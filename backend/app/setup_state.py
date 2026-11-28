"""First-run setup (the setup wizard, ``api/setup.py``): whether it is still pending.

A fresh install (an empty database: no users, no libraries) starts with the setting ``_setup_done`` stored as false:
``main.bootstrap`` then creates no default libraries and no folders, and the job queue and the scheduler start
nothing (no scan, no ISBN lookups, no audiobook covers, no ComicVine, no AI) until the wizard's Finish stores true.
An install made before the wizard existed has no such row: it is marked done at its first start when it has users
or libraries, so it behaves exactly as before. The flag is kept in memory too, so ``jobs.enqueue`` and the scheduler
check it without a database read.
"""

from sqlalchemy import func, select

SETTING = "_setup_done"
# the administrator (user id) who chose the in-app tour at the wizard's Finish; cleared when the tour ends or is
# skipped (``api/auth.py``). Only a Finish stores it: an install set up before never starts the tour by itself
TOUR_PENDING = "_tour_pending"
_pending = False


def pending() -> bool:
    """The wizard has not finished yet (memory; set by ``resolve`` at start and by the wizard's Finish)."""
    return _pending


def set_pending(value: bool) -> None:
    global _pending
    _pending = bool(value)


def resolve(db) -> bool:
    """At start: reads (or, on the first start of this version, decides and stores) whether setup is pending.
    Returns it and keeps it in memory."""
    from . import settings_store
    from .models import Library, User

    if settings_store.is_stored(db, SETTING):
        done = settings_store.get_setting(db, SETTING) is True
    else:
        has_users = (db.scalar(select(func.count(User.id))) or 0) > 0
        has_libraries = db.scalar(select(Library.id).limit(1)) is not None
        done = has_users or has_libraries  # an existing install: as it was; an empty database: the wizard
        settings_store.set_setting(db, SETTING, done)
    set_pending(not done)
    return not done


def finish(db) -> None:
    """The wizard's Finish: stored only (the caller commits). The memory flag follows with
    ``set_pending(False)`` after the commit succeeded, so a failed commit cannot leave memory "done" and the
    database "pending"."""
    from . import settings_store

    settings_store.set_setting(db, SETTING, True)
