"""The first-run setup wizard: ``/api/setup``. Open only while setup is pending (``setup_state``), except
``GET /status``; afterwards every other route answers 409. The account route works only while there is no user; once
the administrator exists, the other routes need that administrator's session. Logic: ``services/setup.py``."""

import threading
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import install_language, jobs, settings_store, setup_state, watcher
from ..config import APP_VERSION
from ..db import get_db
from ..models import Library, User
from ..security import current_user_optional, require_admin
from ..services import samples as svc_samples
from ..services import setup as svc
from .admin import WebSearchTestIn
from .auth import Credentials, create_account, user_dict
from .common import forget_dirs

router = APIRouter(prefix="/api/setup", tags=["setup"])
FINISHED = "Setup is already finished."


def _open() -> None:
    if not setup_state.pending():
        raise HTTPException(409, FINISHED)


def setup_admin(user: User = Depends(require_admin)) -> User:
    """The wizard's routes after the account step: setup still pending, the administrator signed in."""
    _open()
    return user


@router.get("/status")
def setup_status(db: Session = Depends(get_db), user: User | None = Depends(current_user_optional)):
    has_users = (db.scalar(select(func.count(User.id))) or 0) > 0
    return {
        "done": not setup_state.pending(),
        "has_users": has_users,
        "user": user_dict(user) if user else None,
        "version": APP_VERSION,
        # the server's folders: not for whoever finds the address, only for the administrator the wizard has made
        "prefills": svc.prefills() if setup_state.pending() and user is not None and user.is_admin else None,
        "local_ai_configs": svc.LOCAL_AI_CONFIGS,
        "default_palette": settings_store.get_setting(db, "default_palette") or "paper",
        # the wizard's last question: the sample items that ship with the app (services/samples.py)
        "samples": svc_samples.catalogue(),
    }


@router.post("/account")
def setup_account(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    """The administrator account (the first account; atomic, see ``auth.create_account``), signed in at once."""
    _open()
    return user_dict(create_account(db, body, request, response, first_only=True))


@router.get("/mounts")
def setup_mounts(user: User = Depends(setup_admin)):
    return svc.mounts()


class PathIn(BaseModel):
    path: str = Field(max_length=4096)
    library_root: str | None = Field(default=None, max_length=4096)
    mode: str = Field(default="managed", max_length=16)  # "in_place": must exist, never has to be writable


@router.post("/check-path")
def setup_check_path(body: PathIn, user: User = Depends(setup_admin)):
    return svc.check_path(body.path, body.library_root, body.mode)


@router.get("/machine")
def setup_machine(user: User = Depends(setup_admin)):
    return svc.machine()


class AiTestIn(BaseModel):
    kind: str
    base_url: str = Field(default="", max_length=2048)
    api_key: str = Field(default="", max_length=4096)
    model: str = Field(default="", max_length=256)


@router.post("/ai/test")
def setup_ai_test(body: AiTestIn, user: User = Depends(setup_admin)):
    """The model list of a provider typed in the wizard but not saved yet: {ok, models} or {ok: false, error}."""
    from ..services.ai import AIError

    try:
        if body.kind == "openrouter":
            details = svc.test_ai_details(body.kind, body.api_key)
            return {"ok": True, "models": [m["id"] for m in details], "details": details}
        return {"ok": True, "models": svc.test_ai(body.kind, body.base_url, body.api_key, body.model)}
    except AIError as exc:
        return {"ok": False, "models": [], "error": str(exc)}


@router.get("/ollama/status")
def setup_ollama_status(url: str, user: User = Depends(setup_admin)):
    return svc.ollama_status(url)


@router.post("/web-search/test")
def setup_web_search_test(body: WebSearchTestIn, db: Session = Depends(get_db), user: User = Depends(setup_admin)):
    """A search service typed in the wizard (SearXNG or Brave), not saved: {ok, error, count, titles}."""
    from .admin import web_search_test_result

    return web_search_test_result(db, body)


class SmtpTestIn(BaseModel):
    smtp: dict
    to: str = Field(max_length=254)


@router.post("/smtp/test")
def setup_smtp_test(body: SmtpTestIn, db: Session = Depends(get_db), user: User = Depends(setup_admin)):
    """A test e-mail with the SMTP server typed in the wizard, not saved."""
    from ..services import send_reader

    try:
        cfg = send_reader.checked_smtp(send_reader.smtp_settings(db), body.smtp)
        send_reader.send_test(db, body.to, cfg)
    except (ValueError, send_reader.SendError) as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True}


