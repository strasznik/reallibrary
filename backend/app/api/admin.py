import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .. import jobs, maintenance_mode, settings_store, tls, watcher
from .common import MAX_ID, DbId, IdList, PathId, cover_url, forget_dirs
from ..config import APP_VERSION, get_config
from ..db import get_db
from ..env_values import public_ports
from ..models import (CHANGE_DETECTION, FMT_MANGA, FMT_TPB, KIND_AUDIOBOOK, KIND_BOOK, KIND_COMIC, KIND_MANGA,
                      LIBRARY_IN_PLACE, LIBRARY_KINDS, LIBRARY_MANAGED, LIBRARY_MODES, Comic, Job,
                      Library, LibraryGrant, list_load, Series, User)
from ..security import (
    COOKIE_NAME,
    end_other_sessions,
    hash_password,
    key_counts,
    remove_keys,
    require_admin,
    validate_password,
)
from ..services import backup, library_disk
from ..services.comicvine import ComicVine, ComicVineError
from ..services.library import cleanup_empty_series, default_direction
from .auth import user_dict

router = APIRouter(prefix="/api/admin", tags=["admin"])

SECRET_KEYS = {"comicvine_api_key", "google_books_api_key"}


class MaintenanceIn(BaseModel):
    enabled: bool


@router.get("/maintenance")
def maintenance_status(user: User = Depends(require_admin)):
    return maintenance_mode.status()


@router.put("/maintenance")
def change_maintenance(body: MaintenanceIn, user: User = Depends(require_admin)):
    return maintenance_mode.status(body.enabled)


# --- badges -----------------------------------------------------------------------------

@router.get("/badges")
def badges(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.36: the sidebar's counts in one poll, SQL counts only (no file, no write): duplicate groups waiting
    (``GET /duplicates?status=pending`` lists those with two live copies), tag suggestions (``GET
    /tags/suggestions`` lists one group per tag) and trash items. The Dump count stays ``GET /dump/count``."""
    from ..models import DuplicateGroup, DuplicateMember, TagSuggestion, TrashItem

    live_groups = (select(DuplicateMember.group_id)
                   .join(Comic, Comic.id == DuplicateMember.comic_id)
                   .join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
                   .where(DuplicateGroup.status == "pending", Comic.missing.is_(False))
                   .group_by(DuplicateMember.group_id).having(func.count() >= 2))
    duplicates = db.scalar(select(func.count()).select_from(live_groups.subquery()))
    suggestions = db.scalar(select(func.count(func.distinct(TagSuggestion.tag_key)))
                            .join(Comic, Comic.id == TagSuggestion.comic_id)
                            .where(TagSuggestion.status == "pending", Comic.missing.is_(False)))
    trash = db.scalar(select(func.count(TrashItem.id)))
    from ..services.unreadable import listed

    unreadable = db.scalar(select(func.count(Comic.id)).where(*listed()))  # 0.39: Diagnostics -> Unreadable files
    return {"duplicates": duplicates or 0, "tag_suggestions": suggestions or 0, "trash": trash or 0,
            "unreadable": unreadable or 0}


# --- settings ---------------------------------------------------------------------------

@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    values = settings_store.all_settings(db)
    out = {k: values[k] for k in settings_store.PUBLIC_KEYS}
    key = out.pop("comicvine_api_key") or ""
    out["trash_path"] = str(settings_store.trash_dir(db))  # the folder really used (a bad stored value is not)
    out["comicvine_api_key_set"] = bool(key)
    out["comicvine_api_key_hint"] = f"…{key[-4:]}" if len(key) > 8 else ""
    google = out.pop("google_books_api_key") or ""  # the same rule for the Google Books key
    out["google_books_api_key_set"] = bool(google)
    out["google_books_api_key_hint"] = f"…{google[-4:]}" if len(google) > 8 else ""
    out["ai_providers"] = settings_store.public_ai_providers(db)  # never the keys: has_key / key_hint only
    from ..services import web_search_external

    # the external web search without its key (api_key_set / api_key_hint)
    out["web_search_external"] = web_search_external.public(values.get("web_search_external"))
    # 0.46: "Allow new accounts" (Users tab) still follows RC_ALLOW_REGISTRATION: never saved in the panel
    out["allow_registration_from_env"] = not settings_store.is_stored(db, "allow_registration")
    out["last_scan_at"] = values.get("last_scan_at")
    out["last_backup_at"] = values.get("last_backup_at")
    # 0.46: read-only facts for the settings summary (Admin -> Settings): the jobs' shares of the daily web
    # searches, and whether ComicVine is paused or refused the key (memory only: never the throttle lock, which a
    # running ComicVine request holds for seconds)
    from ..services import comicvine
    from ..services.web_search import job_shares

    out["web_search_shares"] = job_shares(db)  # 0.46: from the setting web_search_job_shares
    from ..services.web_search import default_share_percents, stored_percents

    out["web_search_job_shares"] = stored_percents(db)  # 0.50: every job's share (an older stored value rebalanced)
    until = comicvine.paused_until()
    out["comicvine_state"] = {"paused_until": until, "reason": comicvine.pause_reason() if until else "",
                              "key_rejected": bool(key) and comicvine.key_rejected(key)}
    out["held_follow_up"] = jobs.held_follow_up_info(db)  # 0.70: accepts whose follow-up waits for the night
    # 0.74: every setting's default (read only), for the "changed: n" badges of Admin -> Technical settings
    defaults = settings_store.public_defaults()
    defaults["web_search_job_shares"] = default_share_percents()  # the same form as the value above
    out["defaults"] = defaults
    # read only: the install language (names on disk, book-tag vocabulary) and the shipped lists the overlays add to
    from .. import install_language

    out["install_language"] = install_language.current()
    out["shipped_lists"] = shipped_lists()
    out["stamps"] = settings_store.stamps(db)  # sent back with a list or an object that is saved whole
    return out


def shipped_lists() -> dict[str, list[str]]:
    """Overlay setting -> the shipped entries it adds to, as the panel shows them (one per line)."""
    from .. import install_language
    from ..services import data_lists

    source = data_lists.shipped("source_tags")
    aliases = data_lists.shipped("publisher_aliases")
    out = {data_lists.SPECS[name].overlay: list(data_lists.shipped(name))
           for name in ("shop_suffixes", "tag_stop_words", "tag_markers", "scan_words")}
    out["extra_source_tags"] = [*source["groups"], *source["sites"]]
    out["extra_book_tags"] = list(data_lists.shipped(f"book_tags_{install_language.current()}"))
    out["extra_publisher_aliases"] = [f"{e.name}: {', '.join(e.aliases)}" for e in aliases if e.aliases]
    out["extra_non_publishers"] = list(data_lists.shipped("non_publishers"))
    out["extra_magazine_titles"] = [title for title, _ in data_lists.shipped("magazine_titles").titles]
    return out


def check_ocr_langs(value) -> str:
    """Tesseract language codes joined with "+" (eng+pol); HTTPException(400) otherwise."""
    codes = [c.strip() for c in str(value or "").replace(",", "+").split("+") if c.strip()]
    if not codes or not all(re.fullmatch(r"[a-z]{3}(_[a-z]+)?", c) for c in codes):
        raise HTTPException(400, "OCR languages: tesseract codes joined with +, e.g. eng+pol")
    return "+".join(dict.fromkeys(codes))


@router.post("/follow-up/run")
def run_held_follow_up(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.70: the follow-up jobs of the accepts made while "After a Dump accept: run follow-up jobs" was off, queued
    now (the user's "Run them now"). Answers {queued: bool}."""
    return {"queued": jobs.run_held_follow_up(db)}


# "behind an HTTPS reverse proxy" switched on over plain http locked everyone out (the browser
# drops a Secure cookie on http, so no sign-in works afterwards); the frontend translates this text
COOKIE_SECURE_NEEDS_HTTPS = ("Open the app through its HTTPS address first: over plain http the browser would drop "
                             "the secure sign-in cookie and nobody could sign in any more.")


def https_hint(request: Request) -> bool:
    """The request came over HTTPS, or says a proxy in front of the app speaks HTTPS
    (``X-Forwarded-Proto: https`` or ``Forwarded: proto=https``). The headers are read raw, also from a proxy that is
    not trusted: they are only a hint that HTTPS is in front, never used for an address or a permission."""
    if request.url.scheme == "https":
        return True
    xfp = request.headers.get("x-forwarded-proto") or ""
    if any(part.strip().lower() == "https" for part in xfp.split(",")):
        return True
    forwarded = request.headers.get("forwarded") or ""
    return re.search(r'(?:^|[;,\s])proto\s*=\s*"?https"?(?:$|[;,\s])', forwarded, re.IGNORECASE) is not None


def check_cookie_secure_switch(db: Session, value, request: Request | None) -> None:
    """Switching ``cookie_secure`` from off to on is refused (400) unless the request is HTTPS or
    a proxy in front says so (``https_hint``). Keeping it on and switching it off are always allowed; a call without a
    request (code, tests) is not checked."""
    if value is True and request is not None and settings_store.get_setting(db, "cookie_secure") is not True \
            and not https_hint(request):
        raise HTTPException(400, COOKIE_SECURE_NEEDS_HTTPS)


# a list or an object is saved whole: from a tab that loaded an older one it would drop what was added since. The
# frontend translates this text
CHANGED_ELSEWHERE = ("This was changed in another window in the meantime, so nothing was saved. The current state is "
                     "loaded: make your change again.")


def check_stamps(db: Session, body: dict) -> None:
    """``body["stamps"]``: {setting: the stamp the panel loaded with its value} (``settings_store.stamps``). 409 when
    a setting of ``body`` has another value by now. A caller without stamps (the setup wizard, a script) is not checked."""
    sent = body.get("stamps")
    if not isinstance(sent, dict):
        return
    now = settings_store.stamps(db)
    if any(key in body and key in now and stamp != now[key] for key, stamp in sent.items()):
        raise HTTPException(409, CHANGED_ELSEWHERE)


@router.put("/settings")
def put_settings(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin),
                 request: Request = None):
    """Checks and stores the settings (``save_settings``), commits, then the side effects (``after_settings_saved``).
    Split in two so the setup wizard's Finish checks and stores them inside its own single commit."""
    before = save_settings(body, db, request)
    db.commit()
    after_settings_saved(db, body, before)
    return get_settings(db, user)


