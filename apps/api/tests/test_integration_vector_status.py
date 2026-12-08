from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from learnflow.config import settings
from learnflow.routers import platform

from .conftest import auth


@pytest.mark.parametrize(
    ("backend", "probe", "expected"),
    [
        (
            "chroma",
            AsyncMock(return_value=7),
            {"engine": "chromadb", "healthy": True, "vectors": 7},
        ),
        (
            "pgvector",
            AsyncMock(return_value=4),
            {"engine": "pgvector", "healthy": True, "vectors": 4},
        ),
        (
            "pgvector",
            AsyncMock(side_effect=OSError),
            {"engine": "pgvector", "healthy": False, "vectors": 0},
        ),
    ],
)
async def test_vector_integration_status_matches_config(
    client, org_a, monkeypatch, backend, probe, expected
):
    monkeypatch.setattr(settings, "vector_store_backend", backend)
    monkeypatch.setattr(platform.get_vector_store(), "count", probe)
    monkeypatch.setattr(platform.n8n_client, "health", AsyncMock(return_value=False))
    response = await client.get("/api/v1/integrations", headers=auth(org_a))
    assert response.status_code == 200
    assert response.json()["vector_store"] == expected
    probe.assert_awaited_once_with(UUID(org_a["organization_id"]))
