"""Health checks for the admin "Diagnostics" tab. Only metadata calls (statvfs,
is_dir) touch the library disks — no file contents are read."""

import shutil
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import settings_store, watcher
from ..config import get_config
from ..models import Comic, Job, Library, TrashItem, utcnow
from . import library_disk, scan_place
from .collected import tesseract_available
from .comicvine import budget_counts, hourly_total, key_rejected, pause_reason, paused_until, window_total

GB = 1024**3
LANE_TITLES = {"main": "Job lane: main", "fast": "Job lane: fast", "ai": "Job lane: AI", "media": "Job lane: subtitles"}


def _check(key: str, status: str, title: str, detail: str = "", **extra) -> dict:
    return {"key": key, "status": status, "title": title, "detail": detail, **extra}


def _space(path: Path) -> tuple[int, int] | None:
    try:
        usage = shutil.disk_usage(path)
        return usage.free, usage.total
    except OSError:
        return None


def _space_status(free: int, total: int, warn_gb: float, error_gb: float) -> str:
    if free < error_gb * GB:
        return "error"
    if free < warn_gb * GB or (total and free / total < 0.05):
        return "warning"
    return "ok"


def run_checks(db: Session) -> list[dict]:
    cfg = get_config()
    s = settings_store.all_settings(db)
    checks: list[dict] = []

    space = _space(cfg.data_dir)
    if space:
        free, total = space
        checks.append(_check("data_space", _space_status(free, total, 5, 1), "Free space for data",
                             str(cfg.data_dir), free=free, total=total))
    if cfg.reader_fallback:
        checks.append(_check("reader_cache", "warning", "Reader cache disk is missing",
                             f"{cfg.reader_cache_preferred} is not available: comics are extracted into {cfg.cache_dir} "
                             "meanwhile, which can be slower unless that is an SSD"))
    elif cfg.reader_cache_preferred and cfg.reader_cache_preferred != cfg.cache_dir:  # chosen in Admin or env
        reader_space = _space(cfg.reader_cache_preferred)
        if reader_space:
            free, total = reader_space
            checks.append(_check("reader_space", _space_status(free, total, 5, 1), "Free space for the reader cache",
                                 str(cfg.reader_cache_preferred), free=free, total=total))
    if cfg.thumbs_fallback:
        checks.append(_check("thumbs", "warning", "Thumbnails disk is missing",
                             f"{cfg.thumbs_preferred} is not available: covers and page previews show again when it "
                             f"returns (they are not rebuilt meanwhile); covers of new comics go to {cfg.cache_dir}"))
    elif cfg.thumbs_preferred and cfg.thumbs_preferred != cfg.cache_dir:
        thumbs_space = _space(cfg.thumbs_preferred)
        if thumbs_space:
            free, total = thumbs_space
            checks.append(_check("thumbs_space", _space_status(free, total, 5, 1), "Free space for thumbnails",
                                 str(cfg.thumbs_preferred), free=free, total=total))

    seen_devices: set[int] = set()
    for lib in db.scalars(select(Library).order_by(Library.is_dump, Library.sort_order)):
        path = Path(lib.path)
        disk = library_disk.state(db, lib)
        if disk == library_disk.AWAY:
            checks.append(_check(f"lib_{lib.id}", "error", "Library disk is not there", f"{lib.name}: {lib.path}",
                                 note=library_disk.AWAY_NOTE))
        elif not path.is_dir():
            checks.append(_check(f"lib_{lib.id}", "error", "Library folder is missing", f"{lib.name}: {lib.path}"))
        elif disk == library_disk.NO_FILES:
            checks.append(_check(f"lib_{lib.id}", "error", "Library folder looks unmounted", f"{lib.name}: {lib.path}",
                                 note=library_disk.NO_FILES_NOTE))
        if not path.is_dir():
            continue
        try:
            device = path.stat().st_dev
        except OSError:
            device = None
        if device is not None and device not in seen_devices:
            seen_devices.add(device)
            space = _space(path)
            if space:
                free, total = space
                checks.append(_check(f"lib_space_{lib.id}", _space_status(free, total, 20, 2),
                                     "Free space on the library disk", f"{lib.name}: {lib.path}", free=free,
                                     total=total))

    days = int(s.get("auto_backup_days") or 0)
    last = s.get("last_backup_at")
    if not last:
        checks.append(_check("backup", "warning", "No backup yet", "Admin → System → Backups → Back up now"))
    else:
        age = datetime.now() - datetime.fromisoformat(last)
        limit = timedelta(days=max(days, 7) * 2)
        checks.append(_check("backup", "warning" if age > limit else "ok", "Last backup",
                             f"{age.days} d ago", age_days=age.days))

    if place := scan_place.stuck(db):
        checks.append(_check("scan_stuck", "error", "A scan ended the server twice at the same place",
                             place["at"] or place["library"], library_id=place["library_id"],
                             note="Automatic scans leave this library out. Move the file out of the library or give "
                                  "the server more memory, then use “Scan for changes”."))

    w = watcher.status()
    if w["state"] == "error":
        checks.append(_check("watcher", "error", "Folder watching failed", w.get("error") or ""))
    elif w["state"] == "disabled":
        checks.append(_check("watcher", "info", "Folder watching is off", "Use “Scan for changes”"))
    else:
        checks.append(_check("watcher", "ok", "Folder watching", w.get("mode") or w["state"]))

    if s.get("comicvine_api_key"):
        # 0.45: the app's own budgets over all resources, counted from the same request times the budget uses
        used, ten = budget_counts()
        total, per_window = hourly_total(), window_total()
        checks.append(_check("comicvine", "warning" if used >= total else "ok", "ComicVine requests in the last hour",
                             f"{used} / {total}", used=used))
        checks.append(_check("comicvine_window", "warning" if ten >= per_window else "ok",
                             "ComicVine requests in the last 10 minutes", f"{ten} / {per_window}", used=ten))
        until = paused_until()
        if key_rejected(s.get("comicvine_api_key")):  # 0.45: nothing is sent with this key until it is saved again
            checks.append(_check("comicvine_key", "error", "ComicVine rejected the API key",
                                 "No ComicVine request until the key is changed or saved again in Admin → Metadata and AI"))
        elif until and pause_reason() == "blocked":  # 0.45: a ban (HTTP 403 "API Key Blocked")
            checks.append(_check("comicvine_pause", "error", "ComicVine paused (key blocked by ComicVine for heavy use)",
                                 "Stopped jobs continue by themselves after the pause", at=until))
        elif until or s.get("_cv_deferred"):
            checks.append(_check("comicvine_pause", "warning", "ComicVine paused (rate limit)",
                                 "Stopped jobs continue by themselves after the pause",
                                 at=until or max(float(i.get("after") or 0) for i in s["_cv_deferred"])))
    else:
        checks.append(_check("comicvine", "info", "No ComicVine API key", "Admin → Metadata and AI"))

    error = s.get("_chatgpt_error")
    chatgpt_on = settings_store.has_chatgpt(db)  # a switched-off ChatGPT provider is not checked
    if error and chatgpt_on:  # kept until a refresh or a new sign-in succeeds (services/chatgpt.py)
        checks.append(_check("chatgpt", "warning", "The ChatGPT session stopped working", error.get("message") or "",
                             at=error.get("at")))
    elif chatgpt_on and not s.get("_chatgpt_refresh_token"):
        checks.append(_check("chatgpt", "info", "ChatGPT is not connected", "Admin → Metadata and AI"))

    from . import isbn_lookup

    for src in isbn_lookup.source_states(db):  # 0.90: a paused ISBN catalogue and the items waiting for it
        if src["state"] == "paused":
            checks.append(_check(f"isbn_source:{src['source']}", "info", "ISBN catalogue paused",
                                 f"{src['label']}: {src['waiting']} item(s) wait", at=src["paused_until"], **src))

    from . import service_alerts

    for alert in service_alerts.active():  # the admins' banner, one row per service with a problem
        # 0.90: a blip that is not on the banner (``banner``) is a note, not a warning
        status = "warning" if alert["state"] == "failing" and alert.get("banner") else "info"
        checks.append(_check(f"service_alert:{alert['id']}", status, "External service problem",
                             f"{alert['label']}: {alert['message']}", at=alert["last_at"], alert=alert))

    if s.get("ocr_enabled") and not tesseract_available():
        checks.append(_check("ocr", "warning", "OCR is on but tesseract is missing", ""))
    from . import archive

    if archive.BSDTAR and not archive.UNRAR:  # 0.53: solid RAR4 and non-UTF-8 names need unrar
        checks.append(_check("rar_fallback", "warning", "unrar is missing: some CBR files cannot be read",
                             "solid RAR4 archives and member names that are not UTF-8: Debian non-free package unrar"))
    if not archive.BSDTAR and not archive.UNRAR:  # 0.39: CBR/RAR files cannot be read at all
        checks.append(_check("rar_tool", "warning", "No RAR extractor installed: CBR files cannot be read",
                             "bsdtar (libarchive-tools) or unrar"))

    broken = db.scalar(select(func.count(Comic.id)).where(Comic.error.is_not(None), Comic.missing.is_(False))) or 0
    checks.append(_check("broken", "warning" if broken else "ok", "Files that cannot be read", str(broken), count=broken))
    missing = db.scalar(select(func.count(Comic.id)).where(Comic.missing.is_(True), Comic.trashed.is_(False))) or 0
    checks.append(_check("missing", "warning" if missing else "ok", "Files missing from disk", str(missing),
                         count=missing))

    stuck = db.scalar(select(func.count(Job.id)).where(Job.status == "running",
                                                       Job.started_at < utcnow() - timedelta(hours=2))) or 0
    failed = db.scalar(select(func.count(Job.id)).where(Job.status == "failed",
                                                        Job.finished_at > utcnow() - timedelta(days=1))) or 0
    # 0.90: jobs that stopped early (a service could not be asked, or someone stopped them): a note, not a warning
    stopped = db.scalar(select(func.count(Job.id)).where(Job.status == "stopped",
                                                         Job.finished_at > utcnow() - timedelta(days=1))) or 0
    # 0.46: the numbers ride along, the page words them in the user's language
    checks.append(_check("jobs", "warning" if stuck or failed else "ok", "Background jobs",
                         f"{stuck} running > 2 h, {failed} failed, {stopped} stopped in the last 24 h", stuck=stuck,
                         failed=failed, stopped=stopped))

    from ..jobs import STALL_S, lane_status

    for lane in lane_status():  # 0.45: the heartbeat of each job lane
        if not lane["started"]:
            status = "info"  # not started in this process (a command-line run)
        elif not lane["alive"]:
            status = "error"
        else:
            status = "warning" if lane["stalled"] else "ok"
        detail = f"job #{lane['job_id']} ({lane['job_type']})" if lane["job_id"] is not None else "idle"
        checks.append(_check(f"lane_{lane['lane']}", status, LANE_TITLES[lane["lane"]], detail, **lane,
                             stall_s=STALL_S))

    from .replace import LEFTOVERS

    leftovers = [p for p in (s.get(LEFTOVERS) or []) if Path(p).exists()]  # a few paths at most: one stat each
    if leftovers:
        checks.append(_check("leftovers", "warning", "Leftover files to review", " · ".join(leftovers),
                             count=len(leftovers)))

    from . import fill_after_ban

    after_ban = fill_after_ban.status(db)  # 0.46: AI + web search for the comics filled while ComicVine was blocked
    if after_ban["count"]:
        checks.append(_check("fill_after_ban", "info",
                             "Comics filled AI-alone while ComicVine was unavailable, waiting for a web check",
                             str(after_ban["count"]), **after_ban))

    from . import cv_pending

    waiting_cv = cv_pending.status(db)  # 0.46: comics the AI fill left open for ComicVine (ai_fill's cv_pending)
    if waiting_cv["count"]:
        checks.append(_check("cv_pending", "info", "Comics waiting for ComicVine (the AI left fields open)",
                             waiting_cv["reason"] or "", count=waiting_cv["count"], job=waiting_cv["job"]))

    trash_size = db.scalar(select(func.coalesce(func.sum(TrashItem.file_size), 0))) or 0
    db_size = sum(p.stat().st_size for p in (cfg.db_path, cfg.db_path.with_name(cfg.db_path.name + "-wal"))
                  if p.exists())
    checks.append(_check("sizes", "info", "Database / trash", "", db_size=db_size, trash_size=trash_size))
    return checks
