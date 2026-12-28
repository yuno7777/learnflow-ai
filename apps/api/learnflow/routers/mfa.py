"""Personal authenticator management. API keys cannot enroll or remove a factor."""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..deps import PrincipalDep, SessionDep
from ..errors import Forbidden
from ..models import User
from ..security import verify_password
from ..services import audit, mfa

router = APIRouter(prefix="/auth/mfa", tags=["auth"])


class Password(BaseModel):
    password: str


class Confirmation(BaseModel):
    ticket: str = Field(max_length=2048)
    code: str = Field(pattern=r"^[0-9]{6}$")


class Removal(Password):
    code: str = Field(max_length=64)


def account(principal: PrincipalDep, password: str | None = None) -> User:
    user = principal.user
    if user is None or (
        password is not None
        and (user.directory_org_id is not None or not verify_password(password, user.password_hash))
    ):
        raise Forbidden("Verify your account password")
    return user


@router.get("")
async def status(principal: PrincipalDep) -> dict[str, bool]:
    user = account(principal)
    if user.directory_org_id is not None:
        return {"available": False, "enabled": False, "managed": True}
    return {
        "available": mfa.available(),
        "enabled": user.mfa_state is not None,
    }


@router.post("/setup")
async def setup(body: Password, principal: PrincipalDep, response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return mfa.setup(account(principal, body.password))


@router.post("/enable")
async def enable(
    body: Confirmation,
    principal: PrincipalDep,
    session: SessionDep,
    request: Request,
    response: Response,
) -> dict[str, list[str]]:
    user = account(principal)
    if user.directory_org_id is not None:
        raise Forbidden("Your organization manages verification")
    codes = await mfa.enable(session, user, body.ticket, body.code)
    await audit.record(
        session, principal, "auth.mfa_enabled", "user", str(user.id), request=request
    )
    response.headers["Cache-Control"] = "no-store"
    return {"recovery_codes": codes}


@router.post("/disable", status_code=204)
async def disable(
    body: Removal, principal: PrincipalDep, session: SessionDep, request: Request
) -> None:
    user = account(principal, body.password)
    await mfa.verify(session, user, body.code, disable=True)
    await audit.record(
        session, principal, "auth.mfa_disabled", "user", str(user.id), request=request
    )
