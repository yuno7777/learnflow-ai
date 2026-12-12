"""ARQ retries delivery that arrives before the job ledger is visible."""

import uuid

import pytest
from arq import Retry

from learnflow.models import Job
from learnflow.services import jobs
from learnflow.worker import tasks


async def test_missing_job_is_retried_and_then_executed(client, org_a, session, monkeypatch):
    tenant = uuid.UUID(org_a["organization_id"])
    job = Job(
        organization_id=tenant,
        kind="example",
        status="queued",
        idempotency_key="visibility-race",
        payload={},
    )
    session.add(job)
    await session.commit()
    original_start = jobs.start
    calls = 0
    executions = 0

    async def delayed_start(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return await original_start(*args)

    async def body(_session, _gateway, _job):
        nonlocal executions
        executions += 1
        return {"ok": True}

    monkeypatch.setattr(jobs, "start", delayed_start)
    with pytest.raises(Retry):
        await tasks._run(str(job.id), str(tenant), "example", body, ctx={"job_try": 1})
    assert executions == 0

    result = await tasks._run(str(job.id), str(tenant), "example", body, ctx={"job_try": 2})
    assert result == {"ok": True}
    assert executions == 1


async def test_retry_does_not_run_a_job_for_the_wrong_tenant_or_kind(client, org_a, org_b, session):
    tenant = uuid.UUID(org_a["organization_id"])
    job = Job(
        organization_id=tenant,
        kind="example",
        status="queued",
        idempotency_key="retry-scope",
        payload={},
    )
    session.add(job)
    await session.commit()

    async def body(*_args):
        pytest.fail("An out-of-scope job must not execute")

    for target_tenant, kind in (
        (uuid.UUID(org_b["organization_id"]), "example"),
        (tenant, "other"),
    ):
        with pytest.raises(Retry):
            await tasks._run(str(job.id), str(target_tenant), kind, body, ctx={"job_try": 1})
    await session.refresh(job)
    assert job.status == "queued"
    assert job.attempts == 0


@pytest.mark.parametrize(
    ("status", "expected_result"),
    [("succeeded", {"ok": True}), ("failed", {"error": "job_failed"})],
)
async def test_redelivery_does_not_restart_a_terminal_job(
    client, org_a, session, status, expected_result
):
    tenant = uuid.UUID(org_a["organization_id"])
    job = Job(
        organization_id=tenant,
        kind="example",
        status=status,
        idempotency_key="terminal-delivery",
        attempts=1,
        result={"ok": True} if status == "succeeded" else {},
    )
    session.add(job)
    await session.commit()

    async def body(*_args):
        pytest.fail("A terminal job must not execute again")

    result = await tasks._run(str(job.id), str(tenant), "example", body, ctx={"job_try": 2})

    assert result == expected_result
    await session.refresh(job)
    assert job.status == status
    assert job.attempts == 1


async def test_arq_exception_is_recorded_as_terminal_failure(client, org_a, session):
    tenant = uuid.UUID(org_a["organization_id"])
    job = Job(
        organization_id=tenant,
        kind="example",
        status="queued",
        idempotency_key="arq-terminal-failure",
        payload={},
        max_attempts=3,
    )
    session.add(job)
    await session.commit()

    async def body(*_args):
        raise RuntimeError("permanent failure")

    with pytest.raises(RuntimeError, match="permanent failure"):
        await tasks._run(str(job.id), str(tenant), "example", body, ctx={"job_try": 1})

    await session.refresh(job)
    assert job.status == "failed"
    assert job.attempts == 1
    assert job.error == "RuntimeError: permanent failure"
    assert job.finished_at is not None


async def test_database_worker_exception_remains_retryable(client, org_a, session):
    tenant = uuid.UUID(org_a["organization_id"])
    job = Job(
        organization_id=tenant,
        kind="example",
        status="queued",
        idempotency_key="database-retryable-failure",
        payload={},
        max_attempts=3,
    )
    session.add(job)
    await session.commit()

    async def body(*_args):
        raise RuntimeError("transient failure")

    with pytest.raises(RuntimeError, match="transient failure"):
        await tasks._run(str(job.id), str(tenant), "example", body, ctx={})

    await session.refresh(job)
    assert job.status == "retrying"
    assert job.attempts == 1
    assert job.error == "RuntimeError: transient failure"
    assert job.retry_after is not None


async def test_database_retry_backoff_is_bounded(client, org_a, session, monkeypatch):
    tenant = uuid.UUID(org_a["organization_id"])
    monkeypatch.setattr(jobs.settings, "job_retry_base_seconds", 10)
    monkeypatch.setattr(jobs.settings, "job_retry_max_seconds", 25)
    job = Job(
        organization_id=tenant,
        kind="example",
        status="running",
        idempotency_key="bounded-backoff",
        attempts=4,
        max_attempts=5,
    )
    session.add(job)
    await session.flush()

    before = jobs.datetime.now(jobs.UTC)
    await jobs.fail(session, job, "temporary", retryable=True)

    assert job.status == "retrying"
    assert job.retry_after is not None
    assert 24 <= (job.retry_after - before).total_seconds() <= 26