class PullIn(BaseModel):
    url: str = Field(max_length=2048)
    model: str = Field(max_length=256)


@router.post("/ollama/pull")
def setup_ollama_pull(body: PullIn, user: User = Depends(setup_admin)):
    """Downloads one of the fixed local AI models into the user's Ollama (in the background; progress below)."""
    if body.model not in {c["model"] for c in svc.LOCAL_AI_CONFIGS}:
        raise HTTPException(400, "Choose one of the offered models")
    try:
        return svc.start_pull(body.url, body.model)
    except svc.PullBusy as exc:  # another model or server is downloading
        raise HTTPException(409, str(exc)) from None


@router.get("/ollama/pull")
def setup_ollama_pull_state(user: User = Depends(setup_admin)):
    return svc.pull_state()


class FinishIn(BaseModel):
    libraries: list[dict] = Field(default_factory=list, max_length=50)
    dump_path: str = ""
    trash_path: str = ""
    storage_mode: str = "all_ssd"
    reader_cache: str | None = None  # a disk (mount) from /mounts, "hdd_with_ssd_cache" only
    thumbs: str | None = None
    ai_providers: list[dict] = Field(default_factory=list, max_length=20)
    sources: dict = Field(default_factory=dict)
    watch: dict = Field(default_factory=dict)
    allow_registration: bool = False
    scan_now: bool = True
    language: str = "en"
    palette: str = "paper"
    # the external web search, and the Extras (each optional: missing = not asked)
    web_search: dict | None = None
    https: str | None = None  # "off" | "self_signed" | "proxy"
    smtp: dict | None = None
    backups: dict | None = None  # {auto_backup_days, backup_keep}
    ocr_langs: str | None = None
    # the last questions: copy the sample items into the new libraries; start the in-app tour after Finish
    samples: bool = False
    tour: bool = False
    # how the libraries treat their files (models.LIBRARY_MODES): "managed" (the app files, tidies and trashes) or
    # "in_place" (files stay exactly as they are); each library entry may carry its own "mode"
    mode: str = "managed"
    # the Articles question: {"enabled": bool, "fetch": bool, "path": optional folder}; missing = not asked (nothing
    # made). Yes: an Articles library (always managed) with its inbox, and the setting article_fetch
    articles: dict | None = None
    # the EXPERIMENTAL Watch later question: {"enabled": bool, "style": "study" | "video", "path": optional folder};
    # missing = not asked. Yes: a Watch later library (always managed) and the settings watch_later_download (on) and
    # watch_later_style
    watch_later: dict | None = None


HTTPS_CHOICES = ("off", "self_signed", "proxy")


SOURCE_FLAGS = ("comicvine_auto", "isbn_lookup_auto", "audiobook_web_covers")


# one Finish at a time (four at once gave 200, 409, 409 and a 500)
_FINISH_LOCK = threading.Lock()


@router.post("/finish")
def setup_finish(body: FinishIn, request: Request, db: Session = Depends(get_db), user: User = Depends(setup_admin)):
    """Checks every choice (as the admin endpoints do), creates the libraries and their folders, saves the settings
    through the admin panel's own checks, ends the setup and queues the scan now or for the night. One at a time; every check runs before anything is made, the folders come last and go again on a refusal, and
    one commit stores the libraries, the settings and the end of the setup together, so a refused Finish (400)
    changes nothing on disk, in the database or in memory. A retry after a failure updates the rows a first try
    left (same paths), never adds them twice."""
    with _FINISH_LOCK:
        _open()  # again under the lock: a Finish that waited for another one ends here with 409
        created: list = []
        try:
            return _finish(body, request, db, user, created)
        except BaseException:
            db.rollback()
            svc.remove_created(created)
            raise


