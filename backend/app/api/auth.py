import threading

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import maintenance_mode, setup_state
from ..config import APP_AUTHOR, APP_VERSION, get_config
from ..db import get_db
from ..models import User
from ..security import (
    COOKIE_NAME,
    PASSWORD_MAX,
    _token_hash,
    accounts,
    create_session,
    current_user,
    current_user_optional,
    destroy_session,
    end_other_sessions,
    hash_password,
    name_key,
    nobodys_hash,
    password_turn,
    remove_keys,
    validate_password,
    verify_password,
)
from ..settings_store import enabled_ai_providers, get_setting, has_chatgpt, set_setting
from ..setup_state import TOUR_PENDING

router = APIRouter(prefix="/api/auth", tags=["auth"])
TOO_MANY_SIGN_INS = "Too many failed sign-in attempts; try again in a few minutes."
TOO_MANY_ACCOUNTS = "Too many registrations from this address; try again in a few minutes."
TOO_MANY_PASSWORDS = "The current password was wrong too many times; try again in a few minutes."
NAME_MIN = 2


class Credentials(BaseModel):
    username: str = Field(min_length=NAME_MIN, max_length=64)
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class PasswordChange(BaseModel):
    current_password: str
    new_password: str
    remove_keys: bool = False  # the keys of this user's reading apps and AI clients go too


def user_dict(u: User) -> dict:
    return {"id": u.id, "username": u.username, "is_admin": u.is_admin}


def _admin_pending(db: Session) -> tuple[int, int, list[dict]]:
    """(update tasks with work, proposals waiting for review, the update tasks) for the admin notices: proposals
    counted once, the tasks too, and only when something was written since the last time (every page an admin opens
    asks)."""
    from ..services import proposals, unchanged, upgrades

    def count(db: Session) -> tuple[int, int, list[dict]]:
        counts = proposals.counts(db)
        tasks = upgrades.report(db, counts)
        return upgrades.pending(db, counts, tasks), sum(counts.values()), tasks

    return unchanged.answer(db, "admin notices", count)


def notice_state(db: Session) -> dict:
    """What the admins' notices say right now, as ``services.notices`` takes it."""
    _, proposals_pending, tasks = _admin_pending(db)
    return {"proposals_n": proposals_pending, "tasks": tasks, "ai_problem": _ai_state(db)}


def _notices_hidden(db: Session, user: User, proposals_pending: int, tasks: list[dict]) -> list[str]:
    from ..services import notices

    return notices.hidden(db, user.id, proposals_n=proposals_pending, tasks=tasks, ai_problem=_ai_state(db))


def _new_version(db: Session) -> dict | None:
    from ..services.update_check import available

    return available(db)


def _upload_gb(db: Session) -> int:
    from ..services.upload_guard import limit_gb

    return limit_gb(db)


