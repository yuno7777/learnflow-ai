"""Worker failure handling protects database state."""

import uuid

import pytest

from learnflow import db
from learnflow.models import Course, Job
from learnflow.services import jobs
from learnflow.worker.tasks import _run


async def test_failed_job_rolls_back_body_but_records_failure(sessionmaker_fixture, monkeypatch):
    monkeypatch.setattr(db, "get_sessionmaker", lambda: sessionmaker_fixture)
    tenant = uuid.uuid4()
    async with sessionmaker_fixture() as session:
        course = Course(organization_id=tenant, title="Original", slug="original")
        job = Job(
            organization_id=tenant,
            kind="example",
            status="queued",
            idempotency_key="failure-rollback",
        )
        session.add_all([course, job])
        await session.commit()
        course_id, job_id = course.id, job.id

    async def body(session, gateway, job):
        course = await session.get(Course, course_id)
        course.title = "Partial update"
        await jobs.progress(session, job, 0.5, "Partial progress")
        await session.flush()
        raise RuntimeError("fixture failure")

    with pytest.raises(RuntimeError, match="fixture failure"):
        await _run(str(job_id), str(tenant), "example", body)

    async with sessionmaker_fixture() as session:
        course = await session.get(Course, course_id)
        job = await session.get(Job, job_id)
        assert course.title == "Original"
        assert job.status == "retrying"
        assert job.attempts == 1
        assert job.progress == 0.0
        assert "fixture failure" in job.error
