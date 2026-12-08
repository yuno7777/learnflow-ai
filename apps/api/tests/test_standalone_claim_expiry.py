from datetime import UTC, datetime, timedelta
from uuid import uuid4

from learnflow import db
from learnflow.models import Job
from learnflow.worker import standalone


async def test_claim_timestamps_and_expiry(sessionmaker_fixture, monkeypatch):
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker_fixture)
    old = datetime.now(UTC) - timedelta(seconds=standalone.CLAIM_TIMEOUT_SECONDS + 60)
    tenant = uuid4()
    async with sessionmaker_fixture.begin() as session:
        abandoned = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key="abandoned",
            status="running",
            started_at=old,
            attempts=1,
        )
        legacy = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key="legacy",
            status="running",
            updated_at=old,
        )
        queued = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key="queued",
            status="queued",
        )
        redis = Job(
            organization_id=tenant,
            kind="transform_content",
            idempotency_key="redis",
            status="running",
            started_at=old,
            arq_job_id="job:arq",
        )
        session.add_all([abandoned, legacy, queued, redis])

    claimed = await standalone._claim()
    assert claimed is not None and claimed[0] == str(queued.id)
    assert await standalone._expire_abandoned_claims() == 2
    assert await standalone._expire_abandoned_claims() == 0

    async with sessionmaker_fixture() as session:
        for job in (abandoned, legacy):
            saved = await session.get(Job, job.id)
            assert saved.status == "failed"
            assert saved.error == standalone.EXPIRED_CLAIM_ERROR
            assert saved.finished_at is not None
            assert saved.attempts == job.attempts
        saved = await session.get(Job, queued.id)
        assert saved.status == "running"
        assert saved.started_at is not None
        assert (await session.get(Job, redis.id)).status == "running"
