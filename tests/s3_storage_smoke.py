"""Exercise storage migration against real Postgres and S3-compatible storage."""

import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from learnflow.config import settings
from learnflow.db import session_scope
from learnflow.models import AuditLog, Document, KnowledgeBase, Organization
from learnflow.services import migrate_uploads, uploads


async def main() -> None:
    assert settings.upload_backend == "s3"
    assert settings.s3_bucket
    async with uploads._s3_client() as client:
        await client.create_bucket(Bucket=settings.s3_bucket)

    tenant_id, knowledge_base_id, document_id = uuid4(), uuid4(), uuid4()
    content = b"%PDF-1.7 LearnFlow S3 lifecycle smoke"
    source = Path(settings.upload_dir) / tenant_id.hex / f"{document_id.hex}.pdf"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(content)

    async with session_scope() as session:
        session.add(
            Organization(id=tenant_id, name="S3 migration smoke", slug=f"s3-{tenant_id.hex}")
        )
        # These fixtures use raw foreign keys, so insert each parent before its child.
        await session.flush()
        session.add(
            KnowledgeBase(
                id=knowledge_base_id,
                organization_id=tenant_id,
                name="Migration smoke",
                embedding_model="text-embedding-3-small",
                chunk_size_tokens=700,
                chunk_overlap_tokens=100,
            )
        )
        await session.flush()
        session.add(
            Document(
                id=document_id,
                organization_id=tenant_id,
                knowledge_base_id=knowledge_base_id,
                filename="migration-smoke.pdf",
                content_type="application/pdf",
                size_bytes=len(content),
                checksum=hashlib.sha256(content).hexdigest(),
                storage_path=str(source),
            )
        )

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        migrated = await migrate_uploads.migrate_document(session, document)
        assert migrated.status == "migrated"
        assert migrated.destination
        location = migrated.destination

    assert source.is_file()
    assert await uploads.upload_exists(location)
    assert await uploads.read_upload(location) == content

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        rolled_back = await migrate_uploads.rollback_document(session, document)
        assert rolled_back.status == "rolled_back"

    async with session_scope() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        assert document.storage_path == str(source)
        audit_count = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.resource_id == str(document_id),
                AuditLog.action.in_(
                    [migrate_uploads.MIGRATION_ACTION, migrate_uploads.ROLLBACK_ACTION]
                ),
            )
        )
        assert audit_count == 2

    assert source.is_file()
    assert await uploads.upload_exists(location)
    await uploads.delete_upload(location)
    source.unlink()

    async with uploads._s3_client() as client:
        await client.delete_bucket(Bucket=settings.s3_bucket)


if __name__ == "__main__":
    asyncio.run(main())
