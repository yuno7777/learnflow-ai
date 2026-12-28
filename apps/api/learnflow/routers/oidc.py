"""Confidential-client OIDC authorization code flow with browser-bound PKCE."""

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx
import jwt
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from ..config import settings
from ..deps import SessionDep
from ..errors import NotFound, Unauthorized
from ..models import OrganizationMember, Role, User
from ..models.tenancy import LoginTransaction
from ..schemas.auth import TokenPair
from ..security import sha256_hex
from ..services import audit
from .auth import _issue

router = APIRouter(prefix="/auth/oidc", tags=["auth"])
DENIED = "Sign-in could not be verified. Start again or contact your administrator."


class Callback(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=32, max_length=64)
    verifier: str = Field(pattern=r"^[a-zA-Z0-9_-]{43,128}$")


def configuration() -> str:
    endpoints = [
        settings.oidc_issuer,
        settings.oidc_authorization_url,
        settings.oidc_token_url,
        settings.oidc_jwks_url,
        settings.oidc_redirect_uri,
    ]
    try:
        org = str(UUID(settings.directory_org_id))
        for address in endpoints:
            url = urlsplit(address)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username
                or url.fragment
                or url.query
            ):
                raise ValueError
        if (
            org != settings.directory_org_id
            or not settings.oidc_client_id
            or not settings.oidc_client_secret
        ):
            raise ValueError
    except ValueError:
        raise NotFound("Single sign-on is unavailable") from None
    return sha256_hex(json.dumps([org, settings.oidc_client_id, *endpoints]))


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


@router.get("/config")
async def status() -> dict[str, bool]:
    try:
        configuration()
    except NotFound:
        return {"enabled": False}
    return {"enabled": True}


@router.post("/start")
async def start(session: SessionDep, response: Response) -> dict[str, str]:
    config = configuration()
    now = datetime.now(UTC)
    await session.execute(delete(LoginTransaction).where(LoginTransaction.expires_at <= now))
    verifier = secrets.token_urlsafe(48)
    login = LoginTransaction(
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        challenge=challenge(verifier),
        configuration=config,
        expires_at=now + timedelta(minutes=5),
    )
    session.add(login)
    params = urlencode(
        {
            "client_id": settings.oidc_client_id,
            "redirect_uri": settings.oidc_redirect_uri,
            "response_type": "code",
            "scope": "openid",
            "state": login.state,
            "nonce": login.nonce,
            "code_challenge_method": "S256",
            "code_challenge": login.challenge,
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "url": settings.oidc_authorization_url + "?" + params,
        "state": login.state,
        "verifier": verifier,
    }


def provider_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10, follow_redirects=False)


async def exchange(body: Callback, nonce: str) -> str:
    try:
        async with provider_client() as client:
            result = await client.post(
                settings.oidc_token_url,
                auth=(settings.oidc_client_id, settings.oidc_client_secret),
                data={
                    "grant_type": "authorization_code",
                    "code": body.code,
                    "code_verifier": body.verifier,
                    "redirect_uri": settings.oidc_redirect_uri,
                },
            )
            result.raise_for_status()
            token = result.json()["id_token"]
            header = jwt.get_unverified_header(token)
            if header["alg"] != "RS256" or not header["kid"]:
                raise ValueError
            keys = await client.get(settings.oidc_jwks_url)
            keys.raise_for_status()
            matches = [
                key
                for key in keys.json()["keys"]
                if key.get("kid") == header["kid"]
                and key.get("kty") == "RSA"
                and key.get("use", "sig") == "sig"
                and key.get("alg", "RS256") == "RS256"
            ]
            if len(matches) != 1:
                raise ValueError
            key = jwt.PyJWK.from_dict(matches[0], algorithm="RS256")
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=settings.oidc_issuer,
                audience=settings.oidc_client_id,
                options={
                    "require": ["exp", "iat", "sub", "iss", "aud", "nonce"],
                    "strict_aud": True,
                },
            )
            if (
                claims.get("azp", settings.oidc_client_id) != settings.oidc_client_id
                or claims["nonce"] != nonce
            ):
                raise ValueError
            if not isinstance(claims["sub"], str) or not claims["sub"]:
                raise ValueError
            return claims["sub"]
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, TypeError, ValueError, AttributeError):
        raise Unauthorized(DENIED) from None


@router.post("/callback", response_model=TokenPair)
async def callback(
    body: Callback, session: SessionDep, request: Request, response: Response
) -> TokenPair:
    nonce = await session.scalar(
        delete(LoginTransaction)
        .where(
            LoginTransaction.state == body.state,
            LoginTransaction.challenge == challenge(body.verifier),
            LoginTransaction.configuration == configuration(),
            LoginTransaction.expires_at > datetime.now(UTC),
        )
        .returning(LoginTransaction.nonce)
    )
    if not nonce:
        raise Unauthorized(DENIED)
    # Consume the one-time transaction and release its lock before external I/O.
    await session.commit()
    subject = await exchange(body, nonce)
    org = UUID(settings.directory_org_id)
    user = await session.scalar(
        select(User).where(
            User.directory_org_id == org,
            User.directory_issuer == settings.oidc_issuer,
            User.directory_subject == subject,
            User.directory_removed_at.is_(None),
            User.is_active.is_(True),
        )
    )
    if not user or user.mfa_state is not None or user.is_platform_admin:
        raise Unauthorized(DENIED)
    member = await session.scalar(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id == org,
            OrganizationMember.role == Role.learner,
        )
    )
    if not member or not member.organization.is_active:
        raise Unauthorized(DENIED)
    await audit.record(
        session, None, "auth.oidc_login", "user", str(user.id), organization_id=org, request=request
    )
    response.headers["Cache-Control"] = "no-store"
    return await _issue(session, user, member, request)
