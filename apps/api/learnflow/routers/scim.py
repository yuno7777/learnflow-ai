"""SCIM 2.0 Users profile for directory-managed learner accounts."""

import re
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, EmailStr, Field, StrictBool, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..deps import SessionDep
from ..models import Learner, Organization, OrganizationMember, Role, User
from ..services import audit

CORE = "urn:ietf:params:scim:schemas:core:2.0:"
MESSAGES = "urn:ietf:params:scim:api:messages:2.0:"
MEDIA = "application/scim+json"


class DirectoryError(Exception):
    def __init__(self, status: int, detail: str, kind: str | None = None):
        self.status, self.detail, self.kind = status, detail, kind

    def response(self) -> JSONResponse:
        body = {"schemas": [MESSAGES + "Error"], "status": str(self.status), "detail": self.detail}
        if self.kind:
            body["scimType"] = self.kind
        return JSONResponse(
            body,
            status_code=self.status,
            media_type=MEDIA,
            headers={"WWW-Authenticate": "Bearer"} if self.status == 401 else {},
        )


class DirectoryRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def serve(request: Request) -> Response:
            try:
                return await handler(request)
            except DirectoryError as exc:
                return exc.response()
            except (RequestValidationError, ValidationError):
                return DirectoryError(400, "Invalid SCIM request", "invalidValue").response()

        return serve


router = APIRouter(prefix="/scim/v2", route_class=DirectoryRoute, tags=["directory"])


async def directory(request: Request, session: SessionDep) -> UUID:
    if len(settings.scim_token.strip()) < 32 or not settings.oidc_issuer.startswith("https://"):
        raise DirectoryError(404, "Directory unavailable")
    if not secrets.compare_digest(
        request.headers.get("authorization", "").encode(), f"Bearer {settings.scim_token}".encode()
    ):
        raise DirectoryError(401, "Invalid directory credentials")
    try:
        org_id = UUID(settings.directory_org_id)
    except ValueError:
        raise DirectoryError(404, "Directory unavailable") from None
    org = await session.get(Organization, org_id)
    if org is None or not org.is_active:
        raise DirectoryError(404, "Directory unavailable")
    return org_id


Directory = Annotated[UUID, Depends(directory)]


class Entry(BaseModel):
    schemas: list[str]
    userName: EmailStr
    externalId: str = Field(min_length=1, max_length=255, pattern=r"^[!-~]+$")
    displayName: str | None = Field(default=None, min_length=1, max_length=200)
    active: StrictBool = True


def scoped(org: UUID):
    return select(User).where(
        User.directory_org_id == org,
        User.directory_issuer == settings.oidc_issuer,
        User.directory_removed_at.is_(None),
    )


def resource(user: User) -> dict[str, Any]:
    return {
        "schemas": [CORE + "User"],
        "id": str(user.id),
        "userName": user.email,
        "externalId": user.directory_subject,
        "displayName": user.full_name,
        "active": user.is_active,
        "meta": {"resourceType": "User"},
    }


def output(value: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(
        value, media_type=MEDIA, status_code=status, headers={"Cache-Control": "no-store"}
    )


@router.get("/ServiceProviderConfig")
async def capabilities(org: Directory) -> Response:
    return output(
        {
            "schemas": [CORE + "ServiceProviderConfig"],
            "patch": {"supported": True},
            "filter": {"supported": True, "maxResults": 100},
            "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
            "changePassword": {"supported": False},
            "sort": {"supported": False},
            "etag": {"supported": False},
            "authenticationSchemes": [
                {"type": "oauthbearertoken", "name": "Bearer", "description": "Directory token"}
            ],
        }
    )


@router.get("/Users")
async def users(
    session: SessionDep,
    org: Directory,
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=0),
    filter: str | None = Query(None, max_length=512),
) -> Response:
    query = scoped(org)
    if filter is not None:
        match = re.fullmatch(r'(userName|externalId|id)\s+eq\s+"([^"]+)"', filter.strip(), re.I)
        if not match:
            raise DirectoryError(400, "Use equality on userName, externalId or id", "invalidFilter")
        field, value = match.groups()
        if field.lower() == "username":
            query = query.where(User.email == value.lower())
        elif field.lower() == "externalid":
            query = query.where(User.directory_subject == value)
        else:
            try:
                query = query.where(User.id == UUID(value))
            except ValueError:
                raise DirectoryError(400, "Invalid id", "invalidFilter") from None
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.scalars(
        query.order_by(User.id).offset(startIndex - 1).limit(min(100, count))
    )
    items = [resource(user) for user in rows]
    return output(
        {
            "schemas": [MESSAGES + "ListResponse"],
            "totalResults": total,
            "startIndex": startIndex,
            "itemsPerPage": len(items),
            "Resources": items,
        }
    )


