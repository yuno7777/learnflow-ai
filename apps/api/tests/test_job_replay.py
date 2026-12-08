from uuid import UUID, uuid4

import pytest

from learnflow.models import Job

from .conftest import auth


def failed_transform(tenant: dict, **changes) -> Job:
    values = {
        "organization_id": UUID(tenant["organization_id"]),
        "kind": "transform_content",
        "status": "failed",
        "idempotency_key": f"test-transform:{uuid4()}",
        "error": "Provider unavailable",
        "attempts": 1,
        "payload": {"document_ids": [str(uuid4())], "output_type": "summary"},
    }
    return Job(**(values | changes))


async def test_operator_replay_is_audited_and_deduplicated(
    client, org_a, org_b, session, queued_jobs
):
    original = failed_transform(org_a)
    session.add(original)
    await session.commit()
    route = f"/api/v1/jobs/{original.id}/replay"
    reason = {"reason": "  Provider recovered  "}

    foreign = await client.post(route, headers=auth(org_b), json=reason)
    assert foreign.status_code == 404
    empty = await client.post(route, headers=auth(org_a), json={"reason": " "})
    assert empty.status_code == 422
    key = await client.post(
        "/api/v1/api-keys", headers=auth(org_a), json={"name": "worker", "scopes": ["write"]}
    )
    assert key.status_code == 201
    machine = await client.post(route, headers={"X-API-Key": key.json()["key"]}, json=reason)
    assert machine.status_code == 403

    first = await client.post(route, headers=auth(org_a), json=reason)
    second = await client.post(route, headers=auth(org_a), json=reason)
    assert first.status_code == second.status_code == 202
    replay_id = first.json()["id"]
    assert replay_id != str(original.id)
    assert replay_id == second.json()["id"]
    assert first.json()["max_attempts"] == 1
    assert len(queued_jobs) == 1
    assert queued_jobs[0]["kwargs"]["document_ids"] == original.payload["document_ids"]
    await session.refresh(original)
    assert original.status == "failed" and original.error == "Provider unavailable"
    log = await client.get("/api/v1/audit-logs?action=job.replay_requested", headers=auth(org_a))
    assert log.status_code == 200
    entries = log.json()["items"]
    assert len(entries) == 2
    assert all(
        entry["resource_id"] == str(original.id)
        and entry["details"] == {"replay_job_id": replay_id, "reason": "Provider recovered"}
        for entry in entries
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "succeeded"},
        {"kind": "ingest_document"},
        {"payload": {}},
        {"callback_url": "https://example.com/callback"},
    ],
)
async def test_operator_replay_rejects_ineligible_jobs(
    client, org_a, session, queued_jobs, changes
):
    job = failed_transform(org_a, **changes)
    session.add(job)
    await session.commit()
    response = await client.post(
        f"/api/v1/jobs/{job.id}/replay", headers=auth(org_a), json={"reason": "Retry"}
    )
    assert response.status_code == 409
    assert queued_jobs == []
