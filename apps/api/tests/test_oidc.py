"""Signed OIDC exchanges against a local in-memory identity provider."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from learnflow.config import settings

from .conftest import auth
from .test_directory import HEADERS, ROOT, USER, directory, provision

__all__ = ["directory"]
AUTH = "/api/v1/auth/oidc"


@pytest.fixture
def provider(directory, monkeypatch):
    from learnflow.routers import oidc

    for field, value in {
        "oidc_client_id": "learnflow-test",
        "oidc_client_secret": "disposable-client-secret",
        "oidc_redirect_uri": "https://app.example.com/auth/callback",
        "oidc_authorization_url": "https://identity.example.com/authorize",
        "oidc_token_url": "https://identity.example.com/token",
        "oidc_jwks_url": "https://identity.example.com/keys",
    }.items():
        monkeypatch.setattr(settings, field, value)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    claims = {
        "iss": settings.oidc_issuer,
        "sub": USER["externalId"],
        "aud": settings.oidc_client_id,
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
    }

    def handle(request):
        if request.url.path == "/keys":
            return httpx.Response(200, json={"keys": [public | {"kid": "current", "use": "sig"}]})
        assert request.url.path == "/token"
        assert request.headers["authorization"].startswith("Basic ")
        fields = parse_qs(request.content.decode())
        assert fields["code"] == ["temporary-code"]
        assert len(fields["code_verifier"][0]) >= 43
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "current"})
        return httpx.Response(200, json={"id_token": token})

    monkeypatch.setattr(
        oidc, "provider_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    return claims


async def begin(client, provider):
    response = await client.post(AUTH + "/start")
    assert response.status_code == 200, response.text
    data = response.json()
    query = parse_qs(urlsplit(data["url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert "verifier" not in data["url"] and data["verifier"] not in data["url"]
    provider["nonce"] = query["nonce"][0]
    return {"code": "temporary-code", "state": query["state"][0], "verifier": data["verifier"]}


async def test_login_revocation_and_replay(client, provider, org_a):
    user = await provision(client)
    body = await begin(client, provider)
    url = AUTH + "/callback"
    result = await client.post(url, json=body)
    assert result.status_code == 200, result.text
    pair = result.json()
    assert pair["role"] == "learner" and pair["organization_id"] == org_a["organization_id"]
    assert (await client.post(url, json=body)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=auth(pair))).status_code == 200
    status = await client.get("/api/v1/auth/mfa", headers=auth(pair))
    assert status.json() == {"managed": True, "available": False, "enabled": False}
    for active in (False, True):
        updated = await client.put(
            ROOT + "/" + user["id"], headers=HEADERS, json=USER | {"active": active}
        )
        assert updated.status_code == 200
        assert (await client.get("/api/v1/auth/me", headers=auth(pair))).status_code == 401
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert response.status_code == 401


async def test_reject_unbound_or_invalid_identity(client, provider):
    await provision(client)
    for claim, value in [
        ("sub", "other"),
        ("aud", "another-app"),
        ("iss", "https://elsewhere.example.com"),
        ("exp", 1),
        ("nonce", "wrong"),
        ("azp", "other"),
    ]:
        body = await begin(client, provider)
        original = provider.copy()
        provider[claim] = value
        response = await client.post(AUTH + "/callback", json=body)
        assert response.status_code == 401, claim
        provider.clear()
        provider.update(original)
    body = await begin(client, provider)
    body["verifier"] = "A" * 60
    assert (await client.post(AUTH + "/callback", json=body)).status_code == 401
