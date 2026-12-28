"""Admission controls applied before storing or dispatching a document."""

import asyncio
from asyncio import open_connection
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..errors import AppError, Conflict, ValidationFailed
from ..models import Document, DocumentStatus, Organization


class UploadQuotaExceeded(Conflict):
    code = "upload_quota_exceeded"


class ScanUnavailable(AppError):
    status_code = 503
    code = "scan_unavailable"


async def enforce_upload_quota(session: AsyncSession, organization_id: UUID, size: int) -> None:
    """Serialize admission until the caller commits the document in this transaction."""
    quota = settings.upload_quota_bytes
    if not quota:
        return
    tenant = Organization.id == organization_id
    if session.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Acquire the writer lock without touching timestamps.
        await session.execute(
            update(Organization)
            .where(tenant)
            .values(name=Organization.name, updated_at=Organization.updated_at)
            .execution_options(synchronize_session=False)
        )
    else:
        # PostgreSQL FOR NO KEY UPDATE allows concurrent foreign key checks.
        await session.execute(select(Organization.id).where(tenant).with_for_update(key_share=True))
    # A separate statement sees the preceding writer's commit under READ COMMITTED.
    used = await session.scalar(
        select(func.sum(Document.size_bytes)).where(
            Document.organization_id == organization_id, Document.status != DocumentStatus.deleted
        )
    )
    if (used or 0) + size > quota:
        raise UploadQuotaExceeded("This upload would exceed the organization's storage quota")


async def scan_upload(data: bytes) -> None:
    """Require a clean clamd INSTREAM verdict whenever scanning is enabled."""
    if not settings.clamav_enabled:
        return
    if len(data) > settings.max_upload_bytes:
        raise ValidationFailed("File exceeds upload size limit")
    unavailable = "File scanning is temporarily unavailable. Please try again later."
    try:
        async with asyncio.timeout(settings.clamav_timeout_seconds):
            reader, writer = await open_connection(
                settings.clamav_host, settings.clamav_port, limit=1024
            )
            try:
                writer.write(b"zINSTREAM\0")
                for offset in range(0, len(data), 65536):
                    chunk = data[offset : offset + 65536]
                    writer.write(len(chunk).to_bytes(4, "big"))
                    writer.write(chunk)
                    await writer.drain()
                writer.write(bytes(4))
                await writer.drain()
                verdict = await reader.readuntil(b"\0")
            finally:
                writer.close()
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
        raise ScanUnavailable(unavailable) from exc
    if verdict.startswith(b"stream: ") and verdict.endswith(b" FOUND\0"):
        raise ValidationFailed("The uploaded file failed its malware scan")
    if verdict != b"stream: OK\0":
        raise ScanUnavailable(unavailable)
