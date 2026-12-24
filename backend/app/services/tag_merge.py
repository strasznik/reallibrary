"""Merging near-duplicate tags (0.37): "Spider-Man", "Spiderman", "Peter Parker (Spider-Man)".

* A merge stays inside ONE kind: a tag (kind "tag") is the universe an item belongs to, a character, a team, a place
  or a genre is a detail of it, so "spider-man" the tag never becomes "Spider-Man" the character (the item would lose
  its universe). Names in use in several kinds need the kind said (``MIXED``).
* ``tag_cleanup`` job (AI lane): the library's tag names, one kind after the other (``AI_KINDS``) and ordered so
  look-alikes sit next to each other, go to the AI in batches of ``BATCH``; the groups it finds are checked (names from
  the batch only, never an ignored tag, a name in one group only) and stored as ``TagMergeProposal`` rows of that kind
  for an admin (Admin -> Updates). No comic changes here. A group the user rejected, or merged and undid, is not
  offered again while the AI finds the same names (``decided_groups``); with a name more or less it is another group.
* ``merge``: the admin's "Merge" (with the target name they may have edited): every comic carrying a member tag
  gets the target instead, the member tags go, sidecars are rewritten after the commit and the comics queued for
  ComicInfo.xml (``jobs.queue_comicinfo``, which writes only when an admin switched it on), exactly like a tag
  delete (services/tags.py). The member names go to the alias list of the kind (setting ``_tag_aliases``): automatic
  sources (ComicInfo.xml, sidecars, ComicVine through ``library.set_tags``) add the target instead of bringing a
  member back. Every merge leaves a log (``TagMerge`` + ``TagMergeEntry``: which comic had which member tag and
  whether it had the target already).
* ``undo``: the member tags come back on exactly the comics that had them, the target leaves the comics that did
  not have it before, the aliases this merge added go, a target tag the merge created goes when nothing uses it.
"""

import json
import logging
from collections import Counter, defaultdict

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..models import Comic, Tag, TagMerge, TagMergeEntry, TagMergeProposal, comic_tags, utcnow
from .filename_parser import series_key
from .tags import clean_tag_name, ignored_keys, tag_key, tags_named

log = logging.getLogger(__name__)

ALIASES = "_tag_aliases"  # {merged name (``_alias_key``): target name}
BATCH = 250  # default tag names per AI call (0.38; setting tag_cleanup_batch, 50-1000)
# the kinds the AI looks through, each on its own; story arcs are left out: they carry a ComicVine id the arc pages
# list by
AI_KINDS = ("tag", "character", "team", "concept", "location", "genre")
TARGET_IGNORED = "This name is on the list of deleted tags: allow it again on the Tags page first"
NOTHING = "Nothing to merge: none of these tags is on a comic"
MIXED = "These names are tags of different kinds (a universe, a character, a genre): merge one kind at a time"


def _table(db: Session) -> dict[str, str]:
    from ..settings_store import get_setting

    value = get_setting(db, ALIASES)
    return value if isinstance(value, dict) else {}


def _alias_key(kind: str, key: str) -> str:
    """The alias list's key of a merge inside one kind (a ``tag_key`` holds no tab). Keys without a kind are merges of
    older versions: they count for every kind, the kind's own entry first."""
    return f"{kind}\t{key}"


def aliases_by_kind(db: Session, kinds) -> dict[str, dict[str, str]]:
    """``aliases`` of several kinds, the setting read once."""
    table = _table(db)
    shared = {k: v for k, v in table.items() if "\t" not in k}
    out = {}
    for kind in kinds:
        prefix = _alias_key(kind, "")
        own = shared | {k.removeprefix(prefix): v for k, v in table.items() if k.startswith(prefix)}
        out[kind] = {k: v for k, v in own.items() if tag_key(v) != k}
    return out


def aliases(db: Session, kind: str = "tag") -> dict[str, str]:
    """{``tag_key`` of a merged name: the kept tag} for tags of one kind."""
    return aliases_by_kind(db, (kind,))[kind]


