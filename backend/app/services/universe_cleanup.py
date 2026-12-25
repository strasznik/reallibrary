"""1.3: "Tidy tags" (Tags page, admins): the tags a library has, brought to the rule that tags are universes.

Tags name the universe, the franchise or the main character an item belongs to (services/universe_tags.py). A library
made before that rule carries many other user tags (kind "tag"): slugs of every series name part ("amazing-spider-man",
"daredevil-comics"), markers of other tools, words of titles. ``plan`` reads the library and decides each user tag
(nothing written: the Tags page's preview, and ``scripts/tag_cleanup_preview.py`` on a copy of a database):

* merge: it names universes of the shared list in another spelling ("amazing-spider-man" -> "Spider-Man"; a name of
  two universes -> the first, the others added to its comics): ``tag_merge.merge(kind="tag", new_aliases=False)``, so
  each is a "Recent merges" row with its own Undo;
* remove: it names no universe: a tool's marker, an issue or scan slug, a collected edition (``tag_filter.junk_reason``),
  a slug older versions made of a book's own title or author (``_own_title``; all of reason "junk") or any other name
  (reason "other"). It leaves the comics and the tag goes; it is not put on the
  ignored list (automatic sources bring universes only since 1.3);
* keep: a universe already written as this install writes it ("ok"); the user's own ("owner": the target of a merge
  the user made, or a name written with capitals outside Books libraries, which only a person or another tool's
  ComicInfo.xml writes; with ``owner_too``, on by default, such a name that spells a universe is merged too:
  "peter Parker" -> "Spider-Man"); the subjects of books ("book_subject": every comic of the tag in a Books
  library, e.g. "Fantasy" from the book AI; moved to the genres with ``books_to_genre``, on by default, a change of
  kind, nothing lost); a name the rules would remove but the user decided to keep on every comic it is on ("user",
  below);
* genres: spellings of one genre that differ only in case ("travel", "Travel"), the moved subjects included, become
  one (``Plan.genres``; the spelling is ``genre_names.best_spelling``'s; a genre on an item whose genres the user
  edited stays). Several names of one genre, English and Polish ones too, are only proposed (``genre_names.propose``),
  the user merges them;
* names merged before (the alias list): with ``owner_too`` a kept tag that spells a universe is read as that universe
  too, so a default tag of a merged name is the tag the same run makes and a second run finds nothing left to do;
* rename: a name to remove the user ticked to keep as a tag (``Options.keep``: a universe the shared list does not
  know): it becomes the library's spelling of the series of that name, or the slug in title case ("night-courier" ->
  "Night Courier"), a logged merge like the others, and from then on it is the library's own tag.

The user's decisions on a comic are kept: where the user put the tag on it (``comic_tags.source``, see
services/tag_links.py), edited the comic's tags (lock "tags" or "default_tags") or accepted the suggestion of that tag,
a removed tag stays on that comic (merges still re-spell it). Then the default tags (``library.default_names``) are
added to every comic without such a lock that lacks them after the above (as automatic tags). Then each comic keeps at
most ``universe_tags.MAX_AUTO_TAGS`` automatic tags (``universe_tags.rank``: its series' universe first, then one its
title names, then the rest by name); the user's own (their links, names they kept, accepted suggestions, a book
subject kept) always stay and are not counted; the other automatic tags are trimmed (``Plan.trims``, a planned add is
dropped instead). A merge keeps each link's source (the user's when any merged link was); a name the user ticked to
keep becomes their own tag. With ``dismiss_suggestions`` the tag suggestions still waiting for a name that is no
tag any more are dismissed.

``run`` (job ``tag_universe_cleanup``, the user's click) makes the plan again at its start and does it: every change is
logged (``TagCleanupRun`` + ``TagCleanupChange``, the merges as ``TagMerge``), the sidecars of the changed comics are
rewritten after the commits (ComicInfo.xml inside the archives is not: the files keep their own metadata), and
``undo`` (job ``tag_universe_undo``) takes one run back. Both start again by themselves after a restart: a run cut off
goes on in its own row (``_cut_off``), and the sidecars still to be written are kept with the job. Characters, teams,
places, story arcs, concepts and genres from ComicVine and ComicInfo.xml are details, not tags: never touched here, but
for the case of the genres.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from sqlalchemy import delete, insert, or_, select, update
from sqlalchemy.orm import Session

from ..models import (
    KIND_ARTBOOK,
    KIND_BOOK,
    Comic,
    Library,
    Series,
    Tag,
    TagCleanupChange,
    TagCleanupRun,
    TagMerge,
    TagMergeEntry,
    TagSuggestion,
    comic_tags,
    utcnow,
)

log = logging.getLogger(__name__)

APP_MERGES = "RealLibrary"  # TagMerge.by of the app's own merges ("RealLibrary: story arc names") starts with it
CHUNK = 500  # changes per commit (and per hold of the Dump lock)
LOCKS = ("tags", "default_tags")  # the user edited this comic's tags
TOP = 30  # rows of each list in the preview
ALIASES = "_aliases"  # key of a run's summary: the merged names it pointed at a universe (``tag_merge.move_aliases``)


MAX_KEEP = 5000


@dataclass
class Options:
    books_to_genre: bool = True
    owner_too: bool = True
    dismiss_suggestions: bool = True
    keep: list[str] = field(default_factory=list)  # names to remove the user keeps as tags (re-spelled)

    @classmethod
    def from_raw(cls, raw: dict | None) -> Options:
        raw = raw or {}
        flags = {k: bool(raw.get(k, getattr(cls, k))) for k in ("books_to_genre", "owner_too", "dismiss_suggestions")}
        keep = raw.get("keep") or []
        keep = [" ".join(str(n).split())[:255] for n in keep if isinstance(n, str) and n.strip()][:MAX_KEEP] \
            if isinstance(keep, list) else []
        return cls(**flags, keep=keep)


@dataclass
class Decision:
    tag_id: int
    name: str
    action: str  # merge | remove | keep | genre | rename
    reason: str  # universe | junk | other | ok | owner | user | book_subject | kept
    targets: list[str] = field(default_factory=list)
    comics: int = 0  # comics carrying it (not missing)
    links: list[int] = field(default_factory=list)  # every comic carrying it (also missing ones)
    kept_on: list[int] = field(default_factory=list)  # comics where the user's decision keeps it (remove only)
    own: bool = False  # the user's own tag (a merge target of theirs, or written with capitals): never trimmed


@dataclass
class Plan:
    options: Options
    decisions: list[Decision]
    adds: list[tuple[int, str]]  # (comic id, tag name)
    suggestions: list[int]  # pending suggestion ids to dismiss
    before: dict
    after: dict
    before_names: dict[int, set[str]] = field(default_factory=dict)  # comic id -> user tags now (present comics)
    after_names: dict[int, set[str]] = field(default_factory=dict)  # ... after the plan
    trims: list[tuple[int, str]] = field(default_factory=list)  # (comic id, tag name) over the limit, removed
    over_limit: dict = field(default_factory=dict)  # comics with more automatic tags than the limit, before / after
    genres: list[Decision] = field(default_factory=list)  # genres re-spelled like another one of the same name
    aliases: dict[str, str] = field(default_factory=dict)  # merged names whose kept tag becomes a universe of the list


def _locked(raw: str | None, fields: tuple[str, ...] = LOCKS) -> bool:
    try:
        return bool(set(json.loads(raw or "[]")) & set(fields))
    except ValueError:
        return False


def _nicer(a: str, b: str) -> bool:
    """"Spider-Man" over "Spider man": more capitals, then a hyphen, then the longer one."""
    score = lambda n: (sum(ch.isupper() for ch in n), "-" in n, len(n))  # noqa: E731
    return score(a) > score(b)


def proper_name(name: str, series_names: dict[str, str]) -> str:
    """The name a tag the user keeps gets: the library's series of that name ("night-courier" -> the series' own
    spelling), else the slug in title case ("night-courier" -> "Night Courier"); a name written with capitals as it
    is."""
    from .library import own_tag_name
    from .tag_filter import fold, title_case

    if own_tag_name(name):
        return name
    return series_names.get(fold(name)) or title_case(name)


def _own_title(db: Session, name: str, comic_ids: list[int]) -> bool:
    """A slug of several words that only repeats the title, the series, the file name or the author of every book that
    carries it ("example-anna", "the-example-book"): older versions made such tags. A genre of the shared table
    ("self-help") is one also when a book is called so."""
    from .genre_names import known
    from .tag_filter import is_slug, words

    parts = set(words(name))
    if len(parts) < 2 or not is_slug(name) or known(name):
        return False
    return all(parts <= set(words(" ".join(text for text in row if text))) for row in db.execute(
        select(Comic.title, Comic.series_name, Comic.file_name, Comic.original_name, Comic.creators_json)
        .where(Comic.id.in_(comic_ids))))


def _genre_plan(db: Session, moved: list[Decision], comics: dict) -> list[Decision]:
    """The genres that differ from another one only in case, with the spelling to keep (``genre_names.best_spelling``).
    A genre on an item whose genres the user edited stays as it is. ``moved``: the subjects that become genres; their
    target is set here."""
    from .genre_names import GENRE, best_spelling
    from .tags import tag_key

    links: dict[int, list[int]] = defaultdict(list)
    for tag_id, comic_id in db.execute(select(comic_tags.c.tag_id, comic_tags.c.comic_id).join(
            Tag, Tag.id == comic_tags.c.tag_id).where(Tag.kind == GENRE)):
        links[tag_id].append(comic_id)
    names = {i: name for i, name in db.execute(select(Tag.id, Tag.name).where(Tag.kind == GENRE)) if i in links}
    spellings: dict[str, Counter] = defaultdict(Counter)
    locked: set[int] = set()  # genres on an item whose genres the user edited
    for tag_id, name in names.items():
        spellings[tag_key(name)][name] += len(links[tag_id])
        if any(i in comics and _locked(comics[i].locked_fields_json, (GENRE + "s",)) for i in links[tag_id]):
            locked.add(tag_id)
    for d in moved:
        spellings[tag_key(d.name)][d.name] += len(d.links)

    best = {key: best_spelling(rows.items()) for key, rows in spellings.items()}
    out = []
    for d in moved:
        d.targets = [best[tag_key(d.name)]]
    for tag_id, name in names.items():
        if (target := best[tag_key(name)]) != name and tag_id not in locked:
            shown = sum(1 for i in links[tag_id] if i in comics and not comics[i].missing)
            out.append(Decision(tag_id, name, "merge", "case", [target], shown, links[tag_id]))
    return out


def _universe_aliases(table: dict[str, str], ignored: set[str]) -> dict[str, str]:
    """The entries of the alias list whose kept tag spells a universe of the shared list in another way ("the flash" ->
    "Flash"), with the universe: what the plan makes of that tag itself."""
    from .tags import is_ignored
    from .universe_tags import find

    out = {}
    for name, target in table.items():
        universes = [u for u in find(target) if not is_ignored(u, ignored)]
        if universes and target not in universes:
            out[name] = universes[0]
    return out


def make_plan(db: Session, options: Options | None = None) -> Plan:
    """What the cleanup would do now (see the module text). Reads only."""
    from .autotag import vocabulary
    from .filename_parser import series_key
    from .library import default_names, own_tag_name
    from .tag_filter import fold, junk_reason
    from .tag_merge import alias_of, aliases
    from .tags import ignored_keys, tag_key
    from .tag_links import AUTO
    from .universe_tags import MAX_AUTO_TAGS, find, rank

    options = options or Options()
    ignored = ignored_keys(db)
    table = aliases(db)
    moved = _universe_aliases(table, ignored) if options.owner_too else {}
    table |= moved
    libraries = {lib.id: lib for lib in db.scalars(select(Library))}
    books = {i for i, lib in libraries.items() if lib.kind == KIND_BOOK}
    comics = {r.id: r for r in db.execute(
        select(Comic.id, Comic.library_id, Comic.missing, Comic.locked_fields_json, Comic.series_name, Comic.format,
               Comic.title, Series.universe).outerjoin(Series, Series.id == Comic.series_id)).all()}
    tags = {t.id: t for t in db.scalars(select(Tag).where(Tag.kind == "tag"))}
    links: dict[int, list[int]] = defaultdict(list)
    per_comic: dict[int, list[int]] = defaultdict(list)
    manual: set[tuple[int, int]] = set()  # (comic id, tag id) of the links the user made (services/tag_links.py)
    for tag_id, comic_id, source in db.execute(
            select(comic_tags.c.tag_id, comic_tags.c.comic_id, comic_tags.c.source)
            .where(comic_tags.c.tag_id.in_(select(Tag.id).where(Tag.kind == "tag")))):
        links[tag_id].append(comic_id)
        per_comic[comic_id].append(tag_id)
        if source != AUTO:
            manual.add((comic_id, tag_id))
    about_tags = or_(TagMerge.target_kind == "tag", TagMerge.id.in_(select(TagMergeEntry.merge_id).where(
        TagMergeEntry.kind == "tag")))  # a merge of genres or characters says nothing about a tag of that name
    owner_targets = {tag_key(m.target) for m in db.scalars(select(TagMerge).where(TagMerge.undone_at.is_(None),
                                                                                  about_tags))
                     if not (m.by or "").startswith(APP_MERGES)}
    accepted = {(comic_id, key) for comic_id, key in db.execute(
        select(TagSuggestion.comic_id, TagSuggestion.tag_key).where(TagSuggestion.status == "accepted"))}

    def present(ids):
        return [i for i in ids if i in comics and not comics[i].missing]

    keep = {tag_key(n) for n in options.keep}
    series_names: dict[str, str] = {}  # fold -> the library's nicest spelling of a series name
    for (name,) in db.execute(select(Series.name).where(Series.library_id.not_in(
            [i for i, lib in libraries.items() if lib.is_dump]))):
        key = fold(name or "")
        if key and (key not in series_names or _nicer(name, series_names[key])):
            series_names[key] = name

    decisions: list[Decision] = []
    for tag_id, tag in tags.items():
        ids = links.get(tag_id, [])
        if not ids:
            continue
        shown = present(ids)
        books_only = bool(shown) and all(comics[i].library_id in books for i in shown)
        proper = own_tag_name(tag.name)
        owner = tag_key(tag.name) in owner_targets or (proper and not books_only)
        targets = [n for n in find(tag.name) if tag_key(n) not in ignored]
        d = Decision(tag_id, tag.name, "keep", "ok", targets, len(shown), ids, own=owner)
        if targets and tag.name not in targets:
            d.action, d.reason = "merge", "universe"
            if owner and not options.owner_too:
                d.action, d.reason = "keep", "owner"
        elif targets:
            pass  # a universe already as this install writes it
        elif junk_reason(tag.name, "tag"):
            d.action, d.reason = "remove", "junk"
        elif owner:
            d.action, d.reason = "keep", "owner"
        elif books_only and _own_title(db, tag.name, ids):
            d.action, d.reason = "remove", "junk"
        elif books_only:
            d.action, d.reason = ("genre" if options.books_to_genre else "keep"), "book_subject"
        else:
            d.action, d.reason = "remove", "other"
            d.targets = [proper_name(tag.name, series_names)]  # the spelling "keep as a tag" would give
            if tag_key(tag.name) in keep:
                d.action, d.reason = "rename", "kept"
        if d.action == "remove":
            skey = series_key(tag.name)
            d.kept_on = [i for i in ids if i in comics and (_locked(comics[i].locked_fields_json)
                                                             or (i, skey) in accepted or (i, tag_id) in manual)]
            if d.kept_on and len(d.kept_on) == len(ids):
                d.action, d.reason, d.kept_on = "keep", "user", []  # kept on every comic it is on
        decisions.append(d)

    # each comic's user tags after the decisions, then the default tags it lacks
    by_tag = {d.tag_id: d for d in decisions}
    after: dict[int, set[str]] = {}
    mine: dict[int, set[str]] = defaultdict(set)  # tag_key of the names the user decided on each comic
    auto_before: dict[int, int] = {}  # automatic tags a comic carries now
    for comic_id, tag_ids in per_comic.items():
        names: set[str] = set()
        auto = 0
        for tag_id in tag_ids:
            d = by_tag.get(tag_id)
            if d is None:
                continue
            # the user's: a link they made (``comic_tags.source``), a name they ticked or kept on every comic, a
            # suggestion they accepted; every other link is automatic and counts towards the limit
            decided = ((comic_id, tag_id) in manual or d.reason in ("user", "kept") or comic_id in d.kept_on
                       or (comic_id, series_key(d.name)) in accepted)
            auto += not decided
            if d.action in ("merge", "rename"):
                names |= set(d.targets)
                if decided:
                    mine[comic_id] |= {tag_key(n) for n in d.targets}
            elif d.action == "keep" or (d.action == "remove" and comic_id in d.kept_on):
                names.add(d.name)
                if decided or d.reason == "book_subject":
                    mine[comic_id].add(tag_key(d.name))
        after[comic_id] = names
        auto_before[comic_id] = auto
    adds: list[tuple[int, str]] = []
    own_series: dict[int, list[str]] = {}  # the universes of each comic's series name (ranked first when trimming)
    for comic_id, c in comics.items():
        if c.missing or _locked(c.locked_fields_json):
            continue
        library = libraries.get(c.library_id)
        book = library is not None and (library.kind == KIND_BOOK or (c.format == "book"
                                                                    and library.kind != KIND_ARTBOOK))
        names = default_names(c.series_name, book=book, series_universe=c.universe, table=table)
        own_series[comic_id] = [alias_of(table, n) or n for n in names]
        have = {fold(n) for n in after.get(comic_id, ())}
        for name in names:
            name = alias_of(table, name) or name
            if fold(name) not in have and tag_key(name) not in ignored:
                adds.append((comic_id, name))
                have.add(fold(name))
                after.setdefault(comic_id, set()).add(name)

    # at most MAX_AUTO_TAGS automatic tags (``universe_tags.rank``, the series' own universe first) besides the
    # user's decided names, which always stay and are not counted; the rest is trimmed (a planned add is dropped)
    trims: list[tuple[int, str]] = []
    dropped: set[tuple[int, str]] = set()
    over = {"before": 0, "after": 0, "limit": MAX_AUTO_TAGS}
    planned = set(adds)
    for comic_id, names in after.items():
        c = comics.get(comic_id)
        if c is None or c.missing:
            continue  # a lock does not matter here: the user's own links are not counted and never trimmed
        if auto_before.get(comic_id, 0) > MAX_AUTO_TAGS:
            over["before"] += 1
        auto = [n for n in names if tag_key(n) not in mine[comic_id]]
        ranked = rank([sorted(auto, key=str.casefold)], series=own_series.get(comic_id, ()), title=c.title)
        keep = ranked[:MAX_AUTO_TAGS]  # the user's own names are not counted: only automatic tags are trimmed
        for name in ranked[len(keep):]:
            names.discard(name)
            if (comic_id, name) in planned:
                dropped.add((comic_id, name))
            else:
                trims.append((comic_id, name))
        if len(keep) > MAX_AUTO_TAGS:
            over["after"] += 1
    if dropped:
        adds = [a for a in adds if a not in dropped]

    suggestions: list[int] = []
    if options.dismiss_suggestions:
        gone = {series_key(d.name) for d in decisions if d.action in ("merge", "remove", "genre", "rename")}
        vocab = {k for k in vocabulary(db) if k not in gone} | {series_key(n) for names in after.values()
                                                                for n in names}
        suggestions = [sid for sid, key in db.execute(select(TagSuggestion.id, TagSuggestion.tag_key).where(
            TagSuggestion.status == "pending")) if key not in vocab]

    def shown(names_per_comic: dict[int, set[str]]) -> dict[int, set[str]]:
        return {i: n for i, n in names_per_comic.items() if n and i in comics and not comics[i].missing}

    def counts(names_per_comic: dict[int, set[str]]) -> dict:
        return {"tags": len({tag_key(n) for names in names_per_comic.values() for n in names}),
                "links": sum(len(n) for n in names_per_comic.values()), "comics": len(names_per_comic)}

    before_names = shown({i: {tags[t].name for t in ids} for i, ids in per_comic.items()})
    after_names = shown(after)
    return Plan(options, decisions, adds, suggestions, counts(before_names), counts(after_names), before_names,
                after_names, trims, over, _genre_plan(db, [d for d in decisions if d.action == "genre"], comics), moved)


def preview(db: Session, options: Options | None = None, top: int = TOP) -> dict:
    """The plan as the Tags page shows it: counts, the biggest merges, removals and additions, what stays and why."""
    plan = make_plan(db, options)
    groups: dict[str, list[Decision]] = defaultdict(list)
    for d in plan.decisions:
        groups[f"{d.action}:{d.reason}"].append(d)

    def rows(key: str, limit: int | None = None) -> list[dict]:
        found = sorted(groups.get(key, []), key=lambda d: (-d.comics, d.name.casefold()))
        return [{"name": d.name, "targets": d.targets, "comics": d.comics,
                 **({"kept_on": len(d.kept_on)} if d.kept_on else {})} for d in found[:limit or top]]

    def total(key: str) -> dict:
        found = groups.get(key, [])
        return {"tags": len(found), "comics": sum(d.comics for d in found)}

    added = Counter(name for _, name in plan.adds)
    removed_from: Counter = Counter()  # present comics a tag leaves for good (not a re-spelling)
    for d in plan.decisions:
        if d.action in ("remove", "genre"):
            removed_from.update(i for i in d.links if i not in d.kept_on and i in plan.before_names)
    removed_from.update(i for i, _ in plan.trims)
    merged_on = {i for d in plan.decisions if d.action in ("merge", "rename") for i in d.links
                 if i in plan.before_names}
    return {
        "options": asdict(plan.options),
        "before": plan.before, "after": plan.after,
        "merge": {**total("merge:universe"), "rows": rows("merge:universe")},
        # every row: the user may tick names to keep as tags (``Options.keep``)
        "remove": {**total("remove:other"), "rows": rows("remove:other", MAX_KEEP)},
        "kept": {**total("rename:kept"), "rows": rows("rename:kept", MAX_KEEP)},
        "junk": {**total("remove:junk"), "rows": rows("remove:junk")},
        "owner": {**total("keep:owner"), "rows": rows("keep:owner")},
        "user": {**total("keep:user"), "rows": rows("keep:user")},
        "books": {**total("genre:book_subject" if plan.options.books_to_genre else "keep:book_subject"),
                  "rows": rows("genre:book_subject" if plan.options.books_to_genre else "keep:book_subject"),
                  "to_genre": plan.options.books_to_genre},
        "genres": {"tags": len(plan.genres), "comics": sum(d.comics for d in plan.genres),
                   "rows": [{"name": d.name, "targets": d.targets, "comics": d.comics}
                            for d in sorted(plan.genres, key=lambda d: (-d.comics, d.name.casefold()))[:top]]},
        "kept_on_comics": sum(len(d.kept_on) for d in plan.decisions),
        "add": {"links": len(plan.adds), "comics": len({i for i, _ in plan.adds}),
                "rows": [{"name": n, "comics": c} for n, c in added.most_common(top)]},
        # 1.3: automatic tags over the limit (``universe_tags.MAX_AUTO_TAGS``), the least relevant first
        "trim": {"links": len(plan.trims), "comics": len({i for i, _ in plan.trims}),
                 "rows": [{"name": n, "comics": c} for n, c in Counter(n for _, n in plan.trims).most_common(top)]},
        "over_limit": plan.over_limit,
        "suggestions": len(plan.suggestions),
        "comics_losing": len(removed_from),
        "comics_losing_all": sum(1 for i in plan.before_names if not plan.after_names.get(i)),
        "comics_changed": len(set(removed_from) | merged_on | {i for i, _ in plan.adds}),
    }


# --- doing it (job ``tag_universe_cleanup``) and taking it back (job ``tag_universe_undo``) --------------------------

def _tag(db: Session, kind: str, name: str, cv_id: int | None = None) -> Tag:
    from .library import get_or_create_tag

    return get_or_create_tag(db, kind, name, cv_id, raw=True)


def _link(db: Session, comic_id: int, tag_id: int, source: str | None = None) -> bool:
    """Adds one comic-tag link (core SQL: thousands of comics without loading them) with who added it
    (services/tag_links.py; None: the user's). False: it was there."""
    from .tag_links import MANUAL

    if db.execute(select(comic_tags.c.comic_id).where(comic_tags.c.comic_id == comic_id,
                                                      comic_tags.c.tag_id == tag_id)).first():
        return False
    db.execute(insert(comic_tags).values(comic_id=comic_id, tag_id=tag_id, source=source or MANUAL))
    return True


def _source(db: Session, comic_id: int, tag_id: int) -> str | None:
    return db.scalar(select(comic_tags.c.source).where(comic_tags.c.comic_id == comic_id,
                                                       comic_tags.c.tag_id == tag_id))


def _unlink(db: Session, comic_id: int, tag_id: int) -> bool:
    return db.execute(delete(comic_tags).where(comic_tags.c.comic_id == comic_id,
                                               comic_tags.c.tag_id == tag_id)).rowcount > 0


def _tags_of(db: Session, comic_id: int, name: str) -> list[Tag]:
    """The comic's tags (kind "tag") of one name, in any spelling of it."""
    from .tags import tag_key

    key = tag_key(name)
    return [t for t in db.scalars(select(Tag).join(comic_tags, comic_tags.c.tag_id == Tag.id).where(
        comic_tags.c.comic_id == comic_id, Tag.kind == "tag")) if tag_key(t.name) == key]


def _drop_unused(db: Session, tag_ids) -> None:
    for tag_id in set(tag_ids):
        if not db.execute(select(comic_tags.c.comic_id).where(comic_tags.c.tag_id == tag_id).limit(1)).first():
            db.execute(delete(Tag).where(Tag.id == tag_id))


def _chunks(items: list, size: int = CHUNK):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _write_sidecars(db: Session, ctx, ids: list[int], done: dict[str, int]) -> None:
    """The last step: the tags are done and committed, and the job keeps which sidecars are left, so a stop or a kill
    of the app leaves none of them with the tags of before (a rescan would read those back)."""
    from .. import jobs
    from .tags import write_sidecars

    if isinstance(ctx, jobs.JobContext):
        ctx.keep_rest(ids, done)
    ctx.update(message="Writing sidecars", total=len(ids), progress=0)
    for n, part in enumerate(_chunks(ids, 200)):
        jobs.yield_point(ctx, ids[n * 200:], db, done=done)
        write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(part)))))
        db.commit()
        ctx.update(progress=min(len(ids), (n + 1) * 200))


