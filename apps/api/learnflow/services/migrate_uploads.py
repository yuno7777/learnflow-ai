"""Inventory, migrate, and safely roll back original files between storage backends."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import session_scope
from ..models import AuditLog, Document
from . import audit, uploads

MIGRATION_ACTION = "document.storage.migrate"
ROLLBACK_ACTION = "document.storage.rollback"


@dataclass(frozen=True)
class MigrationResult:
    document_id: str
    status: str
    source: str
    destination: str | None = None
    checksum: str | None = None
    error: str | None = None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def inspect_document(document: Document) -> MigrationResult:
    result, _ = await _verified_source(document)
    return result


async def _verified_source(document: Document) -> tuple[MigrationResult, bytes | None]:
    source = document.storage_path
    if source.startswith("s3://"):
        return MigrationResult(str(document.id), "already_migrated", source), None
    if not source or not await uploads.upload_exists(source):
        return MigrationResult(str(document.id), "missing_source", source), None
    data = await uploads.read_upload(source)
    checksum = _sha256(data)
    if checksum != document.checksum:
        return MigrationResult(
            str(document.id),
            "checksum_mismatch",
            source,
            checksum=checksum,
            error=f"expected {document.checksum}",
        ), None
    if len(data) != document.size_bytes:
        return MigrationResult(
            str(document.id),
            "size_mismatch",
            source,
            checksum=checksum,
            error=f"expected {document.size_bytes} bytes, found {len(data)}",
        ), None
    return MigrationResult(str(document.id), "ready", source, checksum=checksum), data


async def migrate_document(session: AsyncSession, document: Document) -> MigrationResult:
    """Copy one original to S3, verify it, then atomically switch its database pointer."""
    if settings.upload_backend != "s3" or not settings.s3_bucket:
        raise ValueError("UPLOAD_BACKEND=s3 and S3_BUCKET are required for migration")
    inspected, data = await _verified_source(document)
    if data is None:
        return inspected

    suffix = Path(document.filename).suffix or Path(inspected.source).suffix
    destination = await uploads.store_upload(
        document.organization_id, document.id, suffix.lower(), data
    )
    try:
        copied = await uploads.read_upload(destination)
        if _sha256(copied) != document.checksum or len(copied) != document.size_bytes:
            raise RuntimeError("Destination verification failed")
    except Exception:
        await uploads.delete_upload(destination)
        raise

    document.storage_path = destination
    await audit.record(
        session,
        None,
        MIGRATION_ACTION,
        "document",
        str(document.id),
        organization_id=document.organization_id,
        details={
            "source": inspected.source,
            "destination": destination,
            "checksum": document.checksum,
            "size_bytes": document.size_bytes,
            "source_retained": True,
        },
    )
    await session.flush()
    return MigrationResult(
        str(document.id), "migrated", inspected.source, destination, document.checksum
    )


async def rollback_document(session: AsyncSession, document: Document) -> MigrationResult:
    """Restore the last audited filesystem pointer after checking both retained copies."""
    event = await session.scalar(
        select(AuditLog)
        .where(
            AuditLog.organization_id == document.organization_id,
            AuditLog.action == MIGRATION_ACTION,
            AuditLog.resource_type == "document",
            AuditLog.resource_id == str(document.id),
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    if event is None:
        raise ValueError("No audited storage migration exists for this document")
    source = str(event.details.get("source", ""))
    destination = str(event.details.get("destination", ""))
    checksum = str(event.details.get("checksum", ""))
    if document.storage_path != destination:
        raise ValueError("Document no longer points at the audited migration destination")
    if not await uploads.upload_exists(source):
        raise FileNotFoundError("Retained filesystem source is missing")
    if not await uploads.upload_exists(destination):
        raise FileNotFoundError("Migrated object is missing")
    source_data = await uploads.read_upload(source)
    destination_data = await uploads.read_upload(destination)
    if _sha256(source_data) != checksum or _sha256(destination_data) != checksum:
        raise RuntimeError("Rollback verification found a checksum mismatch")

    document.storage_path = source
    await audit.record(
        session,
        None,
        ROLLBACK_ACTION,
        "document",
        str(document.id),
        organization_id=document.organization_id,
        details={
            "source": destination,
            "destination": source,
            "checksum": checksum,
            "object_retained": True,
        },
    )
    await session.flush()
    return MigrationResult(str(document.id), "rolled_back", destination, source, checksum)


async def run(
    tenant: uuid.UUID, *, apply: bool, rollback: uuid.UUID | None
) -> list[MigrationResult]:
    """Run an inventory or one resumable transaction per document mutation."""
    if rollback is not None:
        async with session_scope() as session:
            document = await session.scalar(
                select(Document)
                .where(Document.organization_id == tenant, Document.id == rollback)
                .with_for_update()
            )
            if document is None:
                raise ValueError("Document was not found in the requested tenant")
            return [await rollback_document(session, document)]

    async with session_scope() as session:
        document_ids = list(
            (
                await session.scalars(
                    select(Document.id)
                    .where(Document.organization_id == tenant)
                    .order_by(Document.id)
                )
            ).all()
        )
        if not apply:
            documents = list(
                (
                    await session.scalars(
                        select(Document)
                        .where(Document.organization_id == tenant)
                        .order_by(Document.id)
                    )
                ).all()
            )
            return [await inspect_document(document) for document in documents]

    results: list[MigrationResult] = []
    for document_id in document_ids:
        try:
            async with session_scope() as session:
                document = await session.scalar(
                    select(Document)
                    .where(
                        Document.organization_id == tenant,
                        Document.id == document_id,
                    )
                    .with_for_update()
                )
                if document is None:
                    results.append(
                        MigrationResult(str(document_id), "skipped", "", error="not found")
                    )
                    continue
                results.append(await migrate_document(session, document))
        except Exception as exc:
            results.append(MigrationResult(str(document_id), "error", "", error=str(exc)))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Inventory or migrate retained filesystem originals to configured S3 storage."
    )
    parser.add_argument("--tenant", required=True, type=uuid.UUID)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Copy and switch verified originals")
    mode.add_argument("--rollback-document", type=uuid.UUID)
    args = parser.parse_args()
    try:
        results = asyncio.run(run(args.tenant, apply=args.apply, rollback=args.rollback_document))
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps([asdict(result) for result in results], indent=2, sort_keys=True))
    if args.apply and any(r.status not in {"migrated", "already_migrated"} for r in results):
        parser.exit(
            1, "Some originals were not migrated. Review the JSON report before retrying.\n"
        )


if __name__ == "__main__":
    main()
