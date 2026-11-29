"""Readiness covers the configured vector database."""

import asyncpg
import pytest
from fastapi import Response

from learnflow.config import settings
from learnflow.main import ready


async def test_readiness_reports_unavailable_vector_store(monkeypatch: pytest.MonkeyPatch):
    async def unavailable(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(settings, "vector_store_backend", "pgvector")
    monkeypatch.setattr(settings, "pgvector_dsn", "postgresql://localhost/test")
    monkeypatch.setattr(asyncpg, "connect", unavailable)
    response = Response()
    result = await ready(response)
    assert response.status_code == 503
    assert result["checks"]["vector_store"] == "error: OSError"
