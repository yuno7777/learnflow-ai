"""Infrastructure metrics never use tenant identifiers or request paths as labels."""

from learnflow.config import settings

from .conftest import auth
from .test_ingestion_and_rag import _create_kb, _ingest, _upload


async def test_metrics_require_dedicated_token(client, org_a, monkeypatch):
    monkeypatch.setattr(settings, "metrics_token", "")
    assert (await client.get("/metrics")).status_code == 404
    monkeypatch.setattr(settings, "metrics_token", "test-only-secret-" * 3)
    for headers in ({}, auth(org_a), {"Authorization": "Bearer wrong"}):
        assert (await client.get("/metrics", headers=headers)).status_code == 401


async def test_metrics_show_queue_and_bounded_http_totals(client, org_a, monkeypatch):
    token = "test-only-secret-" * 3
    monkeypatch.setattr(settings, "metrics_token", token)
    headers = {"Authorization": f"Bearer {token}"}
    doc = await _upload(client, org_a, await _create_kb(client, org_a))
    await client.get("/unmatched-sensitive-path")
    response = await client.get("/metrics", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert 'learnflow_jobs{status="queued"} 1\n' in response.text
    line = next(
        row
        for row in response.text.splitlines()
        if row.startswith('learnflow_http_requests_total{status="4xx"} ')
    )
    assert int(line.split()[-1]) >= 1
    assert "learnflow_http_request_duration_seconds_sum " in response.text
    for private in [token, org_a["organization_id"], doc["id"], "unmatched-sensitive-path"]:
        assert private not in response.text
    await _ingest(doc, org_a)
    after = await client.get("/metrics", headers=headers)
    assert 'learnflow_jobs{status="queued"} 0\n' in after.text
