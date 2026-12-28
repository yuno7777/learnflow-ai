"""Explicit integration run against a migrated, disposable local PostgreSQL database."""

import os

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from .test_upload_controls import test_parallel_uploads_cannot_exceed_quota as exercise_race


@pytest.fixture
async def engine():
    url = make_url(os.environ["DATABASE_URL"])
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host not in {"localhost", "127.0.0.1"}
        or url.database != "learnflow_test"
        or url.query
    ):
        pytest.fail("Expected disposable local learnflow_test database")
    db = create_async_engine(url, isolation_level="READ COMMITTED")
    try:
        yield db
    finally:
        await db.dispose()


async def test_postgres_quota(client, org_a, monkeypatch, queued_jobs):
    await exercise_race(client, org_a, monkeypatch, queued_jobs)