def move_aliases(db: Session, kind: str, moves: dict[str, str]) -> dict[str, list]:
    """Points merged names at another kept tag: ``moves``: {``tag_key`` of the name: the new target}. Returns what
    ``put_aliases_back`` needs."""
    table = _table(db)
    done = {}
    for key, target in moves.items():
        own = _alias_key(kind, key)
        if table.get(own) != target:
            done[own] = [target, table.get(own)]
            table[own] = target
    if done:
        _save_aliases(db, table)
    return done


def put_aliases_back(db: Session, done: dict[str, list]) -> None:
    """Undoes ``move_aliases``; a name another merge moved since is left alone."""
    table = _table(db)
    for key, (target, previous) in done.items():
        if table.get(key) != target:
            continue
        if previous is None:
            del table[key]
        else:
            table[key] = previous
    _save_aliases(db, table)


def alias_of(table: dict[str, str], name: str) -> str | None:
    """The kept tag a merged name stands for (None: not merged). ``table``: ``aliases(db, kind)``."""
    if not table or not name:
        return None
    target = table.get(tag_key(name))
    return target if target and tag_key(target) != tag_key(name) else None


def add_tag(db: Session, comic: Comic, kind: str, name: str, *, table: dict[str, str] | None = None,
            applied: list | None = None, same_kind: bool = False, source: str = "manual") -> Tag | None:
    """0.38: adds one tag the way every path does it: a merged name becomes the kept tag (noted in ``applied`` as
    {"from", "to"} so the UI can say so); nothing when the comic carries that tag already (of any kind; 1.3
    ``same_kind``: of that kind, so the universe tag "Spider-Man" is added next to the ComicVine character).
    ``source`` (services/tag_links.py): the user's by default (the editors, a tag page, an accepted suggestion: a tag
    the comic carries already from an automatic source becomes the user's too); "auto" for automatic sources."""
    from . import tag_links
    from .library import get_or_create_tag

    table = aliases(db, kind) if table is None else table
    target = alias_of(table, name)
    if target:
        if applied is not None and not any(a["from"] == name for a in applied):
            applied.append({"from": name, "to": target})
        name = target
    key = tag_key(clean_tag_name(kind, name))  # 0.69: a story arc's quoted prefix goes (tags.clean_arc_name)
    found = [t for t in comic.tags if tag_key(t.name) == key and (not same_kind or t.kind == kind)]
    if not found:
        tag = get_or_create_tag(db, kind, name)
        if tag in comic.tags:
            found = [tag]
    if found:
        if source == tag_links.MANUAL and kind == "tag":
            tag_links.mark(db, comic, [t for t in found if t.kind == "tag"], tag_links.MANUAL)  # the user's choice wins
        return None
    comic.tags.append(tag)
    if kind == "tag":
        tag_links.mark(db, comic, [tag], source)
    return tag


def _save_aliases(db: Session, value: dict[str, str]) -> None:
    from ..settings_store import set_setting

    set_setting(db, ALIASES, value)


def _shown(tags: list[Tag]) -> str:
    return max(tags, key=lambda t: sum(ch.isupper() for ch in t.name)).name


# --- the merge and its undo ---------------------------------------------------------------------------

