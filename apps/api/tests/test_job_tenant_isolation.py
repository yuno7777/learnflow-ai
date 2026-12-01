"""Tenant isolation for background-job idempotency."""

import uuid

import pytest

from learnflow.config import settings
from learnflow.errors import Conflict
from learnflow.services import jobs


async def test_idempotency_key_never_returns_another_tenants_job(session, monkeypatch):
    monkeypatch.setattr(settings, "job_queue", "database")
    first_tenant = uuid.uuid4()
    second_tenant = uuid.uuid4()
    original = await jobs.enqueue(session, first_tenant, "example", idempotency_key="same-key")
    repeated = await jobs.enqueue(session, first_tenant, "example", idempotency_key="same-key")
    assert repeated.id == original.id
    with pytest.raises(Conflict):
        await jobs.enqueue(session, second_tenant, "example", idempotency_key="same-key")


async def test_worker_rejects_mismatched_tenant_and_kind(session, monkeypatch):
    monkeypatch.setattr(settings, "job_queue", "database")
    tenant = uuid.uuid4()
    job = await jobs.enqueue(session, tenant, "example", idempotency_key="worker-scope")
    assert await jobs.start(session, job.id, uuid.uuid4(), "example") is None
    assert await jobs.start(session, job.id, tenant, "other") is None
    assert job.status == "queued"
    assert job.attempts == 0
    assert await jobs.start(session, job.id, tenant, "example") is job
    assert job.status == "running"
    assert job.attempts == 1