def _finish(body: FinishIn, request: Request, db: Session, user: User, created: list) -> dict:
    from . import admin

    if body.storage_mode not in ("all_ssd", "hdd_with_ssd_cache"):
        raise HTTPException(400, "storage_mode: all_ssd or hdd_with_ssd_cache")
    if body.language not in ("en", "pl"):
        raise HTTPException(400, "language: en or pl")
    for key in (*SOURCE_FLAGS, "auto_ai_fill"):
        if key in body.sources and not isinstance(body.sources[key], bool):
            raise HTTPException(400, f"{key}: true or false is required")
    extras = _checked_extras(body, db, request)  # checked before anything is made (a refused Finish changes nothing)
    libraries, article_fetch = _with_articles(body)
    libraries, watch_settings = _with_watch_later(body, libraries)
    current = list(db.scalars(select(Library)))
    try:
        plan = svc.plan_libraries(libraries, body.dump_path, body.trash_path,
                                  [(lib.name, lib.path) for lib in current if not lib.is_dump], body.mode)
        disks = {}
        if body.storage_mode == "hdd_with_ssd_cache":
            paths = [str(c["path"]) for c in plan["libraries"]] + ([str(plan["dump"])] if plan["dump"] else [])
            disks = {"reader": svc.pick_disk(paths, "reader", body.reader_cache),
                     "thumbs": svc.pick_disk(paths, "thumbs", body.thumbs)}
    except svc.SetupError as exc:
        raise HTTPException(400, str(exc)) from None
    by_path = {lib.path: lib for lib in current}
    for order, entry in enumerate(plan["libraries"]):
        lib = by_path.get(str(entry["path"]))
        if lib is None:
            db.add(Library(name=entry["name"], path=str(entry["path"]), kind=entry["kind"], sort_order=order,
                           mode=entry["mode"]))
        else:
            lib.name, lib.kind, lib.sort_order, lib.enabled = entry["name"], entry["kind"], order, True
            lib.mode = entry["mode"]
    dump = next((lib for lib in current if lib.is_dump), None)
    if plan["dump"] is None:  # no managed library: no Dump (nothing could be filed from it)
        if dump is not None:
            db.delete(dump)
    elif dump is None:
        db.add(Library(name="Dump", path=str(plan["dump"]), kind="comic", is_dump=True, sort_order=99))
    else:
        dump.path = str(plan["dump"])
    db.flush()
    # the trash folder is checked by plan_libraries / make_folders (overlaps, same disk, made) and stored below
    settings: dict = {"allow_registration": body.allow_registration,
                      "auto_ai_language": body.language, "default_palette": body.palette}
    for key in SOURCE_FLAGS:
        if key in body.sources:
            settings[key] = body.sources[key]
    for key, name in (("comicvine_key", "comicvine_api_key"), ("google_books_key", "google_books_api_key")):
        if str(body.sources.get(key) or "").strip():  # empty: the RC_* key (or none) stays
            settings[name] = str(body.sources[key]).strip()
    if "force_polling" in body.watch:
        if not isinstance(body.watch["force_polling"], bool):
            raise HTTPException(400, "watch_force_polling: true or false is required")
        settings["watch_force_polling"] = body.watch["force_polling"]
    if body.watch.get("poll_seconds") is not None:
        settings["watch_poll_seconds"] = body.watch["poll_seconds"]
    if body.ai_providers:
        settings["ai_providers"] = body.ai_providers
    elif not settings_store.get_setting(db, "ai_providers"):
        # "No AI for now": the automatic AI work is switched off too, so Admin -> Settings shows a named choice
        # ("Off" / "ISBN lookup only") instead of switches that wait for a provider; a preset turns it on later
        settings.update(auto_ai_fill=False, auto_ai_publishers=False, auto_ai_run_check=False, ai_kind_vote="off")
    if body.ai_providers or settings_store.get_setting(db, "ai_providers"):
        # the AI screen's own questions: what a Dump file is (checked by the panel's save below), and whether the AI
        # fills the empty fields of new items without asking (not answered: the default, on)
        settings.update({k: body.sources[k] for k in ("ai_kind_vote", "auto_ai_fill") if k in body.sources})
    settings.update(extras["settings"])
    if article_fetch is not None:
        settings["article_fetch"] = article_fetch
    settings.update(watch_settings)
    # the panel's checks (400 on a bad value, the session then rolled back), stored without a commit
    before = admin.save_settings(settings, db, request)
    if extras["smtp"] is not None:
        from ..services import send_reader

        settings_store.set_setting(db, send_reader.SETTING, extras["smtp"])
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    settings_store.set_setting(db, "_startup_passes_done", done + [k for k in svc.FRESH_INSTALL_PASSES if k not in done])
    if not body.scan_now:
        settings_store.set_setting(db, jobs.SCAN_TONIGHT, datetime.now().isoformat())
    # the install language (names on disk, book-tag vocabulary) is the wizard's language, stored once
    language = install_language.store_once(db, body.language)
    if not settings_store.is_stored(db, "book_types"):
        # the shipped types of that language, stored now: a later version's shipped list never changes the types
        # of an install (its books carry these names); a restored or older database keeps its own list
        settings_store.set_setting(db, "book_types", settings_store.default_book_types(language))
    if body.tour:
        # the tour starts once this administrator opens the app (/auth/status), on any address (also after the
        # move to HTTPS); tied to this Finish, so an install set up earlier never gets it
        settings_store.set_setting(db, setup_state.TOUR_PENDING, user.id)
    setup_state.finish(db)
    # the disk last: folders (taken away again by setup_finish on any failure from here on) and the cache disks
    try:
        svc.make_folders(plan, created)
        in_use = {kind: svc.apply_disk(db, kind, disk, created) for kind, disk in disks.items()}
    except svc.SetupError as exc:
        raise HTTPException(400, str(exc)) from None
    settings_store.set_setting(db, "trash_path", str(plan["trash"]))
    db.commit()  # libraries, settings and the end of the setup together
    created.clear()  # committed: the folders stay
    for kind, value in in_use.items():
        svc.use_disk(kind, value)
    admin.after_settings_saved(db, settings, before)  # while still pending in memory: nothing queued, as before
    install_language.set_current(language)
    setup_state.set_pending(False)
    forget_dirs()
    watcher.restart()
    job_id = jobs.enqueue("scan", by_owner=True) if body.scan_now else None
    # after the end of the setup (the scan of the copies can be queued now); a disk problem is reported, not raised:
    # the setup itself is done
    samples = _install_samples(db) if body.samples else None
    https = _apply_https(body.https, request)
    return {"done": True, "scan": "now" if body.scan_now else "tonight", "job_id": job_id, "https": https,
            "samples": samples}


