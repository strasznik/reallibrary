"""Who put a tag on an item: the user or an automatic source (``comic_tags.source``).

Tags (kind "tag") are universes (services/universe_tags.py). An item gets at most ``universe_tags.MAX_AUTO_TAGS`` of
them from automatic sources; the user adds any number. Each comic-tag link records where it came from:

* ``MANUAL``: the user's own: the item editor (every tag of a saved tag list), the bulk editor, a tag page's "add to",
  an accepted tag suggestion, the tags a sidecar lists as the user's. The column's default: a link made by a path that
  does not say otherwise counts as the user's, so it is never trimmed.
* ``AUTO``: added by the app: the universes of the series name (``library.apply_default_tags``), the ComicInfo.xml
  <Tags> mapping (``library.set_tags`` from a file), a book series' universe (``library.tag_series_universe``), the
  additions of "Tidy tags" (``universe_cleanup``).

Only ``AUTO`` links count towards the limit and only they are trimmed. A user's choice wins: a manual path stamps a
link it touches ``MANUAL`` even when an automatic source added it first; an automatic path never turns a manual link
into an automatic one. A merge keeps the source (``MANUAL`` when any merged link was the user's).

Links made before the column existed are sorted once by ``guess`` (``migrations``), and the tags of a sidecar written
before the column by ``legacy_manual``.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from ..models import Comic, Tag, comic_tags

log = logging.getLogger(__name__)

MANUAL, AUTO = "manual", "auto"
SOURCES = (MANUAL, AUTO)
LOCKS = ("tags", "default_tags")  # the user edited the item's tags
SIDECAR_KEY = "auto_tags"  # the sidecar's list of the item's automatic tags (``sidecar.build``)


def manual_wins(*sources: str | None) -> str:
    """The source of a link that stands for several (a merge): the user's when any of them was."""
    return MANUAL if any(s != AUTO for s in sources) else AUTO


def sources_of(db: Session, comic_id: int | None) -> dict[int, str]:
    """{tag id: source} of every link of the comic (its pending changes flushed first)."""
    if comic_id is None:
        return {}
    db.flush()
    return dict(db.execute(select(comic_tags.c.tag_id, comic_tags.c.source)
                           .where(comic_tags.c.comic_id == comic_id)).all())


def auto_count(db: Session, comic: Comic) -> int:
    """How many automatic tags (kind "tag") the comic carries: what the limit counts."""
    found = sources_of(db, comic.id)
    return sum(1 for t in comic.tags if t.kind == "tag" and found.get(t.id) == AUTO)


def mark(db: Session, comic: Comic, tags, source: str) -> None:
    """Stamps the comic's links to ``tags`` (Tag rows or ids; kind "tag" only matters, others are stamped as well)
    with ``source``. The links are written first (a flush): the ORM inserts them without the column."""
    assert source in SOURCES
    ids = sorted({t if isinstance(t, int) else t.id for t in tags if t is not None})
    if not ids:
        return
    db.flush()
    if comic.id is None:
        return
    db.execute(update(comic_tags).where(comic_tags.c.comic_id == comic.id, comic_tags.c.tag_id.in_(ids))
               .values(source=source))


def auto_names(db: Session, comic: Comic) -> list[str]:
    """The names of the comic's automatic tags (kind "tag"), sorted (the sidecar's ``auto_tags``)."""
    if comic.id is None:
        return []
    rows = db.execute(select(Tag.name).join(comic_tags, comic_tags.c.tag_id == Tag.id).where(
        comic_tags.c.comic_id == comic.id, comic_tags.c.source == AUTO, Tag.kind == "tag")).scalars()
    return sorted(rows)


# --- links older than the column ------------------------------------------------------------------------------------

def _universe_name(name: str) -> bool:
    """``name`` is exactly how an automatic source writes a universe of the shared list (its name or Polish name)."""
    from .universe_tags import lookup

    return any(name in (u.name, u.pl) for u in lookup(name))


def own_name(name: str) -> bool:
    """A name only a person writes this way: written with capitals, not a slug, not a tool's marker or a scan slug
    (``tag_filter.junk_reason``), and not a universe of the shared list as automatic sources write it ("Qx Hero Pick",
    "peter Parker"; not "Spider-Man", not "spider-man"). The rule "Tidy tags" keeps the user's names by."""
    from .library import own_tag_name
    from .tag_filter import junk_reason

    return own_tag_name(name) and not junk_reason(name, "tag") and not _universe_name(name)


def legacy_manual(name: str, locks, *, books: bool) -> bool:
    """The guess for one tag of an item whose record does not say who added it (a sidecar of an older version): the
    user's when the item's tags carry the user's lock, or when the name is the user's own spelling (``own_name``)
    outside a Books library (a book's subjects come from the book AI)."""
    return bool(set(locks or ()) & set(LOCKS)) or (not books and own_name(name))


