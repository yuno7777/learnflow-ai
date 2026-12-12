"""Background job ledger and ARQ Redis queue integration.

===============================================================================
WHAT THIS FILE IS RESPONSIBLE FOR:
===============================================================================
This file manages asynchronous background task scheduling:
1. `Job` Database Ledger: Records every async operation in PostgreSQL *before* enqueuing
   to Redis, guaranteeing auditability even if Redis restarts.
2. Idempotency Key Deduping: Enqueuing with an existing `idempotency_key` immediately
   returns the existing Job record without spawning duplicate background work.
3. ARQ Redis Connection Pool (`get_arq`, `close_arq`): Manages async Redis client for ARQ.
4. Dual Queue Engine Support:
   - `redis`: Production mode with ARQ worker processes consuming Redis streams.
   - `database`: Lightweight single-process mode where `standalone.py` polls PostgreSQL directly.
5. Recover failed publishes from committed, undispatched job rows.
6. Lifecycle Helpers: `start()`, `progress()`, `finish()`, `fail()`.

===============================================================================
WHY DATABASE LEDGER + REDIS QUEUE (Dual-Layer Resilience)?
===============================================================================
Relying solely on Redis for background jobs means in-flight jobs can be lost during Redis
evictions or restarts. By writing a `Job` record to PostgreSQL first, the system maintains
a permanent audit trail, tracks attempt counts, and can reconcile stuck jobs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.jobs import Job as RedisJob
from arq.jobs import JobStatus
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..errors import Conflict
from ..logging import get_logger
from ..models import Job

log = get_logger(__name__)

TERMINAL_STATUSES = frozenset({"failed", "succeeded"})
ARQ_JOB_TIMEOUT_SECONDS = 900
ARQ_LEASE_SECONDS = ARQ_JOB_TIMEOUT_SECONDS + 60
ARQ_RECONCILE_INTERVAL = timedelta(minutes=1)
EXPIRED_ARQ_LEASE = "ARQ execution lease expired. Review possible partial effects before replaying."

_pool: ArqRedis | None = None


async def get_arq() -> ArqRedis:
    """Returns or initializes the singleton ARQ Redis connection pool."""
    global _pool
    if _pool is None:
        _pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    return _pool


async def close_arq() -> None:
    """Gracefully closes the ARQ Redis connection pool on application shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
    _pool = None


async def _publish(arq: ArqRedis, job: Job) -> bool:
    redis_id = f"job:{job.id}"
    delivery = await arq.enqueue_job(
        job.kind,
        str(job.id),
        str(job.organization_id),
        _job_id=redis_id,
        _queue_name=settings.arq_queue_name,
        **job.payload,
    )
    # ARQ returns None if this ID is already queued or has a retained result.
    job.arq_job_id = redis_id
    if settings.arq_defer_dispatch and settings.arq_durable_claims:
        job.arq_reconcile_after = datetime.now(UTC) + ARQ_RECONCILE_INTERVAL
    return delivery is not None


async def recover_undispatched(session: AsyncSession, arq: ArqRedis) -> int:
    """Publish a bounded batch of committed jobs whose initial publish did not finish."""
    if settings.job_queue == "database":
        return 0
    jobs = await session.scalars(
        select(Job)
        .where(Job.status == "queued", Job.arq_job_id.is_(None), Job.is_deleted.is_(False))
        .order_by(Job.created_at, Job.id)
        .limit(25)
        .with_for_update(skip_locked=True)
    )
    dispatched = 0
    for job in jobs:
        try:
            await _publish(arq, job)
        except Exception as exc:
            log.warning(
                "job_dispatch_recovery_failed", job_id=str(job.id), error=type(exc).__name__
            )
            break
        dispatched += 1
    return dispatched


