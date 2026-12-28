"""Opt-in OIDC interoperability check with a disposable, loopback-only Keycloak realm."""

import asyncio
import json
import secrets
import subprocess
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest

from learnflow.config import settings

from .conftest import auth
from .test_directory import HEADERS, ROOT, USER, directory
from .test_oidc import AUTH

__all__ = ["directory"]
# Keycloak 26.8.4, pinned to the multi-platform manifest.
IMAGE = (
    "quay.io/keycloak/keycloak@"
    "sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
)
REDIRECT = "https://learnflow.example.com/auth/callback"


class LoginForm(HTMLParser):
    action = ""

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form" and fields.get("id") == "kc-form-login":
            self.action = fields["action"]


@pytest.fixture
def broker_admin():
    """Enable the disposable admin only for the separate broker scenario."""
    return None


@pytest.fixture
async def keycloak(tmp_path, directory, monkeypatch, broker_admin):
    admin_args = []
    if broker_admin:
        monkeypatch.setenv("KC_BOOTSTRAP_ADMIN_PASSWORD", broker_admin)
        admin_args = [
            "-e",
            "KC_BOOTSTRAP_ADMIN_USERNAME=fixture",
            "-e",
            "KC_BOOTSTRAP_ADMIN_PASSWORD",
        ]
    subject = str(uuid4())
    secret = secrets.token_urlsafe(32)
    password = secrets.token_urlsafe(24)
    realm = {
        "realm": "learnflow",
        "enabled": True,
        "clients": [
            {
                "clientId": "portal",
                "secret": secret,
                "publicClient": False,
                "standardFlowEnabled": True,
                "redirectUris": [REDIRECT],
                "attributes": {"pkce.code.challenge.method": "S256"},
            }
        ],
        "users": [
            {
                "id": subject,
                "username": USER["userName"],
                "email": USER["userName"],
                "emailVerified": True,
                "firstName": "Directory",
                "lastName": "Learner",
                "enabled": True,
                "credentials": [{"type": "password", "value": password, "temporary": False}],
            }
        ],
    }
    if broker_admin:
        # A federated learner has no local password in the broker realm.
        realm["users"][0].pop("credentials")
    folder = tmp_path / "realm"
    folder.mkdir()
    (folder / "learnflow-realm.json").write_text(json.dumps(realm))
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    # The container runs under a different UID. The host parent stays pytest-private.
    key.chmod(0o644)
    cid = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "-p",
            "127.0.0.1::8443",
            "-v",
            f"{folder}:/opt/keycloak/data/import:ro",
            "-v",
            f"{cert}:/fixture/cert.pem:ro",
            "-v",
            f"{key}:/fixture/key.pem:ro",
            *admin_args,
            IMAGE,
            "start-dev",
            "--import-realm",
            "--http-enabled=false",
            "--https-certificate-file=/fixture/cert.pem",
            "--https-certificate-key-file=/fixture/key.pem",
        ],
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(["docker", "port", cid, "8443"], text=True).strip()
        assert address.startswith("127.0.0.1:")
        origin = "https://" + address
        issuer = origin + "/realms/learnflow"
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        async with httpx.AsyncClient(timeout=10) as http, asyncio.timeout(150):
            while True:
                try:
                    res = await http.get(issuer + "/.well-known/openid-configuration")
                    if res.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(1)
        metadata = res.json()
        assert metadata["issuer"] == issuer
        for name, field in [
            ("oidc_authorization_url", "authorization_endpoint"),
            ("oidc_token_url", "token_endpoint"),
            ("oidc_jwks_url", "jwks_uri"),
        ]:
            assert metadata[field].startswith(issuer + "/")
            monkeypatch.setattr(settings, name, metadata[field])
        monkeypatch.setattr(settings, "oidc_issuer", issuer)
        monkeypatch.setattr(settings, "oidc_client_id", "portal")
        monkeypatch.setattr(settings, "oidc_client_secret", secret)
        monkeypatch.setattr(settings, "oidc_redirect_uri", REDIRECT)
        yield subject, password, origin
    finally:
        subprocess.run(["docker", "rm", "-f", cid], check=True)
        key.unlink()
        (folder / "learnflow-realm.json").unlink()


async def authorize(client, password, origin):
    start = (await client.post(AUTH + "/start")).json()
    assert start["url"].startswith(origin + "/")
    async with httpx.AsyncClient(timeout=15) as browser:
        login = await browser.get(start["url"])
        login.raise_for_status()
        form = LoginForm()
        form.feed(login.text)
        assert form.action.startswith(origin + "/")
        result = await browser.post(
            form.action, data={"username": USER["userName"], "password": password}
        )
        assert result.status_code in (302, 303)
        location = result.headers["location"]
        assert location.startswith(REDIRECT + "?")
        query = parse_qs(urlsplit(location).query)
        assert query["state"] == [start["state"]]
        return {"code": query["code"][0], "state": start["state"], "verifier": start["verifier"]}


async def test_keycloak_login_and_suspension(client, keycloak, org_a):
    subject, password, origin = keycloak
    callback = AUTH + "/callback"
    # Same login address, different immutable subject. Never auto-link these accounts.
    other = await client.post(ROOT, headers=HEADERS, json=USER)
    assert other.status_code == 201
    unbound = await authorize(client, password, origin)
    assert (await client.post(callback, json=unbound)).status_code == 401
    moved = await client.put(
        ROOT + "/" + other.json()["id"],
        headers=HEADERS,
        json=USER | {"userName": "other@example.com"},
    )
    assert moved.status_code == 200

    profile = USER | {"externalId": subject}
    created = await client.post(ROOT, headers=HEADERS, json=profile)
    assert created.status_code == 201
    path = ROOT + "/" + created.json()["id"]
    body = await authorize(client, password, origin)
    result = await client.post(callback, json=body)
    assert result.status_code == 200
    pair = result.json()
    assert pair["user"]["id"] == created.json()["id"]
    assert pair["role"] == "learner" and pair["organization_id"] == org_a["organization_id"]
    assert (await client.get("/api/v1/auth/me", headers=auth(pair))).status_code == 200
    assert (await client.post(callback, json=body)).status_code == 401
    pending = await authorize(client, password, origin)
    suspended = await client.put(path, headers=HEADERS, json=profile | {"active": False})
    assert suspended.status_code == 200
    assert (await client.post(callback, json=pending)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=auth(pair))).status_code == 401
    refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert refresh.status_code == 401
    restored = await client.put(path, headers=HEADERS, json=profile)
    assert restored.status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=auth(pair))).status_code == 401
    fresh = await authorize(client, password, origin)
    assert (await client.post(callback, json=fresh)).status_code == 200
