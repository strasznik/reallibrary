"""Deleting a tag from the whole library (Tags page, admins) and keeping it deleted.

A deleted tag leaves every comic (library, Dump, trash) and the `tags` table, the affected sidecars are rewritten
the same way an edit rewrites them, and its name goes to `ignored_tags`. Automatic sources never add an ignored
tag again: ComicInfo.xml and sidecars on a scan (`library.set_tags`), a ComicVine match (`apply_cv` ->
`set_tags`), default tags from series names (`library.apply_default_tags`), tag suggestions
(`autotag.vocabulary`) and the AI's proposal (`api/comics.ai_suggest`). The user's own edits (comic editor, bulk
add, accepting a suggestion) may still add it. Archives are not rewritten here: like any edit, the comics go to
`jobs.queue_comicinfo`, which writes ComicInfo.xml only when the user switched `write_comicinfo` on.
"""

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic, IgnoredTag, Tag, TagSuggestion, comic_tags
from .filename_parser import series_key

log = logging.getLogger(__name__)


def tag_key(name: str) -> str:
    """"Deadpool", "deadpool" and "Deadpool [1234]" (ComicVine id written into ComicInfo.xml) are one tag."""
    from .library import split_cv_id

    return split_cv_id(name or "")[0].strip().casefold()


# 0.69: ComicVine names some story arcs with a series in quotes before the arc
# ('"Avengers" Fear Itself', '"Atlantis Attacks"'), and ComicInfo.xml written from ComicVine carries the same. The
# prefix goes: '"<prefix>" <rest>' -> '<rest>', a name that is only '"<x>"' -> '<x>'. Straight and curly double
# quotes; an apostrophe ("Ra's al Ghul") is no quote. Story arcs only: no other kind carries the pattern.
ARC_KIND = "arc"
_QUOTES = "\"“”„‟″"
_QUOTED_PREFIX = re.compile(rf"^\s*[{_QUOTES}]([^{_QUOTES}]*)[{_QUOTES}](?:\s+(.*?))?\s*$", re.S)


def clean_arc_name(name: str) -> str:
    """'"Avengers" Fear Itself' -> 'Fear Itself', '"Atlantis Attacks"' -> 'Atlantis Attacks'; any other name
    as it is. A ComicVine id written after the name ('"Avengers" Fear Itself [56288]') stays after the clean name."""
    from .library import split_cv_id

    if not name or not any(q in name for q in _QUOTES):
        return name
    base, cv_id = split_cv_id(name)
    m = _QUOTED_PREFIX.match(base)
    if m is None:
        return name
    rest = (m.group(2) or "").strip() or m.group(1).strip()
    if not rest:
        return name
    return f"{rest} [{cv_id}]" if cv_id else rest


def clean_tag_name(kind: str, name: str) -> str:
    """The name a tag of ``kind`` is stored under: a story arc without the quoted prefix, other kinds as they are."""
    return clean_arc_name(name) if kind == ARC_KIND else name


def ignored_keys(db: Session) -> set[str]:
    return set(db.scalars(select(IgnoredTag.key)))


def is_ignored(name: str, keys: set[str]) -> bool:
    return bool(keys) and tag_key(name) in keys


def ignored_series_keys(db: Session) -> set[str]:
    """The ignored names as tag suggestions key them ("Spider-Man" -> "spiderman")."""
    return {series_key(name) for name in db.scalars(select(IgnoredTag.name))}


def tags_named(db: Session, name: str, kind: str | None = None) -> list[Tag]:
    """Every tag row of one name (case and a ComicVine id ignored), of any kind or of ``kind`` only (1.3: the Tags
    page changes kind "tag" only: "Spider-Man" the tag, never the ComicVine character of that name). Compared in
    Python: SQLite's lower() knows ASCII only."""
    key = tag_key(name)
    if not key:
        return []
    query = select(Tag) if kind is None else select(Tag).where(Tag.kind == kind)
    return [t for t in db.scalars(query) if tag_key(t.name) == key]  # a few thousand short rows


def usage(db: Session, name: str, kind: str | None = "tag") -> dict | None:
    """How many comics and series carry the tag (for the confirmation). None when no such tag exists."""
    tags = tags_named(db, name, kind)
    if not tags:
        return None
    ids = [t.id for t in tags]
    rows = db.execute(
        select(Comic.id, Comic.series_id, Comic.library_id, Comic.missing)
        .join(comic_tags, comic_tags.c.comic_id == Comic.id)
        .where(comic_tags.c.tag_id.in_(ids))
    ).all()
    from .library import hidden_library_ids

    hidden = set(db.scalars(hidden_library_ids()))
    present = {r.id: r for r in rows if not r.missing}
    return {
        "name": max(tags, key=lambda t: sum(ch.isupper() for ch in t.name)).name,
        "kinds": sorted({t.kind for t in tags}),
        "comics": len(present),
        "series": len({r.series_id for r in present.values() if r.series_id}),
        "hidden": sum(1 for r in present.values() if r.library_id in hidden),  # the Dump, switched-off libraries
        "missing": len({r.id for r in rows}) - len(present),  # in the trash or gone from disk
    }