async def recover_lost_arq_deliveries(session: AsyncSession, arq: ArqRedis) -> int:
    """Restore missing Redis deliveries for jobs that have never claimed execution."""
    if settings.job_queue == "database" or not (
        settings.arq_defer_dispatch and settings.arq_durable_claims
    ):
        return 0

    candidates = await session.scalars(
        select(Job)
        .where(
            Job.status == "queued",
            Job.attempts == 0,
            Job.arq_job_id.is_not(None),
            Job.is_deleted.is_(False),
            Job.arq_reconcile_after <= datetime.now(UTC),
        )
        .order_by(Job.arq_reconcile_after, Job.id)
        .limit(25)
        .with_for_update(skip_locked=True)
    )
    republished = 0
    for job in candidates:
        if job.arq_job_id is None:
            continue
        status = await RedisJob(job.arq_job_id, arq, _queue_name=settings.arq_queue_name).status()
        job.arq_reconcile_after = datetime.now(UTC) + ARQ_RECONCILE_INTERVAL
        if status == JobStatus.not_found and await _publish(arq, job):
            republished += 1
    return republished


async def _existing_job(
    session: AsyncSession, organization_id: uuid.UUID, kind: str, idempotency_key: str
) -> Job | None:
    job = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
    if job is not None:
        if job.organization_id != organization_id:
            raise Conflict("Idempotency key is already in use")
        log.info("job_idempotent_hit", kind=kind, job_id=str(job.id))
    return job


async def enqueue(
    session: AsyncSession,
    organization_id: uuid.UUID,
    kind: str,
    *,
    idempotency_key: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    max_attempts: int = 3,
    callback_url: str | None = None,
    **task_kwargs: Any,
) -> Job:
    """Create a job ledger row and publish it inline when configured to do so.

    Args:
        session: Active database session.
        organization_id: Target tenant UUID.
        kind: Task function name (e.g. 'ingest_document', 'run_workflow').
        idempotency_key: Unique string preventing duplicate task dispatch.
        resource_type: Optional entity type (e.g. 'document', 'course').
        resource_id: Optional entity UUID string.
        max_attempts: Max retry attempts before permanent failure.
        callback_url: Optional webhook URL to notify upon completion.
        **task_kwargs: Arguments passed to the worker task function.

    Returns:
        Job: The created or existing Job model instance.
    """
    existing = await _existing_job(session, organization_id, kind, idempotency_key)
    if existing is not None:
        return existing

    # Flush pending caller changes, including any tenant created in this transaction.
    await session.flush()
    # Only the producer that inserts a new ledger row may publish it.
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = (
        insert(Job)
        .values(
            organization_id=organization_id,
            kind=kind,
            status="queued",
            idempotency_key=idempotency_key,
            resource_type=resource_type,
            resource_id=resource_id,
            max_attempts=max_attempts,
            callback_url=callback_url,
            payload=task_kwargs,
        )
        .on_conflict_do_nothing(index_elements=[Job.idempotency_key])
        .returning(Job)
    )
    job = await session.scalar(statement)
    if job is None:
        existing = await _existing_job(session, organization_id, kind, idempotency_key)
        if existing is None:
            raise Conflict("Idempotent job changed during scheduling")
        return existing

    # The standalone worker or the Redis dispatcher reads committed jobs.
    if settings.job_queue == "database" or settings.arq_defer_dispatch:
        return job

    # An outage leaves the ledger row queued for recovery after commit.
    try:
        await _publish(await get_arq(), job)
    except Exception as exc:
        log.warning(
            "job_dispatch_deferred", job_id=str(job.id), kind=kind, error=type(exc).__name__
        )
    return job


async def _lock_job(
    session: AsyncSession, job_id: uuid.UUID, organization_id: uuid.UUID, kind: str
) -> Job | None:
    return await session.scalar(
        select(Job)
        .where(
            Job.id == job_id,
            Job.organization_id == organization_id,
            Job.kind == kind,
            Job.is_deleted.is_(False),
        )
        .with_for_update()
    )


def _mark_running(job: Job) -> None:
    job.status = "running"
    job.attempts += 1
    job.started_at = datetime.now(UTC)
    job.progress = 0.0
    job.retry_after = None


async def start(
    session: AsyncSession, job_id: uuid.UUID, organization_id: uuid.UUID, kind: str
) -> Job | None:
    """Lock and start a job that uses the existing single-transaction path."""
    job = await _lock_job(session, job_id, organization_id, kind)
    if job is not None and job.status not in TERMINAL_STATUSES and job.arq_lease_expires_at is None:
        _mark_running(job)
        await session.flush()
    return job