def _logged_comics(db: Session, row: TagCleanupRun) -> set[int]:
    """The comics a run changed, from its log."""
    return set(db.scalars(select(TagCleanupChange.comic_id).where(TagCleanupChange.run_id == row.id,
                                                                  TagCleanupChange.comic_id.is_not(None)))) \
        | set(db.scalars(select(TagMergeEntry.comic_id).where(
            TagMergeEntry.merge_id.in_(json.loads(row.merge_ids_json or "[]")))))


def _cut_off(db: Session, options: Options, by: str | None) -> TagCleanupRun | None:
    """The newest run when the app ended in the middle of it (its summary has no "comics" yet) and it is asked for
    again: gone on with in its row, so one Undo takes all of it back and all its comics get their sidecars."""
    row = db.scalar(select(TagCleanupRun).order_by(TagCleanupRun.id.desc()).limit(1))
    if row is None or row.undone_at is not None or "comics" in json.loads(row.summary_json or "{}") \
            or row.by != by or json.loads(row.options_json or "{}") != asdict(options):
        return None
    return row


COUNTS = ("merged", "kept", "removed", "trimmed", "added", "to_genre", "dismissed", "genres", "genre_pairs", "comics")


def run(db: Session, ctx, params: dict) -> str:
    """The job: the plan made now and done (``_tidy``), then the sidecars of the changed comics."""
    from .. import jobs

    if params.get(jobs.REST_IDS) is None:
        counts, changed = _tidy(db, ctx, params)
    else:  # stopped while it wrote the sidecars
        counts, changed = Counter(), params[jobs.REST_IDS]
    _write_sidecars(db, ctx, changed, {k: counts[k] for k in COUNTS})
    counts = jobs.tally(ctx, **{k: counts[k] for k in COUNTS})
    return (f"Tags tidied: {counts['merged']} merged into universes, {counts['kept']} kept as your tags, "
            f"{counts['removed']} removed from comics, {counts['trimmed']} over the limit trimmed, "
            f"{counts['added']} universe tags added, "
            f"{counts['to_genre']} moved to the genres, {counts['dismissed']} suggestions dismissed "
            f"({counts['comics']} comics)"
            + (f"; {counts['genres']} genres joined that differed only in case" if counts["genres"] else "")
            + (f"; {counts['genre_pairs']} genres under several names wait in Admin → Tools"
               if counts["genre_pairs"] else ""))