def merge(db: Session, target: str, members: list[str], *, by: str | None = None, proposal_id: int | None = None,
          sidecars_now: bool = True, kind: str | None = None, new_aliases: bool = True,
          of_kind: str | None = None) -> dict:
    """Merges the member tags into ``target``, inside one kind (see the module text). ValueError with the reason when
    the target is an ignored name or nothing is on a comic. The caller commits, writes the sidecars (``sidecars_now``
    False) and queues the returned comic ids for ``jobs.queue_comicinfo``. ``of_kind`` (a proposal's kind, the Tags
    page's rename and merge): only the tags of that kind, in any spelling of the names (a ComicVine character of the
    name stays as it is); without it the one kind that has something to merge, ValueError (``MIXED``) when several
    have. ``kind`` (0.69, the story arc names at start; "Tidy tags"): only the tags of that kind with exactly these
    names (target and members), other spellings of the names stay as they are; the kept tag gets the members'
    ComicVine id when it has none. ``new_aliases=False`` (1.3, the universe cleanup): the members' names are not put on
    the alias list (the shared universe list maps them already), older aliases of a member still follow the target."""
    from .library import split_cv_id

    target = " ".join(split_cv_id(target or "")[0].split())[:255]
    tkey = tag_key(target)
    if not tkey:
        raise ValueError("The target name cannot be empty")
    if tkey in ignored_keys(db):
        raise ValueError(TARGET_IGNORED)

    def named(name: str) -> list[Tag]:
        if kind is not None:  # exactly this row: asked of the index, not of every tag of the library
            return list(db.scalars(select(Tag).where(Tag.kind == kind, Tag.name == name)))
        return tags_named(db, name, of_kind)

    target_rows = named(target)
    sources: dict[int, Tag] = {t.id: t for t in target_rows}
    for name in members or []:
        for t in named(name):
            sources.setdefault(t.id, t)
    used = set(db.scalars(select(comic_tags.c.tag_id).where(comic_tags.c.tag_id.in_(list(sources))).distinct()))
    others = [t for t in sources.values() if t.name != target]
    kinds = {t.kind for t in others if t.id in used} or {t.kind for t in others}
    if not kinds:
        raise ValueError(NOTHING)
    if len(kinds) > 1:
        raise ValueError(MIXED)
    merged_kind = kinds.pop()
    sources = {i: t for i, t in sources.items() if t.kind == merged_kind}
    keep = next((t for t in sources.values() if t.name == target), None)
    created = keep is None
    if keep is None:
        keep = Tag(kind=merged_kind, name=target, cv_id=next((t.cv_id for t in sources.values() if t.cv_id), None))
        db.add(keep)
        db.flush()
    sources.pop(keep.id, None)
    if kind is not None and not keep.cv_id:
        keep.cv_id = next((t.cv_id for t in sources.values() if t.cv_id), None)
    comics = list(db.scalars(select(Comic).join(comic_tags, comic_tags.c.comic_id == Comic.id)
                             .where(comic_tags.c.tag_id.in_(list(sources))).distinct().order_by(Comic.id)))
    log_row = TagMerge(proposal_id=proposal_id, target=keep.name, target_kind=keep.kind, target_created=created,
                       members_json=json.dumps(sorted({t.name for t in sources.values()}), ensure_ascii=False),
                       comics=len(comics), by=by)
    db.add(log_row)
    db.flush()
    from . import tag_links

    link_sources: dict[int, dict[int, str]] = defaultdict(dict)  # comic id -> {tag id: source} (tag_links)
    for comic_id, tag_id, source in db.execute(select(comic_tags.c.comic_id, comic_tags.c.tag_id, comic_tags.c.source)
                                               .where(comic_tags.c.tag_id.in_(list(sources) + [keep.id]))):
        link_sources[comic_id][tag_id] = source
    stamps: list[tuple[Comic, str]] = []
    for comic in comics:
        had = keep in comic.tags
        mine = link_sources.get(comic.id, {})
        members = []
        for t in comic.tags:
            if t.id in sources:
                db.add(TagMergeEntry(merge_id=log_row.id, comic_id=comic.id, kind=t.kind, name=t.name,
                                     cv_id=t.cv_id, had_target=had, source=mine.get(t.id)))
                if t.kind == "tag":
                    members.append(mine.get(t.id))
        comic.tags = [t for t in comic.tags if t.id not in sources] + ([] if had else [keep])
        # the kept tag stands for the merged tags: the user's when any of them was (an automatic link stays
        # automatic); a detail merged into a tag (no tag among the members) is the user's merge
        sides = members + ([mine.get(keep.id)] if had and keep.kind == "tag" else [])
        source = tag_links.manual_wins(*sides) if sides else tag_links.MANUAL
        if source != (mine.get(keep.id) if had else None):
            stamps.append((comic, source))
    db.flush()
    for comic, source in stamps:
        tag_links.mark(db, comic, [keep], source)
    for t in sources.values():
        db.delete(t)
    # automatic sources bring the target from now on, not a member (and older aliases follow the target)
    member_keys = {tag_key(t.name) for t in sources.values()}
    moved = {key: keep.name for key, value in aliases(db, merged_kind).items() if tag_key(value) in member_keys}
    if new_aliases:
        moved |= dict.fromkeys(sorted(member_keys - {tkey}), keep.name)
    log_row.aliases_json = json.dumps({key: previous for key, (_, previous)
                                       in move_aliases(db, merged_kind, moved).items()}, ensure_ascii=False)
    db.flush()
    if sidecars_now:
        write_sidecars(db, comics)
    return {"merge_id": log_row.id, "target": keep.name, "members": json.loads(log_row.members_json),
            "comics": len(comics), "comic_ids": [c.id for c in comics]}