@router.get("/status")
def auth_status(db: Session = Depends(get_db), user: User | None = Depends(current_user_optional),
                request: Request = None):
    has_users = (db.scalar(select(func.count(User.id))) or 0) > 0
    upgrades_pending, proposals_pending, tasks = _admin_pending(db) if user and user.is_admin else (0, 0, [])
    return {
        "version": APP_VERSION,
        "maintenance": maintenance_mode.paused(),
        "author": APP_AUTHOR,
        "has_users": has_users,
        # the first-run setup wizard has not finished: the app shows /setup instead of everything else
        "setup_pending": setup_state.pending(),
        "registration_open": (not has_users) or bool(get_setting(db, "allow_registration")),
        "user": user_dict(user) if user else None,
        # covers in grids, in percent of the base size (Admin -> Settings); applies to everyone
        "cover_scale": int(get_setting(db, "cover_scale") or 125),
        # the instance's colour palette (a user's own choice in the browser wins)
        "default_palette": get_setting(db, "default_palette") or "paper",
        # admins see a notice when the chosen reader cache disk is missing (memoized check, no disk access)
        "reader_cache_fallback": bool(user and user.is_admin and get_config().reader_fallback),
        # ... and when the thumbnails disk is missing (covers and page previews are on it)
        "thumbs_fallback": bool(user and user.is_admin and get_config().thumbs_fallback),
        # admins: update tasks with data to fill in (Admin -> Updates)
        "upgrades_pending": upgrades_pending,
        # admins: values found by bulk jobs waiting for review (Admin -> Updates)
        "proposals_pending": proposals_pending,
        # admins: corrections of stored values to look through (Admin -> Tools; 0 once the task is hidden)
        "corrections_pending": next((t["count"] for t in tasks if t["key"] == "corrections" and not t["dismissed"]), 0),
        # admins: the AI provider cannot work (expired / revoked ChatGPT sign-in); settings reads only
        "ai_problem": _ai_problem(db) if user and user.is_admin else None,
        # 1.3: admins: a newer release of the app ({"version", "url"}; services/update_check.py, the stored answer)
        "new_version": _new_version(db) if user and user.is_admin else None,
        # admins: the notices above this user hid, while they say nothing new (services/notices.py)
        "notices_hidden": _notices_hidden(db, user, proposals_pending, tasks) if user and user.is_admin else [],
        # admins: the largest upload in GB (Admin -> Settings): the browser refuses bigger files before sending
        "max_upload_gb": _upload_gb(db) if user and user.is_admin else None,
        # admins: the switched-on AI providers in priority order (no keys); AI actions use the first one, or ask
        # "which AI should do this?" when ai_ask_provider is on
        "ai_providers": [{k: p.get(k) or "" for k in ("id", "kind", "label", "model")} for p in enabled_ai_providers(db)]
        if user and user.is_admin else [],
        "ai_ask_provider": bool(get_setting(db, "ai_ask_provider")) if user and user.is_admin else False,
        # 0.35: admins: deleting a tag asks first (Admin -> Settings); off by default
        "confirm_tag_delete": bool(get_setting(db, "confirm_tag_delete")) if user and user.is_admin else False,
        # signed in: which optional services are set up (an action that needs one is hidden for users and shown
        # switched off to admins while it is not; frontend capabilities.ts). Settings reads only, no request out.
        "features": features(db) if user else {},
        # signed in: the app's plain-http address (e-paper readers refuse a self-signed certificate; the server knows
        # the public http port, the browser on https does not) - the same as Admin -> System -> HTTPS shows
        "http_url": _http_url(request) if user and request is not None else None,
        # signed in: this user chose the in-app tour in the setup wizard and has not finished or skipped it yet
        "tour_pending": bool(user and get_setting(db, TOUR_PENDING) == user.id),
        # signed in: the app was updated since this user last saw "What's new" (GET /api/auth/whats-new has the text)
        "whats_new": _whats_new_pending(db, user) if user else False,
    }


def _whats_new_pending(db: Session, user: User) -> bool:
    from ..services import whats_new

    return whats_new.pending(db, user)


@router.get("/whats-new")
def whats_new_text(lang: str = "en", user: User = Depends(current_user)):
    """What the versions since this user's last visit added (the running version's notes when nothing is new), in
    ``lang`` ("en" or "pl"; a line without its Polish twin stays English and says so)."""
    from ..services import whats_new

    return whats_new.content(user, lang)


@router.post("/whats-new/seen")
def whats_new_seen(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The "What's new" dialog was closed: it does not open by itself again until the next update."""
    from ..services import whats_new

    whats_new.mark_seen(db, user)
    return {"whats_new": False, "last_seen": user.last_seen_version}


@router.post("/tour/done")
def tour_done(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The tour chosen in the setup wizard was finished or skipped: it does not start by itself again (it can be
    opened again from the menu any time)."""
    if get_setting(db, TOUR_PENDING) == user.id:
        set_setting(db, TOUR_PENDING, None)
        db.commit()
    return {"tour_pending": False}


def features(db: Session) -> dict[str, bool]:
    """The optional services this install has set up: ``ai`` (a switched-on AI provider), ``comicvine`` (an API
    key) and ``subtitles`` (a Whisper server and ffmpeg for "Generate subtitles")."""
    from ..services import video_subtitles

    return {
        "ai": bool(enabled_ai_providers(db)),
        "comicvine": bool((get_setting(db, "comicvine_api_key") or "").strip()),
        "subtitles": video_subtitles.configured(video_subtitles.settings(db)) and video_subtitles.ffmpeg_path() is not None,
    }


def _http_url(request: Request) -> str:
    from .admin import _address

    return _address(request, False)


def _ai_state(db: Session) -> dict | None:
    """The stored ChatGPT error, {} when ChatGPT is chosen but the app is not signed in, None when all is well."""
    if not has_chatgpt(db):
        return None
    error = get_setting(db, "_chatgpt_error")
    if error:
        return error
    return {} if not get_setting(db, "_chatgpt_refresh_token") else None


def _ai_problem(db: Session) -> dict | None:
    error = _ai_state(db)
    if error:
        return {"provider": "chatgpt", "message": error.get("message"), "at": error.get("at")}
    if error is not None:
        return {"provider": "chatgpt", "message": "Not connected to ChatGPT", "at": None}
    return None


# the first account becomes the admin. Two registrations at once on an empty database both counted no
# users and both became admins; the count and the insert now happen under this lock (one process per data folder:
# single_instance), and the username check too.
_REGISTER_LOCK = threading.Lock()


def _registration_brake(request: Request) -> None:
    """Every try counts, also one that only learns that a name is taken. Apart from the wrong passwords: nobody waits at
    the sign-in because of it."""
    from ..services.client_ip import login_throttle

    address = ("registration", login_throttle.address(request))
    if wait := login_throttle.wait_for(address):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY_ACCOUNTS, headers={"Retry-After": str(wait)})
    login_throttle.count(address)


