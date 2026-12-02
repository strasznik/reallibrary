"""Saved articles: an optional library kind (rows of ``articles``, never ``comics``), a read-later section for web pages.

ONE FOLDER = ONE ARTICLE, inside the Articles library: ``<library>/<year>/<YYYY-MM-DD> <title>/`` holding

* ``article.md`` - the readable text as Markdown (YAML front matter: title, source, saved, published, site), its
  pictures stored locally and linked as ``images/<name>``, the page's links kept;
* ``images/`` - the pictures (numbered in their order on the page, one copy per content);
* ``article.json`` - the record the database is rebuilt from (address, dates, where each picture came from);
* the original: ``original.mhtml`` (a page saved from its address or by the bookmarklet), or the file the user
  dropped into the inbox, under its own name (moved here, never renamed or rewritten);
* ``My notes/`` - the users' note (services/own_files.py), when there is one.

Three ways in: a Markdown or MHTML file dropped into the library's inbox folder (``Inbox`` / ``Do zapisania``; the
watcher notices it, ``article_import`` files it), the address field on the Articles page, and the bookmarklet (its
popup sends the page the browser shows). The last two are a deliberate exception to "no content downloads": the
server fetches the one page and its pictures (services/net_fetch.py) only when a user saves it, never follows a
link, never fetches again, and the setting ``article_fetch`` switches every outgoing request off.

An Articles library is always managed (the app writes every article into it): the in-place mode is refused.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_ARTICLE, LIBRARY_IN_PLACE, Library

log = logging.getLogger(__name__)

LIBRARY_FOLDERS = ("articles", "article", "artykuly", "artykuły")  # folder names that already mean this kind
DEFAULT_FOLDER = "Articles"
# the inbox inside the library: files dropped there are saved as articles. The name follows the install language;
# both are recognized (any case)
INBOX_NAMES = {"en": "Inbox", "pl": "Do zapisania"}
INBOX_FOLDERS = frozenset(n.lower() for n in INBOX_NAMES.values())
IN_PLACE_REFUSED = "An Articles library is always managed: the app writes every article it saves into it"
ONE_LIBRARY = "There is an Articles library already"


def inbox_name(language: str | None = None) -> str:
    if language is None:
        from ..install_language import current

        language = current()
    return INBOX_NAMES.get(language or "en", INBOX_NAMES["en"])


def inbox_of(library_path: str | Path, language: str | None = None) -> Path:
    """The library's inbox folder: one that exists under either name (any case), else the one of ``language`` (default:
    the install language)."""
    root = Path(library_path)
    try:
        for entry in sorted(root.iterdir()):
            if entry.name.lower() in INBOX_FOLDERS and entry.is_dir() and not entry.is_symlink():
                return entry
    except OSError:
        pass
    return root / inbox_name(language)


def article_library(db: Session) -> Library | None:
    """The Articles library new articles go to: the first switched-on one."""
    return db.scalar(select(Library).where(Library.kind == KIND_ARTICLE, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE, Library.enabled.is_(True))
                     .order_by(Library.sort_order, Library.id))


def has_library(db: Session) -> bool:
    return db.scalar(select(Library.id).where(Library.kind == KIND_ARTICLE).limit(1)) is not None
