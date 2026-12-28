"""Authenticator state is encrypted separately from the signing key."""

import json
import secrets
import time

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import case, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..errors import AppError, Conflict, Forbidden, RateLimited
from ..models import User
from ..security import sha256_hex


class Required(Forbidden):
    code = "mfa_required"


class Unavailable(AppError):
    code = "mfa_unavailable"
    status_code = 503


def now() -> int:
    return int(time.time())


def cipher() -> Fernet:
    try:
        return Fernet(settings.mfa_encryption_key.encode("ascii"))
    except (ValueError, UnicodeError):
        raise Unavailable("Authenticator service is unavailable") from None


def available() -> bool:
    try:
        cipher()
    except Unavailable:
        return False
    return True


def seal(payload: dict) -> str:
    return cipher().encrypt(json.dumps(payload).encode()).decode()


def setup(user: User) -> dict[str, str]:
    if user.mfa_state is not None:
        raise Conflict("An authenticator is already enabled")
    secret = pyotp.random_base32()
    ticket = seal({"setup": str(user.id), "version": user.session_version, "secret": secret})
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="LearnFlow")
    return {"secret": secret, "ticket": ticket, "qr": segno.make_qr(uri).png_data_uri(scale=5)}


def step(secret: str, code: str, last: int) -> int:
    totp = pyotp.TOTP(secret)
    current = now() // totp.interval
    for counter in (current, current - 1, current + 1):
        if counter > last and secrets.compare_digest(totp.at(counter * totp.interval), code):
            return counter
    raise Forbidden("Enter a fresh authenticator code or an unused recovery code")


async def enable(session: AsyncSession, user: User, ticket: str, code: str) -> list[str]:
    try:
        data = json.loads(cipher().decrypt(ticket.encode(), ttl=300))
    except InvalidToken:
        raise Forbidden("Setup expired. Start again") from None
    if data.get("setup") != str(user.id) or data.get("version") != user.session_version:
        raise Forbidden("Start a new setup for this account")
    counter = step(data["secret"], code, -1)
    codes = [secrets.token_hex(10) for _ in range(8)]
    state = seal(
        {
            "owner": str(user.id),
            "secret": data["secret"],
            "last": counter,
            "backup": [sha256_hex(item) for item in codes],
        }
    )
    changed = await session.scalar(
        update(User)
        .where(
            User.id == user.id,
            User.mfa_state.is_(None),
            User.session_version == user.session_version,
        )
        .values(mfa_state=state, session_version=secrets.token_hex(16), mfa_attempts=0)
        .returning(User.id)
    )
    if not changed:
        raise Conflict("Authenticator settings changed. Sign in again")
    return codes


async def verify(
    session: AsyncSession, user: User, code: str | None, *, disable: bool = False
) -> None:
    if not code:
        raise Required("Enter your authenticator code or a recovery code")
    previous = user.mfa_state
    if previous is None:
        raise Conflict("No authenticator is enabled")
    try:
        state = json.loads(cipher().decrypt(previous.encode()))
    except InvalidToken:
        raise Unavailable("Authenticator service is unavailable") from None
    if state.get("owner") != str(user.id):
        raise Unavailable("Authenticator service is unavailable")

    # The conditional write locks the row through verification. A concurrent
    # successful use replaces the ciphertext, invalidating stale attempts.
    window = now() // 300
    attempts = await session.scalar(
        update(User)
        .where(User.id == user.id, User.mfa_state == previous)
        .values(
            mfa_window=window,
            mfa_attempts=case((User.mfa_window == window, User.mfa_attempts + 1), else_=1),
        )
        .execution_options(synchronize_session=False)
        .returning(User.mfa_attempts)
    )
    if attempts is None:
        raise Forbidden("The code was already used. Try a fresh code")
    if attempts > 5:
        raise RateLimited("Too many verification attempts. Try again in five minutes")
    digest = sha256_hex(code.strip().lower())
    if digest in state["backup"]:
        state["backup"].remove(digest)
    elif code.isascii() and code.isdigit() and len(code) == 6:
        state["last"] = step(state["secret"], code, state["last"])
    else:
        raise Forbidden("Enter a fresh authenticator code or an unused recovery code")
    values = {"mfa_state": None if disable else seal(state), "mfa_attempts": 0}
    if disable:
        values["session_version"] = secrets.token_hex(16)
    await session.execute(update(User).where(User.id == user.id).values(**values))