async def lookup(session, org: UUID, uid: UUID, *, lock: bool = False) -> User:
    query = scoped(org).where(User.id == uid)
    user = await session.scalar(query.with_for_update() if lock else query)
    if user is None:
        raise DirectoryError(404, "User not found")
    return user


@router.get("/Users/{uid}")
async def get_user(uid: UUID, org: Directory, session: SessionDep) -> Response:
    return output(resource(await lookup(session, org, uid)))


async def save(session, org, user, request, action):
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise DirectoryError(409, "Account already exists", "uniqueness") from None
    await audit.record(
        session, None, "scim." + action, "user", str(user.id), organization_id=org, request=request
    )


@router.post("/Users")
async def create_user(
    body: Entry, request: Request, org: Directory, session: SessionDep
) -> Response:
    if CORE + "User" not in body.schemas:
        raise DirectoryError(400, "Expected the User schema", "invalidSyntax")
    email = body.userName.lower()
    if await session.scalar(
        select(Learner.id).where(Learner.organization_id == org, Learner.email == email)
    ):
        raise DirectoryError(409, "Account already exists", "uniqueness")
    user = User(
        email=email,
        full_name=body.displayName or email[:200],
        password_hash="!",
        directory_org_id=org,
        directory_issuer=settings.oidc_issuer,
        directory_subject=body.externalId,
        is_active=body.active,
    )
    session.add(user)
    await save(session, org, user, request, "create")
    session.add_all(
        [
            OrganizationMember(organization_id=org, user_id=user.id, role=Role.learner),
            Learner(
                organization_id=org,
                user_id=user.id,
                email=email,
                full_name=user.full_name,
                status="active" if body.active else "inactive",
            ),
        ]
    )
    response = output(resource(user), 201)
    response.headers["Location"] = f"{settings.api_v1_prefix}/scim/v2/Users/{user.id}"
    return response


def patch_entry(user: User, body: dict) -> Entry:
    operations = body.get("Operations")
    if (
        not isinstance(operations, list)
        or not 1 <= len(operations) <= 20
        or body.get("schemas") != [MESSAGES + "PatchOp"]
    ):
        raise DirectoryError(400, "Expected a PatchOp request", "invalidSyntax")
    data = resource(user)
    paths = {"active": "active", "displayname": "displayName", "username": "userName"}
    for operation in operations:
        if not isinstance(operation, dict) or str(operation.get("op")).lower() not in {
            "replace",
            "add",
        }:
            raise DirectoryError(400, "Use replace or add", "invalidSyntax")
        value = operation.get("value")
        fields = {str(operation["path"]): value} if "path" in operation else value
        if not isinstance(fields, dict) or not fields:
            raise DirectoryError(400, "Missing patch attributes", "invalidValue")
        for field, item in fields.items():
            if field.lower() not in paths:
                raise DirectoryError(400, "Unsupported attribute", "invalidPath")
            data[paths[field.lower()]] = item
    return Entry.model_validate(data)


@router.put("/Users/{uid}")
@router.patch("/Users/{uid}")
@router.delete("/Users/{uid}", status_code=204)
async def modify(
    uid: UUID, request: Request, org: Directory, session: SessionDep, body: dict | None = None
) -> Response:
    user = await lookup(session, org, uid, lock=True)
    learner = await session.scalar(
        select(Learner).where(Learner.organization_id == org, Learner.user_id == uid)
    )
    if not learner:
        raise DirectoryError(409, "Directory profile is missing")
    deleting = request.method == "DELETE"
    if deleting:
        user.directory_removed_at = datetime.now(UTC)
        active = False
    else:
        entry = (
            patch_entry(user, body or {})
            if request.method == "PATCH"
            else Entry.model_validate(body or {})
        )
        if entry.externalId != user.directory_subject or CORE + "User" not in entry.schemas:
            raise DirectoryError(400, "Identity is immutable", "mutability")
        email = entry.userName.lower()
        if await session.scalar(
            select(Learner.id).where(
                Learner.organization_id == org, Learner.id != learner.id, Learner.email == email
            )
        ):
            raise DirectoryError(409, "Account already exists", "uniqueness")
        user.email = learner.email = email
        user.full_name = learner.full_name = entry.displayName or email[:200]
        active = entry.active if "active" in entry.model_fields_set else user.is_active
    if active != user.is_active or deleting:
        user.session_version = secrets.token_hex(16)
    user.is_active = active
    learner.status = "active" if active else "inactive"
    await save(session, org, user, request, "delete" if deleting else "update")
    return Response(status_code=204) if deleting else output(resource(user))