def _with_watch_later(body: FinishIn, libraries: list) -> tuple[list, dict]:
    """The libraries with the Watch later library when its experimental question was answered yes (never from the list
    of kinds), and the settings that answer stores."""
    from ..models import KIND_WATCH
    from ..services import watch_later

    libraries = [e for e in libraries if not (isinstance(e, dict) and e.get("kind") == KIND_WATCH)]
    answer = body.watch_later
    if answer is None:
        return libraries, {}
    if not isinstance(answer, dict) or not isinstance(answer.get("enabled"), bool):
        raise HTTPException(400, "watch_later: enabled true or false is required")
    if not answer["enabled"]:
        return libraries, {}
    style = answer.get("style", watch_later.STYLES[0])
    if style not in watch_later.STYLES:
        raise HTTPException(400, "watch_later: style " + " or ".join(watch_later.STYLES))
    path = str(answer.get("path") or "").strip() or svc.prefills()["watch_later_path"]
    libraries.append({"kind": KIND_WATCH, "name": watch_later.DEFAULT_NAME, "path": path, "enabled": True,
                      "mode": "managed", "language": body.language})
    return libraries, {"watch_later_download": True, "watch_later_style": style}


def _with_articles(body: FinishIn) -> tuple[list, bool | None]:
    """The libraries to make, with the Articles library when the Articles question was answered yes (never from the
    list of kinds: it is asked on its own), and the answer for ``article_fetch`` (None: not asked)."""
    from ..models import KIND_ARTICLE

    libraries = [e for e in body.libraries if not (isinstance(e, dict) and e.get("kind") == KIND_ARTICLE)]
    answer = body.articles
    if answer is None:
        return libraries, None
    if not isinstance(answer, dict) or not isinstance(answer.get("enabled"), bool):
        raise HTTPException(400, "articles: enabled true or false is required")
    if not answer["enabled"]:
        return libraries, None
    fetch = answer.get("fetch", True)
    if not isinstance(fetch, bool):
        raise HTTPException(400, "articles: fetch true or false is required")
    path = str(answer.get("path") or "").strip() or svc.prefills()["articles_path"]
    libraries.append({"kind": KIND_ARTICLE, "name": "Articles", "path": path, "enabled": True,
                      "mode": "managed", "language": body.language})
    return libraries, fetch