async def claim_arq(
    session: AsyncSession, job_id: uuid.UUID, organization_id: uuid.UUID, kind: str
) -> tuple[Job | None, datetime | None]:
    """Record ownership and the attempt in a transaction before task effects begin."""
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=ARQ_LEASE_SECONDS)
    job = await session.scalar(
        update(Job)
        .where(
            Job.id == job_id,
            Job.organization_id == organization_id,
            Job.kind == kind,
            Job.is_deleted.is_(False),
            Job.status.in_(("queued", "retrying")),
            Job.attempts < Job.max_attempts,
        )
        .values(
            status="running",
            attempts=Job.attempts + 1,
            started_at=now,
            progress=0.0,
            arq_lease_expires_at=expiry,
            arq_reconcile_after=None,
            retry_after=None,
            finished_at=None,
        )
        .returning(Job)
    )
    if job is not None:
        return job, expiry
    job = await _lock_job(session, job_id, organization_id, kind)
    if job and job.status in {"queued", "retrying"} and job.attempts >= job.max_attempts:
        await fail(session, job, "ARQ job exhausted its attempt limit", retryable=False)
    return job, None


async def lock_arq_claim(
    session: AsyncSession,
    job_id: uuid.UUID,
    organization_id: uuid.UUID,
    kind: str,
    expiry: datetime,
) -> Job | None:
    """Hold the ledger row throughout execution only if this claim is still active."""
    eligible = (
        Job.id == job_id,
        Job.organization_id == organization_id,
        Job.kind == kind,
        Job.is_deleted.is_(False),
        Job.status == "running",
        Job.arq_lease_expires_at == expiry,
        Job.arq_lease_expires_at > datetime.now(UTC),
    )
    if session.get_bind().dialect.name == "sqlite":
        # SQLite has no row lock. A guarded write holds its writer lock through execution.
        return await session.scalar(
            update(Job).where(*eligible).values(arq_lease_expires_at=expiry).returning(Job)
        )
    return await session.scalar(select(Job).where(*eligible).with_for_update())


async def expire_arq_claims(session: AsyncSession) -> int:
    """Record stale ARQ attempts for review while skipping active Postgres row locks."""
    expired = await session.scalars(
        select(Job)
        .where(
            Job.status == "running",
            Job.is_deleted.is_(False),
            Job.arq_lease_expires_at <= datetime.now(UTC),
        )
        .order_by(Job.arq_lease_expires_at, Job.id)
        .limit(25)
        .with_for_update(skip_locked=True)
    )
    jobs = expired.all()
    for job in jobs:
        await fail(session, job, EXPIRED_ARQ_LEASE, retryable=False)
    return len(jobs)


async def progress(
    session: AsyncSession, job: Job, value: float, message: str | None = None
) -> None:
    """Updates job progress float [0.0, 1.0] and status message."""
    job.progress = max(0.0, min(1.0, value))
    if message:
        job.message = message[:500]
    await session.flush()


async def finish(session: AsyncSession, job: Job, *, result: dict[str, Any] | None = None) -> None:
    """Marks a job successfully finished with result dictionary."""
    job.status = "succeeded"
    job.progress = 1.0
    job.result = result or {}
    job.finished_at = datetime.now(UTC)
    job.arq_lease_expires_at = None
    job.retry_after = None
    await session.flush()


async def fail(session: AsyncSession, job: Job, error: str, *, retryable: bool = True) -> None:
    """Persist a failure, retrying only when the active executor will redeliver it."""
    should_retry = retryable and job.attempts < job.max_attempts
    job.status = "retrying" if should_retry else "failed"
    job.error = error[:2000]
    job.finished_at = datetime.now(UTC)
    job.arq_lease_expires_at = None
    if should_retry:
        exponent = max(0, job.attempts - 1)
        delay = min(
            settings.job_retry_base_seconds * (2**exponent),
            settings.job_retry_max_seconds,
        )
        job.retry_after = datetime.now(UTC) + timedelta(seconds=delay)
    else:
        job.retry_after = None
    await session.flush()
