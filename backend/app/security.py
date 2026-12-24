import hashlib
import secrets
import unicodedata
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_config
from .db import get_db
from .models import AuthSession, User, utcnow

COOKIE_NAME = "rc_session"
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def validate_password(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password must be at least 8 characters long.")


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
