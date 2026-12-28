"""Signed SAML through a real Keycloak broker, with no external accounts."""

import secrets
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import uuid4

import httpx
import pytest

from .keycloak_live import REDIRECT, LoginForm, directory, keycloak
from .test_directory import HEADERS, ROOT, USER
from .test_oidc import AUTH

__all__ = ["directory", "keycloak"]


@pytest.fixture
def broker_admin():
    return secrets.token_urlsafe(32)


class ProviderPicker(HTMLParser):
    campus = ""

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href", "")
        if tag == "a" and "/broker/campus/login" in href:
            self.campus = href


class PostForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action = ""
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form":
            self.action = fields["action"]
        if tag == "input" and "name" in fields:
            self.fields[fields["name"]] = fields.get("value", "")


async def setup_broker(http, origin, admin, subject, password):
    upstream_id = str(uuid4())
    acs = origin + "/realms/learnflow/broker/campus/endpoint"
    issuer = origin + "/realms/school"
    token = await http.post(
        "/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": "fixture",
            "password": admin,
        },
    )
    token.raise_for_status()
    http.headers["Authorization"] = "Bearer " + token.json()["access_token"]
    school = {
        "realm": "school",
        "enabled": True,
        "clients": [
            {
                "clientId": "learnflow-broker",
                "protocol": "saml",
                "enabled": True,
                "redirectUris": [acs],
                "adminUrl": acs,
                "attributes": {
                    "saml.client.signature": "false",
                    "saml.server.signature": "true",
                    "saml.assertion.signature": "true",
                    "saml.signature.algorithm": "RSA_SHA256",
                    "saml_name_id_format": "persistent",
                    "saml.force.post.binding": "true",
                },
            }
        ],
        "users": [
            {
                "username": "student",
                "enabled": True,
                "firstName": "Directory",
                "lastName": "Learner",
                "email": USER["userName"],
                "emailVerified": True,
                "attributes": {"saml.persistent.name.id.for.learnflow-broker": [upstream_id]},
                "credentials": [{"type": "password", "value": password, "temporary": False}],
            }
        ],
    }
    (await http.post("/admin/realms", json=school)).raise_for_status()
    keys = (await http.get("/admin/realms/school/keys")).raise_for_status().json()
    cert = next(k["certificate"] for k in keys["keys"] if k["kid"] == keys["active"]["RS256"])
    broker = {
        "alias": "campus",
        "providerId": "saml",
        "enabled": True,
        "config": {
            "entityId": "learnflow-broker",
            "idpEntityId": issuer,
            "singleSignOnServiceUrl": issuer + "/protocol/saml",
            "nameIDPolicyFormat": "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent",
            "validateSignature": "true",
            "signingCertificate": cert,
            "wantAssertionsSigned": "true",
            "wantAuthnRequestsSigned": "false",
            "postBindingAuthnRequest": "false",
            "postBindingResponse": "true",
        },
    }
    base = "/admin/realms/learnflow"
    (await http.post(base + "/identity-provider/instances", json=broker)).raise_for_status()
    link = await http.post(
        base + f"/users/{subject}/federated-identity/campus",
        json={"userId": upstream_id, "userName": "student"},
    )
    link.raise_for_status()
    keys = (await http.get(base + "/keys")).raise_for_status().json()
    unrelated = next(k["certificate"] for k in keys["keys"] if k["kid"] == keys["active"]["RS256"])
    assert unrelated != cert
    return acs, broker, unrelated


async def saml_login(browser, url, origin, password, acs):
    assert url.startswith(origin + "/")
    page = await browser.get(url)
    page.raise_for_status()
    picker = ProviderPicker()
    picker.feed(page.text)
    assert picker.campus
    link = urljoin(url, picker.campus)
    assert link.startswith(origin + "/realms/learnflow/broker/campus/login")
    response = await browser.get(link)
    for _ in range(6):
        if not response.is_redirect:
            break
        target = response.headers["location"]
        assert target.startswith(origin + "/")
        response = await browser.get(target)
    response.raise_for_status()
    assert response.url.path.startswith("/realms/school/")
    login = LoginForm()
    login.feed(response.text)
    assert login.action.startswith(origin + "/realms/school/")
    assertion = await browser.post(login.action, data={"username": "student", "password": password})
    assertion.raise_for_status()
    post = PostForm()
    post.feed(assertion.text)
    assert post.action == acs
    assert post.fields["SAMLResponse"] and post.fields["RelayState"]
    return await browser.post(acs, data=post.fields)


async def test_brokered_saml(client, keycloak, broker_admin, org_a):
    subject, _, origin = keycloak
    password = secrets.token_urlsafe(24)
    async with httpx.AsyncClient(base_url=origin, timeout=20) as admin:
        acs, broker, unrelated = await setup_broker(admin, origin, broker_admin, subject, password)
        endpoint = "/admin/realms/learnflow/identity-provider/instances/campus"
        for invalid in [
            {"idpEntityId": origin + "/realms/other"},
            {"signingCertificate": unrelated},
        ]:
            config = broker | {"config": broker["config"] | invalid}
            (await admin.put(endpoint, json=config)).raise_for_status()
            start = (await client.post(AUTH + "/start")).json()
            async with httpx.AsyncClient(timeout=15) as browser:
                denied = await saml_login(browser, start["url"], origin, password, acs)
                assert denied.status_code == 400, list(invalid)
                assert "location" not in denied.headers
        (await admin.put(endpoint, json=broker)).raise_for_status()
    created = await client.post(ROOT, headers=HEADERS, json=USER | {"externalId": subject})
    assert created.status_code == 201
    start = (await client.post(AUTH + "/start")).json()
    async with httpx.AsyncClient(timeout=15) as browser:
        result = await saml_login(browser, start["url"], origin, password, acs)
        for _ in range(6):
            assert result.is_redirect, result.status_code
            location = result.headers["location"]
            if location.startswith(REDIRECT + "?"):
                break
            assert location.startswith(origin + "/")
            result = await browser.get(location)
    assert location.startswith(REDIRECT + "?")
    query = parse_qs(urlsplit(location).query)
    assert query["state"] == [start["state"]]
    body = {"state": start["state"], "code": query["code"][0], "verifier": start["verifier"]}
    response = await client.post(AUTH + "/callback", json=body)
    assert response.status_code == 200
    pair = response.json()
    assert pair["role"] == "learner" and pair["organization_id"] == org_a["organization_id"]
    assert pair["user"]["id"] == created.json()["id"]
    assert (await client.post(AUTH + "/callback", json=body)).status_code == 401