def _tidy(db: Session, ctx, params: dict) -> tuple[Counter, list[int]]:
    """The plan, step by step (merges, removals, moves to the genres, default tags, suggestions), committed in chunks
    under the Dump lock, logged for ``undo``: what was done and the comics whose sidecars are to be written."""
    from .. import locks
    from . import genre_names, tag_merge
    from .tag_links import AUTO, MANUAL

    options = Options.from_raw(params)
    plan = make_plan(db, options)
    moved = tag_merge.move_aliases(db, "tag", plan.aliases)
    run_row = _cut_off(db, options, params.get("by"))
    if run_row is None:
        run_row = TagCleanupRun(by=params.get("by"), options_json=json.dumps(asdict(options)))
        db.add(run_row)
        db.flush()
    before = json.loads(run_row.summary_json or "{}")  # of a run that was cut off: its counts and moved aliases
    moved |= before.pop(ALIASES, None) or {}
    counts: Counter = Counter(before)
    merge_ids: list[int] = json.loads(run_row.merge_ids_json or "[]")
    changed = _logged_comics(db, run_row)

    def save() -> None:
        """One step is done: committed with its log and the counts so far."""
        run_row.merge_ids_json = json.dumps(merge_ids)
        run_row.summary_json = json.dumps(dict(counts) | {ALIASES: moved})
        db.commit()

    save()

    def change(action: str, comic_id: int | None = None, kind: str | None = None, name: str | None = None,
               cv_id: int | None = None, suggestion_id: int | None = None, source: str | None = None) -> None:
        db.add(TagCleanupChange(run_id=run_row.id, action=action, comic_id=comic_id, kind=kind, name=name,
                                cv_id=cv_id, suggestion_id=suggestion_id, source=source))
        if comic_id is not None:
            changed.add(comic_id)

    merges = [d for d in plan.decisions if d.action in ("merge", "rename")]
    ctx.update(total=len(merges), progress=0, message="Merging tags into their universes")
    for i, d in enumerate(merges):
        ctx.update(progress=i, message=d.name)
        with locks.background_hold():
            try:
                out = tag_merge.merge(db, d.targets[0], [d.name], by=params.get("by"), kind="tag", new_aliases=False,
                                      sidecars_now=False)
            except ValueError as exc:
                db.rollback()
                ctx.fail_item(d.name, str(exc))
                continue
            merge_ids.append(out["merge_id"])
            changed.update(out["comic_ids"])
            counts["merged" if d.action == "merge" else "kept"] += 1
            kept = _tag(db, "tag", out["target"])
            if d.action == "rename":  # a name the user ticked to keep: their own tag from now on
                db.execute(update(comic_tags).where(comic_tags.c.tag_id == kept.id,
                                                    comic_tags.c.comic_id.in_(out["comic_ids"]))
                           .values(source=MANUAL))
            for extra in d.targets[1:]:  # a name of two universes: the others too (with the merged link's source)
                tag = _tag(db, "tag", extra)
                for comic_id in out["comic_ids"]:
                    source = _source(db, comic_id, kept.id)
                    if _link(db, comic_id, tag.id, source):
                        change("added", comic_id, "tag", extra, source=source)
            save()
    db.expire_all()

    for action in ("remove", "genre"):
        work = [(d, comic_id) for d in plan.decisions if d.action == action for comic_id in d.links
                if comic_id not in d.kept_on]
        ctx.update(total=len(work), progress=0,
                   message="Removing tags that name no universe" if action == "remove" else "Moving book subjects "
                                                                                            "to the genres")
        for n, part in enumerate(_chunks(work)):
            with locks.background_hold():
                for d, comic_id in part:
                    source = _source(db, comic_id, d.tag_id)
                    if not _unlink(db, comic_id, d.tag_id):
                        continue
                    change("removed", comic_id, "tag", d.name, source=source)
                    counts["removed" if action == "remove" else "to_genre"] += 1
                    if action == "genre":
                        genre = _tag(db, "genre", d.targets[0])
                        if _link(db, comic_id, genre.id):
                            change("added", comic_id, "genre", d.targets[0])
                _drop_unused(db, [d.tag_id for d, _ in part])
                save()
            ctx.update(progress=min(len(work), (n + 1) * CHUNK))

    ctx.update(total=len(plan.trims), progress=0, message="Trimming automatic tags over the limit")
    for n, part in enumerate(_chunks(plan.trims)):
        with locks.background_hold():
            for comic_id, name in part:
                for tag in _tags_of(db, comic_id, name):
                    if _source(db, comic_id, tag.id) != AUTO:
                        continue  # the user's own link of the name: never trimmed
                    if _unlink(db, comic_id, tag.id):
                        change("removed", comic_id, "tag", tag.name, tag.cv_id, source=AUTO)
                        counts["trimmed"] += 1
                    _drop_unused(db, [tag.id])
            save()
        ctx.update(progress=min(len(plan.trims), (n + 1) * CHUNK))

    ctx.update(total=len(plan.adds), progress=0, message="Adding the universe tags of series names")
    for n, part in enumerate(_chunks(plan.adds)):
        with locks.background_hold():
            for comic_id, name in part:
                if _link(db, comic_id, _tag(db, "tag", name).id, AUTO):
                    change("added", comic_id, "tag", name, source=AUTO)
                    counts["added"] += 1
            save()
        ctx.update(progress=min(len(plan.adds), (n + 1) * CHUNK))

    ctx.update(total=len(plan.genres), progress=0, message="Joining genres that differ only in case")
    for i, d in enumerate(plan.genres):
        with locks.background_hold():
            try:
                out = tag_merge.merge(db, d.targets[0], [d.name], by=params.get("by"), kind="genre", new_aliases=False,
                                      sidecars_now=False)
            except ValueError as exc:
                db.rollback()
                ctx.fail_item(d.name, str(exc))
                continue
            merge_ids.append(out["merge_id"])
            changed.update(out["comic_ids"])
            counts["genres"] += 1
            save()
        ctx.update(progress=i + 1)
    if pairs := genre_names.propose(db):  # several names of one genre: the user merges them
        counts["genre_pairs"] = pairs
    db.commit()

    if plan.suggestions:
        with locks.background_hold():
            for sug in db.scalars(select(TagSuggestion).where(TagSuggestion.id.in_(plan.suggestions),
                                                              TagSuggestion.status == "pending")):
                sug.status = "dismissed"
                change("dismissed", suggestion_id=sug.id)
                counts["dismissed"] += 1
            save()

    counts["comics"] = len(changed)
    save()
    log.info("Tag cleanup %s: %s", run_row.id, dict(counts))
    db.expire_all()
    return counts, sorted(changed)


