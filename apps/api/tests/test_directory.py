"""Directory provisioning is restricted to the configured organization and learner role."""

import pytest

from learnflow.config import settings

from .conftest import auth

ROOT = "/api/v1/scim/v2/Users"
TOKEN = "fixture-directory-token-for-disposable-tests"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/scim+json"}
USER = {
    "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
    "externalId": "subject-123",
    "userName": "new.learner@example.com",
    "displayName": "New Learner",
    "active": True,
}


@pytest.fixture
def directory(monkeypatch, org_a):
    monkeypatch.setattr(settings, "directory_org_id", org_a["organization_id"])
    monkeypatch.setattr(settings, "oidc_issuer", "https://identity.example.com")
    monkeypatch.setattr(settings, "scim_token", TOKEN)


async def provision(client):
    response = await client.post(ROOT, headers=HEADERS, json=USER)
    assert response.status_code == 201, response.text
    assert response.headers["content-type"].startswith("application/scim+json")
    return response.json()


async def test_directory_boundary(client, org_a, org_b, directory, monkeypatch):
    for headers in [{}, auth(org_a), auth(org_b), {"Authorization": "Bearer wrong"}]:
        assert (await client.get(ROOT, headers=headers)).status_code == 401
    for payload in [
        USER | {"userName": org_a["user"]["email"]},
        USER | {"userName": org_b["user"]["email"]},
    ]:
        assert (await client.post(ROOT, headers=HEADERS, json=payload)).status_code == 409
    item = await provision(client)
    assert (await client.post(ROOT, headers=HEADERS, json=USER)).status_code == 409
    assert (
        await client.post(ROOT, headers=HEADERS, json=USER | {"userName": "other@example.com"})
    ).status_code == 409
    forbidden = await client.post(
        "/api/v1/organizations/current/members",
        headers=auth(org_b),
        json={"email": USER["userName"], "full_name": "New Learner", "role": "learner"},
    )
    assert forbidden.status_code == 409
    monkeypatch.setattr(settings, "directory_org_id", org_b["organization_id"])
    assert (await client.get(ROOT, headers=HEADERS)).json()["totalResults"] == 0
    assert (await client.get(ROOT + "/" + item["id"], headers=HEADERS)).status_code == 404


async def test_directory_lifecycle(client, directory, org_a):
    item = await provision(client)
    path = ROOT + "/" + item["id"]
    assert item["externalId"] == USER["externalId"]
    assert (await client.get(path, headers=HEADERS)).json() == item
    for field in ("userName", "externalId"):
        response = await client.get(
            ROOT, headers=HEADERS, params={"filter": f'{field} eq "{USER[field]}"'}
        )
        assert response.json()["Resources"] == [item]
    assert (await client.get(ROOT, headers=HEADERS, params={"count": 0})).json()["Resources"] == []
    assert (
        await client.get(ROOT, headers=HEADERS, params={"filter": "unsupported"})
    ).status_code == 400
    learners = (await client.get("/api/v1/learners", headers=auth(org_a))).json()["items"]
    assert [row["email"] for row in learners] == [USER["userName"]]
    patch = {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
        "Operations": [{"op": "Replace", "path": "active", "value": False}],
    }
    result = await client.patch(path, headers=HEADERS, json=patch)
    assert result.json()["active"] is False
    profile = {key: value for key, value in USER.items() if key != "active"}
    assert (await client.put(path, headers=HEADERS, json=profile)).json()["active"] is False
    changed = await client.put(path, headers=HEADERS, json=USER | {"displayName": "Reactivated"})
    assert changed.json()["displayName"] == "Reactivated" and changed.json()["active"]
    assert (await client.delete(path, headers=HEADERS)).status_code == 204
    assert (await client.get(path, headers=HEADERS)).status_code == 404
    assert (await client.get(ROOT, headers=HEADERS)).json()["totalResults"] == 0


async def test_directory_disabled_by_default(client):
    assert (await client.get(ROOT, headers=HEADERS)).status_code == 404


async def test_onboarding_respects_directory_suspension(client, directory, org_a):
    from learnflow.worker.tasks import run_workflow

    from .test_workflows_and_webhooks import _workflow

    item = await provision(client)
    headers = auth(org_a)
    workflow = await _workflow(client, org_a, "learner_onboarding")
    learner = (await client.get("/api/v1/learners", headers=headers)).json()["items"][0]
    execution = await client.post(
        f"/api/v1/workflows/{workflow['id']}/trigger",
        headers=headers,
        json={"learner_id": learner["id"]},
    )
    jobs = (await client.get("/api/v1/jobs?kind=run_workflow", headers=headers)).json()
    await client.put(ROOT + "/" + item["id"], headers=HEADERS, json=USER | {"active": False})
    await run_workflow(
        {}, jobs["items"][0]["id"], org_a["organization_id"], execution_id=execution.json()["id"]
    )
    profile = await client.get(f"/api/v1/learners/{learner['id']}", headers=headers)
    assert profile.json()["status"] == "inactive"
    assert "onboarding_checklist" not in profile.json()["profile"]
