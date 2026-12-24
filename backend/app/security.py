import hashlib
import logging
import secrets
import threading
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_config
from .db import get_db
from .models import KEY_SCOPE_MCP, ApiKey, AuthSession, User, utcnow

log = logging.getLogger(__name__)

COOKIE_NAME = "rc_session"
_hasher = PasswordHasher()

# Making or checking a password hash takes 64 MiB of memory and a processor for a moment (argon2), on purpose. Two at a
# time are enough for a home; the others wait, at the sign-in form at most eight (a waiting request holds one of the
# threads that answer everybody), and more than that are asked to come back.
_turns = threading.BoundedSemaphore(2)
_waiting = threading.BoundedSemaphore(8)
_own = threading.local()
SIGN_INS_BUSY = "Many people are signing in right now; try again in a moment."


@contextmanager
def password_turn(*, may_refuse: bool = False) -> Iterator[None]:
    """This thread's turn to work on passwords; one taken around several checks counts once. ``may_refuse``: 429 when
    too many wait already."""
    if getattr(_own, "turn", False):
        yield
        return
    if not _turns.acquire(blocking=False):
        if may_refuse and not _waiting.acquire(blocking=False):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, SIGN_INS_BUSY, headers={"Retry-After": "5"})
        try:
            _turns.acquire()
        finally:
            if may_refuse:
                _waiting.release()
    _own.turn = True
    try:
        yield
    finally:
        _own.turn = False
        _turns.release()


def hash_password(password: str) -> str:
    with password_turn():
        return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        with password_turn():
            return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


@lru_cache(maxsize=1)
def nobodys_hash() -> str:
    """A hash no password fits. An unknown user name is checked against it, so the answer takes as long as for a known
    one and does not tell which names exist."""
    return hash_password(secrets.token_urlsafe(32))


PASSWORD_MIN, PASSWORD_MAX = 8, 256  # the sign-in form takes no longer one


def validate_password(password: str) -> None:
    if len(password) < PASSWORD_MIN:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password must be at least 8 characters long.")
    if len(password) > PASSWORD_MAX:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password must be at most 256 characters long.")


def name_key(username: str) -> str:
    """A user name for comparing: capital letters do not count, in any alphabet (SQLite's own ``lower()`` knows a-z
    only), nor does the way an accented letter was typed (one character, or a letter and its mark)."""
    return unicodedata.normalize("NFC", username).strip().lower()


def accounts(db: Session, username: str) -> list[User]:
    """The accounts this user name means, the one written exactly like that first. Names are unique this way, so
    there is one; two accounts made while only a-z counted may differ in the case of another letter."""
    key = name_key(username)
    names = db.execute(select(User.id, User.username).order_by(User.id)).all()
    ids = [id_ for id_, name in sorted(names, key=lambda row: row.username != username.strip())
           if name_key(name) == key] if key else []
    return [user for user in (db.get(User, id_) for id_ in ids) if user is not None]


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cookie_secure(db: Session) -> bool:
    """The setting "behind an HTTPS reverse proxy" (Admin -> System -> HTTPS, setup wizard); its default is
    RC_COOKIE_SECURE, so an install that set the variable keeps it until the setting is saved."""
    from . import settings_store

    return settings_store.get_setting(db, "cookie_secure") is True


def create_session(db: Session, user: User, response: Response, user_agent: str | None, *, https: bool = False) -> None:
    cfg = get_config()
    token = secrets.token_urlsafe(32)
    db.add(
        AuthSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            expires_at=utcnow() + timedelta(days=cfg.session_days),
            user_agent=(user_agent or "")[:255],
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=cfg.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(db) or https,  # served over HTTPS (app.tls or a proxy): Secure cookie
        path="/",
    )


def destroy_session(db: Session, request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        db.query(AuthSession).filter(AuthSession.token_hash == _token_hash(token)).delete()
        db.commit()
    response.delete_cookie(COOKIE_NAME, path="/")


def end_other_sessions(db: Session, user_id: int, keep_token: str | None = None) -> int:
    """Signs a user out everywhere after a password change (a lost phone, a leaked password), except the session
    of keep_token (the user who changed their own password stays signed in on this device)."""
    q = db.query(AuthSession).filter(AuthSession.user_id == user_id)
    if keep_token:
        q = q.filter(AuthSession.token_hash != _token_hash(keep_token))
    return q.delete(synchronize_session=False)


def key_counts(db: Session) -> dict[int, dict[str, int]]:
    """The keys of each user that has some: of reading apps ("device_keys") and of AI clients ("ai_keys"). They are
    no sessions: they go on working after a new password."""
    out: dict[int, dict[str, int]] = {}
    for user_id, scope, n in db.execute(select(ApiKey.user_id, ApiKey.scope, func.count(ApiKey.id))
                                        .group_by(ApiKey.user_id, ApiKey.scope)):
        row = out.setdefault(user_id, {"device_keys": 0, "ai_keys": 0})
        row["ai_keys" if scope == KEY_SCOPE_MCP else "device_keys"] += n
    return out


def remove_keys(db: Session, user_id: int) -> int:
    """Every key of a user, asked for together with a new password: each reading app and AI client needs a new one."""
    n = db.query(ApiKey).filter(ApiKey.user_id == user_id).delete(synchronize_session=False)
    log.info("%d keys of user %d removed with the password change", n, user_id)
    return n


def current_user_optional(request: Request, db: Session = Depends(get_db)) -> User | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    sess = db.get(AuthSession, _token_hash(token))
    if sess is None or sess.expires_at < utcnow():
        return None
    from .library_access import bind_user

    return bind_user(db, sess.user)


def current_user(user: User | None = Depends(current_user_optional)) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in.")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator rights required.")
    return user