def undo(db: Session, merge_id: int, *, sidecars_now: bool = True) -> dict:
    """Takes one merge back (see the module text). ValueError when it was undone already or is unknown."""
    from .correction_writes import newer_than
    from .library import get_or_create_tag

    row = db.get(TagMerge, merge_id)
    if row is None:
        raise ValueError("Merge not found")
    if row.undone_at is not None:
        raise ValueError("This merge was undone already")
    target = db.scalar(select(Tag).where(Tag.kind == row.target_kind, Tag.name == row.target))
    per_comic: dict[int, list[TagMergeEntry]] = defaultdict(list)
    for e in db.scalars(select(TagMergeEntry).where(TagMergeEntry.merge_id == row.id).order_by(TagMergeEntry.id)):
        per_comic[e.comic_id].append(e)
    comics = []
    restored: list[tuple[Comic, list]] = []
    for comic_id, entries in per_comic.items():
        comic = db.get(Comic, comic_id)
        if comic is None or newer_than(db, "comic", comic, row.created_at):
            continue  # deleted for good since (its id may be another comic's by now)
        tags = list(comic.tags)
        back: list[tuple[Tag, str | None]] = []
        for e in entries:
            tag = get_or_create_tag(db, e.kind, e.name, e.cv_id, raw=True)  # 0.69: the name exactly as it was
            if tag not in tags:
                tags.append(tag)
                back.append((tag, e.source))
        if target is not None and not entries[0].had_target:
            tags = [t for t in tags if t.id != target.id]
        comic.tags = tags
        comics.append(comic)
        restored.append((comic, back))
    db.flush()
    from . import tag_links

    for comic, back in restored:  # each member link with the source it had (the user's when not recorded)
        for source in tag_links.SOURCES:
            tag_links.mark(db, comic, [t for t, s in back if (s or tag_links.MANUAL) == source], source)
    put_aliases_back(db, {key: [row.target, previous]
                          for key, previous in json.loads(row.aliases_json or "{}").items()})
    if row.target_created and target is not None:
        used = db.scalar(select(func.count()).select_from(comic_tags).where(comic_tags.c.tag_id == target.id))
        if not used:
            db.delete(target)
    row.undone_at = utcnow()
    if row.proposal_id:
        proposal = db.get(TagMergeProposal, row.proposal_id)
        if proposal is not None:
            proposal.status, proposal.decided_at = "undone", utcnow()
    db.flush()
    if sidecars_now:
        write_sidecars(db, comics)
    return {"merge_id": row.id, "target": row.target, "comics": len(comics), "comic_ids": [c.id for c in comics]}


# --- 0.69: story arc names without ComicVine's quoted series prefix (every start) -------------------------------

ARC_NAMES_BY = "RealLibrary: story arc names"  # TagMerge.by of the merges made at start