def _install_samples(db: Session) -> dict:
    """``samples.install``; an unexpected failure is logged and reported like a disk problem (the setup is done)."""
    import logging

    try:
        return svc_samples.install(db)
    except Exception as exc:  # noqa: BLE001 - the Finish succeeded; the wizard shows the reason
        logging.getLogger(__name__).warning("Setup: the sample items could not be added (%s)", exc)
        return {"added": [], "present": [], "skipped": [], "job_id": None,
                "errors": [{"title": "", "kind": "", "folder": "", "error": str(exc)[:200]}]}


def _checked_extras(body: FinishIn, db: Session, request: Request | None = None) -> dict:
    """The external web search and the Extras, checked like the admin panel checks them; returns the
    settings to save ({"settings": {...}, "smtp": dict | None}). HTTPException(400) on a bad value. Also the palette, the watch values and the AI providers, so all of them are refused before anything is
    made, and "behind an HTTPS proxy" only over HTTPS (``admin.check_cookie_secure_switch``)."""
    from ..services import send_reader, web_search_external
    from .admin import check_cookie_secure_switch, check_ocr_langs

    if body.palette not in settings_store.PALETTES:
        raise HTTPException(400, "default_palette: paper, graphite, sage or dusk")
    if body.watch.get("poll_seconds") is not None:
        try:
            int(body.watch["poll_seconds"])
        except (TypeError, ValueError):
            raise HTTPException(400, "watch_poll_seconds: a number is required") from None
    if "force_polling" in body.watch and not isinstance(body.watch["force_polling"], bool):
        raise HTTPException(400, "watch_force_polling: true or false is required")
    if body.ai_providers:
        try:
            settings_store.checked_ai_providers(db, body.ai_providers)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    out: dict = {}
    if body.web_search is not None:
        try:
            out["web_search_external"] = web_search_external.merged(body.web_search, web_search_external.config(db))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    if body.https is not None:
        if body.https not in HTTPS_CHOICES:
            raise HTTPException(400, "https: off, self_signed or proxy")
        out["cookie_secure"] = body.https == "proxy"
        check_cookie_secure_switch(db, out["cookie_secure"], request)
    if body.backups is not None:
        for key in ("auto_backup_days", "backup_keep"):
            if key in body.backups:
                value = body.backups[key]
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3650:
                    raise HTTPException(400, f"{key}: a whole number from 0")
                out[key] = value
    if body.ocr_langs is not None:
        out["ocr_langs"] = check_ocr_langs(body.ocr_langs)
    smtp = None
    if body.smtp is not None:
        try:
            smtp = send_reader.checked_smtp(send_reader.smtp_settings(db), body.smtp)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    return {"settings": out, "smtp": smtp}


def _apply_https(choice: str | None, request: Request) -> dict | None:
    """"the app's own certificate": a self-signed certificate for the address the wizard was opened with
    (and localhost), HTTPS switched on; under ``app.serve`` the app restarts on the HTTPS port a second after the
    answer. Returns {restarting, url} or None. A certificate that cannot be made leaves HTTPS off (logged)."""
    import logging

    from .. import tls
    from .admin import _address

    if choice != "self_signed":
        return None
    host = request.url.hostname or "localhost"
    names = list(dict.fromkeys(n if n.isascii() else n.encode("idna").decode("ascii") for n in (host, "localhost")))
    try:
        cert, key = tls.self_signed(names)
        tls.store(cert, key)
    except (ValueError, tls.CertificateError) as exc:
        logging.getLogger(__name__).warning("Setup: the self-signed certificate could not be made (%s); HTTPS stays off",
                                            exc)
        return {"restarting": False, "url": _address(request, False), "error": str(exc)[:200]}
    tls.set_enabled(True)
    restarting = tls.supervised()
    if restarting:
        tls.request_restart()
    return {"restarting": restarting, "url": _address(request, True)}
