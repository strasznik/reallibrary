"""Corrections of stored tags (services/corrections.py): the universe tags older merges took off.

A merge of duplicate tags used to join tags of different kinds: "spider-man", the universe of an item, became
"Spider-Man", the character, and the item had no universe any more (``tag_merge`` keeps to one kind now). The merge log
(``TagMergeEntry``) knows every tag such a merge took and from which item; this kind gives it back: the tag exactly as
it was, next to the character, and the merge itself stays (its own Undo works before and after).

Left alone: an item whose tags the user edited since (lock "tags" or "default_tags"), one that carries the universe
again, a name the user deleted (the ignored list) or dismissed as a suggestion for the item, and a name that would be no
tag today (no universe of the shared list, not written by the user). ``sure``: the item's series names the universe too;
otherwise only the merge log says that it was there.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..models import KIND_BOOK, Comic, Tag, TagMerge, TagMergeEntry, TagSuggestion, comic_tags
from . import corrections, tag_links
from .filename_parser import series_key
from .library import default_names, get_or_create_tag, is_book_item, locked_fields, own_tag_name
from .tags import ignored_keys, is_ignored
from .universe_tags import canonical, find

BY_SERIES = "A merge turned this tag into a character, a team or a concept; the series is of this universe"
BY_LOG = "A merge turned this tag into a character, a team or a concept"
MERGE_UNDONE = "The merge was undone since: this tag belongs to the item again"


def _lost(db: Session, comic_id: int | None = None) -> dict[int, list[tuple[TagMergeEntry, str]]]:
    """comic id -> the tags (kind "tag") merges into another kind took from it, each with the merge's target."""
    query = (select(TagMergeEntry, TagMerge.target).join(TagMerge, TagMerge.id == TagMergeEntry.merge_id)
             .where(TagMerge.undone_at.is_(None), TagMergeEntry.kind == "tag", TagMerge.target_kind != "tag")
             .order_by(TagMergeEntry.id))
    if comic_id is not None:
        query = query.where(TagMergeEntry.comic_id == comic_id)
    out: dict[int, list[tuple[TagMergeEntry, str]]] = defaultdict(list)
    for entry, target in db.execute(query):
        out[entry.comic_id].append((entry, target))
    return out


def _names(comic: Comic) -> list[str]:
    return sorted(t.name for t in comic.tags if t.kind == "tag")


def item_label(comic: Comic) -> str:
    number = f" #{comic.number}" if comic.number else ""
    title = f" - {comic.title}" if comic.title and comic.title != comic.series_name else ""
    return f"{comic.series_name or ''}{number}{title}".strip(" -") or comic.file_name


def _propose(db: Session) -> Iterator[corrections.Fix]:
    lost = _lost(db)
    ignored = ignored_keys(db)
    refused = {(s.comic_id, s.tag_key) for s in db.scalars(select(TagSuggestion).where(
        TagSuggestion.status == "dismissed", TagSuggestion.comic_id.in_(select(TagMergeEntry.comic_id))))}
    ids = sorted(lost)
    for start in range(0, len(ids), 500):
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids[start:start + 500]), Comic.missing.is_(False),
                                                    Comic.trashed.is_(False))
                                .options(selectinload(Comic.tags), joinedload(Comic.series),
                                         joinedload(Comic.library)).order_by(Comic.id)):
            if set(tag_links.LOCKS) & locked_fields(comic):
                continue
            old = _names(comic)
            have = {u for name in old for u in (find(name) or [name])}
            series = set(default_names(comic.series_name, book=is_book_item(comic),
                                       series_universe=comic.series.universe if comic.series else None))
            back: list[str] = []
            sure = True
            # the tag that is the universe's own name first: "spawn" before "gunslinger-spawn"
            for entry, target in sorted(lost[comic.id], key=lambda e: canonical(e[0].name) is None):
                named = find(entry.name) or find(target)
                if entry.name in old or not (named or own_tag_name(entry.name)):
                    continue
                universes = set(named or [entry.name])
                if universes <= have or any(is_ignored(n, ignored) or (comic.id, series_key(n)) in refused
                                            for n in {entry.name, *universes}):
                    continue
                back.append(entry.name)
                have |= universes
                sure = sure and bool(universes & series)
            if back:
                yield corrections.Fix("comic", comic.id, item_label(comic), {"tags": old}, {"tags": sorted([*old, *back])},
                                      BY_SERIES if sure else BY_LOG, sure)


def _current(db: Session, fix: corrections.Fix) -> dict:
    return {"tags": _names(db.get(Comic, fix.entity_id))}


def _apply(db: Session, fix: corrections.Fix) -> dict:
    """The tags back on the item, with the ComicVine id and who added them (the user or the app) of the merge log.
    Returns what the undo needs: the merges and the tags made for it."""
    comic = db.get(Comic, fix.entity_id)
    wanted = set(fix.new["tags"]) - set(fix.old["tags"])
    books = comic.library is not None and comic.library.kind == KIND_BOOK
    merges, made = [], []
    for entry, _ in _lost(db, comic.id).get(comic.id, []):
        if entry.name not in wanted:
            continue
        wanted.discard(entry.name)
        if db.scalar(select(Tag.id).where(Tag.kind == "tag", Tag.name == entry.name)) is None:
            made.append(entry.name)
        tag = get_or_create_tag(db, "tag", entry.name, entry.cv_id, raw=True)
        comic.tags.append(tag)
        mine = tag_links.legacy_manual(entry.name, (), books=books)  # an old log does not say who added it
        tag_links.mark(db, comic, [tag], entry.source or (tag_links.MANUAL if mine else tag_links.AUTO))
        merges.append(entry.merge_id)
    if wanted:
        raise ValueError(MERGE_UNDONE)
    return {"merges": merges, "made": made}


def _undo(db: Session, fix: corrections.Fix) -> None:
    kept = fix.kept or {}
    if db.scalar(select(TagMerge.id).where(TagMerge.id.in_(kept.get("merges", [])),
                                           TagMerge.undone_at.is_not(None)).limit(1)):
        raise ValueError(MERGE_UNDONE)
    comic = db.get(Comic, fix.entity_id)
    back = set(fix.new["tags"]) - set(fix.old["tags"])
    comic.tags = [t for t in comic.tags if t.kind != "tag" or t.name not in back]
    db.flush()
    for tag in db.scalars(select(Tag).where(Tag.kind == "tag", Tag.name.in_(kept.get("made", [])),
                                            Tag.id.not_in(select(comic_tags.c.tag_id)))):
        db.delete(tag)


corrections.register(corrections.Kind(
    key="lost_universes", label="Universe tags lost in a merge",
    hint="Older merges of duplicate tags could turn the universe of an item (a tag) into a character, a team or a "
         "concept. Applying gives the tag back; the character stays.",
    propose=_propose, apply=_apply, undo=_undo, current=_current))
