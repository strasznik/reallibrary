"""Folder names on a disk that ignores upper and lower case (exFAT, macOS, Windows, many shares; most of them ignore the
Unicode form of a name too).

"Dc" and "DC" are one folder there, and it has one name. When the folder template asks for another spelling than the
folder has, nothing can be moved from one to the other: the folder itself is spelled anew (``spell_way``), with every
stored path below it. It gets a new spelling only when all files that belong in it ask for the same one
(``agreed``); two publishers "Dc" and "DC" would else take turns at every tidy-up. A name that differs in its Unicode
form only stays as the disk keeps it.
"""

from __future__ import annotations

import logging
import os
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy.orm import Session

from .. import audit
from . import safe_move

log = logging.getLogger(__name__)

PROBES = 20  # files looked at for one that is there, to ask the disk


def composed(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def folded(text: str) -> str:
    """One key for every spelling such a disk takes for one name."""
    return composed(composed(text).casefold())


def ignored_by(paths: Iterable[str]) -> bool:
    """The disk of these files ignores case: asked with the first of them that is there (two or three ``stat``s)."""
    for _n, path in zip(range(PROBES), paths, strict=False):
        if os.path.lexists(path):
            return safe_move.ignores_case(path)
    return False


class Names(set):
    """Paths that are taken; with ``fold`` any spelling of one is."""

    def __init__(self, paths: Iterable[str] = (), *, fold: bool = False):
        super().__init__(folded(p) if fold else p for p in paths)
        self.fold = fold

    def add(self, path: str) -> None:
        super().add(folded(path) if self.fold else path)

    def __contains__(self, path: object) -> bool:
        return super().__contains__(folded(path) if self.fold and isinstance(path, str) else path)


Parts = tuple[str, ...]


def agreed(root: Path, paths: Iterable[str], wanted: Iterable[Parts]) -> dict[Parts, Parts]:
    """{folder the files ask for (its parts below ``root``): that folder as it will be spelled}. Every level by itself:
    the spelling all of them ask for; while they do not agree, or differ from the disk's in the Unicode form only, the
    one the folder has (``paths``: where the library's files are now)."""
    has: dict[Parts, str] = {}
    prefix = str(root).rstrip("/") + "/"
    for path in paths:
        if not path.startswith(prefix):
            continue
        parts = path[len(prefix):].split("/")[:-1]
        for i in range(1, len(parts) + 1):
            has.setdefault(tuple(folded(p) for p in parts[:i]), parts[i - 1])
    folders = set(wanted)
    asked: dict[Parts, set[str]] = {}
    for parts in folders:
        for i in range(1, len(parts) + 1):
            asked.setdefault(tuple(folded(p) for p in parts[:i]), set()).add(parts[i - 1])

    def name(key: Parts) -> str:
        spellings, now = asked[key], has.get(key)
        one = min(spellings)
        if now is not None and (len(spellings) > 1 or composed(now) == composed(one)):
            return now
        return one

    return {parts: tuple(name(tuple(folded(p) for p in parts[:i])) for i in range(1, len(parts) + 1))
            for parts in folders}


def spell_way(db: Session, root: Path, folder: Path, seen: dict[Path, Path]) -> Path:
    """The folders between ``root`` and ``folder`` that are there under another spelling get the one asked for (each
    committed on its own). Returns ``folder`` as it is spelled now: a folder that cannot get the new spelling keeps its
    own. ``seen``: what this run found for the folders before."""
    here = root
    for part in folder.relative_to(root).parts:
        want = here / part
        if want not in seen:
            now = _listed(want)
            same = now is None or composed(now) == composed(part)
            seen[want] = want if now is None or not same and _respell(db, here / now, want) else here / now
        here = seen[want]
    return here


def _listed(want: Path) -> str | None:
    """The name of ``want`` in its folder's listing; None when it is not there."""
    if not want.is_dir():
        return None
    names = os.listdir(want.parent)
    if want.name in names:
        return want.name
    return next((n for n in names if folded(n) == folded(want.name) and safe_move.same_entry(want.parent / n, want)),
                None)


def _respell(db: Session, now: Path, want: Path) -> bool:
    from .library_move import path_clash, rewrite_root
    from .write_guard import guard_tree

    guard_tree(now, "rename a folder")
    problem = path_clash(db, str(now), str(want))
    if problem:
        log.warning("The folder %s keeps its spelling: %s", now, problem)
        return False
    safe_move.respell(now, want)
    try:
        rewrite_root(db, str(now), str(want))
        db.commit()
    except BaseException:
        db.rollback()
        safe_move.respell(want, now)
        raise
    db.expire_all()  # rows in memory still hold the old paths
    audit.record("spell folder", None, want.name, now, want)
    return True