def delete_tag(db: Session, name: str, *, sidecars_now: bool = True, kind: str | None = "tag") -> dict | None:
    """Removes the tag from every comic and deletes it; remembers the name so automatic sources skip it.
    Rewrites the affected sidecars (files still on disk) like an edit does. The caller commits and queues the
    returned comic ids for `jobs.queue_comicinfo`. None when no such tag exists. ``sidecars_now=False``: the caller
    writes them (``write_sidecars``) after its commit. 1.3: only the tags (kind "tag") of that name: a ComicVine
    character, team or story arc of the same name stays, and the ignored list keeps only tags away."""
    tags = tags_named(db, name, kind)
    if not tags:
        return None
    ids = {t.id for t in tags}
    shown = max(tags, key=lambda t: sum(ch.isupper() for ch in t.name)).name
    comics = list(db.scalars(
        select(Comic).join(comic_tags, comic_tags.c.comic_id == Comic.id).where(comic_tags.c.tag_id.in_(ids))
        .distinct()))
    for comic in comics:
        comic.tags = [t for t in comic.tags if t.id not in ids]
    db.flush()
    for tag in tags:
        db.delete(tag)
    skey = series_key(shown)
    for sug in db.scalars(select(TagSuggestion).where(TagSuggestion.tag_key == skey,
                                                       TagSuggestion.status == "pending")):
        sug.status = "dismissed"
    key = tag_key(shown)
    if db.scalar(select(IgnoredTag).where(IgnoredTag.key == key)) is None:
        db.add(IgnoredTag(key=key, name=shown[:255]))
    db.flush()
    if sidecars_now:
        write_sidecars(db, comics)
    return {"name": shown, "tags": len(tags), "comics": len(comics), "comic_ids": [c.id for c in comics]}


def write_sidecars(db: Session, comics) -> None:
    """The sidecars of the comics a tag was deleted from (0.32: the route writes them after its commit, so a tag
    on hundreds of comics does not keep the database locked while their sidecars are written on the HDD)."""
    from .library import save_sidecar

    for comic in comics:
        if not comic.missing:  # a trashed comic's sidecar went with it; a restore reads it, set_tags skips the tag
            try:
                save_sidecar(db, comic)
            except OSError as exc:  # the database has the change; the comic's next write makes the sidecar
                log.warning("Sidecar of %s not written: %s", comic.path, exc)


def list_ignored(db: Session) -> list[dict]:
    return [{"name": i.name, "created_at": i.created_at.isoformat() if i.created_at else None}
            for i in db.scalars(select(IgnoredTag).order_by(IgnoredTag.name))]


def allow_again(db: Session, name: str) -> bool:
    """Takes the name off the ignored list: scans, ComicVine and suggestions may add it again."""
    row = db.scalar(select(IgnoredTag).where(IgnoredTag.key == tag_key(name)))
    if row is None:
        return False
    db.delete(row)
    return True


# --- 0.68: a tag added to or removed from many comics at once (the tag's own page) -----------------------

def _picked(db: Session, comic_ids) -> list[Comic]:
    """The comics a tag page may change: in a library (not the Dump), not in the trash. Like the bulk editor."""
    ids = list(dict.fromkeys(comic_ids))
    if not ids:
        return []
    return [c for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))
            if not c.trashed and not c.missing and not c.library.is_dump]


def remove_from(db: Session, name: str, comic_ids, kind: str | None = None) -> dict:
    """Removes the tag (every kind of that name, or of ``kind`` only: what the tag page lists) from the given comics
    only. The tag
    itself stays, nothing goes to the ignored list. The user reviewed these comics' tags: "default_tags" is locked
    (a removed default tag is not added back) and the tag is not suggested for them again. The caller commits,
    writes the sidecars of ``comic_ids`` after the commit and queues them for ``jobs.queue_comicinfo``."""
    from .library import lock

    tags = tags_named(db, name, kind)
    ids = {t.id for t in tags}
    key = tag_key(name)
    shown = max(tags, key=lambda t: sum(ch.isupper() for ch in t.name)).name if tags else name.strip()
    skey = series_key(shown)
    changed: list[Comic] = []
    picked = _picked(db, comic_ids)

    def hit(t: Tag) -> bool:
        return t.id in ids or (tag_key(t.name) == key and (kind is None or t.kind == kind))

    for comic in picked:
        if not any(hit(t) for t in comic.tags):
            continue
        comic.tags = [t for t in comic.tags if not hit(t)]
        lock(comic, "default_tags")
        changed.append(comic)
    if changed and skey:
        known = {s.comic_id: s for s in db.scalars(select(TagSuggestion).where(
            TagSuggestion.tag_key == skey, TagSuggestion.comic_id.in_([c.id for c in changed])))}
        for comic in changed:  # removed by hand: not proposed again (a dismissed suggestion never comes back)
            sug = known.get(comic.id)
            if sug is None:
                db.add(TagSuggestion(tag_name=shown[:255], tag_key=skey, tag_kind="tag", comic_id=comic.id,
                                     source="owner", status="dismissed"))
            else:
                sug.status = "dismissed"
    db.flush()
    return {"name": shown, "removed": len(changed), "skipped": len(list(dict.fromkeys(comic_ids))) - len(changed),
            "comic_ids": [c.id for c in changed]}


