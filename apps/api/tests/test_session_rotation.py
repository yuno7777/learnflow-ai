"""Rotation must preserve the original membership and consume a token once."""

import asyncio
from uuid import UUID

from sqlalchemy import delete, update

from learnflow.models import Organization, OrganizationMember, RefreshToken, Role


async def test_concurrent_refresh_has_one_winner(client, org_a):
    async def rotate():
        return await client.post(
            "/api/v1/auth/refresh", json={"refresh_token": org_a["refresh_token"]}
        )

    responses = await asyncio.gather(rotate(), rotate())
    assert sorted(response.status_code for response in responses) == [200, 401]


async def test_selected_membership_survives_rotation_and_rejoin_invalidates(
    client, org_a, org_b, session
):
    user_id = UUID(org_a["user"]["id"])
    org_id = UUID(org_b["organization_id"])
    member = OrganizationMember(user_id=user_id, organization_id=org_id, role=Role.learner)
    session.add(member)
    await session.commit()
    login = await client.post(
        "/api/v1/auth/login",
        json={
            "email": org_a["user"]["email"],
            "password": "Sup3rSecret!pass",
            "organization_id": str(org_id),
        },
    )
    assert login.status_code == 200
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["organization_id"] == str(org_id)
    assert refreshed.json()["role"] == "learner"
    await session.execute(delete(OrganizationMember).where(OrganizationMember.id == member.id))
    session.add(OrganizationMember(user_id=user_id, organization_id=org_id, role=Role.org_admin))
    await session.commit()
    denied = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": refreshed.json()["refresh_token"]}
    )
    assert denied.status_code == 401


async def test_unbound_legacy_refresh_requires_login(client, org_a, session):
    await session.execute(update(RefreshToken).values(membership_id=None))
    await session.commit()
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": org_a["refresh_token"]}
    )
    assert response.status_code == 401


async def test_inactive_organization_rejects_login_and_rotation(client, org_a, session):
    await session.execute(
        update(Organization)
        .where(Organization.id == UUID(org_a["organization_id"]))
        .values(is_active=False)
    )
    await session.commit()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": org_a["user"]["email"], "password": "Sup3rSecret!pass"},
    )
    assert login.status_code == 401
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": org_a["refresh_token"]}
    )
    assert refreshed.status_code == 401