def arc_names_plan(db: Session) -> list[dict]:
    """What the start-up fix does (nothing written): the story arcs named '"<prefix>" <rest>' / '"<x>"'
    (``tags.clean_arc_name``) grouped by the clean name, each group merged into the arc of that name (or one made with
    the members' ComicVine id). Only story arcs: a character or team of the clean name stays apart. Left as they are,
    with the reason: a name a user took back by undoing such a merge ("undone": user merges and undos are
    permanent), a clean name deleted on the Tags page ("ignored"), an arc with another ComicVine id than the arc of
    the clean name ("other_arc": two arcs ComicVine keeps apart by that prefix)."""
    from .tags import ARC_KIND, clean_arc_name

    arcs = list(db.scalars(select(Tag).where(Tag.kind == ARC_KIND).order_by(Tag.id)))
    groups: dict[str, list[Tag]] = defaultdict(list)
    for t in arcs:
        if clean_arc_name(t.name) != t.name:
            groups[clean_arc_name(t.name)].append(t)
    if not groups:
        return []  # every start: one query when there is nothing to do
    undone: set[str] = set()
    for row in db.scalars(select(TagMerge).where(TagMerge.undone_at.is_not(None), TagMerge.target_kind == ARC_KIND)):
        undone |= {m for m in json.loads(row.members_json) if tag_key(clean_arc_name(m)) == tag_key(row.target)}
    ignored = ignored_keys(db)
    plain = [t for t in arcs if clean_arc_name(t.name) == t.name]
    usage = dict(db.execute(select(comic_tags.c.tag_id, func.count()).where(
        comic_tags.c.tag_id.in_([t.id for ts in groups.values() for t in ts])).group_by(comic_tags.c.tag_id)).all())
    out = []
    for clean, members in sorted(groups.items(), key=lambda g: g[0].casefold()):
        same = [t for t in plain if t.name == clean] or [t for t in plain if tag_key(t.name) == tag_key(clean)]
        target = max(same, key=lambda t: (bool(t.cv_id), -t.id)) if same else None
        name = target.name if target else clean
        cv_id = target.cv_id if target else None
        if cv_id is None:
            with_id = [t for t in members if t.cv_id and t.name not in undone]
            cv_id = max(with_id, key=lambda t: (usage.get(t.id, 0), -t.id)).cv_id if with_id else None
        row = {"target": name, "target_id": target.id if target else None, "cv_id": cv_id, "members": [],
               "skipped": []}
        for t in members:
            entry = {"id": t.id, "name": t.name, "cv_id": t.cv_id, "comics": usage.get(t.id, 0)}
            if t.name in undone:
                row["skipped"].append(entry | {"why": "undone"})
            elif tag_key(name) in ignored:
                row["skipped"].append(entry | {"why": "ignored"})
            elif t.cv_id and cv_id and t.cv_id != cv_id:
                row["skipped"].append(entry | {"why": "other_arc"})
            else:
                row["members"].append(entry)
        out.append(row)
    return out


def clean_arc_names(db: Session) -> dict:
    """The start-up fix (``main._clean_arc_names``): every group of ``arc_names_plan`` merged by ``merge`` (kind
    "arc" only, exact names), so each change is a "Recent merges" row with its Undo and the quoted names come in as
    the clean arc from now on (aliases). The caller commits, writes the sidecars of ``comic_ids`` and queues them for
    ComicInfo.xml, like a user's merge does. Idempotent: an arc without the prefix is never touched."""
    from .tags import ARC_KIND

    merged, skipped, comic_ids = [], [], set()
    for row in arc_names_plan(db):
        skipped += [{"target": row["target"]} | s for s in row["skipped"]]
        if not row["members"]:
            continue
        try:
            out = merge(db, row["target"], [m["name"] for m in row["members"]], by=ARC_NAMES_BY, kind=ARC_KIND,
                        sidecars_now=False)
        except ValueError as exc:
            skipped += [{"target": row["target"]} | m | {"why": str(exc)} for m in row["members"]]
            continue
        merged.append({"merge_id": out["merge_id"], "target": out["target"], "members": out["members"],
                       "comics": out["comics"]})
        comic_ids |= set(out["comic_ids"])
    return {"merged": merged, "skipped": skipped, "comic_ids": sorted(comic_ids)}