def add_to(db: Session, name: str, comic_ids, *, applied: list | None = None) -> dict:
    """Adds the tag by hand to the given comics (an ignored name too: the user's own edit). 1.3: always as a tag
    (kind "tag", tags are universes), in the best spelling the library has of that name (most capitals), also on a comic
    that carries a character or a team of that name (until 1.3 the existing row's kind was kept, so "Deadpool" added
    the character; a name that is only a story arc stays an arc); a merged name adds the kept tag (``applied``). Comics that carry the tag already are skipped.
    Pending suggestions of it on these comics are accepted. The caller commits, writes the sidecars and queues the
    comic ids, like ``remove_from``."""
    from .library import split_cv_id
    from .tag_merge import add_tag, aliases

    clean = " ".join(split_cv_id(name or "")[0].split())[:255]
    if not tag_key(clean):
        raise ValueError("No tag name")
    tags = tags_named(db, clean)
    shown = max(tags, key=lambda t: sum(ch.isupper() for ch in t.name)).name if tags else clean
    # a story arc stays a story arc (its page lists the arc's issues by its ComicVine id)
    kind = ARC_KIND if tags and all(t.kind == ARC_KIND for t in tags) else "tag"
    table = aliases(db, kind)
    changed: list[Comic] = []
    for comic in _picked(db, comic_ids):
        if add_tag(db, comic, kind, shown, table=table, applied=applied, same_kind=kind == "tag") is not None:
            changed.append(comic)
    skey = series_key(shown)
    if changed and skey:
        known = {s.comic_id: s for s in db.scalars(select(TagSuggestion).where(
            TagSuggestion.tag_key == skey, TagSuggestion.comic_id.in_([c.id for c in changed])))}
        for comic in changed:  # 1.3: the user's own add is kept like an accepted suggestion (never trimmed by Tidy tags)
            sug = known.get(comic.id)
            if sug is None:
                db.add(TagSuggestion(tag_name=shown[:255], tag_key=skey, tag_kind="tag", comic_id=comic.id,
                                     source="owner", status="accepted"))
            else:
                sug.status = "accepted"
    db.flush()
    return {"name": shown, "added": len(changed), "skipped": len(list(dict.fromkeys(comic_ids))) - len(changed),
            "comic_ids": [c.id for c in changed]}


# --- 0.62: several tags deleted at once (job ``tag_cleanup_apply``: the Tags page's bulk delete) ---------------------

MAX_DELETE = 20000
PORTION = 100  # sidecars per hold of the Dump lock


def delete_names(names) -> list[str]:
    """The names a bulk delete takes: one line each, every name once."""
    return list(dict.fromkeys(" ".join(str(n).split())[:255] for n in names or [] if str(n).strip()))


def run_delete_many(db: Session, ctx, params: dict) -> str:
    """The job: each name deleted like the single delete (``delete_tag``: kind "tag" only, remembered as ignored),
    under the Dump lock one at a time, the sidecars after each commit (``PORTION`` per hold of the lock, so an accept
    does not wait for those of a tag thousands of comics carry), ComicInfo.xml through the usual queue. A stop of the
    app comes between two names. Older queued jobs of this type carry ``items`` ({"name", "action": "delete"}); only
    deletes are done."""
    from .. import jobs, locks

    raw = params.get("names")
    if raw is None:
        raw = [i.get("name") for i in params.get("items") or [] if isinstance(i, dict) and i.get("action") == "delete"]
    names = jobs.rest_only(params, delete_names(raw)[:MAX_DELETE])
    ctx.update(total=len(names), progress=0)
    deleted = comics = 0
    for i, name in enumerate(names):
        jobs.yield_point(ctx, names[i:], db, done={"deleted": deleted, "comics": comics})
        ctx.update(progress=i, message=name)
        db.commit()
        with locks.background_hold():  # like DELETE /tags: a scan or an accept may write the same sidecars
            out = delete_tag(db, name, sidecars_now=False)
            if out is None:
                db.rollback()
                ctx.fail_item(name, "This tag is gone")
                continue
            db.commit()
        ids = out.pop("comic_ids", [])
        for start in range(0, len(ids), PORTION):
            db.commit()
            with locks.background_hold():
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(ids[start:start + PORTION])))))
        jobs.queue_comicinfo(ids)
        comics += len(ids)
        deleted += 1
    ctx.update(progress=len(names))
    n = jobs.tally(ctx, deleted=deleted, comics=comics)
    return f"Tags deleted: {n['deleted']} ({n['comics']} comics changed)"
