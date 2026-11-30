"""The notices admins see above every page can be hidden, per account, until there is something new.

Five notices (the frontend's Layout.tsx): the reader cache disk is missing, the thumbnails disk is missing, values
or missing data wait in Admin -> Updates, the AI sign-in does not work, a newer version of the app is released (1.3:
hidden until a still newer one appears). "Hide" stores a *signature* of what the
notice said at that moment (table ``notice_dismissals``, one row per user and notice). The notice stays hidden
while the present signature holds nothing new compared with the stored one:

* a disk notice: the same folder and the same outage (``since``: when the running app first saw the disk missing;
  a disk that returned and went away again is a new outage, a restart of the app too);
* the AI notice: the same problem (``since``: when the sign-in stopped working; a failure after it worked in
  between is a new one) of the same kind (not signed in / the session expired);
* the updates notice: no more values to review than when it was hidden and none newer (the highest proposal id),
  and no update task with more comics to fill in, or newer ones, than then. A count that only shrinks stays hidden,
  and the stored signature follows it down, so growth after that shows the notice again.

When the condition of a notice is gone, its dismissals are forgotten (every user's): the next occurrence shows.
Hiding changes only the notice: the badge next to "Admin panel" and Admin -> Updates show everything.
"""

import json
import logging

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import Comic, NoticeDismissal, Proposal

log = logging.getLogger(__name__)

READER_CACHE, THUMBS, UPDATES, AI_PROBLEM = "reader_cache", "thumbs", "updates", "ai_problem"
NEW_VERSION = "new_version"  # 1.3: a newer release of the app (services/update_check.py)
NOTICES = (READER_CACHE, THUMBS, UPDATES, AI_PROBLEM, NEW_VERSION)


def disk_signature(preferred, since) -> dict:
    return {"path": str(preferred), "since": since}


def ai_signature(problem: dict | None) -> dict | None:
    """``problem``: the stored ChatGPT error, {} when the app is simply not signed in, None when all is well."""
    if problem is None:
        return None
    return {"kind": "error" if problem else "missing", "since": problem.get("since") or problem.get("at")}


def updates_signature(proposals_n: int, newest_proposal: int, tasks: list[dict]) -> dict | None:
    """``tasks``: ``upgrades.report``. Only what the notice counts: tasks with work that were not dismissed in
    Admin -> Updates, and the values waiting for review."""
    work = {t["key"]: [t["count"], t.get("newest", 0)] for t in tasks if t["count"] and not t["dismissed"]}
    if not proposals_n and not work:
        return None
    return {"proposals": proposals_n, "newest": newest_proposal if proposals_n else 0, "tasks": work}


def something_new(notice: str, hidden: dict, now: dict) -> bool:
    """Does the notice say more now than when it was hidden?"""
    if notice != UPDATES:
        return hidden != now
    if now.get("proposals", 0) > hidden.get("proposals", 0) or now.get("newest", 0) > hidden.get("newest", 0):
        return True
    before = hidden.get("tasks") or {}
    for key, (count, newest) in (now.get("tasks") or {}).items():
        if key not in before or count > before[key][0] or newest > before[key][1]:
            return True
    return False


def _newest_proposal(db: Session) -> int:
    return db.scalar(select(func.max(Proposal.id)).join(Comic, Comic.id == Proposal.comic_id).where(
        Proposal.status == "pending", Comic.missing.is_(False))) or 0


def signatures(db: Session, *, proposals_n: int, tasks: list[dict], ai_problem: dict | None,
               only: set[str] | None = None) -> dict[str, dict | None]:
    """The present signature of each notice (None: the notice is not shown at all). ``only``: just these notices
    (the proposals query is skipped when nobody asks about the updates notice)."""
    cfg = get_config()
    out: dict[str, dict | None] = {}
    for notice in NOTICES if only is None else only:
        if notice == READER_CACHE:
            out[notice] = (disk_signature(cfg.reader_cache_preferred, cfg.reader_fallback_since)
                           if cfg.reader_fallback else None)
        elif notice == THUMBS:
            out[notice] = disk_signature(cfg.thumbs_preferred, cfg.thumbs_fallback_since) if cfg.thumbs_fallback else None
        elif notice == UPDATES:
            out[notice] = updates_signature(proposals_n, _newest_proposal(db) if proposals_n else 0, tasks)
        elif notice == AI_PROBLEM:
            out[notice] = ai_signature(ai_problem)
        elif notice == NEW_VERSION:
            from .update_check import available, signature

            out[notice] = signature(available(db))
    return out


def hidden(db: Session, user_id: int, **state) -> list[str]:
    """The notices this user hid and that say nothing new since (asked by /auth/status of an admin). Forgets the
    dismissals of notices whose condition is gone and lets a stored signature follow a shrinking count; a failed
    write (a busy database) only postpones that."""
    rows = list(db.scalars(select(NoticeDismissal).where(NoticeDismissal.user_id == user_id)))
    if not rows:
        return []
    now = signatures(db, only={r.notice for r in rows if r.notice in NOTICES}, **state)
    out, gone, changed = [], [], False
    for row in rows:
        present = now.get(row.notice)
        if present is None:
            gone.append(row.notice)
            continue
        try:
            stored = json.loads(row.signature_json)
        except ValueError:
            stored = {}
        if something_new(row.notice, stored, present):
            continue  # shown again; the row stays until the user hides it again or the condition clears
        out.append(row.notice)
        if stored != present:  # the same work, less of it: remember the smaller numbers
            row.signature_json, changed = json.dumps(present, sort_keys=True), True
    if gone or changed:
        try:
            if gone:  # everyone's: the next occurrence is news for every admin
                db.execute(delete(NoticeDismissal).where(NoticeDismissal.notice.in_(gone)))
            db.commit()
        except Exception:  # noqa: BLE001 - never fail /auth/status over housekeeping
            db.rollback()
            log.debug("notice dismissals not updated", exc_info=True)
    return sorted(out)


def hide(db: Session, user_id: int, notice: str, **state) -> bool:
    """Hides the notice for this user as it is right now. False: the notice is not shown (nothing to hide)."""
    present = signatures(db, only={notice}, **state)[notice]
    if present is None:
        return False
    row = db.get(NoticeDismissal, (user_id, notice))
    if row is None:
        row = NoticeDismissal(user_id=user_id, notice=notice)
        db.add(row)
    row.signature_json = json.dumps(present, sort_keys=True)
    db.commit()
    return True
