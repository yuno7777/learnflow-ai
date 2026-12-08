"""Regression coverage for an outage during ARQ enqueue."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from arq.jobs import JobStatus

from learnflow.config import settings
from learnflow.models import Job
from learnflow.services import jobs


@pytest.mark.parametrize("already_queued", [False, True])
async def test_redis_recovery_reuses_the_delivery_id(
    sessionmaker_fixture, monkeypatch, already_queued
):
    monkeypatch.setattr(settings, "job_queue", "arq")
    monkeypatch.setattr(jobs, "get_arq", AsyncMock(side_effect=ConnectionError("offline")))
    tenant = uuid.uuid4()
    document = str(uuid.uuid4())

    async with sessionmaker_fixture.begin() as session:
        job = await jobs.enqueue(
            session, tenant, "ingest_document", idempotency_key="outage", document_id=document
        )
        job_id = job.id
        assert job.status == "queued"
        assert job.arq_job_id is None

    arq = AsyncMock()
    if already_queued:
        arq.enqueue_job.return_value = None
    delivery_id = f"job:{job_id}"
    async with sessionmaker_fixture.begin() as session:
        assert await jobs.recover_undispatched(session, arq) == 1
    arq.enqueue_job.assert_awaited_once_with(
        "ingest_document",
        str(job_id),
        str(tenant),
        _job_id=delivery_id,
        _queue_name=settings.arq_queue_name,
        document_id=document,
    )

    async with sessionmaker_fixture.begin() as session:
        assert await jobs.recover_undispatched(session, arq) == 0
        persisted = await session.get(Job, job_id)
        assert persisted.arq_job_id == delivery_id
        assert persisted.status == "queued"


@pytest.mark.parametrize("commit_job", [False, True])
async def test_deferred_dispatch_publishes_only_committed_jobs(
    sessionmaker_fixture, monkeypatch, commit_job
):
    monkeypatch.setattr(settings, "job_queue", "arq")
    monkeypatch.setattr(settings, "arq_defer_dispatch", True)
    get_arq = AsyncMock()
    monkeypatch.setattr(jobs, "get_arq", get_arq)
    arq = AsyncMock()
    tenant = uuid.uuid4()

    async with sessionmaker_fixture() as producer:
        job = await jobs.enqueue(producer, tenant, "ingest_document", idempotency_key="deferred")
        job_id = job.id
        async with sessionmaker_fixture.begin() as dispatcher:
            assert await jobs.recover_undispatched(dispatcher, arq) == 0
        arq.enqueue_job.assert_not_awaited()
        if commit_job:
            await producer.commit()
        else:
            await producer.rollback()

    async with sessionmaker_fixture.begin() as dispatcher:
        assert await jobs.recover_undispatched(dispatcher, arq) == int(commit_job)
    get_arq.assert_not_awaited()
    if commit_job:
        arq.enqueue_job.assert_awaited_once_with(
            "ingest_document",
            str(job_id),
            str(tenant),
            _job_id=f"job:{job_id}",
            _queue_name=settings.arq_queue_name,
        )
    else:
        arq.enqueue_job.assert_not_awaited()


async def test_lost_delivery_recovery_skips_existing_and_started_jobs(
    sessionmaker_fixture, monkeypatch
):
    monkeypatch.setattr(settings, "job_queue", "arq")
    monkeypatch.setattr(settings, "arq_defer_dispatch", True)
    monkeypatch.setattr(settings, "arq_durable_claims", True)
    arq = AsyncMock()
    tenant = uuid.uuid4()
    past = datetime.now(UTC) - timedelta(minutes=1)

    async with sessionmaker_fixture.begin() as session:
        for status, attempts, due in (
            ("queued", 0, past),
            ("queued", 0, None),
            ("retrying", 1, past),
            ("running", 1, past),
        ):
            delivery_id = str(uuid.uuid4())
            session.add(
                Job(
                    organization_id=tenant,
                    kind="ingest_document",
                    idempotency_key=delivery_id,
                    arq_job_id=delivery_id,
                    status=status,
                    attempts=attempts,
                    arq_reconcile_after=due,
                )
            )

    lookup = AsyncMock(return_value=JobStatus.queued)
    monkeypatch.setattr(jobs.RedisJob, "status", lookup)
    async with sessionmaker_fixture.begin() as session:
        assert await jobs.recover_lost_arq_deliveries(session, arq) == 0
    async with sessionmaker_fixture.begin() as session:
        assert await jobs.recover_lost_arq_deliveries(session, arq) == 0
    lookup.assert_awaited_once()
    arq.enqueue_job.assert_not_awaited()
