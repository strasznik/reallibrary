""""What's new": after an update each user sees, once, what the versions since their last visit added, in their own
UI language (``GET /api/auth/whats-new``, ``POST /api/auth/whats-new/seen``; the frontend's ``WhatsNew`` dialog).

``User.last_seen_version`` is the version whose notes the user has seen. A new account gets the running version, and
an account without one (made before this existed, on a database the migration could not fill) gets it silently on its
first page: a fresh install or a new user never sees the dialog. The migration that adds the column gives the
accounts of an updated install the release before the running one, so the first version with this feature shows its
own notes once.

Versions are labels: "newer" means "above it in HISTORY.md" (``history.release_order``), never a comparison of
numbers. Unreleased is never shown (it is not a version anyone runs). The text is read from the files shipped in the
image (parsed once): no disk access per request.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..config import APP_VERSION
from ..models import User
from . import history


def previous_release(running: str | None = None) -> str | None:
    """The release just before ``running`` (default: this version) in HISTORY.md, or None."""
    order = history.release_order()
    running = running or APP_VERSION
    if running not in order:
        return None
    i = order.index(running)
    return order[i + 1] if i + 1 < len(order) else None


def versions_since(seen: str | None, running: str | None = None) -> list[str]:
    """The released versions newer than ``seen`` up to ``running``, newest first. Nothing when ``seen`` is unknown
    (None), the same or newer (a downgrade); only the running one when ``seen`` is a label HISTORY.md does not have;
    nothing when the running version is not in HISTORY.md (a build of unreleased work under an older label)."""
    running = running or APP_VERSION
    order = history.release_order()
    if not seen or seen == running or running not in order:
        return []
    if seen not in order:
        return [running]
    start, end = order.index(running), order.index(seen)
    return order[start:end] if start < end else []


def _with_entries(labels: list[str]) -> list[dict]:
    by_label = {v["version"]: v for v in history.version_history()}
    return [by_label[label] for label in labels if label in by_label]


def pending(db: Session, user: User) -> bool:
    """Does this user get the dialog now? An account without a seen version gets the running one, silently."""
    seen = getattr(user, "last_seen_version", None)  # a stand-in user of a caller (tests) may not have it
    if seen is None:
        if isinstance(user, User):
            user.last_seen_version = APP_VERSION
            db.commit()
        return False
    return bool(_with_entries(versions_since(seen)))


def content(user: User, lang: str) -> dict:
    """The dialog's text: the versions since the user's last seen one (newest first), or, when there is nothing new
    (opened again from the footer), the running version's notes. Polish from HISTORY.pl.md where it has the line."""
    labels = versions_since(user.last_seen_version)
    shown = _with_entries(labels)
    is_new = bool(shown)
    if not shown:
        shown = _with_entries([APP_VERSION])
    return {
        "current": APP_VERSION,
        "last_seen": user.last_seen_version,
        "pending": is_new,
        "versions": history.localized(shown, "pl" if lang == "pl" else "en"),
    }


def mark_seen(db: Session, user: User) -> None:
    """OK (or closing the dialog): the running version's notes are seen. A newer seen version (after a downgrade)
    is kept, so going back up shows nothing twice."""
    order = history.release_order()
    seen = user.last_seen_version
    if seen in order and APP_VERSION in order and order.index(seen) < order.index(APP_VERSION):
        return
    user.last_seen_version = APP_VERSION
    db.commit()