def undo(db: Session, ctx, params: dict) -> str:
    """The job: one run taken back, newest change first: added tags go, removed ones come back, dismissed suggestions
    wait again, then its merges are undone (``tag_merge.undo``). A comic deleted since is skipped. Cut off by a restart
    it goes over the whole log again (what is back already stays so)."""
    from .. import jobs, locks
    from . import tag_merge

    if params.get(jobs.REST_IDS) is not None:  # stopped while it wrote the sidecars
        _write_sidecars(db, ctx, params[jobs.REST_IDS], {"comics": 0})
        return f"Tag cleanup taken back ({jobs.tally(ctx, comics=0)['comics']} comics)"
    row = db.get(TagCleanupRun, int(params.get("run_id") or 0))
    if row is None:
        raise ValueError("This tag cleanup is not known")
    if row.undone_at is not None:
        raise ValueError("This tag cleanup was undone already")
    known = {i for i in db.scalars(select(Comic.id))}
    changes = list(db.scalars(select(TagCleanupChange).where(TagCleanupChange.run_id == row.id)
                              .order_by(TagCleanupChange.id.desc())))
    ctx.update(total=len(changes), progress=0, message="Taking the tag cleanup back")
    for n, part in enumerate(_chunks(changes)):
        with locks.background_hold():
            for ch in part:
                if ch.action == "dismissed":
                    sug = db.get(TagSuggestion, ch.suggestion_id) if ch.suggestion_id else None
                    if sug is not None and sug.status == "dismissed":
                        sug.status = "pending"
                    continue
                if ch.comic_id not in known or not ch.kind or not ch.name:
                    continue
                if ch.action == "added":
                    tag = db.scalar(select(Tag).where(Tag.kind == ch.kind, Tag.name == ch.name))
                    if tag is not None and _unlink(db, ch.comic_id, tag.id):
                        _drop_unused(db, [tag.id])
                elif ch.action == "removed":
                    _link(db, ch.comic_id, _tag(db, ch.kind, ch.name, ch.cv_id).id, ch.source)
            db.commit()
        ctx.update(progress=min(len(changes), (n + 1) * CHUNK))
    db.expire_all()
    for merge_id in reversed(json.loads(row.merge_ids_json or "[]")):
        with locks.background_hold():
            merge = db.get(TagMerge, merge_id)
            if merge is not None and merge.undone_at is not None:
                continue  # taken back already: by hand, or before a restart
            try:
                tag_merge.undo(db, merge_id, sidecars_now=False)
            except ValueError as exc:
                db.rollback()
                ctx.fail_item(str(merge_id), str(exc))
                continue
            db.commit()
    tag_merge.put_aliases_back(db, json.loads(row.summary_json or "{}").get(ALIASES) or {})
    row.undone_at = utcnow()
    db.commit()
    touched = sorted(_logged_comics(db, row) & known)
    db.expire_all()
    _write_sidecars(db, ctx, touched, {"comics": len(touched)})
    return f"Tag cleanup taken back ({jobs.tally(ctx, comics=len(touched))['comics']} comics)"


def runs(db: Session, limit: int = 10) -> list[dict]:
    return [{"id": r.id, "by": r.by, "options": json.loads(r.options_json or "{}"),
             "summary": {k: v for k, v in json.loads(r.summary_json or "{}").items() if k != ALIASES},
             "created_at": r.created_at.isoformat() if r.created_at else None,
             "undone_at": r.undone_at.isoformat() if r.undone_at else None}
            for r in db.scalars(select(TagCleanupRun).order_by(TagCleanupRun.id.desc()).limit(limit))]
