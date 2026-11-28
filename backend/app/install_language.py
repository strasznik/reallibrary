"""The install language: the one language an instance uses for the names it writes on disk (the folders of the
user's own notes and files, ``services/own_files.py``) and for the AI's vocabulary of book tags
(``services/book_tags.py``).

It is chosen once and never changes, so an install never mixes two sets of folder names or two tag vocabularies:

* a fresh install stores the setup wizard's language answer at Finish (``store_once``);
* an install that existed before this setting (set up, no stored value, the one-time pass not done yet) gets
  ``LEGACY`` stored at its first start (``resolve``): the folder names and tag rules it had were the Polish ones;
* an install without a stored value otherwise (the wizard still pending, or a database made by code and tests)
  uses ``DEFAULT`` without storing it.

The app's descriptions language (``auto_ai_language``) is a separate setting the admin can change at any time; it
starts from the same wizard answer. The value is kept in memory too (set at start and by the wizard's Finish), so
path code reads it without a database session.
"""

from __future__ import annotations

SETTING = "install_language"
LANGUAGES = ("en", "pl")
DEFAULT = "en"
LEGACY = "pl"  # installs set up before the install language existed used the Polish names
PASS = "install_language_kept"  # in _startup_passes_done; services/setup.FRESH_INSTALL_PASSES marks it done

_current = DEFAULT


def current() -> str:
    """The install language in effect (memory)."""
    return _current


def set_current(value: str) -> None:
    global _current
    _current = value if value in LANGUAGES else DEFAULT


def _valid(value) -> str | None:
    return value if isinstance(value, str) and value in LANGUAGES else None


def resolve(db, pending: bool) -> str:
    """At start, right after ``setup_state.resolve``: reads the stored language; an install that is set up, has none
    stored and has not run the pass yet gets ``LEGACY`` stored once. Marks the pass done on a set-up install, keeps
    the value in memory and returns it. A stored value is never changed."""
    from . import settings_store

    done = settings_store.get_setting(db, "_startup_passes_done") or []
    stored = _valid(settings_store.get_setting(db, SETTING)) if settings_store.is_stored(db, SETTING) else None
    if stored is None and not pending and PASS not in done:
        stored = LEGACY
        settings_store.set_setting(db, SETTING, stored)
    if not pending and PASS not in done:
        settings_store.set_setting(db, "_startup_passes_done", [*done, PASS])
    set_current(stored or DEFAULT)
    return current()


def store_once(db, language: str) -> str:
    """The setup wizard's Finish: stores ``language`` unless a value is stored already (a restored or older
    database keeps its own). Returns the value in effect; the caller commits, then calls ``set_current``."""
    from . import settings_store

    if settings_store.is_stored(db, SETTING) and (value := _valid(settings_store.get_setting(db, SETTING))):
        return value
    value = _valid(language) or DEFAULT
    settings_store.set_setting(db, SETTING, value)
    return value
