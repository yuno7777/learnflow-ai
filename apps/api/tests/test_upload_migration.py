"""Checksum-gated and audited original-file migration coverage."""

from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from learnflow.config import settings
from learnflow.models import AuditLog, Document
from learnflow.services import migrate_uploads, uploads

from .test_ingestion_and_rag import _create_kb, _upload
from .test_upload_storage import FakeS3


async def _filesystem_document(client, org, session) -> Document:
    kb_id = await _create_kb(client, org)
    uploaded = await _upload(client, org, kb_id)
    return await session.get(Document, UUID(uploaded["id"]))


def _use_fake_s3(monkeypatch):
    fake = FakeS3()

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(settings, "upload_backend", "s3")
    monkeypatch.setattr(settings, "s3_bucket", "learnflow-private")
    monkeypatch.setattr(settings, "s3_prefix", "originals")
    monkeypatch.setattr(uploads, "_s3_client", client)
    return fake


async def test_migration_verifies_copy_and_records_audit(client, org_a, session, monkeypatch):
    document = await _filesystem_document(client, org_a, session)
    source = document.storage_path
    _use_fake_s3(monkeypatch)

    result = await migrate_uploads.migrate_document(session, document)

    assert result.status == "migrated"
    assert result.source == source
    assert result.destination == document.storage_path
    assert document.storage_path.startswith("s3://learnflow-private/originals/")
    assert Path(source).is_file()
    assert await uploads.read_upload(document.storage_path) == Path(source).read_bytes()
    event = await session.scalar(
        select(AuditLog).where(AuditLog.action == migrate_uploads.MIGRATION_ACTION)
    )
    assert event is not None
    assert event.organization_id == document.organization_id
    assert event.details["source"] == source
    assert event.details["destination"] == document.storage_path
    assert event.details["source_retained"] is True

    repeated = await migrate_uploads.migrate_document(session, document)
    assert repeated.status == "already_migrated"


async def test_migration_refuses_corrupted_source(client, org_a, session, monkeypatch):
    document = await _filesystem_document(client, org_a, session)
    Path(document.storage_path).write_bytes(b"corrupted")
    _use_fake_s3(monkeypatch)

    result = await migrate_uploads.migrate_document(session, document)

    assert result.status == "checksum_mismatch"
    assert not document.storage_path.startswith("s3://")


async def test_rollback_verifies_and_retains_both_copies(client, org_a, session, monkeypatch):
    document = await _filesystem_document(client, org_a, session)
    source = document.storage_path
    _use_fake_s3(monkeypatch)
    migrated = await migrate_uploads.migrate_document(session, document)

    rolled_back = await migrate_uploads.rollback_document(session, document)

    assert rolled_back.status == "rolled_back"
    assert document.storage_path == source
    assert await uploads.upload_exists(migrated.destination or "")
    assert Path(source).is_file()
    actions = (
        await session.scalars(
            select(AuditLog.action)
            .where(
                AuditLog.resource_id == str(document.id),
                AuditLog.action.in_(
                    [
                        migrate_uploads.MIGRATION_ACTION,
                        migrate_uploads.ROLLBACK_ACTION,
                    ]
                ),
            )
            .order_by(AuditLog.created_at, AuditLog.id)
        )
    ).all()
    assert actions == [migrate_uploads.MIGRATION_ACTION, migrate_uploads.ROLLBACK_ACTION]


async def test_invalid_size_never_writes_an_object(client, org_a, session, monkeypatch):
    document = await _filesystem_document(client, org_a, session)
    document.size_bytes += 1
    fake = _use_fake_s3(monkeypatch)
    result = await migrate_uploads.migrate_document(session, document)
    assert result.status == "size_mismatch"
    assert not fake.objects


def test_partial_migration_reports_failure_after_printing_results(monkeypatch, capsys):
    async def partial(*args, **kwargs):
        return [
            migrate_uploads.MigrationResult("one", "migrated", "first"),
            migrate_uploads.MigrationResult("two", "missing_source", "second"),
        ]

    monkeypatch.setattr(migrate_uploads, "run", partial)
    monkeypatch.setattr("sys.argv", ["migrate", "--tenant", str(UUID(int=1)), "--apply"])
    with pytest.raises(SystemExit) as error:
        migrate_uploads.main()
    assert error.value.code == 1
    report = capsys.readouterr().out
    assert "migrated" in report and "missing_source" in report
