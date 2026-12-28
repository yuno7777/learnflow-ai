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


async def issue(client, org, *scopes):
    result = await client.post(
        "/api/v1/api-keys", headers=auth(org), json={"name": "integration", "scopes": scopes}
    )
    assert result.status_code == 201, result.text
    return {"X-API-Key": result.json()["key"]}


@pytest.mark.parametrize(
    ("scope", "path"),
    [
        ("jobs:read", "/jobs"),
        ("documents:read", "/documents"),
        ("documents:read", "/knowledge-bases"),
        ("analytics:overview", "/analytics/overview"),
    ],
)
async def test_specific_reads(client, org_a, scope, path):
    headers = await issue(client, org_a, scope)
    assert (await client.get("/api/v1" + path, headers=headers)).status_code == 200
    for denied in ["/learners", "/api-keys", "/analytics/usage"]:
        assert (await client.get("/api/v1" + denied, headers=headers)).status_code == 403
    assert (await client.post("/api/v1/documents", headers=headers)).status_code == 403


async def test_upload_and_query_are_independent(client, org_a, org_b):
    from .test_ingestion_and_rag import _create_kb

    kb = await _create_kb(client, org_a)
    upload = await issue(client, org_a, "documents:upload")
    query = await issue(client, org_a, "rag:query")
    files = {"file": ("policy.md", b"Travel policy", "text/markdown")}
    path = f"/api/v1/documents?knowledge_base_id={kb}"
    assert (await client.post(path, headers=query, files=files)).status_code == 403
    result = await client.post(path, headers=upload, files=files)
    assert result.status_code == 202
    detail = "/api/v1/documents/" + result.json()["id"]
    assert (await client.delete(detail, headers=upload)).status_code == 403
    other = await issue(client, org_b, "documents:read")
    assert (await client.get(detail, headers=other)).status_code == 404
    body = {"question": "What is the policy?", "knowledge_base_id": kb}
    for headers, status in [(query, 200), (upload, 403)]:
        response = await client.post("/api/v1/rag/query", headers=headers, json=body)
        assert response.status_code == status, response.text


async def test_machine_keys_cannot_mint_more_keys(client, org_a):
    headers = await issue(client, org_a, "write")
    result = await client.post("/api/v1/api-keys", headers=headers, json={"name": "nested"})
    assert result.status_code == 403