def create_account(db: Session, body: Credentials, request: Request, response: Response, *,
                   first_only: bool = False) -> User:
    """Registers an account and signs it in. ``first_only`` (the setup wizard): only the first account (the admin)."""
    username = body.username.strip()
    if len(username) < NAME_MIN:  # the length the form asks for, without the spaces around the name
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The user name must be at least 2 characters long.")
    with _REGISTER_LOCK:
        has_users = (db.scalar(select(func.count(User.id))) or 0) > 0
        if has_users and first_only:
            raise HTTPException(status.HTTP_409_CONFLICT, "The administrator account exists already; sign in.")
        if has_users and not get_setting(db, "allow_registration"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled.")
        if has_users:
            _registration_brake(request)
        if accounts(db, username):
            raise HTTPException(status.HTTP_409_CONFLICT, "This username is already taken.")
        validate_password(body.password)
        # a new account has nothing to catch up on: "What's new" shows from the next update on
        user = User(username=username, password_hash=hash_password(body.password), is_admin=not has_users,
                    last_seen_version=APP_VERSION)
        db.add(user)
        db.commit()
    create_session(db, user, response, request.headers.get("user-agent"), https=request.url.scheme == "https")
    return user


@router.post("/register")
def register(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    return user_dict(create_account(db, body, request, response))


@router.post("/login")
def login(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    from ..services.client_ip import login_throttle

    name = name_key(body.username)

    def brake() -> None:
        wait = login_throttle.retry_after(request, name)  # 0.74: before the password is checked
        if wait:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY_SIGN_INS,
                                headers={"Retry-After": str(wait)})

    brake()
    with password_turn(may_refuse=True):
        brake()  # again: the ones that came at the same moment and were checked first count too
        found = accounts(db, body.username)
        user = next((u for u in found if verify_password(u.password_hash, body.password)), None)
        if user is None:
            if not found:
                verify_password(nobodys_hash(), body.password)
            login_throttle.failed(request, name)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password.")
        login_throttle.succeeded(request, name)
    create_session(db, user, response, request.headers.get("user-agent"), https=request.url.scheme == "https")
    return user_dict(user)


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    destroy_session(db, request, response)
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_dict(user)


@router.post("/password")
def change_password(body: PasswordChange, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    from ..services.client_ip import login_throttle

    # whoever sits at a browser left signed in may not guess on and on. Counted for this session alone: the user's own
    # other devices, and the sign-in, never wait because of it
    session = ("password", _token_hash(request.cookies.get(COOKIE_NAME) or ""))

    def brake() -> None:
        if wait := login_throttle.wait_for(session):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY_PASSWORDS, headers={"Retry-After": str(wait)})

    brake()
    with password_turn():
        brake()  # as in ``login``: the tries that came at the same moment count too
        if not verify_password(user.password_hash, body.current_password):
            login_throttle.count(session)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect.")
    login_throttle.forget(session)
    validate_password(body.new_password)
    db_user = db.get(User, user.id)
    db_user.password_hash = hash_password(body.new_password)
    end_other_sessions(db, user.id, keep_token=request.cookies.get(COOKIE_NAME))  # this device stays signed in
    if body.remove_keys:
        remove_keys(db, user.id)
    db.commit()
    return {"ok": True}
