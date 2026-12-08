import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from learnflow import db
from learnflow.config import settings
from learnflow.models import Job
from learnflow.services import jobs
from learnflow.worker import tasks


async def test_arq_interruption_leaves_a_durable_attempt_until_expiry(
    sessionmaker_fixture, monkeypatch
):
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker_fixture)
    monkeypatch.setattr(settings, "arq_durable_claims", True)
    tenant = uuid4()
    async with sessionmaker_fixture.begin() as session:
        job = Job(organization_id=tenant, kind="example", idempotency_key="arq-lease")
        session.add(job)

    async def interrupted(session, gateway, claimed):
        claimed.message = "Uncommitted task work"
        await session.flush()
        raise asyncio.CancelledError

    async def must_not_run(*args):
        pytest.fail("An interrupted attempt must not execute again automatically")

    args = (str(job.id), str(tenant), "example")
    with pytest.raises(asyncio.CancelledError):
        await tasks._run(*args, interrupted, ctx={"job_try": 1})
    assert await tasks._run(*args, must_not_run, ctx={"job_try": 2}) == {
        "error": "job_already_claimed"
    }

    async with sessionmaker_fixture.begin() as session:
        claimed = await session.get(Job, job.id)
        assert claimed.status == "running" and claimed.attempts == 1
        assert claimed.message is None
        assert claimed.arq_lease_expires_at is not None
        assert await jobs.expire_arq_claims(session) == 0
        claimed.arq_lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    async with sessionmaker_fixture.begin() as session:
        assert await jobs.expire_arq_claims(session) == 1
    assert await tasks._run(*args, must_not_run, ctx={"job_try": 3}) == {"error": "job_failed"}
    async with sessionmaker_fixture() as session:
        failed = await session.get(Job, job.id)
        assert failed.attempts == 1 and failed.arq_lease_expires_at is None
        assert failed.error == jobs.EXPIRED_ARQ_LEASE and failed.finished_at is not None
