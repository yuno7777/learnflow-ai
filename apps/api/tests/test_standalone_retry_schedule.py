"""Durable retry scheduling for the database worker."""

import uuid
from datetime import UTC, datetime, timedelta

from learnflow import db
from learnflow.models import Job
from learnflow.worker import standalone


async def test_claim_skips_retry_until_persisted_schedule_is_due(sessionmaker_fixture, monkeypatch):
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker_fixture)
    tenant = uuid.uuid4()
    due_id = uuid.uuid4()
    future_id = uuid.uuid4()
    now = datetime.now(UTC)
    async with sessionmaker_fixture.begin() as session:
        session.add_all(
            [
                Job(
                    id=future_id,
                    organization_id=tenant,
                    kind="ingest_document",
                    idempotency_key="future-retry",
                    status="retrying",
                    attempts=1,
                    retry_after=now + timedelta(minutes=5),
                ),
                Job(
                    id=due_id,
                    organization_id=tenant,
                    kind="ingest_document",
                    idempotency_key="due-retry",
                    status="retrying",
                    attempts=1,
                    retry_after=now - timedelta(seconds=1),
                ),
            ]
        )

    claimed = await standalone._claim()

    assert claimed is not None
    assert claimed[0] == str(due_id)
    async with sessionmaker_fixture() as session:
        due = await session.get(Job, due_id)
        future = await session.get(Job, future_id)
        assert due.status == "running"
        assert due.retry_after is None
        assert future.status == "retrying"


async def test_claim_accepts_legacy_retry_without_schedule(sessionmaker_fixture, monkeypatch):
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker_fixture)
    tenant = uuid.uuid4()
    job_id = uuid.uuid4()
    async with sessionmaker_fixture.begin() as session:
        session.add(
            Job(
                id=job_id,
                organization_id=tenant,
                kind="ingest_document",
                idempotency_key="legacy-retry",
                status="retrying",
                attempts=1,
                retry_after=None,
            )
        )

    claimed = await standalone._claim()

    assert claimed is not None
    assert claimed[0] == str(job_id)
