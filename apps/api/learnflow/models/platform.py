"""API keys, audit logging, refresh tokens, and the background job ledger.

===============================================================================
WHAT THIS FILE IS RESPONSIBLE FOR:
===============================================================================
This file defines system-level operational and authentication models:
1. `APIKey`: Machine integration credentials, storing SHA-256 hash and display prefix.
2. `AuditLog`: Immutable record of sensitive actions performed by users/API keys.
3. `RefreshToken`: Single-use rotating refresh tokens stored as SHA-256 hashes.
4. `Job`: Persistent state and progress tracking ledger for all background tasks
   (ingestion, generation, evaluation, workflows).

===============================================================================
HOW IT CONNECTS TO THE REST OF THE PROJECT:
===============================================================================
- `routers/auth.py`: Creates, queries, and revokes `RefreshToken` rows during login/refresh.
- `routers/platform.py`: Manages `APIKey` and queries `Job` status.
- `services/audit.py`: Writes `AuditLog` rows when significant mutations occur.
- `services/jobs.py` & `worker/tasks.py`: Update `Job` status, progress, and results.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Entity, TenantEntity


class APIKey(TenantEntity):
    """Machine authentication key (e.g. `lf_...`) used by external scripts and n8n."""

    __tablename__ = "api_keys"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    scopes: Mapped[list[Any]] = mapped_column(default=list, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(TenantEntity):
    """Immutable audit trail recording administrative actions (user invites, course publishing)."""

    __tablename__ = "audit_logs"

    actor_type: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # "user" | "api_key" | "system"
    actor_id: Mapped[str | None] = mapped_column(String(64))
    actor_label: Mapped[str | None] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(60), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(64), index=True)
    request_id: Mapped[str | None] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class RefreshToken(Entity):
    """Single-use rotating refresh token for issuing new access JWTs."""

    __tablename__ = "refresh_tokens"

    # Retain the original identifier even if the membership is later removed.
    membership_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    session_version: Mapped[str | None] = mapped_column(String(32))

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(300))


class Job(TenantEntity):
    """Database ledger for tracking background task status, progress, and errors.

    Used by ARQ workers and standalone pollers to persist job state independently of Redis.
    """

    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_job_idempotency"),)

    arq_job_id: Mapped[str | None] = mapped_column(String(80), index=True)
    arq_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    arq_reconcile_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    kind: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False, index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    message: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(60))
    resource_id: Mapped[str | None] = mapped_column(String(64), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    callback_url: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
