"""MFA enrollment, session invalidation, replay protection and account recovery."""

import asyncio
from uuid import UUID

import pyotp
import pytest
from cryptography.fernet import Fernet

from learnflow.config import settings
from learnflow.models import User

from .conftest import auth

PASSWORD = "Sup3rSecret!pass"
ROOT = "/api/v1/auth"


async def test_invalid_code_is_not_echoed(client):
    secret = "sensitive" * 10
    result = await client.post(
        ROOT + "/login", json={"email": "test@example.com", "password": PASSWORD, "code": secret}
    )
    assert result.status_code == 422
    assert secret not in result.text


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "mfa_encryption_key", Fernet.generate_key().decode())


async def start(client, org):
    response = await client.post(
        ROOT + "/mfa/setup", headers=auth(org), json={"password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


async def confirm(client, org, setup):
    return await client.post(
        ROOT + "/mfa/enable",
        headers=auth(org),
        json={"ticket": setup["ticket"], "code": pyotp.TOTP(setup["secret"]).now()},
    )


async def login(client, org, code=None):
    return await client.post(
        ROOT + "/login",
        json={
            "email": org["user"]["email"],
            "password": PASSWORD,
            "code": code,
        },
    )


async def test_binding_rotation_and_recovery(client, org_a, org_b, session):
    setup = await start(client, org_a)
    assert setup["qr"].startswith("data:image/png;base64,")
    assert (await confirm(client, org_b, setup)).status_code == 403
    enabled = await confirm(client, org_a, setup)
    assert enabled.status_code == 200, enabled.text
    assert enabled.headers["cache-control"] == "no-store"
    codes = enabled.json()["recovery_codes"]
    assert len(set(codes)) == 8
    user = await session.get(User, UUID(org_a["user"]["id"]))
    assert setup["secret"] not in user.mfa_state and codes[0] not in user.mfa_state
    assert (await client.get(ROOT + "/me", headers=auth(org_a))).status_code == 401
    expired = await client.post(ROOT + "/refresh", json={"refresh_token": org_a["refresh_token"]})
    assert expired.status_code == 401
    challenge = await login(client, org_a)
    assert challenge.json()["error"]["code"] == "mfa_required"
    a, b = await asyncio.gather(*(login(client, org_a, codes[0]) for _ in range(2)))
    assert sorted([a.status_code, b.status_code]) == [200, 403]
    current = (a if a.status_code == 200 else b).json()
    disabled = await client.post(
        ROOT + "/mfa/disable", headers=auth(current), json={"password": PASSWORD, "code": codes[1]}
    )
    assert disabled.status_code == 204
    assert (await client.get(ROOT + "/me", headers=auth(current))).status_code == 401
    assert (await login(client, org_a)).status_code == 200


async def test_replay_throttling_and_missing_key(client, org_a, monkeypatch):
    from learnflow.services import mfa

    setup = await start(client, org_a)
    assert (await confirm(client, org_a, setup)).status_code == 200
    clock = mfa.now() + 60
    monkeypatch.setattr(mfa, "now", lambda: clock)
    code = pyotp.TOTP(setup["secret"]).at(clock)
    assert (await login(client, org_a, code)).status_code == 200
    assert (await login(client, org_a, code)).status_code == 403
    for _ in range(4):
        assert (await login(client, org_a, "invalid")).status_code == 403
    assert (await login(client, org_a, "invalid")).status_code == 429
    clock += 600
    monkeypatch.setattr(settings, "mfa_encryption_key", "")
    assert (await login(client, org_a, code)).status_code == 503


async def test_setup_requires_password_and_configuration(client, org_a, monkeypatch):
    response = await client.post(ROOT + "/mfa/setup", headers=auth(org_a), json={"password": "bad"})
    assert response.status_code == 403
    monkeypatch.setattr(settings, "mfa_encryption_key", "")
    assert (await client.get(ROOT + "/mfa", headers=auth(org_a))).json() == {
        "available": False,
        "enabled": False,
    }
    response = await client.post(
        ROOT + "/mfa/setup", headers=auth(org_a), json={"password": PASSWORD}
    )
    assert response.status_code == 503
