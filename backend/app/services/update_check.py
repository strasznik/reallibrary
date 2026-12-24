"""1.3: "A new version is available": once a day the app asks GitHub for the version tags of its own repository
and shows a newer version, with a link to its release notes, to the admins (a notice above every page and Admin ->
Updates). On by default; the setting ``update_check`` turns it off.

This is the one call the app makes on its own without a feature the user switched on (a deliberate exception to "no
telemetry", recorded in CLAUDE.md, docs/DEVELOPMENT.md and the README's privacy table). It sends nothing about the
install: one anonymous GET of the public tags API with a fixed User-Agent (no version, no id, no cookie), at most
once a day, from the scheduler only (never on a page request, never while the setup wizard is pending). No network,
a timeout, a rate limit or an unexpected answer is logged at INFO and tried again the next day, some hours later (GitHub's
hourly limit is per address: another program behind it may use it up at the same hour every day): no error banner, no
``service_alerts`` episode (the check is a courtesy, not a service the user set up).

Versions are labels "1.N" with N a counter (1.9 < 1.10): compared by the counter as a whole number, never as text or a
decimal. Every version is a git tag "v1.N"; the tags are asked, not ``releases/latest``, which answers 404 as long as a
repository has tags but no GitHub Release. Pages read only the stored result (setting ``_update_available``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from .. import settings_store
from ..config import APP_VERSION, REPO_URL

log = logging.getLogger(__name__)

SETTING = "update_check"  # on (default): the daily check runs
STATE = "_update_available"  # {"version", "url", "checked_at"} of the last answer ("version" None: none newer; "no_answer")
EVERY = timedelta(hours=24)
AFTER_NO_ANSWER = EVERY + timedelta(hours=5)
TIMEOUT = 10.0
USER_AGENT = "RealLibrary update check"  # fixed: no version, no install id
API = REPO_URL.replace("https://github.com/", "https://api.github.com/repos/", 1) + "/tags?per_page=100"
RELEASES = REPO_URL + "/releases"
_LABEL = re.compile(r"^v?(\d+)\.(\d+)$")

Fetch = Callable[[str], list]


def counter(label: str | None) -> tuple[int, int] | None:
    """"1.10" -> (1, 10), "v1.3" -> (1, 3); anything else (a pre-release name, a draft) -> None."""
    m = _LABEL.match((label or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def newer(latest: str | None, current: str | None = None) -> bool:
    """Is ``latest`` a later release than ``current`` (default: this version)? 1.10 is later than 1.9; an unreadable
    label never is."""
    a, b = counter(latest), counter(current or APP_VERSION)
    return a is not None and b is not None and a > b


def _http_get(url: str) -> list:
    import httpx

    res = httpx.get(url, timeout=TIMEOUT, follow_redirects=True,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    res.raise_for_status()
    return res.json()


FETCH: Fetch = _http_get  # tests replace it (no network in tests)


def _state(db: Session) -> dict:
    value = settings_store.get_setting(db, STATE)
    return value if isinstance(value, dict) else {}


def due(db: Session, now: datetime | None = None) -> bool:
    """The check is on and the last one is a day old (one without an answer: a day and some hours), or there was none."""
    if not settings_store.get_setting(db, SETTING):
        return False
    state = _state(db)
    last = state.get("checked_at")
    now = now or datetime.now(UTC)
    try:
        return last is None or datetime.fromisoformat(last) <= now - (AFTER_NO_ANSWER if state.get("no_answer") else EVERY)
    except (TypeError, ValueError):
        return True


def check(db: Session, fetch: Fetch | None = None, now: datetime | None = None) -> dict | None:
    """Asks for the version tags once and stores the highest one. Returns the stored state, or None when the check
    is off. Never raises for the network or the answer."""
    if not settings_store.get_setting(db, SETTING):
        return None
    now = now or datetime.now(UTC)
    state = {**_state(db), "checked_at": now.isoformat()}
    try:
        data = (fetch or FETCH)(API)
        names = [t.get("name") for t in data if isinstance(t, dict)] if isinstance(data, list) else []
        tags = [name for name in names if isinstance(name, str) and counter(name)]
        if not tags:
            raise ValueError("no version tag in the answer")
        tag = max(tags, key=counter)  # (GitHub promises no order)
        state.update(version=tag.lstrip("v"), url=f"{RELEASES}/tag/{tag}")
        state.pop("no_answer", None)
    except Exception as exc:  # noqa: BLE001 - offline, a timeout, a rate limit, an odd answer: quietly next day
        status = getattr(getattr(exc, "response", None), "status_code", None)
        log.info("Update check: no answer from GitHub (%s); tried again tomorrow",
                 f"HTTP {status}" if status else type(exc).__name__)
        state["no_answer"] = True
    settings_store.set_setting(db, STATE, state)
    db.commit()
    return state


def available(db: Session) -> dict | None:
    """The newer version to show ({"version", "url"}), or None: the check is off, nothing newer, never answered."""
    if not settings_store.get_setting(db, SETTING):
        return None
    state = _state(db)
    if not newer(state.get("version")):
        return None
    return {"version": state["version"], "url": state.get("url") or RELEASES}


def run_if_due() -> None:
    """The scheduler's daily step (jobs._scheduler; never while the setup wizard is pending)."""
    from ..db import session_scope

    with session_scope() as db:
        if not due(db):
            return
        state = check(db)
    if state and newer(state.get("version")):
        log.info("Update check: version %s is available (this is %s)", state["version"], APP_VERSION)


def signature(info: dict | None) -> dict | None:
    """The admins' notice (services/notices.py): hidden until a newer version than the one hidden appears."""
    return {"version": info["version"]} if info else None
