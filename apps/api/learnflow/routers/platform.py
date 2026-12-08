"""Platform operations: API keys, audit logging, background jobs, and integration health router.

===============================================================================
WHAT THIS FILE IS RESPONSIBLE FOR:
===============================================================================
This file provides administrative platform tools:
1. API Keys (`/api-keys`):
   - Generates machine API keys (`lf_live_...`).
   - Secret Masking: Raw secret is returned once on creation (`APIKeyCreated`); only prefix
     (`lf_live_...`) and SHA-256 hash are stored.
   - Revocation: Flags `revoked_at = now`.
2. Audit Trail (`/audit-logs`): Filterable compliance log of security actions across the tenant.
3. Background Jobs (`/jobs`): Inspects progress, status, and results of async ARQ tasks.
4. Integrations Health (`/integrations`): Probes connected infrastructure components
   (LLM provider, Embeddings, ChromaDB vector collection count, Redis connection, n8n cluster
   health).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, status

from ..automation import n8n_client
from ..config import settings
from ..deps import PrincipalDep, RepoDep, SessionDep, require
from ..errors import Conflict, Forbidden, NotFound
from ..models import APIKey, AuditLog, Job
from ..rag.vectorstore import get_vector_store
from ..redis_client import get_redis
from ..schemas.automation import (
    APIKeyCreate,
    APIKeyCreated,
    APIKeyOut,
    AuditLogOut,
    JobOut,
    JobReplayRequest,
)
from ..schemas.common import Page, PageParams, page_params
from ..security import generate_api_key
from ..services import audit, jobs

keys_router = APIRouter(prefix="/api-keys", tags=["platform"])
audit_router = APIRouter(prefix="/audit-logs", tags=["platform"])
jobs_router = APIRouter(prefix="/jobs", tags=["platform"])
integrations_router = APIRouter(prefix="/integrations", tags=["platform"])


# -----------------------------------------------------------------------------
# API Key Management
# -----------------------------------------------------------------------------


@keys_router.get(
    "",
    response_model=Page[APIKeyOut],
    dependencies=[Depends(require("apikey:manage"))],
    summary="List API keys (hashes are never returned)",
)
async def list_keys(repo: RepoDep, params: PageParams = Depends(page_params)) -> Page[APIKeyOut]:
    """Lists machine API keys created for this organization."""
    items, total = await repo.list(
        APIKey, sort=params.sort, limit=params.limit, offset=params.offset
    )
    return Page(
        items=[APIKeyOut.model_validate(i) for i in items],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@keys_router.post(
    "",
    response_model=APIKeyCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require("apikey:manage"))],
    summary="Create an API key — the raw value is shown once",
)
async def create_key(
    body: APIKeyCreate,
    repo: RepoDep,
    session: SessionDep,
    principal: PrincipalDep,
    request: Request,
) -> APIKeyCreated:
    """Generates a new API key. Raw token is returned only once in response."""
    raw, prefix, key_hash = generate_api_key()
    record = repo.add(
        APIKey(
            name=body.name,
            prefix=prefix,
            key_hash=key_hash,
            scopes=body.scopes,
            created_by=principal.user.id if principal.user else None,
            expires_at=(
                datetime.now(UTC) + timedelta(days=body.expires_in_days)
                if body.expires_in_days
                else None
            ),
        )
    )
    await repo.flush()
    await audit.record(
        session,
        principal,
        "api_key.create",
        "api_key",
        str(record.id),
        request=request,
        details={"name": body.name, "prefix": prefix},
    )
    return APIKeyCreated(**APIKeyOut.model_validate(record).model_dump(), key=raw)


@keys_router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require("apikey:manage"))],
    summary="Revoke an API key",
)
async def revoke_key(
    key_id: uuid.UUID, repo: RepoDep, session: SessionDep, principal: PrincipalDep, request: Request
) -> None:
    """Revokes an API key, immediately blocking all future requests using this token."""
    record = await repo.get(APIKey, key_id)
    if record.revoked_at is not None:
        raise Conflict("Key is already revoked")
    record.revoked_at = datetime.now(UTC)
    await repo.flush()
    await audit.record(
        session, principal, "api_key.revoke", "api_key", str(key_id), request=request
    )


# -----------------------------------------------------------------------------
# Audit Log Endpoints
# -----------------------------------------------------------------------------


@audit_router.get(
    "",
    response_model=Page[AuditLogOut],
    dependencies=[Depends(require("audit:read"))],
    summary="Audit trail",
)
async def list_audit(
    repo: RepoDep,
    params: PageParams = Depends(page_params),
    action: str | None = Query(None),
    resource_type: str | None = Query(None),
) -> Page[AuditLogOut]:
    """Queries immutable audit trail records with filters on action and entity type."""
    where = []
    if action:
        where.append(AuditLog.action == action)
    if resource_type:
        where.append(AuditLog.resource_type == resource_type)
    items, total = await repo.list(
        AuditLog, where=where, sort=params.sort, limit=params.limit, offset=params.offset
    )
    return Page(
        items=[AuditLogOut.model_validate(i) for i in items],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


# -----------------------------------------------------------------------------
# Background Job Status Endpoints
# -----------------------------------------------------------------------------


@jobs_router.get("", response_model=Page[JobOut], summary="Background jobs")
async def list_jobs(
    repo: RepoDep,
    params: PageParams = Depends(page_params),
    job_status: str | None = Query(None, alias="status"),
    kind: str | None = Query(None),
) -> Page[JobOut]:
    """Lists background jobs from the PostgreSQL ledger."""
    where = []
    if job_status:
        where.append(Job.status == job_status)
    if kind:
        where.append(Job.kind == kind)
    items, total = await repo.list(
        Job, where=where, sort=params.sort, limit=params.limit, offset=params.offset
    )
    return Page(
        items=[JobOut.model_validate(i) for i in items],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@jobs_router.get("/{job_id}", response_model=JobOut, summary="Job status and progress")
async def get_job(job_id: uuid.UUID, repo: RepoDep) -> Job:
    """Returns status, progress percentage, and error messages for a background job."""
    return await repo.get(Job, job_id)


@jobs_router.post(
    "/{job_id}/replay",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require("job:replay"))],
    summary="Request a new attempt for a failed content transformation",
)
async def replay_job(
    job_id: uuid.UUID,
    body: JobReplayRequest,
    repo: RepoDep,
    session: SessionDep,
    principal: PrincipalDep,
    request: Request,
) -> Job:
    if principal.user is None:
        raise Forbidden("Job replay requires a signed-in administrator")
    original = await repo.get(Job, job_id)
    if original.is_deleted:
        raise NotFound("Job not found")
    if original.status != "failed" or original.kind != "transform_content" or original.callback_url:
        raise Conflict("Only failed content transformations without callbacks can be replayed")
    document_ids = original.payload.get("document_ids")
    output_type = original.payload.get("output_type")
    instructions = original.payload.get("instructions", "")
    if not isinstance(document_ids, list) or not document_ids or not isinstance(output_type, str):
        raise Conflict("Original job has no replayable input")
    if not all(isinstance(item, str) for item in document_ids) or not isinstance(instructions, str):
        raise Conflict("Original job has no replayable input")

    replay = await jobs.enqueue(
        session,
        repo.organization_id,
        original.kind,
        idempotency_key=f"operator-replay:{original.id}",
        resource_type=original.resource_type,
        resource_id=original.resource_id,
        max_attempts=1,
        document_ids=document_ids,
        output_type=output_type,
        instructions=instructions,
    )
    await audit.record(
        session,
        principal,
        "job.replay_requested",
        "job",
        str(original.id),
        request=request,
        details={"replay_job_id": str(replay.id), "reason": body.reason},
    )
    return replay


# -----------------------------------------------------------------------------
# Infrastructure Health & Integrations
# -----------------------------------------------------------------------------


@integrations_router.get("", summary="Connected service health and configuration")
async def integrations(repo: RepoDep) -> dict[str, dict]:
    """Pings and reports readiness of connected infrastructure (Redis, ChromaDB, n8n)."""
    try:
        redis_ok = bool(await get_redis().ping())
    except Exception:
        redis_ok = False
    try:
        vector_count = await get_vector_store().count(repo.organization_id)
        vector_ok = True
    except Exception:
        vector_count, vector_ok = 0, False

    return {
        "llm": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
            "fallback": settings.llm_fallback_provider,
            "configured": settings.llm_provider == "mock"
            or bool(settings.openai_api_key)
            or settings.llm_provider == "ollama",
        },
        "embeddings": {
            "provider": settings.embedding_provider,
            "model": settings.embedding_model,
        },
        "vector_store": {
            "engine": "pgvector" if settings.vector_store_backend == "pgvector" else "chromadb",
            "healthy": vector_ok,
            "vectors": vector_count,
        },
        "redis": {"healthy": redis_ok},
        "n8n": {"base_url": settings.n8n_base_url, "healthy": await n8n_client.health()},
        "email": {"adapter": "smtp" if settings.smtp_host else "mock"},
    }