def write_sidecars(db: Session, comics) -> None:
    from .tags import write_sidecars as write

    write(db, comics)


def merges(db: Session, before: int | None = None, limit: int = 30) -> list[dict]:
    """The merges made, newest first; with ``before`` (the id of the last one shown) those older than it."""
    query = select(TagMerge).order_by(TagMerge.id.desc()).limit(limit)
    rows = db.scalars(query.where(TagMerge.id < before) if before else query)
    return [{"id": m.id, "target": m.target, "members": json.loads(m.members_json), "comics": m.comics,
             "by": m.by, "created_at": m.created_at.isoformat() if m.created_at else None,
             "undone_at": m.undone_at.isoformat() if m.undone_at else None} for m in rows]


# --- the AI's proposals ---------------------------------------------------------------------------------

def inventory(db: Session, kind: str) -> list[tuple[str, int]]:
    """Every tag name of one kind once (cases joined) with the number of comics carrying it; no ignored names.
    Ordered by the folded name, so "Spider-Man" and "Spiderman" are neighbours and land in one batch."""
    ignored = ignored_keys(db)
    rows = db.execute(select(Tag.name, func.count(comic_tags.c.comic_id))
                      .join(comic_tags, comic_tags.c.tag_id == Tag.id)
                      .join(Comic, Comic.id == comic_tags.c.comic_id)
                      .where(Comic.missing.is_(False), Tag.kind == kind)
                      .group_by(Tag.id)).all()
    merged: dict[str, list] = {}
    for name, n in rows:
        key = tag_key(name)
        if not key or key in ignored:
            continue
        entry = merged.setdefault(key, [name, 0, Counter()])
        entry[1] += n
        entry[2][name] += n
    out = [(spellings.most_common(1)[0][0], total) for _, total, spellings in merged.values()]
    return sorted(out, key=lambda e: (series_key(e[0]) or e[0].casefold(), e[0].casefold()))


def batch_size(db: Session) -> int:
    from ..settings_store import get_setting

    try:
        return max(50, min(1000, int(get_setting(db, "tag_cleanup_batch") or BATCH)))
    except (TypeError, ValueError):
        return BATCH


def batches(db: Session) -> list[tuple[str, list[tuple[str, int]]]]:
    """The AI calls of one run: (kind, the names of the batch), the tags first; a kind with one name has no pair."""
    size = batch_size(db)
    out = []
    for kind in AI_KINDS:
        names = inventory(db, kind)
        if len(names) > 1:
            out += [(kind, names[i:i + size]) for i in range(0, len(names), size)]
    return out


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["groups"],
    "properties": {
        "groups": {"type": "array", "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["target", "members", "reason"],
            "properties": {
                "target": {"type": "string", "description": "The name to keep: usually the most used spelling "
                           "of the group"},
                "members": {"type": "array", "items": {"type": "string"},
                            "description": "Every tag of the list that means the same, exactly as written there"},
                "reason": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
        }},
    },
}

SYSTEM = (
    "You tidy the tags of a private comic, manga and book collection. Tags name characters, teams, places, "
    "genres and concepts. In the list ([name, number of comics]) find groups of tags that mean exactly the same "
    "thing written differently: spelling, punctuation or case ('Spider-Man', 'Spiderman'), a real name given with "
    "the hero name ('Peter Parker (Spider-Man)' and 'Spider-Man'), a Polish and an English name of the same "
    "character, team or genre ('Kaczor Donald', 'Donald Duck'). Never group different characters or teams that "
    "share a family or a name part (Spider-Man and Spider-Woman, Batman and Batgirl, X-Men and X-Force), "
    "different people who carried one hero name, or a genre with a narrower one. When unsure, leave the tags "
    "out. For each group give the name to keep (prefer the most used spelling; a new name only to fix an obvious "
    "typo) and every member exactly as written in the list. Most tags are in no group. Answer with JSON matching "
    "the schema."
)


