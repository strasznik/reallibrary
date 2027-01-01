"""Jobs that end the server: not started again for ever.

A job that takes all the memory ends the process at once: its row is still "running" at the next start, where a job of
``jobs.AUTO_RESUME`` starts again - and ends the server again. ``counted`` (the start of the app, for each such job)
counts how often in a row that happened to the same job (its type and parameters). After ``KILLS`` times it is not
queued again by itself: the job is failed with a message, and for ``REST`` seconds the same job asked for by the app
itself is not taken either (``resting``; most of them are asked for again at every start). Somebody's own request or
retry always runs.

What does not count: an orderly stop of the app (``stopping`` leaves a small file, like ``scan_place``: a full database
lock must not keep a stop waiting), and an end of the process after the job got further (what it has left,
``jobs.REST_IDS``, changed). Any end of the job itself forgets it (``ended``). Scans have their own count by place
(``scan_place``)."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .. import settings_store
from ..config import get_config

log = logging.getLogger(__name__)

KILLS = 3  # the server may end for a reason of its own (a power cut) beside a harmless job: one more than for a scan
REST = 24 * 3600
FORGET = 7 * 24 * 3600  # an old count says nothing any more
KILLED = "_jobs_killed"  # setting: {key: {"times", "left", "at"}}
OWN = ("rest_ids", "failed_before", "done_before")  # jobs.REST_IDS ...: where the job is, not which one it is

_known: dict[str, dict] = {}  # the setting as of this start: nothing is read from the database per job
_last = {"in_order": False}  # how the run before this one ended


def _stop_file() -> Path:
    return get_config().data_dir / "stopped-in-order"


def stopping() -> None:
    """An orderly stop of the app begins: a job it cuts off did not end the server."""
    try:
        _stop_file().touch()
    except OSError as exc:  # a full data disk: this stop counts like any other end
        log.debug("Orderly stop not noted: %s", exc)


def load(db: Session) -> None:
    """The start of the app, before ``counted``. The caller commits."""
    stored = settings_store.get_setting(db, KILLED) or {}
    try:
        _stop_file().unlink()
        in_order = True
    except OSError:
        in_order = False
    now = time.time()
    _known.clear()
    if not in_order:
        _known.update({k: v for k, v in stored.items() if now - v["at"] < FORGET})
    if _known != stored:
        settings_store.set_setting(db, KILLED, dict(_known) or None)
    _last["in_order"] = in_order


def key(job_type: str, params: dict) -> str:
    return job_type + " " + json.dumps({k: v for k, v in params.items() if k not in OWN}, sort_keys=True)


def counted(db: Session, job_type: str, params: dict) -> bool:
    """The process ended while this job was running: True when it must not start again by itself. The caller commits."""
    if _last["in_order"]:
        return False
    k, left = key(job_type, params), params.get("rest_ids")
    before = _known.get(k)
    times = before["times"] + 1 if before and before["left"] == left else 1
    _known[k] = {"times": times, "left": left, "at": time.time()}
    settings_store.set_setting(db, KILLED, dict(_known))
    return times >= KILLS


def resting(job_type: str, params: dict) -> bool:
    """The app itself asks for a job that ended the server again and again: not now."""
    if not _known:
        return False
    record = _known.get(key(job_type, params))
    return record is not None and record["times"] >= KILLS and time.time() - record["at"] < REST


def ended(job_type: str, params: dict) -> None:
    """The job came to an end of its own, whatever its result: the server outlived it."""
    from ..db import session_scope

    if not _known or _known.pop(key(job_type, params), None) is None:
        return
    try:
        with session_scope() as db:
            settings_store.set_setting(db, KILLED, dict(_known) or None)
    except OperationalError as exc:  # a busy database: the job's own end must not fail for this
        log.info("The count of a job that ended the server before could not be cleared: %s", exc)