def save_settings(body: dict, db: Session, request: Request | None = None) -> dict:
    """Every check of ``PUT /settings`` and the stores, without a commit (HTTPException(400) on a bad value: the
    caller's session is then rolled back, nothing is kept). Returns what ``after_settings_saved`` compares with."""
    allowed = set(settings_store.PUBLIC_KEYS)
    before = {"cv_key": settings_store.get_setting(db, "comicvine_api_key") or "",
              "google_key": settings_store.get_setting(db, "google_books_api_key") or "",
              "spoilers": bool(settings_store.get_setting(db, "allow_spoilers")),
              "tracking": bool(settings_store.get_setting(db, "track_new_volumes"))}
    check_stamps(db, body)
    if "cookie_secure" in body:
        check_cookie_secure_switch(db, body["cookie_secure"], request)
    defaults = settings_store._defaults()
    _check_comicvine_budgets(db, body)
    for key, value in body.items():
        if key not in allowed:
            continue
        if key in SECRET_KEYS:
            if value is not None and not isinstance(value, str):
                raise HTTPException(400, f"{key}: text is required")
            value = (value or "").strip()
        if isinstance(defaults.get(key), str) and not isinstance(value, str):
            # a null template or a number as the language would break every later Dump proposal or the request
            raise HTTPException(400, f"{key}: text is required")
        if key == "ai_providers":
            try:
                settings_store.save_ai_providers(db, value)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            continue
        if key == "web_search_external":  # an empty api_key keeps the stored one
            from ..services import web_search_external

            try:
                value = web_search_external.merged(value, web_search_external.config(db))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
        if key == "ocr_langs":
            value = check_ocr_langs(value)
        if key.startswith("extra_"):  # an overlay of a shipped list (services/data_lists.py)
            from ..services import data_lists

            try:
                value = data_lists.clean_overlay(key, value)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
        if key in ("allow_spoilers", "track_new_volumes", "auto_disk_cleanup", "auto_tidy_folders", "unpack_zips",
                   "confirm_tag_delete", "dump_accept_follow_up", "cookie_secure", "sort_ignore_articles"):
            if not isinstance(value, bool):
                raise HTTPException(400, f"{key}: true or false is required")
        if key == "trusted_proxies":  # 0.70: addresses, comma or space separated, or a list
            import ipaddress

            items = value.replace(",", " ").split() if isinstance(value, str) else value
            if not isinstance(items, list):
                raise HTTPException(400, "trusted_proxies: a list of IP addresses is required")
            try:
                value = sorted({str(ipaddress.ip_address(str(v).strip())) for v in items if str(v).strip()})
            except ValueError:
                raise HTTPException(400, "Trusted proxies: IP addresses only, e.g. 192.168.1.10") from None
        if key == "cover_scale":
            try:
                value = min(250, max(60, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "cover_scale: a number is required") from None
        if key == "default_language":
            value = (value or "").strip().lower()
            if value and not re.fullmatch(r"[a-z]{2}", value):
                raise HTTPException(400, "Default language: a two-letter code (en, pl, ...) or empty")
        if key == "in_place_check_hours":
            try:
                value = min(168, max(1, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key}: a number of hours is required") from None
        if key in ("issue_padding", "watch_poll_seconds", "watch_debounce_seconds", "auto_backup_days",
                   "series_descriptions_daily", "author_bios_daily",
                   "backup_keep", "extract_cache_mb", "cache_expire_days", "trash_retention_days", "forget_missing_after_days"):
            try:
                value = max(0, int(value))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key}: a number is required")
        if key in ("folder_template", "file_template_comic", "file_template_manga") and "{series}" not in str(value) \
                and key != "folder_template":
            raise HTTPException(400, "File name template must contain {series}")
        if key == "search_links":
            if not isinstance(value, list) or not all(
                isinstance(x, dict) and x.get("name") and "{query}" in str(x.get("url", "")) for x in value
            ):
                raise HTTPException(400, "Each search link needs a name and a URL containing {query}")
        if key == "tag_cleanup_batch":
            try:
                value = min(1000, max(50, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "tag_cleanup_batch: a number is required") from None
        if key == "comicvine_hourly_total":  # 0.45: ComicVine requests per hour over all resources
            from ..services.comicvine import HOURLY_TOTAL_RANGE

            try:
                value = min(HOURLY_TOTAL_RANGE[1], max(HOURLY_TOTAL_RANGE[0], int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "comicvine_hourly_total: a number is required") from None
        if key == "comicvine_window_total":  # 0.45: ComicVine requests per 10 minutes (spreads the hour)
            from ..services.comicvine import WINDOW_TOTAL_RANGE

            try:
                value = min(WINDOW_TOTAL_RANGE[1], max(WINDOW_TOTAL_RANGE[0], int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "comicvine_window_total: a number is required") from None
        if key == "web_search_daily":  # 0.43: web searches per day (0 = never)
            try:
                value = min(1000, max(0, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "web_search_daily: a number is required") from None
        if key == "web_search_job_shares":  # 0.46: per-job shares of the daily web searches
            from ..services.web_search import check_share_percents

            try:
                value = check_share_percents(value)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
        if key == "ai_search_timeout":
            try:
                value = min(120, max(3, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "ai_search_timeout: a number is required") from None
        if key == "max_upload_gb":
            try:
                value = min(1000, max(1, int(value)))
            except (TypeError, ValueError):
                raise HTTPException(400, "max_upload_gb: a number is required") from None
        if key == "trash_path":
            value = _check_trash_path(db, value)
        if key.startswith("watch_later_"):  # EXPERIMENTAL Watch later (services/watch_later.py)
            from ..services import watch_later

            try:
                value = watch_later.check_setting(key, value)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
        if key == "default_palette" and value not in settings_store.PALETTES:
            raise HTTPException(400, "default_palette: paper, graphite, sage or dusk")
        if key == "book_source":  # 0.46 (was metadata_source {"book": ...}); comics follow metadata_order
            if value not in settings_store.BOOK_SOURCES:
                raise HTTPException(400, "book_source: filename_ai or filename")
        if key == "description_language_mode":  # 0.74: the app's language or each publication's
            from ..services.description_language import MODES

            if value not in MODES:
                raise HTTPException(400, "description_language_mode: app or publication")
        if key == "ai_kind_vote":  # 1.4: when the AI is asked what a Dump file is
            from ..services.dump_kind_check import MODES

            if value not in MODES:
                raise HTTPException(400, "ai_kind_vote: always, unsure, click or off")
        if key == "metadata_order":  # 0.46: who fills new comics first
            from ..services.ai_fill import ORDERS

            if value not in ORDERS:
                raise HTTPException(400, "metadata_order: ai_first or comicvine_first")
        if key == "main_search_link":
            value = str(value or "").strip()
            links = body.get("search_links", settings_store.get_setting(db, "search_links")) or []
            if value and not any(isinstance(x, dict) and x.get("name") == value for x in links):
                raise HTTPException(400, "The main search engine must be one of the search links")
        settings_store.set_setting(db, key, value)
    return before


def after_settings_saved(db: Session, body: dict, before: dict) -> None:
    """What a saved ``body`` sets off (after the commit): the watcher, waiting jobs, caches."""
    if any(k.startswith("watch_") for k in body):
        watcher.restart()
    if any(k.startswith("extra_") for k in body):  # an overlay of a shipped list: read again (committed now)
        from ..services import data_lists

        data_lists.invalidate()
    new_google_key = settings_store.get_setting(db, "google_books_api_key") or ""
    if new_google_key and new_google_key != before["google_key"]:  # Google Books with the user's key
        from ..services.isbn_lookup import key_saved

        key_saved(db)
        db.commit()
    new_cv_key = settings_store.get_setting(db, "comicvine_api_key") or ""
    if "comicvine_api_key" in body:  # 0.45: a key saved (again) may be asked again after ComicVine rejected it
        from ..services.comicvine import clear_key_rejected

        clear_key_rejected()
    from ..services.comicvine import automatic_allowed, cv_match_on, series_descriptions_on

    if new_cv_key and new_cv_key != before["cv_key"]:  # a new key: what has been waiting for it (visible in the jobs dock)
        from ..services.ai_fill import ai_available

        values = settings_store.all_settings(db)
        if cv_match_on(values, ai_available(db)):
            jobs.enqueue("metadata")
        elif series_descriptions_on(values):
            jobs.enqueue("metadata", {"series_only": True})
    if settings_store.get_setting(db, "allow_spoilers") and not before["spoilers"]:
        jobs.enqueue("page_previews")  # build the previews now instead of after the next scan
    if settings_store.get_setting(db, "track_new_volumes") and not before["tracking"] and automatic_allowed(db):
        jobs.enqueue("check_new_volumes")
    if body.get("unpack_zips") is False:
        _read_zips_as_files(db)
    if "trusted_proxies" in body:
        from ..services.client_ip import forget_proxies

        forget_proxies()  # 0.70: the saved list counts at once
    if {"ai_kind_vote", "comicvine_auto", "comicvine_api_key", "ai_providers"} & set(body):
        from ..services import dump_kind_check

        dump_kind_check.forget_mode()
        dump_kind_check.reset(db)  # 1.4: other sources may be asked now: the Dump files are looked at again
        db.commit()
    if body.get("dump_accept_follow_up") is True:
        jobs.run_held_follow_up(db)  # 0.70: switched back on: what waited for the night is queued now


WINDOW_ABOVE_HOURLY = "ComicVine requests per 10 minutes cannot be more than the requests per hour."


def _check_comicvine_budgets(db: Session, body: dict) -> None:
    """0.46: a 10-minute ComicVine budget above the hourly one is refused when saved (400), instead of
    being capped silently; also an hourly budget lowered below the 10-minute one. Both as they would be stored
    (clamped to their ranges), the one not in the request as stored. A value that is not a number is left to the
    checks of the loop."""
    from ..services.comicvine import HOURLY_TOTAL_RANGE, WINDOW_TOTAL_RANGE

    if "comicvine_window_total" not in body and "comicvine_hourly_total" not in body:
        return
    try:
        hourly = int(body.get("comicvine_hourly_total", settings_store.get_setting(db, "comicvine_hourly_total")))
        window = int(body.get("comicvine_window_total", settings_store.get_setting(db, "comicvine_window_total")))
    except (TypeError, ValueError):
        return
    hourly = min(HOURLY_TOTAL_RANGE[1], max(HOURLY_TOTAL_RANGE[0], hourly))
    window = min(WINDOW_TOTAL_RANGE[1], max(WINDOW_TOTAL_RANGE[0], window))
    if window > hourly:
        raise HTTPException(400, WINDOW_ABOVE_HOURLY)


def _read_zips_as_files(db: Session) -> None:
    """0.32: unpacking switched off: Dump ZIPs still waiting to be unpacked (or that failed) are read as plain
    files now (``unzip.no_longer_to_unpack``), so they can be filed; before, they stayed "waiting" for good."""
    from ..models import Comic
    from ..services import unzip

    paths = [c.path for c in db.scalars(select(Comic).where(Comic.id.in_(unzip.stale_ids(db))))]
    if paths:
        jobs.enqueue("scan_paths", {"paths": paths})


# --- external web search -----------------------------------------------------------------------

class WebSearchTestIn(BaseModel):
    kind: str = Field(max_length=16)
    url: str = Field(default="", max_length=2048)
    api_key: str = Field(default="", max_length=4096)
    max_results: int = 5


def web_search_test_result(db: Session, body: WebSearchTestIn) -> dict:
    """A search service typed but not saved yet: one fixed query; an empty key uses the saved one."""
    from ..services import web_search_external

    try:
        cfg = web_search_external.merged(body.model_dump(), web_search_external.config(db))
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "count": 0, "titles": []}
    if cfg["kind"] == "off":
        return {"ok": False, "error": "Choose SearXNG or Brave Search first", "count": 0, "titles": []}
    return web_search_external.test(cfg)


@router.post("/web-search/test")
def test_external_web_search(body: WebSearchTestIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return web_search_test_result(db, body)


# --- HTTPS ------------------------------------------------------------------------------

def _address(request: Request, https: bool) -> str:
    host = request.url.hostname or "localhost"
    if ":" in host:
        host = f"[{host}]"
    http_port, https_port = public_ports()
    port = https_port if https else http_port
    default = 443 if https else 80
    return f"{'https' if https else 'http'}://{host}{'' if port == default else f':{port}'}"


@router.get("/https")
def https_status(request: Request, user: User = Depends(require_admin)):
    http_port, https_port = public_ports()
    return {
        "enabled": tls.enabled(),
        "active": request.url.scheme == "https",
        "supervised": tls.supervised(),
        "certificate": tls.info(),
        "http_port": http_port,
        "https_port": https_port,
        "https_url": _address(request, True),
        "http_url": _address(request, False),
    }


class CertificateIn(BaseModel):
    cert: str
    key: str


@router.post("/https/certificate")
def upload_certificate(body: CertificateIn, request: Request, user: User = Depends(require_admin)):
    """PEM certificate (with the intermediate chain, "fullchain") and its private key."""
    try:
        tls.store(body.cert.encode(), body.key.encode())
    except tls.CertificateError as exc:
        raise HTTPException(400, str(exc)) from None
    return https_status(request, user)


class SelfSignedIn(BaseModel):
    names: list[str]


@router.post("/https/self-signed")
def make_self_signed(body: SelfSignedIn, request: Request, user: User = Depends(require_admin)):
    names = [n.strip() for n in body.names if n.strip()]
    if not names:
        raise HTTPException(400, "Enter at least one address (host name or IP)")
    try:
        # certificates carry ASCII names: "zażółć.lan" goes in as its IDNA form (xn--...)
        names = [n if n.isascii() else n.encode("idna").decode("ascii") for n in names]
        cert, key = tls.self_signed(names)
    except ValueError:  # UnicodeError included: a name IDNA cannot encode, or one cryptography refuses
        raise HTTPException(400, "Use an ASCII host name or an IP address") from None
    tls.store(cert, key)
    return https_status(request, user)


@router.delete("/https/certificate")
def delete_certificate(request: Request, user: User = Depends(require_admin)):
    if tls.enabled():
        raise HTTPException(400, "Turn HTTPS off before removing the certificate")
    tls.remove()
    return https_status(request, user)


class HttpsSwitch(BaseModel):
    enabled: bool


@router.put("/https")
def switch_https(body: HttpsSwitch, request: Request, user: User = Depends(require_admin)):
    """Turns HTTPS on/off. Under ``app.serve`` (the Docker image) the app restarts in the new mode."""
    if body.enabled and not tls.has_certificate():
        raise HTTPException(400, "Add a certificate first")
    if body.enabled == tls.enabled():
        return {"restarting": False, "url": _address(request, body.enabled)}
    tls.set_enabled(body.enabled)
    restarting = tls.supervised()
    if restarting:
        tls.request_restart()
    return {"restarting": restarting, "url": _address(request, body.enabled)}


# --- version history (Admin -> Updates) --------------------------------------------------------

@router.get("/history")
def history(lang: str = "en", user: User = Depends(require_admin)):
    """What changed in each version, features and fixes apart (HISTORY.md shipped in the image); ``lang=pl``: the
    Polish text of HISTORY.pl.md where a version has it (older versions stay English, marked ``in_english``)."""
    from ..config import APP_VERSION
    from ..services.history import localized, version_history

    return {"current": APP_VERSION, "versions": localized(version_history(), lang)}


# --- gaps left by updates -------------------------------------------------------------------

@router.get("/upgrades")
def upgrade_tasks(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import unchanged, upgrades

    return unchanged.answer(db, "upgrades", lambda db: upgrades.report(db, with_ai=True))  # the page asks again by itself


def _job_provider(db: Session, provider: str | None) -> str:
    """The provider id an AI job gets: the one the admin picked, or "auto" (the job follows the priority order
    and falls back to the next provider). Errors at once when nothing can be used."""
    settings = settings_store.provider_settings(db, provider)
    return settings["_provider_id"] if provider and provider != settings_store.AUTO_PROVIDER \
        else settings_store.AUTO_PROVIDER


@router.post("/upgrades/{key}/run")
def run_upgrade(key: str, source: str = "comicvine", provider: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """Starts the task's job; ``source=ai`` (tasks that offer it) asks the AI instead of ComicVine."""
    from ..services import upgrades
    from ..services.ai import AIError

    task = next((t for t in upgrades.report(db) if t["key"] == key), None)
    if task is None:
        raise HTTPException(404, "Unknown task")
    if source == "ai":
        if not any(t.get("ai_count") for t in upgrades.TASKS if t["key"] == key):
            raise HTTPException(400, "This task cannot use the AI")
        try:  # a provider the admin picked, or "auto": the job follows the priority order with fallback
            provider_id = _job_provider(db, provider)
        except AIError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"job_id": jobs.enqueue(task["job"], {"source": "ai", "provider": provider_id}, dedupe=False,
                                       by_owner=True)}
    if task["blocked"]:
        raise HTTPException(400, task["blocked"])
    background = any(t.get("background") for t in upgrades.TASKS if t["key"] == key)
    return {"job_id": jobs.enqueue(task["job"], by_owner=not background)}


@router.post("/upgrades/{key}/dismiss")
def dismiss_upgrade(key: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import upgrades

    upgrades.dismiss(db, key)
    db.commit()
    return upgrades.report(db)


# --- comic descriptions (Admin -> Updates) and proposals waiting for review ----------------------

@router.get("/descriptions")
def descriptions_report(min_words: int = 7, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import descriptions, unchanged

    words = max(1, min(min_words, 100))
    return unchanged.answer(db, ("descriptions", words), lambda db: descriptions.report(db, words))


class FillDescriptions(BaseModel):
    source: str
    provider: str | None = None
    min_words: int = 7
    include: list[str] = ["empty", "short"]
    lang: str = "en"
    series_id: DbId | None = None  # only the comics of one series (asked after its AI description)


@router.post("/descriptions/fill")
def fill_descriptions(body: FillDescriptions, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """An explicit admin action: looks descriptions up in a job; they wait in the proposals list for review."""
    from ..services import descriptions
    from ..services.ai import AIError

    include = [x for x in body.include if x in ("empty", "short")]
    if body.source not in ("comicvine", "ai"):
        raise HTTPException(400, "Unknown source")
    if not include:
        raise HTTPException(400, "Choose which descriptions to fill in")
    min_words = max(1, min(body.min_words, 100))
    params = {"source": body.source, "min_words": min_words, "include": include, "lang": body.lang}
    if body.source == "ai":
        try:
            params["provider"] = _job_provider(db, body.provider)
        except AIError as exc:
            raise HTTPException(400, str(exc)) from None
    elif not settings_store.get_setting(db, "comicvine_api_key"):
        raise HTTPException(400, "Add a ComicVine API key first")
    else:
        from ..services.comicvine import AUTO_OFF_MESSAGE, automatic_allowed

        if not automatic_allowed(db):  # 0.46: a ComicVine batch is automatic work (the AI source still runs)
            raise HTTPException(400, AUTO_OFF_MESSAGE)
    ids = descriptions.candidates(db, min_words, include, comicvine_only=body.source == "comicvine")
    if body.series_id:
        in_series = set(db.scalars(select(Comic.id).where(Comic.series_id == body.series_id)))
        ids = [cid for cid in ids if cid in in_series]
        if not ids:
            return {"job_id": None, "candidates": 0}
        params["comic_ids"] = ids
    return {"job_id": jobs.enqueue("fill_descriptions", params, dedupe=False, by_owner=True), "candidates": len(ids)}


@router.get("/proposals")
def list_proposals(kind: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import proposals

    return proposals.listing(db, kind)


class ProposalIds(BaseModel):
    ids: IdList


@router.post("/proposals/apply")
def apply_proposals(body: ProposalIds, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A few rows are written right away ({applied, skipped, refused: [{id, reason}]}, ``refused`` only when a row was
    not written); more go to the apply_proposals job (one sidecar per comic on the library disk), answered with
    {job_id, queued}."""
    from ..services import proposals

    ids = list(dict.fromkeys(body.ids))
    if len(ids) > proposals.INLINE_APPLY_MAX:
        return {"job_id": jobs.enqueue("apply_proposals", {"ids": ids}, dedupe=False, by_owner=True),
                "queued": len(ids)}
    out = proposals.apply(db, ids)
    refused = proposals.not_applied(db, ids)
    return out | {"refused": refused} if refused else out


class ProposalEdit(BaseModel):
    payload: dict


@router.patch("/proposals/{proposal_id}")
def edit_proposal(proposal_id: PathId, body: ProposalEdit, db: Session = Depends(get_db),
                  user: User = Depends(require_admin)):
    """The admin's version of one pending proposal; it is applied as a hand edit (pinned)."""
    from ..services import proposals

    p = proposals.get_pending(db, proposal_id)
    if p is None:
        raise HTTPException(404, proposals.DECIDED)
    payload = proposals.edit(db, p, body.payload)
    return {"id": p.id, "payload": payload, "edited": True}


class ProposalAi(BaseModel):
    instruction: str | None = None  # e.g. "keep only the main writer and artist"
    draft: dict | None = None  # the version being edited (else the stored proposal)
    provider: str | None = None
    lang: str = "en"


@router.post("/proposals/{proposal_id}/ai")
def ai_proposal(proposal_id: PathId, body: ProposalAi, db: Session = Depends(get_db),
                      user: User = Depends(require_admin)):
    """The AI's correction of one proposal, following the admin's instruction. Nothing is saved: the result
    goes into the editor of the review list."""
    from ..services import proposals
    from ..services.ai import AIError, refine_proposal, with_fallback
    from ..services.description_language import for_comic

    p = proposals.get_pending(db, proposal_id)
    if p is None:
        raise HTTPException(404, proposals.DECIDED)
    draft = proposals.clean_payload(p.kind, body.draft if body.draft is not None else json.loads(p.payload_json))
    try:
        instruction = (body.instruction or "").strip()
        payload, _ = with_fallback(settings_store.provider_chain(db, body.provider, body.lang),
                                   lambda s: refine_proposal(for_comic(db, s, p.comic), p.comic, p.kind, draft, instruction),
                                   job="manual:proposal",
                                   comic_id=p.comic_id)
    except AIError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"payload": proposals.clean_payload(p.kind, payload)}


@router.post("/proposals/reject")
def reject_proposals(body: ProposalIds, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import proposals

    return proposals.reject(db, body.ids)


# --- reader cache and thumbnails locations -----------------------------------------------------
# Two separate disk choices with the same shape. Moving runs as a job (progress in the jobs dock): the reader
# cache switches at once and drops its old working copies; the thumbnails folder copies its covers and
# previews over first and switches after, so they never go missing meanwhile.

MOVE_JOBS = {"reader": "move_reader_cache", "thumbs": "move_thumbs"}


def _move_active(db: Session, kind: str) -> bool:
    return db.scalar(select(Job.id).where(Job.type == MOVE_JOBS[kind], Job.status.in_(["queued", "running"]))
                     .limit(1)) is not None


def _disk_state(db: Session, kind: str) -> dict:
    from ..services import reader_cache

    cfg = get_config()
    libs = [lib.path for lib in db.scalars(select(Library))]
    if kind == "reader":
        root, preferred, fallback = cfg.reader_root, cfg.reader_cache_preferred, cfg.reader_fallback
        setting, env_dir, used = "reader_cache_path", cfg.reader_cache_dir, reader_cache.used_bytes(cfg.reader_root)
    else:
        root, preferred, fallback = cfg.thumbs_root, cfg.thumbs_preferred, cfg.thumbs_fallback
        setting, env_dir = "thumbs_path", cfg.thumbs_dir
        used = reader_cache.used_bytes(cfg.thumbs_root, reader_cache.KEPT)
    return {
        "path": str(root),
        "preferred": str(preferred) if preferred else None,
        "fallback": fallback,
        "source": "admin" if settings_store.get_setting(db, setting) else ("env" if env_dir else "default"),
        "used": used,
        "limit_mb": int(settings_store.get_setting(db, "extract_cache_mb") or 4096) if kind == "reader" else None,
        "disks": reader_cache.candidates(libs, kind),
        "moving": _move_active(db, kind),
    }


def _reader_cache_state(db: Session) -> dict:
    return _disk_state(db, "reader")


@router.get("/reader-cache")
def reader_cache_state(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _reader_cache_state(db)


@router.get("/thumbs")
def thumbs_state(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _disk_state(db, "thumbs")


class ReaderCacheIn(BaseModel):
    mount: str


def _start_move(db: Session, kind: str, mount: str) -> dict:
    """Checks the target (a listed disk, the folder can be created, the marker written) and queues the move."""
    from ..services import reader_cache

    state = _disk_state(db, kind)
    disk = next((d for d in state["disks"] if d["mount"] == mount), None)
    if disk is None:
        raise HTTPException(400, "That disk is not available to the app")
    if state["moving"]:
        raise HTTPException(409, "A move is already in progress")
    cfg = get_config()
    folder = Path(disk["folder"])
    try:
        folder.mkdir(parents=True, exist_ok=True)
        reader_cache.mark(folder, kind)
    except OSError as exc:
        raise HTTPException(400, f"Cannot write to {folder}: {exc.strerror or exc}") from None
    env_dir = cfg.reader_cache_dir if kind == "reader" else cfg.thumbs_dir
    # the data folder is the default location: no setting needed (and the RC_* folder may apply again)
    value = "" if disk["is_data"] and not env_dir else str(folder)
    job_id = jobs.enqueue(MOVE_JOBS[kind], {"folder": str(folder), "value": value}, by_owner=True)
    return _disk_state(db, kind) | {"job_id": job_id}


@router.put("/reader-cache")
def move_reader_cache(body: ReaderCacheIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Moves the reader cache to another disk (job "move_reader_cache"): switches to it, then drops the
    working copies in the old place (they are rebuilt from the library on the next read)."""
    return _start_move(db, "reader", body.mount)


@router.put("/thumbs")
def move_thumbs(body: ReaderCacheIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Moves covers and page previews to another disk (job "move_thumbs"); they are carried over, never
    rebuilt (that would read every comic file)."""
    return _start_move(db, "thumbs", body.mount)


# --- CBR/CB7 -> CBZ ------------------------------------------------------------------------

def _convertible(*columns):
    """Library comics in RAR/7z/tar archives. Dump files have their own consent checkbox; e-books and their attachments
    (an extras RAR in a Books library) are never converted."""
    from ..services.comicinfo_writer import CONVERTIBLE, comic_archive_clause

    return select(*columns).join(Library, Library.id == Comic.library_id).where(
        Comic.file_ext.in_(CONVERTIBLE), Comic.missing.is_(False), Comic.trashed.is_(False),
        Library.is_dump.is_(False), comic_archive_clause())


@router.get("/convertible")
def convertible(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The files that can be converted to CBZ on request. Thousands of rows in a large library: the page asks
    ``/convertible/count`` first, and for the list when it is opened."""
    comics = db.scalars(_convertible(Comic).order_by(Comic.series_name, Comic.number_value)
                        .options(*list_load(Comic.path), selectinload(Comic.series).load_only(Series.name)))
    return [
        {"id": c.id, "file_name": c.file_name, "ext": c.file_ext, "size": c.file_size, "path": c.path,
         "library": c.library.name, "series_name": c.series.name if c.series else c.series_name, "number": c.number,
         "cover_url": cover_url(c), "error": c.error}  # 0.49: versioned like every comic cover (an id comes back)
        for c in comics
    ]


@router.get("/convertible/count")
def convertible_count(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """How many there are, their size, and the highest id: "all of them" means up to that one."""
    count, size, newest = db.execute(_convertible(func.count(Comic.id), func.sum(Comic.file_size),
                                                  func.max(Comic.id))).one()
    return {"count": count, "size": size or 0, "newest": newest or 0}


class ConvertIn(BaseModel):
    """The files to convert: ``comic_ids``, or with ``every`` all of the list up to the id ``up_to`` (``newest`` of the
    count the page showed) without those in ``without``."""

    comic_ids: IdList = []
    every: bool = False
    without: IdList = []
    up_to: int = Field(default=0, ge=0, le=MAX_ID)


@router.post("/convert-cbz")
def start_conversion(body: ConvertIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.comicinfo_writer import CONVERTIBLE, is_comic_archive

    if not body.comic_ids and not body.every:
        raise HTTPException(400, "Choose at least one file")
    if body.every:
        without = set(body.without)
        comics = [c for c in db.scalars(_convertible(Comic).where(Comic.id <= body.up_to)) if c.id not in without]
    else:  # the same comics the "convertible" list offers
        comics = [c for c in db.scalars(select(Comic).where(Comic.id.in_(body.comic_ids)))
                  if c.file_ext in CONVERTIBLE and not c.missing and not c.trashed and not c.library.is_dump
                  and is_comic_archive(c)]
    if not comics:
        raise HTTPException(400, "None of the chosen files can be converted")
    # the copy is written next to the original: check every disk the files live on (libraries can be mounts)
    disks: dict[int, tuple[Path, int]] = {}
    for c in comics:
        for folder in (Path(c.path).parent, Path(c.library.path)):
            try:
                dev = os.stat(folder).st_dev
                break
            except OSError:
                continue
        else:
            continue  # nowhere to write: the job reports that file as failed
        where, need = disks.get(dev, (folder, 0))
        disks[dev] = (where, need + (c.file_size or 0))
    for folder, need in disks.values():
        if shutil.disk_usage(folder).free < need * 1.2:
            raise HTTPException(400, f"Not enough free space on the disk of {folder} for the converted copies")
    return {"job_id": jobs.enqueue("convert_cbz", {"comic_ids": sorted({c.id for c in comics})}, dedupe=False,
                                   by_owner=True)}


class CvTest(BaseModel):
    api_key: str | None = None


@router.post("/comicvine/test")
def test_comicvine(body: CvTest, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    key = (body.api_key or "").strip() or settings_store.get_setting(db, "comicvine_api_key")
    try:
        ComicVine(key, manual=True).test()  # the user's own test: also with "Use ComicVine automatically" off
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


class GoogleBooksTest(BaseModel):
    api_key: str | None = None  # a key typed but not saved yet; empty: the saved one


@router.post("/google-books/test")
def test_google_books(body: GoogleBooksTest, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.90: "Test key" of the Google Books key: one request (services/isbn_lookup.test_google_key); a
    refusal answers 400 with what went wrong (a rejected key, the Books API off, the quota), never the key."""
    from ..services import isbn_lookup

    key = (body.api_key or "").strip() or str(settings_store.get_setting(db, isbn_lookup.SETTING_GOOGLE_KEY) or "")
    ok, kind, message = isbn_lookup.test_google_key(key)
    if not ok:
        raise HTTPException(400, message)
    return {"ok": True, "kind": kind}


@router.get("/isbn-sources")
def isbn_sources(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.90: the ISBN catalogues' state for the admin panel: ok / paused until / skipped (keyless Google),
    and how many items wait for each."""
    from ..services import isbn_lookup

    return {"sources": isbn_lookup.source_states(db)}


# --- libraries ----------------------------------------------------------------------------

class LibraryIn(BaseModel):
    name: str | None = None
    path: str | None = None
    kind: str | None = None
    sort_order: int | None = None
    enabled: bool | None = None
    mode: str | None = None  # "managed" | "in_place" (services/write_guard.py)
    is_dump: bool = False  # an install without a Dump (all libraries were in place) adds one
    trash_path: str | None = None  # with is_dump: the trash folder for the managed libraries from now on
    change_detection: str | None = None  # in-place libraries: "auto" | "events" | "scheduled" | "manual"


class LibraryOrder(BaseModel):
    ids: IdList


def _check_trash_path(db: Session, value) -> str:
    """The trash folder: absolute, not overlapping a library or the Dump, existing or
    creatable, writable, and on the disk of a library (a folder on the container's own file system would be lost
    with the next image, and a move to another disk is a slow copy)."""
    problem = settings_store.trash_path_problem(db, value)
    if problem:
        raise HTTPException(400, problem)
    p = Path(os.path.normpath(Path(value.strip()).expanduser()))
    if p == settings_store.trash_dir(db):
        return str(p)  # unchanged
    from ..services import library_move

    problem = library_move.claim_problem(db, p)
    if problem:
        raise HTTPException(409, problem)
    existing = p
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    try:
        device = os.stat(existing).st_dev
    except OSError as exc:
        raise HTTPException(400, f"Cannot read the trash folder: {exc}") from None
    devices = set()
    for lib in db.scalars(select(Library)):
        if lib.in_place:  # nothing of an in-place library ever goes to the trash folder
            continue
        try:
            devices.add(os.stat(lib.path).st_dev)
        except OSError:
            continue
    if devices and device not in devices:
        raise HTTPException(400, "The trash folder must be on the same disk as a library (a folder elsewhere, "
                                 "e.g. inside the container, would be lost on the next update)")
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".rc-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise HTTPException(400, f"The trash folder cannot be created or written to: {exc}") from None
    return str(p)


def _check_path(db: Session, path: str, exclude_id: int | None = None, mode: str = LIBRARY_MANAGED) -> str:
    """A library folder checked (absolute, overlapping no other library, no move under way) and made. An in-place
    library's folder must be there and readable: it is never made, and it never has to be writable."""
    try:  # an unknown "~user" (RuntimeError) or a NUL byte was an error page
        p = Path(path).expanduser()
    except (RuntimeError, ValueError):
        p = Path("")
    if "\x00" in str(path) or not p.is_absolute():
        raise HTTPException(400, "Use an absolute path (e.g. /library/Comics-2)")
    p = Path(os.path.normpath(p))
    for lib in db.scalars(select(Library)):
        if lib.id == exclude_id:
            continue
        other = Path(lib.path)
        if p == other or other in p.parents or p in other.parents:
            raise HTTPException(400, f"Path overlaps library \"{lib.name}\" ({lib.path})")
    from ..services import library_move

    # the old copy of a moved library may still be deleted by "Remove the old copy": never a library again until
    # it is removed or kept (and never the new folder of a move under way)
    problem = library_move.claim_problem(db, p, library_id=exclude_id)
    if problem:
        raise HTTPException(409, problem)
    if mode == LIBRARY_IN_PLACE:
        from ..services.setup import CANNOT_READ, MUST_EXIST

        if not p.is_dir():
            raise HTTPException(400, MUST_EXIST)
        if not os.access(p, os.R_OK | os.X_OK):
            raise HTTPException(400, CANNOT_READ)
        trash = settings_store.get_setting(db, "trash_path") or ""
        if trash and (Path(trash) == p or p in Path(trash).parents):
            raise HTTPException(400, "The trash folder lies inside this folder: choose another trash folder first")
        return str(p)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(400, f"Cannot create folder: {exc}")
    return str(p)


@router.get("/libraries")
def admin_libraries(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..models import LibraryMove
    from ..services.library_move import SWITCHED, OPEN

    from .library import library_count, library_counts

    counts = library_counts(db)  # the sidebar's numbers, for every kind (audiobooks, courses, podcasts: own rows)
    # a move not finished yet (or an old copy waiting): Admin -> Libraries shows it under the library
    moving = set(db.scalars(select(LibraryMove.library_id).where(LibraryMove.status.in_((*OPEN, SWITCHED)))))
    from ..services import change_detect
    from ..services.library_caps import capabilities

    return [
        {"id": lib.id, "name": lib.name, "path": lib.path, "kind": lib.kind, "is_dump": lib.is_dump,
         "sort_order": lib.sort_order, "enabled": lib.enabled, "comic_count": library_count(counts, lib),
         "exists": Path(lib.path).is_dir(), "disk": library_disk.state(db, lib), "moving": lib.id in moving,
         "mode": lib.mode or LIBRARY_MANAGED, "capabilities": capabilities(lib),
         **({"change_detection": lib.change_detection or "auto", "detection": change_detect.describe(db, lib)}
            if lib.in_place else {})}
        for lib in db.scalars(select(Library).order_by(Library.is_dump, Library.sort_order, Library.id))
    ]


def _mode_of(body: LibraryIn, current: str | None = None) -> str:
    mode = body.mode or current or LIBRARY_MANAGED
    if mode not in LIBRARY_MODES:
        raise HTTPException(400, "mode: managed or in_place")
    if body.change_detection is not None and body.change_detection not in CHANGE_DETECTION:
        raise HTTPException(400, "change_detection: auto, events, scheduled or manual")
    return mode


@router.post("/libraries")
def add_library(body: LibraryIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    if not body.name or not body.path:
        raise HTTPException(400, "Name and path are required")
    kind = body.kind if body.kind in LIBRARY_KINDS else KIND_COMIC
    mode = _mode_of(body)
    if body.is_dump:
        return _add_dump(body, db)
    if kind == "article":  # saved articles (services/articles.py): one library, always managed
        from ..services import articles

        if mode == LIBRARY_IN_PLACE:
            raise HTTPException(400, articles.IN_PLACE_REFUSED)
        if articles.has_library(db):
            raise HTTPException(400, articles.ONE_LIBRARY)
    if kind == "watch_later":  # EXPERIMENTAL Watch later (services/watch_later.py): one library, always managed
        from ..services import watch_later

        if mode == LIBRARY_IN_PLACE:
            raise HTTPException(400, watch_later.IN_PLACE_REFUSED)
        if watch_later.has_library(db):
            raise HTTPException(400, watch_later.ONE_LIBRARY)
    if body.sort_order is None:  # new libraries go last
        body.sort_order = (db.scalar(select(func.max(Library.sort_order)).where(Library.is_dump.is_(False))) or 0) + 1
    lib = Library(name=body.name.strip(), path=_check_path(db, body.path, mode=mode), kind=kind,
                  sort_order=body.sort_order, enabled=body.enabled if body.enabled is not None else True,
                  mode=mode, change_detection=body.change_detection or "auto")
    db.add(lib)
    if kind == "watch_later":  # adding it is the administrator's yes to the experimental downloads (Settings turns
        # them off again)
        settings_store.set_setting(db, "watch_later_download", True)
    db.commit()
    if kind == "podcast" and mode == LIBRARY_MANAGED:  # an optional kind's Dump folder (Dump/Podcasts) comes with its first library
        from ..services.library import missing_dump_hints

        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        for folder in missing_dump_hints(Path(dump.path), {kind}) if dump and not library_disk.away(db, dump) else []:
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning("Cannot create %s: %s", folder, exc)
    if kind == "article":  # its inbox: files dropped there are saved as articles
        from ..services.articles import inbox_of

        try:
            inbox_of(lib.path).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logging.getLogger(__name__).warning("Cannot create the inbox of %s: %s", lib.path, exc)
    forget_dirs()  # 0.70: the sidebar's folder check (kept 15 minutes) sees it at once
    watcher.restart()
    jobs.enqueue("scan", {"library_id": lib.id}, by_owner=True)
    # a managed library whose files would be copied (not renamed) into the trash: the panel says so
    warning = _trash_disk_warning(db, settings_store.trash_dir(db)) if mode == LIBRARY_MANAGED else None
    return {"id": lib.id, "trash_other_disk": warning}


def _add_dump(body: LibraryIn, db: Session) -> dict:
    """The Dump of an install that had none (its libraries were all in place): managed, with its kind folders."""
    from ..services.library import missing_dump_hints

    if db.scalar(select(Library.id).where(Library.is_dump.is_(True))) is not None:
        raise HTTPException(400, "There is a Dump already (you can change its path)")
    if body.mode == LIBRARY_IN_PLACE:
        raise HTTPException(400, "The Dump is always managed (files are filed from it)")
    trash = (body.trash_path or "").strip()
    if trash and (problem := settings_store.trash_path_problem(db, trash)):
        raise HTTPException(400, problem)
    lib = Library(name=(body.name or "Dump").strip(), path=_check_path(db, body.path), kind=KIND_COMIC, is_dump=True,
                  sort_order=99)
    db.add(lib)
    db.flush()
    warning = None
    if trash:  # checked like the Settings field (now with the Dump's disk among the libraries) and stored with it
        try:
            stored = _check_trash_path(db, trash)
        except HTTPException:
            db.rollback()
            raise
        settings_store.set_setting(db, "trash_path", stored)
        warning = _trash_disk_warning(db, Path(stored))
    db.commit()
    kinds = set(db.scalars(select(Library.kind).where(Library.is_dump.is_(False))))
    for folder in missing_dump_hints(Path(lib.path), kinds):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logging.getLogger(__name__).warning("Cannot create %s: %s", folder, exc)
    forget_dirs()
    watcher.restart()
    jobs.enqueue("scan", {"library_id": lib.id}, by_owner=True)
    return {"id": lib.id, "trash_other_disk": warning}


def _trash_disk_warning(db: Session, trash: Path) -> list[str] | None:
    """The names of the managed libraries (and the Dump) on another disk than the trash folder (moving their files
    to the trash copies them instead of a rename); None when all share it. The interface words it."""
    existing = trash
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    try:
        device = os.stat(existing).st_dev
    except OSError:
        return None
    other = []
    for lib in db.scalars(select(Library)):
        if lib.in_place:
            continue
        try:
            if os.stat(lib.path).st_dev != device:
                other.append(lib.name)
        except OSError:
            continue
    return other or None


def _dump_files_for(db: Session, lib: Library) -> list[int]:
    from ..services.organizer import dump_files_for

    return dump_files_for(db, lib)


@router.patch("/libraries/{library_id}")
def edit_library(library_id: PathId, body: LibraryIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(404, "Library not found")
    rescan = False
    took_files = lib.enabled and not lib.in_place
    mode = _mode_of(body, lib.mode)
    if mode != (lib.mode or LIBRARY_MANAGED):
        if lib.is_dump:
            raise HTTPException(400, "The Dump is always managed (files are filed from it)")
        if lib.kind == "article" or body.kind == "article":
            from ..services.articles import IN_PLACE_REFUSED

            raise HTTPException(400, IN_PLACE_REFUSED)
        if "watch_later" in (lib.kind, body.kind):
            from ..services.watch_later import IN_PLACE_REFUSED as WATCH_IN_PLACE

            raise HTTPException(400, WATCH_IN_PLACE)
        from ..services import library_move

        if library_move.open_move(db, lib.id) is not None or library_move.library_busy(lib.id):
            raise HTTPException(409, "This library is being moved: finish or cancel the move first")
        lib.mode = mode
        rescan = True  # the watcher follows the new mode; one stat-only pass catches up
    if body.change_detection is not None:
        lib.change_detection = body.change_detection
        rescan = rescan or lib.in_place
    if body.name:
        lib.name = body.name.strip()
    if body.path and body.path != lib.path:
        from ..services import library_move

        if library_move.open_move(db, lib.id) is not None or library_move.library_busy(lib.id):
            raise HTTPException(409, "This library is being moved: finish or cancel the move first")
        lib.path = _check_path(db, body.path, exclude_id=lib.id, mode=lib.mode or LIBRARY_MANAGED)
        lib.folder_ino = None  # another folder: the one that held the files says nothing about it
        rescan = True
    force = False
    if body.kind in LIBRARY_KINDS and body.kind != lib.kind and not lib.is_dump \
            and ({KIND_AUDIOBOOK, "video", "podcast", "article", "watch_later"} & {lib.kind, body.kind}):
        # audiobooks, video courses, podcasts and articles are rows of their own: a library holding comics,
        # audiobooks, courses, podcasts or articles keeps its kind
        from ..models import Article, Audiobook, Podcast, VideoCourse, WatchVideo

        holds = db.scalar(select(Comic.id).where(Comic.library_id == lib.id).limit(1)) is not None \
            or db.scalar(select(Audiobook.id).where(Audiobook.library_id == lib.id).limit(1)) is not None \
            or db.scalar(select(VideoCourse.id).where(VideoCourse.library_id == lib.id).limit(1)) is not None \
            or db.scalar(select(Podcast.id).where(Podcast.library_id == lib.id).limit(1)) is not None \
            or db.scalar(select(Article.id).where(Article.library_id == lib.id).limit(1)) is not None \
            or db.scalar(select(WatchVideo.id).where(WatchVideo.library_id == lib.id).limit(1)) is not None
        if body.kind == "article":
            from ..services import articles

            if lib.in_place:
                raise HTTPException(400, articles.IN_PLACE_REFUSED)
            if articles.has_library(db):
                raise HTTPException(400, articles.ONE_LIBRARY)
        if body.kind == "watch_later":
            from ..services import watch_later

            if lib.in_place:
                raise HTTPException(400, watch_later.IN_PLACE_REFUSED)
            if watch_later.has_library(db):
                raise HTTPException(400, watch_later.ONE_LIBRARY)
        if holds and "watch_later" in (lib.kind, body.kind):
            raise HTTPException(400, "A library holding files cannot switch to or from YouTube; add a new library instead")
        if holds and "article" in (lib.kind, body.kind):
            raise HTTPException(400, "A library holding files cannot switch to or from Articles; add a new library instead")
        if holds:
            if "podcast" in (lib.kind, body.kind):
                raise HTTPException(400, "A library holding files cannot switch to or from Podcasts; add a new library instead")
            if "video" in (lib.kind, body.kind):
                raise HTTPException(400, "A library holding files cannot switch to or from Videos; add a new library instead")
            raise HTTPException(400, "A library holding files cannot switch to or from Audiobooks; add a new library instead")
    if body.kind in LIBRARY_KINDS and body.kind != lib.kind and not lib.is_dump:
        # e-books and comics are different file types read in different ways: a switch re-reads the folder
        force = rescan = bool({KIND_BOOK, "magazine"} & {lib.kind, body.kind})  # magazines are named apart
        lib.kind = body.kind
        # switching comic <-> manga changes the default reading direction and the volume format
        for comic in db.scalars(select(Comic).where(Comic.library_id == lib.id)):
            locked = comic.locked_fields_json or ""
            if "reading_direction" not in locked:
                comic.reading_direction = default_direction(lib, comic)
            if "format" not in locked and comic.format in (FMT_TPB, FMT_MANGA):
                comic.format = FMT_MANGA if lib.kind == KIND_MANGA else FMT_TPB
    if body.sort_order is not None:
        lib.sort_order = body.sort_order
    if body.enabled is not None and not lib.is_dump and body.enabled != lib.enabled:
        lib.enabled = body.enabled
        rescan = rescan or body.enabled  # back on: catch up with what changed on disk meanwhile
        if not body.enabled:
            watcher.restart()
    homeless = _dump_files_for(db, lib) if took_files and not (lib.enabled and not lib.in_place) else []
    db.commit()
    if homeless:  # Dump files proposed for a library that takes none any more get a new proposal
        jobs.enqueue("dump_analyze", {"comic_ids": homeless})
    forget_dirs()  # 0.70: a new path or a library back on is checked again at the next list
    if rescan:
        watcher.restart()
        if lib.enabled:
            jobs.enqueue("scan", {"library_id": lib.id, "force": force}, by_owner=True)
    return {"ok": True}


@router.post("/libraries/{library_id}/accept-folder")
def accept_library_folder(library_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The admin says the library's folder is right although none of its files is in it (emptied or replaced on
    purpose, services/library_disk.py): the scan marks them missing and reads what is there now."""
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(404, "Library not found")
    if not lib.enabled:
        raise HTTPException(400, "The library is switched off")
    return {"job_id": jobs.enqueue("scan", {"library_id": lib.id, "accept_folder": True}, by_owner=True)}


@router.post("/libraries/order")
def order_libraries(body: LibraryOrder, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The sidebar order: ids first to last (libraries not listed keep their place after them)."""
    libs = {lib.id: lib for lib in db.scalars(select(Library).where(Library.is_dump.is_(False)))}
    position = 0
    for lib_id in body.ids:
        if lib_id in libs:
            libs[lib_id].sort_order = position
            position += 1
    for lib in sorted((lib for lib in libs.values() if lib.id not in body.ids), key=lambda lib: (lib.sort_order, lib.id)):
        lib.sort_order = position
        position += 1
    db.commit()
    return {"ok": True}


@router.delete("/libraries/{library_id}")
def delete_library(library_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Removes the library from the app. Files on disk are NOT touched."""
    lib = db.get(Library, library_id)
    if lib is None:
        raise HTTPException(404, "Library not found")
    if lib.is_dump:
        raise HTTPException(400, "The Dump folder cannot be removed (you can change its path)")
    from ..services import library_move

    if library_move.open_move(db, lib.id) is not None or library_move.library_busy(lib.id):
        raise HTTPException(409, "This library is being moved: finish or cancel the move first")
    from ..services.reading_stats import keep_library

    keep_library(db, lib.id)
    homeless = _dump_files_for(db, lib)
    db.delete(lib)
    db.flush()
    cleanup_empty_series(db)
    db.commit()
    if homeless:  # they get a new proposal
        jobs.enqueue("dump_analyze", {"comic_ids": homeless})
    watcher.restart()
    return {"ok": True}


MISSING_SHOWN = 100  # the newest missing files the panel lists; its total counts every one
MORE_MISSING = "More files are missing by now: {n}. Nothing was removed; look at the list again."


def _missing_total(db: Session) -> int:
    return db.scalar(select(func.count(Comic.id)).where(Comic.missing.is_(True), Comic.trashed.is_(False))) or 0


@router.get("/missing")
def list_missing(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Comics whose files are gone from disk (kept until forgotten — the disk may just be unmounted): how many there
    are, and the newest ``MISSING_SHOWN`` of them."""
    comics = db.scalars(select(Comic).where(Comic.missing.is_(True), Comic.trashed.is_(False))
                        .order_by(Comic.updated_at.desc()).limit(MISSING_SHOWN))
    return {"total": _missing_total(db), "items": [
        {"id": c.id, "path": c.path, "library": c.library.name, "series": c.series_name,
         "missing_since": c.updated_at.isoformat() + "Z"}
        for c in comics
    ]}


class ForgetIn(BaseModel):
    comic_ids: IdList | None = None  # omitted: every missing file
    expected: int | None = Field(default=None, ge=0, le=MAX_ID)  # how many "every" was when it was confirmed


@router.post("/libraries/purge-missing")
def purge_missing(body: ForgetIn | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Forget comics whose files disappeared, with what the users read and listed of them. "Every one" is the number the
    administrator saw: 409 when more are missing by now (another disk went away since)."""
    from ..services.maintenance import forget_missing

    body = body or ForgetIn()
    if body.comic_ids is None and body.expected is not None and (now := _missing_total(db)) > body.expected:
        raise HTTPException(409, MORE_MISSING.format(n=now))
    return {"removed": forget_missing(db, comic_ids=body.comic_ids)}


# --- users -----------------------------------------------------------------------------------

class UserEdit(BaseModel):
    library_ids: IdList | None = None  # omitted = keep, null = all, [] = none
    library_ids_before: IdList | None = None  # what the dialog was opened with: 409 when it is another by now
    is_admin: bool | None = None
    password: str | None = None
    remove_keys: bool = False  # with ``password``: the keys of their reading apps and AI clients go too


@router.get("/users")
def list_users(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    grants, keys = {}, key_counts(db)
    for grant in db.scalars(select(LibraryGrant)):
        grants.setdefault(grant.user_id, []).append(grant.library_id)
    return [user_dict(u) | {"created_at": u.created_at.isoformat() + "Z",
                            "library_ids": sorted(grants.get(u.id, [])) if u.limited_libraries else None}
            | keys.get(u.id, {"device_keys": 0, "ai_keys": 0})
            for u in db.scalars(select(User).order_by(User.id))]


@router.patch("/users/{user_id}")
def edit_user(user_id: PathId, body: UserEdit, request: Request, db: Session = Depends(get_db),
              user: User = Depends(require_admin)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    if body.is_admin is not None:
        if target.id == user.id and not body.is_admin:
            raise HTTPException(400, "You cannot remove your own admin rights")
        target.is_admin = body.is_admin
    changed = "library_ids" in body.model_fields_set
    if changed:
        if target.is_admin:
            raise HTTPException(400, "Administrators have access to all libraries")
        if "library_ids_before" in body.model_fields_set:
            granted = db.scalars(select(LibraryGrant.library_id).where(LibraryGrant.user_id == target.id))
            now = set(granted) if target.limited_libraries else None
            if now != (None if body.library_ids_before is None else set(body.library_ids_before)):
                raise HTTPException(409, CHANGED_ELSEWHERE)
        ids = set(body.library_ids or [])
        available = set(db.scalars(select(Library.id).where(Library.is_dump.is_(False))))
        if not ids <= available:
            raise HTTPException(400, "Library not available")
        target.limited_libraries = body.library_ids is not None
        db.query(LibraryGrant).filter_by(user_id=target.id).delete(synchronize_session=False)
        db.add_all(LibraryGrant(user_id=target.id, library_id=i) for i in ids)
    if changed or body.is_admin is not None:
        end_other_sessions(db, target.id, request.cookies.get(COOKIE_NAME) if target.id == user.id else None)
    if body.password:
        validate_password(body.password)
        target.password_hash = hash_password(body.password)
        # a reset signs the account out everywhere (a lost phone keeps no access); an admin resetting their own
        # password stays signed in on this device
        end_other_sessions(db, target.id, request.cookies.get(COOKIE_NAME) if target.id == user.id else None)
        if body.remove_keys:
            remove_keys(db, target.id)
    db.commit()
    if changed or body.is_admin is not None:
        from ..services import home_cache

        home_cache.invalidate("library access")
    return user_dict(target)


@router.delete("/users/{user_id}")
def delete_user(user_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    if user_id == user.id:
        raise HTTPException(400, "You cannot delete your own account")
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    db.delete(target)
    db.commit()
    return {"ok": True}


# --- backups ------------------------------------------------------------------------------------

@router.get("/backups")
def list_backups(user: User = Depends(require_admin)):
    return backup.list_backups()


@router.post("/backups")
def create_backup(user: User = Depends(require_admin)):
    return {"job_id": jobs.enqueue("backup", {"label": "manual"}, dedupe=False, by_owner=True)}


@router.get("/backups/{name}")
def download_backup(name: str, user: User = Depends(require_admin)):
    try:
        path = backup.resolve(name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "Backup not found")
    return FileResponse(path, media_type="application/zip", filename=name)


@router.delete("/backups/{name}")
def delete_backup(name: str, user: User = Depends(require_admin)):
    try:
        backup.delete_backup(backup.resolve(name))
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "Backup not found")
    return {"ok": True}


@router.post("/backups/{name}/verify")
def verify_backup(name: str, user: User = Depends(require_admin)):
    try:
        backup.resolve(name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "Backup not found")
    return {"job_id": jobs.enqueue("verify_backup", {"name": name}, by_owner=True, dedupe=False)}


@router.post("/backups/{name}/restore")
def restore_backup(name: str, user: User = Depends(require_admin)):
    try:
        backup.validate(backup.resolve(name))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))
    return {"job_id": jobs.enqueue("restore", {"name": name}, dedupe=False, by_owner=True)}


@router.put("/backups/upload")
async def upload_backup(request: Request, user: User = Depends(require_admin)):
    from datetime import datetime

    from ..services.upload_guard import discard, stream_to_file

    name = f"reallibrary-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}-uploaded.zip"
    target = (await run_in_threadpool(backup.backup_dir)) / name
    # written under a name outside the backups list ("*.zip") and renamed only once it is complete and valid: a
    # dropped connection leaves no broken backup that the list offers and the rotation counts
    part = target.with_name(f".{name}.part")

    def too_big(size: int) -> None:
        if size > 2 * 1024**3:
            raise HTTPException(413, "File too large")

    try:
        await stream_to_file(request, part, None, check=too_big)  # 0.36: every file step in a worker thread
        try:
            await run_in_threadpool(backup.validate, part)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        await run_in_threadpool(os.replace, part, target)
    except BaseException:
        await discard(part)
        raise
    return {"name": name}


# --- system ---------------------------------------------------------------------------------------

# the size of the cache folders, walked at most once per CACHE_SIZE_TTL: the Admin page
# polls /system every 10 s and the walk stats every file (tens of thousands in a large library). Keyed by the folders (a moved
# cache is walked at once); "Clear reader cache" forgets it (``forget_cache_size``)
CACHE_SIZE_TTL = 300.0
_cache_size: tuple[tuple, float, int] | None = None  # (folders, when, bytes)
_cache_size_lock = threading.Lock()


def _walk_size(roots) -> int:
    total = 0
    for root in roots:
        for dirpath, _d, files in os.walk(root):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
    return total


def cache_size(roots) -> int:
    global _cache_size
    roots = tuple(str(r) for r in dict.fromkeys(roots))
    with _cache_size_lock:  # one walk at a time: a second poll waits for it and takes its result
        known = _cache_size
        if known is not None and known[0] == roots and time.monotonic() - known[1] < CACHE_SIZE_TTL:
            return known[2]
        size = _walk_size(roots)
        _cache_size = (roots, time.monotonic(), size)
        return size


def forget_cache_size() -> None:
    global _cache_size
    with _cache_size_lock:
        _cache_size = None


@router.get("/system")
def system_info(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.collected import tesseract_available

    cfg = get_config()
    # the reader cache and the thumbnails folder may live on other disks
    cache_bytes = cache_size([cfg.cache_dir, cfg.reader_root, cfg.thumbs_root])
    disk = shutil.disk_usage(cfg.data_dir)
    return {
        "version": APP_VERSION,
        "watcher": watcher.status(),
        "ocr_available": tesseract_available(),
        "comics": db.scalar(select(func.count(Comic.id)).where(Comic.missing.is_(False))),
        "missing": db.scalar(select(func.count(Comic.id)).where(Comic.missing.is_(True), Comic.trashed.is_(False))),
        "errors": db.scalar(select(func.count(Comic.id)).where(Comic.error.is_not(None), Comic.missing.is_(False))),
        "series": db.scalar(select(func.count(Series.id))),
        "pending_metadata": db.scalar(select(func.count(Comic.id)).where(Comic.meta_status == "pending")),
        "unmatched": db.scalar(select(func.count(Comic.id)).where(Comic.meta_status == "unmatched")),
        "cache_bytes": cache_bytes,
        "data_free_bytes": disk.free,
        "data_dir": str(cfg.data_dir),
    }


@router.get("/stats/kinds")
def stats_by_kind(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Statistics per library kind (Comics, Manga, Artbooks, Books, the Dump) and in total (0.28); reading numbers
    are the asking user's. Database only."""
    from ..services.stats import by_kind

    return by_kind(db, user.id)


@router.get("/stats/folders")
def folder_usage(level: int = 1, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Disk usage per folder, computed from the database (no disk access — NAS friendly).

    level 0 = per library, 1 = first-level folders ("Comics/Marvel"),
    2 = second-level folders ("Comics/Marvel/The Amazing Spider-Man").
    """
    level = max(0, min(level, 2))
    libraries = {lib.id: lib for lib in db.scalars(select(Library))}
    groups: dict[str, dict] = {}
    of_folder: dict[tuple[int, str], dict] = {}  # a folder's files are in one group: its path is read once
    rows = db.execute(select(Comic.library_id, Comic.path, Comic.file_size).where(Comic.missing.is_(False)))
    for library_id, path, size in rows:
        lib = libraries.get(library_id)
        if lib is None:
            continue
        inside = library_id, os.path.dirname(path)
        group = of_folder.get(inside)
        if group is None:
            try:
                parts = Path(path).relative_to(lib.path).parts[:-1]
            except ValueError:
                parts = ()
            folder = parts[:level] if level else ()
            key = "/".join((lib.name, *folder)) if len(folder) == level else f"{'/'.join((lib.name, *folder))} (files)"
            group = of_folder[inside] = groups.setdefault(key, {"path": key, "library": lib.name, "size": 0, "count": 0})
        group["size"] += size or 0
        group["count"] += 1
    items = sorted(groups.values(), key=lambda g: -g["size"])
    return {
        "level": level,
        "total_size": sum(g["size"] for g in items),
        "total_files": sum(g["count"] for g in items),
        "groups": items,
    }


@router.get("/ai/models")
def ai_models(provider: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Lists the models of one provider (?provider=<id>) — also serves as a connection test, so it works for a
    switched-off provider too."""
    from ..services.ai import AIError, list_models

    try:
        settings = settings_store.provider_settings(db, provider, allow_disabled=True)
        if settings.get("ai_provider") == "openrouter":  # the picker shows prices, context, images
            from ..services.ai import openrouter_models

            details = openrouter_models(settings)
            return {"models": [m["id"] for m in details], "details": details}
        return {"models": list_models(settings)}
    except AIError as exc:
        raise HTTPException(400, str(exc))


# --- AI usage and prices (services/ai_usage.py, services/ai_prices.py) -----------------------------

@router.post("/ai/providers/{provider_id}/test-web-search")
def test_web_search(provider_id: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.43: one small question with the web search tool; OK only when a search really ran. The result is kept
    with the provider (a failure switches its web search off) and returned as the provider's public entry."""
    from ..services import ai_usage, web_search
    from ..services.ai import AIError

    try:
        settings = settings_store.provider_settings(db, provider_id, allow_disabled=True)
    except AIError as exc:
        raise HTTPException(400, str(exc)) from None
    if settings.get("ai_provider") not in web_search.KINDS:
        raise HTTPException(400, "This AI provider cannot search the web")
    db.commit()  # nothing open while the provider answers
    with ai_usage.context(job="manual:web_search_test"):
        ok, error = web_search.test(settings)
    entry = settings_store.record_web_search_test(db, provider_id, ok, error)
    db.commit()
    return entry


@router.get("/ai/usage")
def ai_usage_report(period: str = "30d", db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Calls, tokens and cost per provider and model for today / 7d / 30d / all."""
    from ..services import ai_usage

    return ai_usage.report(db, period)


def _prices_view(db: Session) -> list[dict]:
    from ..services import ai_prices

    stored = ai_prices.all_prices(db)
    return [{"provider_id": p["id"], "label": p.get("label") or p["id"], "kind": p["kind"],
             "model": p.get("model") or "", "enabled": settings_store.provider_enabled(p),
             "price": stored.get(p["id"]) or None,
             "in_force": ai_prices.price_for(db, p["id"], p["kind"]),
             "azure_search": ai_prices.search_term(p.get("model") or "")}
            for p in settings_store.ai_providers(db)]


@router.get("/ai/prices")
def ai_prices_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import ai_prices

    return {"providers": _prices_view(db), "currencies": list(ai_prices.CURRENCIES)}


class ManualPrice(BaseModel):
    currency: str = "USD"
    input: float | None = None
    output: float | None = None
    cached_input: float | None = None
    per_search: float | None = None  # 0.45: the price of one web search call


@router.put("/ai/prices/{provider_id}")
def ai_price_manual(provider_id: str, body: ManualPrice, db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    """Prices typed by hand, per 1M tokens (all empty: removed). Calls made before keep their cost."""
    from ..services import ai_prices

    if not any(p["id"] == provider_id for p in settings_store.ai_providers(db)):
        raise HTTPException(404, "Unknown AI provider")
    try:
        ai_prices.set_manual(db, provider_id, body.model_dump())
    except ai_prices.PriceError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"providers": _prices_view(db)}


@router.get("/ai/azure-prices")
def ai_azure_prices(search: str, region: str, currency: str = "USD", db: Session = Depends(get_db),
                          user: User = Depends(require_admin)):
    """Price entries found in the public Azure Retail Prices API for a model name and a region."""
    from ..services import ai_prices

    try:
        items = ai_prices.fetch(search, region, currency)
    except ai_prices.PriceError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"options": ai_prices.options(items), "meters": len(items)}


class AzurePrice(BaseModel):
    search: str
    region: str
    currency: str = "USD"
    group: str


@router.post("/ai/prices/{provider_id}/azure")
def ai_price_azure(provider_id: str, body: AzurePrice, db: Session = Depends(get_db),
                         user: User = Depends(require_admin)):
    """Uses an Azure price entry for the provider (read now from the price list)."""
    from ..services import ai_prices

    if not any(p["id"] == provider_id for p in settings_store.ai_providers(db)):
        raise HTTPException(404, "Unknown AI provider")
    try:
        items = ai_prices.fetch(body.search, body.region, body.currency)
        ai_prices.set_azure(db, provider_id, body.search, body.region, body.currency, body.group,
                            client=_Prefetched(items))
    except ai_prices.PriceError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"providers": _prices_view(db)}


@router.post("/ai/prices/refresh")
def ai_prices_refresh(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Refresh prices": every price read from Azure is read again."""
    from ..services import ai_prices

    out = ai_prices.refresh_azure(db)
    db.commit()
    return out | {"providers": _prices_view(db)}


class _Prefetched:
    """A stand-in HTTP client that answers with meters already fetched (no second request)."""

    def __init__(self, items: list[dict]):
        self.items = items

    def get(self, *_a, **_kw):
        import httpx

        return httpx.Response(200, json={"Items": self.items, "NextPageLink": None})


# --- EXPERIMENTAL: Sign in with ChatGPT (plan usage) -----------------------------------------------

class ChatGPTFinish(BaseModel):
    callback_url: str


@router.get("/ai/chatgpt")
def chatgpt_status(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import chatgpt

    return chatgpt.status(db)


@router.post("/ai/chatgpt/start")
def chatgpt_start(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import chatgpt

    return chatgpt.start_login(db)


@router.post("/ai/chatgpt/finish")
def chatgpt_finish(body: ChatGPTFinish, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import chatgpt

    try:
        return chatgpt.finish_login(db, body.callback_url)
    except chatgpt.ChatGPTError as exc:
        raise HTTPException(400, str(exc))


@router.post("/ai/chatgpt/disconnect")
def chatgpt_disconnect(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import chatgpt

    chatgpt.disconnect(db)
    return {"ok": True}


@router.get("/io-stats")
def io_stats(user: User = Depends(require_admin)):
    """Operations that touched the library disks in the last 24 h, by job (Diagnostics panel)."""
    from .. import iostats

    return iostats.summary(24)


@router.get("/health")
def health_checks(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.health import run_checks

    return run_checks(db)


# --- external services: the admins' banner ----------------------------------------------------

class ServiceAlertAck(BaseModel):
    id: str | None = Field(default=None, max_length=200)  # None: every shown alert


@router.get("/service-alerts")
def service_alerts_list(user: User = Depends(require_admin)):
    """The external services with problems (AI providers, ComicVine, the ChatGPT sign-in, the ISBN catalogues,
    Whisper) worth the admins' banner (0.90: 3 failures in a row or failing for 10 minutes; Diagnostics lists the
    blips too): not acknowledged, still failing or last failure within 24 h, also those that work again (``state``
    "recovered"). Memory only: polled by every admin page (services/service_alerts.py)."""
    from ..services import service_alerts

    return {"alerts": service_alerts.active(banner=True), "window_s": service_alerts.WINDOW}  # 0.90: worth the banner


@router.post("/service-alerts/ack")
def service_alerts_ack(body: ServiceAlertAck, user: User = Depends(require_admin)):
    """"Got it": acknowledges one alert (``id``) or all of them; a new failure opens it again. Answers {acked: n}."""
    from ..services import service_alerts

    return {"acked": service_alerts.acknowledge(body.id or None)}


# --- the notices above every page: "Hide" ------------------------------------------------------

class NoticeHide(BaseModel):
    id: str = Field(max_length=32)


@router.post("/notices/hide")
def notice_hide(body: NoticeHide, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Hides one of the admins' notices (reader_cache | thumbs | updates | ai_problem) for this account until it
    says something new (services/notices.py). Answers {hidden: [...]}: this account's hidden notices."""
    from ..services import notices
    from .auth import notice_state

    if body.id not in notices.NOTICES:
        raise HTTPException(404, "Unknown notice.")
    state = notice_state(db)
    notices.hide(db, user.id, body.id, **state)
    return {"hidden": notices.hidden(db, user.id, **state)}


@router.post("/fill-after-ban")
def queue_fill_after_ban(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.46: Diagnostics "Ask the AI with web search": queues the job for the comics the AI filled alone while
    ComicVine was unavailable (services/fill_after_ban.py). 409 with the reason when it could not ask now."""
    from ..services import fill_after_ban

    reason = fill_after_ban.why_not(db)
    if reason is not None:
        raise HTTPException(409, fill_after_ban.REASONS[reason])
    db.commit()
    return {"job_id": fill_after_ban.queue(by_owner=True)}


@router.get("/broken")
def broken_files(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comics = db.scalars(select(Comic).where(Comic.error.is_not(None), Comic.missing.is_(False)).limit(200))
    return [{"id": c.id, "path": c.path, "error": c.error, "library": c.library.name} for c in comics]


@router.get("/trash/untracked")
def untracked_trash_files(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.46: Diagnostics "Files in the trash folder without a trash item": read only (one walk of the trash folder,
    on the admin's click); the app never moves or deletes them."""
    from ..services.trash import untracked_files

    return untracked_files(db)


@router.get("/unreadable")
def unreadable_files(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.39: every file that cannot be read, in one place (no limit: none may be forgotten), with the reason code
    the UI explains, where it lives, first seen and last tried. Database only."""
    from ..services.unreadable import listed, summary

    comics = db.scalars(select(Comic).where(*listed()).order_by(Comic.read_failed_at.desc(), Comic.path))
    items = [summary(c) for c in comics]
    retry = db.scalar(select(Job.id).where(Job.type == "read_retry", Job.status.in_(["queued", "running"])).limit(1))
    return {"items": items, "count": len(items), "retry_job": retry}


class RetryUnreadable(BaseModel):
    comic_ids: IdList = []
    all: bool = False


@router.post("/unreadable/retry")
def retry_unreadable(body: RetryUnreadable, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.39: "Try again" (chosen files) or "Try all again": the job ``read_retry`` reads them in full again; files
    that read now leave the list."""
    if not body.all and not body.comic_ids:
        raise HTTPException(400, "Choose the files to try again")
    params = {"all": True} if body.all else {"comic_ids": sorted(set(body.comic_ids))}
    return {"job_id": jobs.enqueue("read_retry", params, by_owner=True)}


@router.get("/detected-languages")
def detected_languages(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.41: how many comics got each language from the OCR detection (``language_source`` "ocr", not locked by
    hand), the ones Diagnostics -> "Detect again" would read again. Database only."""
    counts = dict(db.execute(
        jobs.language_ocr_query().with_only_columns(Comic.language, func.count())
        .where(Comic.language.is_not(None), Comic.language_source == "ocr",
               func.instr(func.coalesce(Comic.locked_fields_json, ""), '"language"') == 0)  # set by hand
        .group_by(Comic.language).order_by(func.min(Comic.id))).all())
    running = db.scalar(select(func.count(Job.id)).where(Job.type == "detect_language",
                                                        Job.status.in_(("queued", "running"))))
    return {"items": [{"language": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])],
            "running": bool(running)}


class Redetect(BaseModel):
    language: str


@router.post("/detected-languages/redetect")
def redetect_language(body: Redetect, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.41: "Detect again" for one language: the ``detect_language`` job reads the comics OCR gave that language
    once more (never one set by hand or by the file). The user's explicit action; nothing else queues it."""
    from ..services.language import normalize

    lang = normalize(body.language)
    if not lang:
        raise HTTPException(400, "Unknown language")
    logging.getLogger(__name__).info("Language detection again for %r asked by %s", lang, user.username)
    return {"job_id": jobs.enqueue("detect_language", {"force": True, "language": lang}, by_owner=True)}


@router.get("/books-outside-books")
def books_outside(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.28: evident books filed in Comics or Manga (a book of 0.27 or older), each with the files that move with
    it (other formats, attachments). Database only."""
    from ..services.organizer import book_group, books_library, books_outside_books

    target = books_library(db)
    out = []
    for comic in books_outside_books(db):
        files = [c.file_name for c in book_group(db, comic, target)] if target else [comic.file_name]
        out.append({"id": comic.id, "path": comic.path, "library": comic.library.name, "files": files})
    return {"books_library": target.name if target else None, "items": out}


class BooksMove(BaseModel):
    comic_ids: IdList


@router.post("/books-outside-books/move")
def move_books_outside(body: BooksMove, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Moves the chosen books (with their other formats and attachments) into the Books library: the user's
    one click in Diagnostics. Each book on its own (move_to_library: one FILE line per file, never over a file);
    one that cannot move is reported and the rest go on."""
    from .. import locks

    # 0.46: never beside a job moving files (FILES_LOCK before DUMP_LOCK)
    if not locks.FILES_LOCK.acquire(timeout=locks.FILES_REQUEST_WAIT):
        raise HTTPException(409, locks.FILES_MOVING)
    try:
        return _move_books_outside(body, db, user)
    finally:
        locks.FILES_LOCK.release()


def _move_books_outside(body: BooksMove, db: Session, user: User) -> dict:
    from .. import audit, locks
    from ..services import safe_move
    from ..services.organizer import books_outside_books, move_book_to_books

    if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
        raise HTTPException(409, locks.DUMP_BUSY)
    moved, errors = 0, []
    try:
        wanted = set(body.comic_ids)
        with audit.actor(user.username):
            for comic in [c for c in books_outside_books(db) if c.id in wanted]:
                name = comic.file_name
                try:
                    moves = move_book_to_books(db, comic)
                    safe_move.commit_or_move_back(db, moves)
                    moved += len(moves)
                except Exception as exc:  # noqa: BLE001 - one book that cannot move does not stop the others
                    db.rollback()
                    errors.append(f"{name}: {exc}")
    finally:
        locks.DUMP_LOCK.release()
    return {"moved": moved, "errors": errors}


@router.get("/logs")
def get_logs(level: str = "INFO", q: str = "", limit: int = 300, user: User = Depends(require_admin)):
    from ..logs import recent

    return recent(level, q, min(max(limit, 1), 2000))


@router.get("/logs/download")
def download_logs(user: User = Depends(require_admin)):
    from ..logs import log_file

    path = log_file()
    if not path.exists():
        raise HTTPException(404, "No log file yet")
    return FileResponse(path, media_type="text/plain", filename="reallibrary.log")


@router.post("/cache/clear")
def clear_cache(user: User = Depends(require_admin)):
    """Drops extracted comics and rendered pages (covers are kept)."""
    for name in ("extract", "thumbs"):
        shutil.rmtree(get_config().reader_root / name, ignore_errors=True)
    forget_cache_size()  # the Admin page shows the size after it at once
    return {"ok": True}


# --- publishers (merge "Marvel Comics" into "Marvel") ---------------------------------------------------

@router.get("/publishers")
def publisher_names(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.publishers import ALIASES, library_publisher_names

    return {"publishers": library_publisher_names(db), "aliases": settings_store.get_setting(db, ALIASES) or {}}


class PublisherMergeIn(BaseModel):
    target: str
    sources: list[str]


@router.post("/publishers/merge")
def merge_publishers(body: PublisherMergeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the merge (it may move files): names, series, folders and future names follow the target.
    Another spelling of the target's own name ("MARVEL" into "Marvel") is a source too."""
    target = body.target.strip()
    sources = [s.strip() for s in body.sources if s.strip() and s.strip() != target]
    if not target or not sources:
        raise HTTPException(400, "Choose the name to keep and at least one other publisher")
    return {"job_id": jobs.enqueue("merge_publishers", {"target": target[:200], "sources": sources[:50]},
                                   dedupe=False, by_owner=True)}


# --- 0.52: tidy series names (one name per series key; services/series_names.py) ------------------------------

@router.get("/series-names")
def series_names_plan(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What "Tidy series names" proposes: renames (current -> the key's name, why), merges of one run kept in two
    series, keys left alone. Database only, nothing is changed."""
    from ..services import series_names

    return series_names.library_plan(db)


class SeriesNameIn(BaseModel):
    series_id: DbId
    name: str


class SeriesNamesIn(BaseModel):
    items: list[SeriesNameIn]


@router.post("/series-names/apply")
def series_names_apply(body: SeriesNamesIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Renames the clicked series to the names the list showed (one row or "Apply all"); a row the list no longer
    proposes that way is skipped. Answers {applied: [ids], skipped: [ids]}."""
    from ..services import series_names

    if len(body.items) > 5000:
        raise HTTPException(400, "Too many series at once")
    out = series_names.apply_renames(db, [(i.series_id, i.name) for i in body.items])
    ids = out.pop("dump_ids")
    if ids:  # the Dump follows the new names now, not only on the daily pass
        jobs.enqueue("dump_analyze", {"comic_ids": ids})
    return out


class SeriesSplitIn(BaseModel):
    series_id: DbId
    groups: list[list[DbId]]


@router.post("/series-names/split")
def series_names_split(body: SeriesSplitIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.56: splits a series named only after a line ("Marvel Masterworks") by character, as the list
    showed it (``groups``: the comic ids per new series); 409 when the plan changed since. Answers {series: [{id,
    name, count}], comic_ids}."""
    from ..services import series_names
    from .library import _series_write

    if len(body.groups) > 500 or sum(len(g) for g in body.groups) > 5000:
        raise HTTPException(400, "Too many comics at once")
    return _series_write(db, lambda session: series_names.apply_split(session, body.series_id, body.groups))


def _omnibus_done(db: Session, out: dict) -> dict:
    """The Dump files of both names take the series' name on the next proposal pass, queued now."""
    from ..services import series_names

    ids = series_names.dump_ids_of(db, out.pop("keys", []))
    if ids:
        jobs.enqueue("dump_analyze", {"comic_ids": ids})
    return out


@router.post("/series-names/omnibus")
def series_names_omnibus(body: SeriesNameIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.67: "X Omnibus" -> "X" as the list showed it (``omnibus_names.rename``: the key of "X", the comics'
    series names; 409 when the list is old). Answers {rename_id, series_id, name}; Undo:
    ``POST /admin/series-names/omnibus/{rename_id}/undo``."""
    from ..services import omnibus_names
    from .library import _series_write

    return _omnibus_done(db, _series_write(
        db, lambda session: omnibus_names.rename(session, body.series_id, body.name, by=user.username)))


@router.post("/series-names/omnibus/{rename_id}/undo")
def series_names_omnibus_undo(rename_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.67: takes one "X Omnibus" -> "X" rename back (``omnibus_names.undo``)."""
    from ..services import omnibus_names
    from .library import _series_write

    return _omnibus_done(db, _series_write(
        db, lambda session: omnibus_names.undo(session, rename_id, by=user.username)))


class BookNameIn(BaseModel):
    comic_id: DbId
    title: str
    series: str


@router.get("/book-names")
def book_names_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Library books whose shop-slug / ". eBook" / Anna's Archive name or missing cycle could not
    be fixed automatically because the name is locked (``review``), the renames that can be undone (``renames``) and
    the AI job's state (``ai``). services/book_titles.py."""
    from ..services import book_titles

    with settings_store.read_once(db):  # the AI's answers for all books are one setting, asked for each book
        return book_titles.plan(db)


@router.post("/book-names/apply")
def book_names_apply(body: BookNameIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's click on a row: the book gets the name the row showed (locked; 409 when the proposal changed)."""
    from ..services import book_titles
    from .library import _series_write

    return _series_write(db, lambda session: book_titles.apply_owner(session, body.comic_id, body.title, body.series,
                                                                     by=user.username))


@router.post("/book-names/{rename_id}/undo")
def book_names_undo(rename_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Takes one book rename back (``book_titles.undo``)."""
    from ..services import book_titles
    from .library import _series_write

    return _series_write(db, lambda session: book_titles.undo(session, rename_id, by=user.username))


_book_names_run_lock = threading.Lock()


@router.post("/book-names/run")
def book_names_run(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Run again" in Admin -> Tools -> Book names queues the book names pass (job
    ``book_titles_pass``, the same ``fix_all`` as after the update: user locks and undone renames respected) on the
    user's request; a pass already waiting or running is not queued twice (``already``: its job id)."""
    from ..services import book_titles

    with _book_names_run_lock:  # two clicks at once: one job
        db.rollback()  # a fresh read: a job queued by another request a moment ago is seen
        waiting = db.scalar(select(Job.id).where(Job.type == book_titles.PASS_JOB,
                                                 Job.status.in_(("queued", "running"))).order_by(Job.id).limit(1))
        if waiting is not None:
            return {"job_id": waiting, "already": True}
        return {"job_id": jobs.enqueue(book_titles.PASS_JOB, by_owner=True), "already": False}


@router.post("/book-names/ask-ai")
def book_names_ask_ai(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the AI for the books whose name or cycle only the AI can still give (409 without a provider)."""
    from ..services import book_titles
    from ..services.ai_fill import providers_for

    if not providers_for(db):
        raise HTTPException(409, "No AI configured or switched on (Admin -> Metadata and AI)")
    ids = book_titles.ai_candidates(db)
    return {"job_id": book_titles.queue_ai(ids, by_owner=True), "books": len(ids)}


class PublisherNameKeyIn(BaseModel):
    key: str = Field(min_length=1, max_length=600)
    name: str | None = Field(default=None, max_length=255)  # the publisher typed for an unclear name


@router.get("/publisher-names")
def publisher_names_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Book publisher names written in many ways ("PUBLISHER S.A., ul. ... = Publisher")
    (services/publisher_names.py): what the pass still changes (``auto``), merges and similar names to approve, locked
    names, and the changes made with their undo (``fixes``)."""
    from ..services import publisher_names

    with settings_store.read_once(db):  # the merges and picks are settings, asked for each publisher
        return publisher_names.plan(db)


@router.post("/publisher-names/apply")
def publisher_names_apply(body: PublisherNameKeyIn, db: Session = Depends(get_db),
                          user: User = Depends(require_admin)):
    """The user's click on a merge, a similar pair, a locked name or an unclear name (``name``: typed for it; 409
    when the proposal changed)."""
    from ..services import publisher_names
    from .library import _series_write

    return _series_write(db, lambda session: publisher_names.approve(session, body.key, by=user.username,
                                                                     name=body.name))


@router.post("/publisher-names/dismiss")
def publisher_names_dismiss(body: PublisherNameKeyIn, db: Session = Depends(get_db),
                            user: User = Depends(require_admin)):
    """Hides a proposal for good (the pass never applies it either)."""
    from ..services import publisher_names
    from .library import _series_write

    return _series_write(db, lambda session: publisher_names.dismiss(session, body.key))


@router.post("/publisher-names/{fix_id}/undo")
def publisher_names_undo(fix_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Takes one change back (``publisher_names.undo``)."""
    from ..services import publisher_names
    from .library import _series_write

    return _series_write(db, lambda session: publisher_names.undo(session, fix_id, by=user.username))


_publisher_names_run_lock = threading.Lock()


@router.post("/publisher-names/run")
def publisher_names_run(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Run again": queues the publisher names pass (never twice; ``already``: the waiting job's id)."""
    from ..services import publisher_names

    with _publisher_names_run_lock:
        db.rollback()
        waiting = db.scalar(select(Job.id).where(Job.type == publisher_names.PASS_JOB,
                                                 Job.status.in_(("queued", "running"))).order_by(Job.id).limit(1))
        if waiting is not None:
            return {"job_id": waiting, "already": True}
        return {"job_id": jobs.enqueue(publisher_names.PASS_JOB, by_owner=True), "already": False}


_book_authors_run_lock = threading.Lock()


@router.get("/book-authors")
def book_authors_plan(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Book authors ("Surname; Given; Surname; Given" is two people): Admin -> Tools -> "Book authors": whether the pass is
    still to come, and the books whose authors the user locked that read otherwise under the rule."""
    from ..services import book_author_names

    return {"pending": book_author_names.pending(db), "locked": book_author_names.review(db)}


@router.post("/book-authors/run")
def book_authors_run(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Run again": queues the book authors pass (never twice; ``already``: the waiting job's id)."""
    from ..services import book_author_names

    with _book_authors_run_lock:
        db.rollback()
        waiting = db.scalar(select(Job.id).where(Job.type == book_author_names.PASS_JOB,
                                                 Job.status.in_(("queued", "running"))).order_by(Job.id).limit(1))
        if waiting is not None:
            return {"job_id": waiting, "already": True}
        return {"job_id": jobs.enqueue(book_author_names.PASS_JOB, by_owner=True), "already": False}


@router.post("/book-authors/{comic_id}/apply")
def book_authors_apply(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's "Apply" on a locked row: the proposed authors written, the lock kept, the sidecar written."""
    from .. import locks
    from ..services import book_author_names
    from ..services.library import save_sidecar

    with locks.background_hold():
        try:
            names = book_author_names.apply_locked(db, comic_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.commit()
    comic = db.get(Comic, comic_id)
    if comic is not None and not comic.missing:
        try:
            save_sidecar(db, comic)
        except OSError as exc:  # the database holds it
            logging.getLogger(__name__).warning("Book authors: sidecar of %s not written: %s", comic.path, exc)
    return {"names": names}


@router.get("/omnibus-formats")
def omnibus_formats_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.70: comics the start fix made omnibuses (a TPB with "Omnibus" in the file name), newest first, each
    with an Undo (``services/omnibus_formats.py``)."""
    from ..services import omnibus_formats

    return {"items": omnibus_formats.listing(db)}


@router.post("/omnibus-formats/{comic_id}/undo")
def omnibus_formats_undo(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.70: the comic's format before the fix comes back, locked (``omnibus_formats.undo``)."""
    from ..services import omnibus_formats
    from .library import _series_write

    def work(session: Session) -> dict:
        comic = omnibus_formats.undo(session, comic_id)
        return {"comic_ids": [comic.id], "id": comic.id, "format": comic.format}

    return _series_write(db, work)


@router.get("/annual-formats")
def annual_formats_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """1.7: comics the start fix made annuals (an issue or one-shot with "Annual" in the file name), newest first,
    each with an Undo (``services/annual_formats.py``)."""
    from ..services import annual_formats

    return {"items": annual_formats.listing(db)}


@router.post("/annual-formats/{comic_id}/undo")
def annual_formats_undo(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """1.7: the comic's format before the fix comes back, locked (``annual_formats.undo``)."""
    from ..services import annual_formats
    from .library import _series_write

    def work(session: Session) -> dict:
        comic = annual_formats.undo(session, comic_id)
        return {"comic_ids": [comic.id], "id": comic.id, "format": comic.format}

    return _series_write(db, work)


# --- tidy up folders (files into the folder template's place) ---------------------------------------------

@router.get("/reorganize")
def reorganize_preview(library_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.reorganize import plan

    items = plan(db, library_id)
    return {"count": len(items), "items": items[:500]}


class ReorganizeIn(BaseModel):
    library_id: DbId | None = None


@router.post("/reorganize")
def reorganize_start(body: ReorganizeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return {"job_id": jobs.enqueue("reorganize_folders", {"library_id": body.library_id}, dedupe=False,
                                   by_owner=True)}


@router.get("/reorganize/renames")
def reorganize_renames(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Book files Tidy up folders renamed after their book, newest first, one entry per book and tidy-up
    (``book_file_names.renames``), each with an Undo."""
    from ..services import book_file_names

    return {"renames": book_file_names.renames(db)}


@router.post("/reorganize/renames/{rename_id}/undo")
def reorganize_rename_undo(rename_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Gives a book's files the names they had before that tidy-up and locks them (``book_file_names.undo``). Like
    every request that moves a file: FILES_LOCK first (409 while a job moves files), then DUMP_LOCK as the user."""
    from .. import audit, locks
    from ..services import book_file_names

    try:
        with locks.files_for_request():
            if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                raise HTTPException(409, locks.DUMP_BUSY)
            try:
                with audit.actor(user.username):
                    return book_file_names.undo(db, rename_id, by=user.username)
            except LookupError as exc:
                db.rollback()
                raise HTTPException(404, str(exc)) from None
            except ValueError as exc:
                db.rollback()
                raise HTTPException(409, str(exc)) from None
            finally:
                locks.DUMP_LOCK.release()
    except locks.FilesBusy as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/disk-cleanup")
def disk_cleanup_preview(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What "Clean up now" would remove (nothing is deleted here): counts, sizes, sample paths."""
    from ..services import disk_cleanup

    return disk_cleanup.summary(db, disk_cleanup.scan(db))


class DiskCleanupIn(BaseModel):
    move_files: bool = False


@router.post("/disk-cleanup")
def disk_cleanup_start(body: DiskCleanupIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return {"job_id": jobs.enqueue("disk_cleanup", {"move_files": body.move_files}, by_owner=True)}


# --- 0.53: series descriptions in bulk (services/series_describe.py) ----------------------------------------------

@router.get("/series-descriptions")
def series_descriptions_status(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import series_describe

    return series_describe.status(db)


@router.post("/series-descriptions/start")
def start_series_descriptions(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import series_describe

    return {"job_id": series_describe.start(db), **series_describe.status(db)}


@router.post("/series-descriptions/stop")
def stop_series_descriptions(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import series_describe

    return {"cancelled": series_describe.stop(db), **series_describe.status(db)}


# --- 0.64: series with mixed runs (services/mixed_runs.py) --------------------------------------------------------

@router.get("/mixed-runs")
def mixed_runs_list(series: Annotated[list[DbId] | None, Query(max_length=100)] = None, db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    """Library series of single issues that look like several runs (reasons, example files, the newest AI check and
    its applied split, the start year fix); with ``series`` only those. Database only, nothing is changed."""
    from ..services import mixed_runs

    return mixed_runs.listing(db, series)


@router.get("/mixed-runs/waiting")
def mixed_runs_waiting(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The ids of the series an AI check still waits for: what the page asks while checks run."""
    from ..services import mixed_runs

    return mixed_runs.waiting(db)


@router.post("/mixed-runs/fix-all")
def mixed_runs_fix_all(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Fix all with AI": the user's AI Assist (``run_check.request_series``, auto-applied, each with its own Undo)
    for every listed series not answered yet for its comics as they are, one job each on the AI lane (tier 2, one at
    a time), within the series check's share of today's web searches (``batch``). A series the user pinned, one
    with a check waiting, and one the AI already answered for these comics are skipped."""
    from ..services import mixed_runs, run_check, series_rules

    queued, skipped = [], 0
    for row in mixed_runs.listing(db)["series"]:
        check = row["check"]
        if not row["splittable"] or (check and (check["status"] == "pending"
                                                or (check["status"] == "ready" and not check["stale"]))):
            skipped += 1
            continue
        series = db.get(Series, row["id"])
        if series is None or not series_rules.splittable(series, True):
            skipped += 1
            continue
        queued.append(run_check.request_series(db, series, user.username, auto_apply=True, batch=True).id)
    return {"queued": len(queued), "skipped": skipped}


# --- the series consistency report (services/series_report.py): a series is a run -------------------------------

class SeriesReportIds(BaseModel):
    ids: list[str] = Field(max_length=2000)


class SeriesReportSkip(BaseModel):
    id: str
    skipped: bool = True


@router.get("/series-report")
def series_report_view(db: Session = Depends(get_db), user=Depends(require_admin)):
    """The stored report: groups to accept or skip, what the user decided before (information)."""
    from ..services import series_report

    out = series_report.view(db)
    out["running"] = db.scalar(select(Job.id).where(Job.type == "series_report",
                                                    Job.status.in_(("queued", "running"))).limit(1)) is not None
    return out


@router.get("/series-report/log")
def series_report_log(before: Annotated[int, Query(ge=0, le=MAX_ID)] = 0, db: Session = Depends(get_db),
                      user=Depends(require_admin)):
    """The accepted groups, a portion at a time (``before``: the id of the last one shown): each can be taken back,
    however old."""
    from ..services import series_report

    return series_report.log_page(db, before)


class SeriesReportRun(BaseModel):
    # also ask the AI about the pairs of volumes that may be one creative run and nobody confirmed yet (one
    # question per pair, remembered; services/creative_runs.py). Never asked without this
    ask_ai: bool = False


@router.post("/series-report/run", status_code=202)
def series_report_run(body: SeriesReportRun | None = None, user=Depends(require_admin)):
    """Builds the report again (a job: database only, no file is read; ``ask_ai``: plus the AI questions)."""
    return {"job_id": jobs.enqueue("series_report", {"by": user.username, "ask_ai": bool(body and body.ask_ai)},
                                   by_owner=True)}


@router.post("/series-report/skip")
def series_report_skip(body: SeriesReportSkip, user=Depends(require_admin)):
    from ..services import series_report

    series_report.skip(body.id, body.skipped)
    return {"ok": True}


@router.post("/series-report/apply")
def series_report_apply(body: SeriesReportIds, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Accepts groups one by one. MERGE / MOVE / NEW SERIES change the database only (each is logged and can be
    undone); BACK TO DUMP queues the ``back_to_dump`` job for its files. A group that cannot be accepted is
    reported with its reason and the others go on."""
    from ..locks import DUMP_BUSY, DUMP_LOCK_WAIT
    from ..services import back_to_dump as btd
    from ..services import series_report
    from ..services.run_split import locked_write

    applied, failed, back = [], [], []
    for group_id in dict.fromkeys(body.ids):
        try:
            g = series_report.group(group_id)
            if g.get("by_hand") and len(set(body.ids)) > 1:
                raise ValueError(series_report.BY_HAND)  # it includes a series the user decided: one click, one group
            if g["action"] == series_report.CHECK:
                raise ValueError("Nothing is proposed for this series: look at it and decide")
            if g["action"] == series_report.BACK:
                ids, named = [], btd.job_named(db)
                for it in g["items"]:
                    comic = db.get(Comic, it["id"])
                    if comic is None or comic.series_id != it["series_id"]:
                        continue
                    if btd.refusal(db, comic, named=named, disk=False) is None:
                        ids.append(btd.group(db, comic)[0].id)
                if not ids:
                    raise ValueError(series_report.NOTHING)
                ids = list(dict.fromkeys(ids))
                fix_id = series_report.note_back(db, g, ids, by=user.username)
                db.commit()
                back += ids
                applied.append({"id": group_id, "fix_id": fix_id, "moved": len(ids)})
                continue
            out = locked_write(db, lambda session, gid=group_id: series_report.apply(session, gid, by=user.username),
                               DUMP_LOCK_WAIT)
            if out is None:
                raise ValueError(DUMP_BUSY)
            applied.append({"id": group_id, **out})
        except (LookupError, ValueError) as exc:
            db.rollback()
            failed.append({"id": group_id, "reason": str(exc)})
    out = {"applied": applied, "failed": failed}
    if back:  # (no "job_id" key without a job: the page follows every job id it is given)
        out["job_id"] = btd.queue(back, by=user.username)
    return out


@router.post("/series-report/undo/{fix_id}")
def series_report_undo(fix_id: PathId, db: Session = Depends(get_db), user=Depends(require_admin)):
    from ..locks import DUMP_BUSY, DUMP_LOCK_WAIT
    from ..services import series_report
    from ..services.run_split import locked_write

    try:
        out = locked_write(db, lambda session: series_report.undo(session, fix_id, by=user.username), DUMP_LOCK_WAIT)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if out is None:
        raise HTTPException(409, DUMP_BUSY)
    return out
