"""API key creation rejects scopes the authorization layer cannot use."""

import pytest
from httpx import AsyncClient

from .conftest import auth


@pytest.mark.parametrize("scopes", [[], ["admin"], ["read", "unknown"]])
async def test_api_key_creation_rejects_invalid_scopes(client: AsyncClient, org_a: dict, scopes):
    response = await client.post(
        "/api/v1/api-keys",
        headers=auth(org_a),
        json={"name": "invalid key", "scopes": scopes},
    )
    assert response.status_code == 422


async def test_api_key_creation_defaults_to_read(client: AsyncClient, org_a: dict):
    response = await client.post(
        "/api/v1/api-keys",
        headers=auth(org_a),
        json={"name": "default key"},
    )
    assert response.status_code == 201
    assert response.json()["scopes"] == ["read"]

    key = response.json()["key"]
    read = await client.get("/api/v1/learners", headers={"X-API-Key": key})
    assert read.status_code == 200
    write = await client.post("/api/v1/learners", headers={"X-API-Key": key}, json={})
    assert write.status_code == 403