def ask(settings: dict, batch: list[tuple[str, int]]) -> dict:
    from .ai import _ask

    prompt = "Find the duplicate tags.\n\n" + json.dumps([[n, c] for n, c in batch], ensure_ascii=False,
                                                         separators=(",", ":"))
    return _ask(settings, prompt, None, SYSTEM, SCHEMA)


def clean_groups(db: Session, data: dict, batch: list[tuple[str, int]], taken: set[str],
                 decided: list[tuple[str, set[str]]] = ()) -> list[dict]:
    """Groups the app may offer: members from this batch only (matched by tag key, shown as the list writes
    them), at least two different tags, no ignored name, no name already in another proposal (``taken``: keys,
    updated here), not a group the user decided against (``decided``: ``decided_groups``)."""
    from .library import split_cv_id

    known = {tag_key(n): n for n, _ in batch}
    ignored = ignored_keys(db)
    out = []
    for group in (data or {}).get("groups") or []:
        if not isinstance(group, dict):
            continue
        target = " ".join(split_cv_id(str(group.get("target") or ""))[0].split())[:255]
        tkey = tag_key(target)
        if not tkey or tkey in ignored:
            continue
        names = []
        for raw in group.get("members") or []:
            key = tag_key(str(raw)) if isinstance(raw, str) else ""
            if key in known and key not in ignored and key not in taken and known[key] not in names:
                names.append(known[key])
        keys = {tag_key(n) for n in names} | {tkey}
        members = [n for n in names if tag_key(n) != tkey]
        if len(keys) < 2 or not members:
            continue
        if tkey not in known and len(names) < 2:
            continue  # a new name for one tag would be a rename, not a merge
        tags = keys & known.keys()  # another new name for the same tags is the same question
        if any(tags == others | ({kept} & known.keys()) for kept, others in decided):
            continue
        taken |= keys
        reason = group.get("reason")
        out.append({"target": known.get(tkey, target), "members": members,
                    "notes": str(reason).strip()[:300] if isinstance(reason, str) and reason.strip() else None})
    return out


def sort_proposals(conn) -> dict[str, int]:
    """The one-time sort of the proposals made before each had a kind (a migration; ``conn``: a connection or a
    session): a waiting proposal whose members are in use in one kind only, with another name of that kind to join, is
    of that kind; one that mixes kinds is withdrawn (accepting it would turn universes into details). The next AI pass
    looks at each kind on its own. Returns the counts {"kept": n, "withdrawn": n}."""
    rows = conn.execute(select(TagMergeProposal.id, TagMergeProposal.target, TagMergeProposal.members_json)
                        .where(TagMergeProposal.status == "pending")).all()
    out = {"kept": 0, "withdrawn": 0}
    if not rows:
        return out
    kinds: dict[str, set[str]] = defaultdict(set)  # tag_key -> the kinds the name is in use as
    for kind, name in conn.execute(select(Tag.kind, Tag.name).where(
            Tag.id.in_(select(comic_tags.c.tag_id).distinct()))).all():
        kinds[tag_key(name)].add(kind)
    for proposal_id, target, members_json in rows:
        members = {tag_key(n) for n in json.loads(members_json)} - {tag_key(target)}
        found = set().union(*(kinds.get(m, ()) for m in members))
        kind = found.pop() if len(found) == 1 else None
        joined = sum(kind in kinds.get(key, ()) for key in members | {tag_key(target)})
        values = {"kind": kind} if kind and joined > 1 else {"status": "withdrawn", "decided_at": utcnow()}
        conn.execute(update(TagMergeProposal).where(TagMergeProposal.id == proposal_id).values(**values))
        out["kept" if "kind" in values else "withdrawn"] += 1
    log.info("Migration: %(kept)d proposals of duplicate tags kept, %(withdrawn)d mixing kinds withdrawn", out)
    return out


def pending_keys(db: Session) -> dict[str, set[str]]:
    """kind -> the names (``tag_key``) of the proposals still waiting for the user."""
    keys: dict[str, set[str]] = defaultdict(set)
    for p in db.scalars(select(TagMergeProposal).where(TagMergeProposal.status == "pending")):
        keys[p.kind].add(tag_key(p.target))
        keys[p.kind] |= {tag_key(n) for n in json.loads(p.members_json)}
    return keys


