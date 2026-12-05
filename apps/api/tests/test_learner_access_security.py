"""Learner provisioning must not change another user's password."""

import uuid

from httpx import AsyncClient

from .conftest import auth


async def test_existing_account_password_cannot_be_replaced(
    client: AsyncClient, org_a: dict, org_b: dict
):
    email = f"learner-{uuid.uuid4().hex}@example.com"
    first = await client.post(
        "/api/v1/learners",
        headers=auth(org_a),
        json={"email": email, "full_name": "Existing Learner"},
    )
    assert first.status_code == 201
    grant = await client.post(
        f"/api/v1/learners/{first.json()['id']}/access",
        headers=auth(org_a),
        json={"password": "OriginalPassword123!"},
    )
    assert grant.status_code == 200
    second = await client.post(
        "/api/v1/learners",
        headers=auth(org_b),
        json={"email": email, "full_name": "Existing Learner"},
    )
    assert second.status_code == 201
    attempt = await client.post(
        f"/api/v1/learners/{second.json()['id']}/access",
        headers=auth(org_b),
        json={"password": "ReplacementPassword123!"},
    )
    assert attempt.status_code == 409
    original = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "OriginalPassword123!"}
    )
    replacement = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "ReplacementPassword123!"}
    )
    assert original.status_code == 200
    assert replacement.status_code == 401