def guess(conn, *, write: bool = True) -> dict[str, int]:
    """The one-time sort of the links made before the column (a migration; ``conn``: a connection or a session).
    A tag link (kind "tag") counts as the user's (``MANUAL``) when:

    1. the item's tags carry the user's lock ("tags" or "default_tags": the item editor, the bulk editor's removal,
       a tag page's "remove from");
    2. the user accepted the suggestion of that tag for the item (a tag page's "add to" records one too);
    3. a merge the user made (not undone, not one of the app's own, not a merge of "Tidy tags" unless the user ticked
       that name to keep) put the tag on the item;
    4. the name is the user's own spelling (``own_name``) and the item is not in a Books library (the rule "Tidy tags"
       keeps such names by).

    Every other tag link is automatic: a universe written as the shared list writes it, a slug, a lower-case name
    (the series-name defaults, ComicInfo.xml <Tags>, a book universe). Other kinds (characters, teams, ...) keep the
    default. Returns the counts {"manual": n, "auto": n} of the tag links; ``write=False`` only counts."""
    from .filename_parser import ascii_key, series_key
    from .tags import tag_key

    rows = conn.execute(text(
        "SELECT ct.comic_id, ct.tag_id, t.name, c.locked_fields_json, l.kind FROM comic_tags ct "
        "JOIN tags t ON t.id = ct.tag_id JOIN comics c ON c.id = ct.comic_id "
        "LEFT JOIN libraries l ON l.id = c.library_id WHERE t.kind = 'tag'")).all()
    if not rows:
        return {MANUAL: 0, AUTO: 0}
    accepted = {(cid, key) for cid, key in conn.execute(text(
        "SELECT comic_id, tag_key FROM tag_suggestions WHERE status = 'accepted'")).all()}
    tidy: dict[int, set[str]] = {}  # merge id of a "Tidy tags" run -> the names the user ticked to keep (tag_key)
    for merge_ids, options in conn.execute(text(
            "SELECT merge_ids_json, options_json FROM tag_cleanup_runs WHERE undone_at IS NULL")).all():
        try:
            keep = {tag_key(n) for n in (json.loads(options or "{}").get("keep") or []) if isinstance(n, str)}
            for merge_id in json.loads(merge_ids or "[]"):
                tidy[int(merge_id)] = keep
        except (ValueError, TypeError, AttributeError):
            continue
    merged: dict[int, set[str]] = defaultdict(set)  # comic id -> targets (tag_key) of the user's merges it was in
    for merge_id, target, members, by, comic_id in conn.execute(text(
            "SELECT m.id, m.target, m.members_json, m.by, e.comic_id FROM tag_merges m "
            "JOIN tag_merge_entries e ON e.merge_id = m.id WHERE m.undone_at IS NULL")).all():
        if (by or "").startswith("RealLibrary"):
            continue  # the app's own merges (story arc names)
        if merge_id in tidy:
            try:
                names = {tag_key(n) for n in json.loads(members or "[]")}
            except ValueError:
                names = set()
            if not names & tidy[merge_id]:
                continue  # "Tidy tags" re-spelled it: the link keeps what it was
        merged[comic_id].add(tag_key(target))
    lock_cache: dict[str | None, bool] = {}
    name_cache: dict[str, bool] = {}
    manual: list[dict] = []
    auto: list[dict] = []
    for comic_id, tag_id, name, locks_raw, lib_kind in rows:
        if locks_raw not in lock_cache:
            try:
                lock_cache[locks_raw] = bool(set(json.loads(locks_raw or "[]")) & set(LOCKS))
            except (ValueError, TypeError):
                lock_cache[locks_raw] = False
        if name not in name_cache:
            name_cache[name] = own_name(name)
        mine = (lock_cache[locks_raw] or (comic_id, series_key(name)) in accepted
                or (comic_id, ascii_key(name)) in accepted  # stored by 0.56-1.15, brought over later in the migration
                or tag_key(name) in merged.get(comic_id, ())
                or (lib_kind != "book" and name_cache[name]))
        (manual if mine else auto).append({"c": comic_id, "t": tag_id})
    if write:
        for source, links in ((MANUAL, manual), (AUTO, auto)):
            for start in range(0, len(links), 1000):
                conn.execute(text("UPDATE comic_tags SET source = :s WHERE comic_id = :c AND tag_id = :t"),
                             [{**link, "s": source} for link in links[start:start + 1000]])
        log.info("Migration: tag sources guessed (%d the user's, %d automatic)", len(manual), len(auto))
    return {MANUAL: len(manual), AUTO: len(auto)}