def decided_groups(db: Session) -> dict[str, list[tuple[str, set[str]]]]:
    """kind -> the groups the user rejected, or merged and undid: (target, members) as ``tag_key``."""
    groups: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
    for p in db.scalars(select(TagMergeProposal).where(TagMergeProposal.status.in_(("rejected", "undone")))):
        groups[p.kind].append((tag_key(p.target), {tag_key(n) for n in json.loads(p.members_json)}))
    return groups


def run_cleanup(db: Session, ctx, provider: str | None, lang: str | None) -> str:
    """The ``tag_cleanup`` job: one AI call per batch (provider chain with fallback, usage recorded), proposals
    committed per batch; no comic changes."""
    from .. import settings_store
    from . import genre_names
    from .ai import AIError, ProviderChain

    found = genre_names.propose(db)  # the ones the app knows itself: several names of one genre
    parts = batches(db)
    db.commit()
    chain = ProviderChain(settings_store.provider_chain(db, provider, lang))
    batch_id = f"job-{getattr(ctx, 'job_id', '')}"
    taken, decided = pending_keys(db), decided_groups(db)
    failed = 0
    ctx.update(total=len(parts), progress=0)
    for i, (kind, part) in enumerate(parts):
        ctx.update(progress=i, message=f"{part[0][0]} … {part[-1][0]}")
        try:
            while True:
                settings = chain.settings
                try:
                    data = ask(settings, part)
                    chain.ok()
                    break
                except AIError as exc:
                    if chain.failed(exc) != "retry":
                        raise
        except AIError as exc:
            ctx.fail_item(i, str(exc))
            failed += 1
            if chain.stopped:
                return f"{chain.stop_message(exc)} (found {found} groups){chain.summary()}"
            continue
        for group in clean_groups(db, data, part, taken[kind], decided[kind]):
            db.add(TagMergeProposal(batch=batch_id, kind=kind, target=group["target"],
                                    members_json=json.dumps(group["members"], ensure_ascii=False),
                                    notes=group["notes"], source=f"ai:{settings.get('_provider_id')}"))
            found += 1
        db.commit()
    ctx.update(progress=len(parts))
    return (f"Found {found} groups of duplicate tags in {sum(len(part) for _, part in parts)} tags ({len(parts)} AI calls"
            + (f", {failed} failed" if failed else "") + ") — review them in Admin → Tools" + chain.summary())


def proposal_listing(db: Session) -> list[dict]:
    """Pending proposals with what each name stands for now (comics per name, of the proposal's kind); names gone
    since are dropped, a proposal with nothing left to merge is not shown."""
    ids_by_key: dict[tuple[str, str], list[int]] = defaultdict(list)
    for tag_id, kind, name in db.execute(select(Tag.id, Tag.kind, Tag.name)):  # a few thousand short rows, once
        ids_by_key[(kind, tag_key(name))].append(tag_id)
    rows = db.execute(select(comic_tags.c.tag_id, func.count()).group_by(comic_tags.c.tag_id)).all()
    per_tag = dict(rows)

    def count(kind: str, name: str) -> int:
        # comics per tag row summed: a comic with two spellings counts twice, rare enough for a review list
        return sum(per_tag.get(i, 0) for i in ids_by_key.get((kind, tag_key(name)), []))

    out = []
    for p in db.scalars(select(TagMergeProposal).where(TagMergeProposal.status == "pending")
                        .order_by(TagMergeProposal.id)):
        members = [{"name": n, "comics": count(p.kind, n)} for n in json.loads(p.members_json)]
        members = [m for m in members if m["comics"]]
        if not members:
            continue
        out.append({"id": p.id, "kind": p.kind, "target": p.target, "target_comics": count(p.kind, p.target),
                    "members": members,
                    "notes": p.notes, "source": p.source,
                    "created_at": p.created_at.isoformat() if p.created_at else None})
    return out
