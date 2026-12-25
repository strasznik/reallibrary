"""Book publishers written in many ways become one name ("HELION S.A., ul. Przykładowa 1, 00-000 MIASTO, tel.: ...",
"Helion" and "Helion s.a." are one publisher, "Helion").

Where a book's publisher comes in (its metadata, the AI, the ISBN catalogues, a Dump proposal) the name is cleaned and
spelled as the library spells it: ``publishers.canonical(db, name, book=True)``. This module is the one-time pass over
what came in before (job ``publisher_names_pass``, queued once by ``main._publisher_names_once``, again by "Run again"
in Admin -> Tools -> Publisher names) and that panel's review list.

Only books: the comics, other formats and attachments of Books libraries, and Dump files whose proposal goes to a Books
library (the comic row and the proposal). Comics keep ComicVine's names (their folders are named after the publisher).

Groups (``groups``):
- the same name: one key (``series_key``) after ``clean_name`` (quotes, contact data, legal form, case): "HELION SA",
  "Helion S.A.", "HELION S.A., ul. ..." and "Helion" are one group. Applied by the pass on its own. A name that is only
  contact data ("tel.: ..., e-mail: ...") becomes empty (its own group, key "").
- "Wydawnictwo X" / "Dom Wydawniczy X" / "Wydawnictwo Internetowe X" and "X Publishing|Publications|Books|Media|Press"
  join "X" only when "X" is a book publisher too, and only on an admin's click (``merges``).
- names whose own word (``core``: without "Wydawnictwo", "Publishing", "Press", ... wherever they stand) is the same
  ("Example" / "Agencja Wydawnicza Example") or differs by a letter or two ("Sine Qua Non" / "Sine Que Non") are only
  listed (``similar``), a click merges. Two names the shared list knows as two publishers are never proposed as one.
- imprints ("Helion (Sensus)", "Sensus", "Onepress", "Znak Literanova") have keys of their own: never merged.
- ``clean_name`` also takes off places of publication and a second publisher ("Munich ; New York :
  Prestel" -> "Prestel", ``publisher_places.tidy``), so such names join their publisher's group. What stays unclear (a
  place only, "Princeton"; a series and cut places) is only listed (``unclear``, ``publisher_places.review``) with a
  proposal where one is obvious; an admin's click (or a name typed) applies it to that name's books and proposals.

The name a group gets (``display``): the user's earlier pick (a merge, this pass's own spelling, a locked clean name),
else the most frequent written variant that is clean (no quotes, contact data or legal form) and not shouted
("HELION"), else the clean form with the shouted words written as names ("HELION" -> "Helion").

User locks: a comic whose ``publisher_name`` is locked keeps it (the app cannot tell whether the user typed it or
applied a proposal) and is listed (``locked``, one click applies the group's name, the lock stays); so is a Dump
proposal whose publisher the user edited. Every change is a ``PublisherFix`` row with the old names; "Undo" puts them
back (and locks them: no pass renames them again) and keeps that group out of the pass."""

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from itertools import combinations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import KIND_BOOK, Comic, Job, Library, OrganizeItem, Publisher, PublisherFix, Series, utcnow
from .filename_parser import series_key
from .publisher_places import fold, review
from .publishers import ALIASES, BOOK_ALIASES, all_caps, calm, canonical, clean_name, merged_spellings, shouty

log = logging.getLogger(__name__)

# a new marker for the places of publication (``publisher_places``): the pass runs once more on the next
# start (the groups made one by the earlier pass have nothing left to change: idempotent). Was "publisher_names_2026_11_17".
PASS_KEY = "publisher_names_2026_11_18"
PASS_JOB = "publisher_names_pass"
DECLINED = "_publisher_names_declined"  # keys an admin dismissed or undid: never proposed or applied again
PREFIXES = ("wydawnictwo internetowe", "dom wydawniczy", "wydawnictwo")
SUFFIXES = ("publishing", "publications", "books", "media", "press")
# words that say what a company does, not which one it is: names are compared without them ("similar")
GENERIC = frozenset(
    "wydawnictwo wydawnictwa wydawn wydawnicza wydawniczy wydawnicze dom agencja oficyna grupa internetowe publishing "
    "publisher publishers publication publications pub books book media press comics studio studios entertainment "
    "group company editions edition editorial ediciones edizioni editions verlag the of and i".split())
SIMILAR_MIN = 6  # letters: a shorter core has too many neighbours to be listed for a typing error
SIMILAR_LONG = 9  # from this length two different letters may be a typing error, below it one
OPEN = ("proposed", "error")  # Dump proposals the pass may rewrite


@dataclass
class Row:
    """One place a book's publisher name is written: a comic row or a Dump proposal."""
    kind: str  # "comic" | "item"
    id: int
    comic_id: int
    name: str
    locked: bool  # comic: ``publisher_name`` locked; item: the user edited its publisher
    label: str


@dataclass
class Group:
    keys: set[str]
    rows: list[Row] = field(default_factory=list)
    owner: str | None = None
    basis: Counter | None = None  # a merge: the names as they were before the pass rewrote them (``_union``)
    known: str | None = None  # a calm spelling of the key the library has (a ``Publisher`` row): over a shouted one

    @property
    def names(self) -> Counter:
        return Counter(r.name for r in self.rows)

    @property
    def display(self) -> str | None:
        if self.keys == {""}:
            return None  # only contact data: no name
        if self.owner:
            return self.owner
        # a name written only in capitals ("ZQPRESS") takes the library's calm spelling of it;
        # 0.90: so does any other spelling of the same key (a publisher row the comics share is never renamed)
        return self.known or display_name(self.basis or self.names)

    def changes(self) -> list[Row]:
        d = self.display
        return [r for r in self.rows if not r.locked and r.name != (d or "")]

    def locked(self) -> list[Row]:
        d = self.display
        return [r for r in self.rows if r.locked and r.name != (d or "")]

    def variants(self) -> list[dict]:
        return [{"name": n, "count": c} for n, c in sorted(self.names.items(), key=lambda x: (-x[1], x[0]))]


def display_name(names: Counter) -> str:
    """The most frequent clean, not shouted variant; else the most frequent one cleaned and calmed. A name written one
    way only and already clean stays as it is ("ABC-CLIO", "Wydawnictwo ZQKSIĄŻKA": no group, nothing to choose)."""
    ordered = sorted(names.items(), key=lambda x: (-x[1], x[0]))
    if len(ordered) == 1 and ordered[0][0] and clean_name(ordered[0][0]) == ordered[0][0]:
        return ordered[0][0]
    for name, _ in ordered:
        if name and clean_name(name) == name and not shouty(name):
            return name
    for name, _ in ordered:
        if clean := clean_name(name):
            return calm(clean)
    return ""


def key_of(name: str | None) -> str:
    """The group key of a written name ("" = only contact data)."""
    clean = clean_name(name or "")
    return series_key(clean) if clean else ""


def core(name: str | None) -> str:
    """The name's own word: folded, without the generic words of ``GENERIC`` ("Wydawnictwo Example" and "Example Press"
    -> "example"); "" when nothing else is left."""
    words = re.findall(r"[^\W_]+", fold(clean_name(name or "") or ""))
    return "".join(w for w in words if w not in GENERIC)


def near(a: str, b: str, limit: int) -> bool:
    """At most ``limit`` letters typed wrong, missing, added or swapped with the next one between the two words; a
    different digit is no typing error ("studio84" / "studio85")."""
    if abs(len(a) - len(b)) > limit or [c for c in a if c.isdigit()] != [c for c in b if c.isdigit()]:
        return False
    before, row = [], list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, cb in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > limit:
            return False
    return row[-1] <= limit


def short_forms(name: str) -> list[tuple[str, str]]:
    """(rule, shorter name): "Wydawnictwo Lingo" -> ("prefix", "Lingo"), "Insignis Media" -> ("suffix", "Insignis")."""
    clean = clean_name(name) or ""
    low = clean.casefold()
    out = []
    for prefix in PREFIXES:  # the longest first
        if low.startswith(prefix + " ") and len(clean) > len(prefix) + 1:
            out.append(("prefix", clean[len(prefix):].strip()))
            break
    for suffix in SUFFIXES:
        if low.endswith(" " + suffix) and len(clean) > len(suffix) + 1:
            out.append(("suffix", clean[: -len(suffix)].strip(" ,")))
            break
    return [(rule, short) for rule, short in out if series_key(short)]


# --- reading -------------------------------------------------------------------------------------------------------

def book_library_ids(db: Session) -> list[int]:
    return list(db.scalars(select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))))


def _locked(locked_json: str | None, field_name: str) -> bool:
    try:
        return field_name in json.loads(locked_json or "[]")
    except ValueError:
        return False


def rows(db: Session) -> list[Row]:
    libs = book_library_ids(db)
    if not libs:
        return []
    out: list[Row] = []
    for cid, name, locks, title, file_name in db.execute(
            select(Comic.id, Comic.publisher_name, Comic.locked_fields_json, Comic.title, Comic.file_name)
            .where(Comic.library_id.in_(libs), Comic.publisher_name.is_not(None), Comic.publisher_name != "",
                   Comic.missing.is_(False))):
        out.append(Row("comic", cid, cid, name, _locked(locks, "publisher_name"), title or file_name))
    dump = select(Library.id).where(Library.is_dump.is_(True))
    for iid, item_name, edited, cid, name, locks, title, file_name in db.execute(
            select(OrganizeItem.id, OrganizeItem.publisher, OrganizeItem.edited_json, Comic.id, Comic.publisher_name,
                   Comic.locked_fields_json, Comic.title, Comic.file_name)
            .join(Comic, Comic.id == OrganizeItem.comic_id)
            .where(OrganizeItem.library_id.in_(libs), OrganizeItem.status.in_(OPEN), Comic.library_id.in_(dump),
                   Comic.missing.is_(False), Comic.trashed.is_(False))):
        label = title or file_name
        if name:
            out.append(Row("comic", cid, cid, name, _locked(locks, "publisher_name"), label))
        if item_name:
            out.append(Row("item", iid, cid, item_name, _locked(edited, "publisher"), label))
    return out


def declined(db: Session) -> set[str]:
    return set(settings_store.get_setting(db, DECLINED) or [])


def _owner_picks(db: Session) -> dict[str, str]:
    """key -> the user's spelling: targets of publisher merges (Admin -> Publishers -> Merge) and the merges approved in
    Admin -> Tools -> Publisher names (a book alias to another key). The pass's own spelling of a group is no pick: it
    is worked out again from the names (the same answer)."""
    picks: dict[str, str] = {}
    merged = settings_store.get_setting(db, ALIASES) or {}
    for target in (merged.values() if isinstance(merged, dict) else []):
        if isinstance(target, str) and target.strip():
            picks.setdefault(key_of(target), target)
    for target in merged_spellings(db).values():  # a spelling merge ("MARVEL" into "Marvel")
        picks.setdefault(key_of(target), target)
    books = settings_store.get_setting(db, BOOK_ALIASES) or {}
    for k, target in (books.items() if isinstance(books, dict) else []):
        if isinstance(target, str) and target.strip() and key_of(target) != k:
            picks[k] = target
            picks[key_of(target)] = target
    return picks


def _originals(db: Session) -> dict[tuple[str, int], tuple[str, str]]:
    """(kind, id) -> (name the pass wrote, name before it) for the pass's changes not undone."""
    out: dict[tuple[str, int], tuple[str, str]] = {}
    for name, changes_json in db.execute(select(PublisherFix.name, PublisherFix.changes_json).where(
            PublisherFix.kind == "same", PublisherFix.undone_at.is_(None)).order_by(PublisherFix.id)):
        changes = json.loads(changes_json or "{}")
        for kind, plural in (("comic", "comics"), ("item", "items")):
            for rid, old in changes.get(plural, []):
                out.setdefault((kind, rid), (name or "", old))
    return out


def _shared(db: Session, pub: Publisher, books: list[int]) -> bool:
    """A publisher row the book pass never renames or deletes: ComicVine's (``cv_id``) or one a series outside the
    Books libraries uses (the comics' folders are named after it)."""
    if pub.cv_id is not None:
        return True
    return db.scalar(select(Series.id).where(Series.publisher_id == pub.id, Series.library_id.not_in(books))
                     .limit(1)) is not None


def _known_spellings(db: Session) -> dict[str, str]:
    """{key: the library's calm spelling} from its ``Publisher`` rows (clean, not shouted); a row ComicVine or the
    comics use first (it never changes), then the one most series use."""
    counts = Counter(db.scalars(select(Series.publisher_id).where(Series.publisher_id.is_not(None))))
    elsewhere = set(db.scalars(select(Series.publisher_id).where(  # ``_shared``, asked once for all of them
        Series.publisher_id.is_not(None), Series.library_id.not_in(book_library_ids(db))).distinct()))
    ranked = []
    for pub in db.scalars(select(Publisher)):
        n = pub.name
        if n and clean_name(n) == n and not shouty(n) and not all_caps(n):
            ranked.append((pub.cv_id is None and pub.id not in elsewhere, -counts.get(pub.id, 0), pub.id, n))
    known: dict[str, str] = {}
    for *_rank, n in sorted(ranked):
        known.setdefault(key_of(n), n)
    return known


def groups(db: Session) -> dict[str, Group]:
    """Strict groups by key; the user's pick per group (see the module's doc)."""
    out: dict[str, Group] = {}
    for row in rows(db):
        k = key_of(row.name)
        out.setdefault(k, Group({k})).rows.append(row)
    picks = _owner_picks(db)
    known = _known_spellings(db)
    for k, group in out.items():
        group.known = known.get(k)
        if k and k in picks:
            group.owner = picks[k]
        elif k:
            typed = Counter(r.name for r in group.rows if r.locked and clean_name(r.name) == r.name)
            if typed:
                group.owner = sorted(typed.items(), key=lambda x: (-x[1], x[0]))[0][0]
    return out


def _union(db: Session, parts: list[Group], before: dict[tuple[str, int], tuple[str, str]]) -> Group:
    """Groups merged: the first part's user pick, else the other's, else the shared list's name of the publisher, else
    the most frequent clean name among the names as they came in (before the pass calmed "Wydawnictwo NASZA
    KSIĘGARNIA": "Nasza Księgarnia" wins). ``before``: ``_originals``, read once for all the pairs of a list."""
    merged = Group(set().union(*(g.keys for g in parts)), [r for g in parts for r in g.rows])
    merged.owner = next((g.owner for g in parts if g.owner), None)
    merged.known = next((g.known for g in parts if g.known), None)
    basis: Counter = Counter()
    for r in merged.rows:
        wrote, old = before.get((r.kind, r.id), (None, None))
        basis[old if wrote == r.name and old else r.name] += 1
    merged.basis = basis
    if merged.owner is None and (entry := next((e for g in parts if (e := _entry(g))), None)) is not None:
        merged.owner = _list_target(db, entry)
        merged.keys.add(key_of(merged.owner))
    return merged


def _entry(group: Group):
    """The shared list's publisher of a group, or None."""
    from .publisher_list import resolve

    return next((e for n in (group.display, *group.names) if n and (e := resolve(n))), None)


def _two_publishers(a: Group, b: Group) -> bool:
    """The shared list knows the two groups as two different publishers."""
    ea, eb = _entry(a), _entry(b)
    return ea is not None and eb is not None and ea is not eb


def suggestions(db: Session, strict: dict[str, Group] | None = None) -> tuple[list[dict], list[dict]]:
    """(merges, similar): what only an admin's click merges. Each: key, rule, the merged group."""
    strict = groups(db) if strict is None else strict
    gone, before = declined(db), _originals(db)
    merges: dict[str, dict] = {}
    for k, group in strict.items():
        if not k:
            continue
        for name in set([group.display or ""] + [clean_name(n) or "" for n in group.names]):
            for rule, short in short_forms(name):
                sk = series_key(short)
                if sk not in strict or sk == k or f"merge:{k}>{sk}" in gone or f"merge:{k}>{sk}" in merges \
                        or strict[sk].display == group.display or _two_publishers(strict[sk], group):
                    continue  # no such shorter publisher, dismissed, already one name, or two of the shared list
                union = _union(db, [strict[sk], group], before)
                if union.changes():
                    merges[f"merge:{k}>{sk}"] = {"key": f"merge:{k}>{sk}", "rule": rule, "group": union}
    for item in listed(db, strict, gone, before):
        if not any(frozenset(m["group"].keys) == frozenset(item["group"].keys) for m in merges.values()):
            merges[item["key"]] = item
    paired = {frozenset(m["group"].keys) for m in merges.values()}
    similar = []
    for a, b in _similar_keys(strict):
        key = f"similar:{a}|{b}"
        if key in gone or any({a, b} <= keys for keys in paired) or strict[a].display == strict[b].display \
                or (_entry(strict[a]) and _entry(strict[b])):
            continue  # dismissed, a merge above, one name already, or both on the shared list (``listed`` has them)
        similar.append({"key": key, "rule": "similar", "group": _union(db, [strict[a], strict[b]], before)})
    return list(merges.values()), similar


def _similar_keys(strict: dict[str, Group]) -> list[tuple[str, str]]:
    """Pairs of group keys (sorted) whose names have the same ``core``, or cores a typing error apart (``near``)."""
    by_core: dict[str, list[str]] = {}
    for k, group in strict.items():
        if k and len(own := core(group.display)) >= 2:
            by_core.setdefault(own, []).append(k)
    pairs = {tuple(sorted(p)) for keys in by_core.values() for p in combinations(keys, 2)}
    cores = sorted((c for c in by_core if len(c) >= SIMILAR_MIN), key=len)
    for i, a in enumerate(cores):
        limit = 1 if len(a) < SIMILAR_LONG else 2
        for b in cores[i + 1:]:
            if len(b) - len(a) > limit:
                break
            if a[0] == b[0] and near(a, b, limit):  # the first letter is rarely the wrong one ("northern"/"southern")
                pairs |= {tuple(sorted((x, y))) for x in by_core[a] for y in by_core[b]}
    return sorted(pairs)


def _list_target(db: Session, entry) -> str:
    """The name a publisher of the shared list gets here: a spelling of it the user merged into or picked, else the
    list's name."""
    from .publisher_list import publisher_key

    keys = {publisher_key(s) for s in entry.spellings}
    picks = settings_store.get_setting(db, ALIASES) or {}
    books = settings_store.get_setting(db, BOOK_ALIASES) or {}
    for target in (*(picks.values() if isinstance(picks, dict) else ()), *merged_spellings(db).values(),
                   *(books.values() if isinstance(books, dict) else ())):
        if isinstance(target, str) and target.strip() and publisher_key(target) in keys:
            return target
    return entry.name


def listed(db: Session, strict: dict[str, Group], gone: set[str], before: dict) -> list[dict]:
    """Book publishers the shared list (``publisher_list``) writes another way: "Wydawnictwo Znak" -> "Znak", "Marvel
    Comics" -> "Marvel". Never applied by the pass (names already in the library change only on an admin's click,
    key "list:<key>><key>"); a group the user named (a merge, a pick, a locked clean name) is left as it is. An
    imprint is a publisher of its own: never proposed as its parent."""
    from .publisher_list import entry_of

    out = []
    for k, group in sorted(strict.items()):
        if not k or group.owner or not group.display:
            continue
        entry = entry_of(group.display)
        if entry is None:
            continue
        target = _list_target(db, entry)
        tk = key_of(target)
        key = f"list:{k}>{tk}"[:255]
        if tk == k or key in gone:
            continue
        if tk in strict:
            union = _union(db, [strict[tk], group], before)
        else:
            union = Group(set(group.keys) | {tk}, list(group.rows))
        union.owner = target
        if union.changes():
            out.append({"key": key, "rule": "list", "group": union})
    return out


def listed_comics(db: Session) -> list[dict]:
    """Publishers of comics, manga and the other libraries (not books) that the shared list writes another way
    ("Marvel Comics" -> "Marvel"): listed for an admin's click, which queues the publisher merge (``merge_publishers``,
    it moves files of a ``{publisher}`` folder template). Key "comics:<name>"; hidden ones stay hidden."""
    from sqlalchemy import func

    from .publisher_list import entry_of

    books = set(book_library_ids(db))
    counts: Counter = Counter()
    for name, lib, n in db.execute(select(Comic.publisher_name, Comic.library_id, func.count(Comic.id))
                                   .where(Comic.publisher_name.is_not(None), Comic.publisher_name != "",
                                          Comic.missing.is_(False))
                                   .group_by(Comic.publisher_name, Comic.library_id)):
        if lib not in books:
            counts[name] += n
    for name in db.scalars(select(Publisher.name).join(Series, Series.publisher_id == Publisher.id)
                           .where(Series.library_id.not_in(books) if books else True).distinct()):
        counts.setdefault(name, 0)
    gone = declined(db)
    out = []
    for name, n in sorted(counts.items(), key=lambda x: (-x[1], x[0].casefold())):
        entry = entry_of(name)
        if entry is None or f"comics:{name}"[:600] in gone:
            continue
        target = _list_target(db, entry)
        if target != name:
            out.append({"key": f"comics:{name}"[:600], "name": name, "target": target, "comics": n,
                        "parent": entry.parent})
    return out


# --- writing -------------------------------------------------------------------------------------------------------

def _target_publisher(db: Session, display: str) -> Publisher:
    """The publisher row a group's book series point at: the one of that exact name, else a row of the same key only
    books use, renamed ("HELION" spelled as the group), else a new row. 0.90: a row ComicVine or the comics use is
    never renamed (their folders are named after it): the books get a row of their own."""
    pub = db.scalar(select(Publisher).where(Publisher.name == display))
    if pub is None:
        k = series_key(display)
        books = book_library_ids(db)
        pub = next((p for p in db.scalars(select(Publisher).order_by(Publisher.id))
                    if series_key(p.name) == k and not _shared(db, p, books)), None)
        if pub is None:
            pub = Publisher(name=display)
            db.add(pub)
            db.flush()
        else:
            pub.name = display
    return pub


def apply_group(db: Session, group: Group, *, key: str, kind: str, by: str | None,
                only: list[Row] | None = None, series_too: bool = False) -> tuple[PublisherFix | None, list[int]]:
    """Writes the group's name into its rows (``only``: these rows, also locked ones: an admin's click), its book
    series' publisher (with ``only``: when ``series_too``), the book publisher aliases (never with ``only``). Returns
    the ``PublisherFix`` (None: nothing changed) and the comics whose sidecar to write after the commit."""
    from .organizer import refresh_destination

    display = group.display
    todo = only if only is not None else group.changes()
    changes: dict = {"comics": [], "items": [], "series": [], "aliases": {}}
    sidecars: list[int] = []
    for row in todo:
        if row.kind == "comic":
            comic = db.get(Comic, row.id)
            if comic is None or comic.publisher_name != row.name:
                continue
            changes["comics"].append([comic.id, comic.publisher_name])
            comic.publisher_name = display
            sidecars.append(comic.id)
        else:
            item = db.get(OrganizeItem, row.id)
            if item is None or item.publisher != row.name or item.status not in OPEN:
                continue
            changes["items"].append([item.id, item.publisher])
            item.publisher = display or ""
            refresh_destination(db, item)
    if display and (only is None or series_too):
        libs = book_library_ids(db)
        target = None
        for series in db.scalars(select(Series).where(Series.library_id.in_(libs), Series.publisher_id.is_not(None))):
            pub = db.get(Publisher, series.publisher_id)
            if pub is None or pub.name == display or key_of(pub.name) not in group.keys:
                continue
            target = target or _target_publisher(db, display)
            if pub.id != target.id:
                changes["series"].append([series.id, pub.name])
                series.publisher_id = target.id
        db.flush()
        for pub in list(db.scalars(select(Publisher))):  # never one ComicVine or any series uses
            if pub.name != display and key_of(pub.name) in group.keys and pub.cv_id is None \
                    and db.scalar(select(Series.id).where(Series.publisher_id == pub.id).limit(1)) is None:
                db.delete(pub)  # an empty variant row (get_or_create_publisher makes it again when needed)
    if display and only is None:
        books = dict(settings_store.get_setting(db, BOOK_ALIASES) or {})
        before = dict(books)
        for k, v in list(books.items()):  # an older group merged into this one now ends at its name
            if key_of(v) in group.keys:
                books[k] = display
        for k in group.keys:
            books[k] = display
        for k in set(books) | set(before):
            if books.get(k) != before.get(k):
                changes["aliases"][k] = before.get(k)
        if changes["aliases"]:
            settings_store.set_setting(db, BOOK_ALIASES, books)
    if not (changes["comics"] or changes["items"] or changes["series"]):
        return None, []
    fix = PublisherFix(key=key[:255], kind=kind, name=display, changes_json=json.dumps(changes, ensure_ascii=False),
                       by=(by or "")[:64] or None)
    db.add(fix)
    db.flush()
    return fix, sidecars


def undo(db: Session, fix_id: int, by: str | None = None) -> dict:
    """Puts the old names back where the fix's name still stands (locked: no pass renames them again), the book
    series' publishers and the aliases; the group is never proposed or applied again."""
    from .library import lock
    from .organizer import refresh_destination

    fix = db.get(PublisherFix, fix_id)
    if fix is None:
        raise LookupError("No such publisher name change")
    if fix.undone_at is not None:
        raise ValueError("Already undone")
    changes = json.loads(fix.changes_json or "{}")
    comic_ids: list[int] = []
    for cid, old in changes.get("comics", []):
        comic = db.get(Comic, cid)
        if comic is not None and comic.publisher_name == fix.name:
            comic.publisher_name = old
            lock(comic, "publisher_name")
            comic_ids.append(cid)
    for iid, old in changes.get("items", []):
        item = db.get(OrganizeItem, iid)
        if item is not None and (item.publisher or "") == (fix.name or "") and item.status in OPEN:
            item.publisher = old
            refresh_destination(db, item)
    if changes.get("aliases"):
        books = dict(settings_store.get_setting(db, BOOK_ALIASES) or {})
        for k, old in changes["aliases"].items():
            if books.get(k) == fix.name:
                if old is None:
                    books.pop(k, None)
                else:
                    books[k] = old
        settings_store.set_setting(db, BOOK_ALIASES, books)
    # 0.90: the aliases are back first; the series get their publisher of exactly the old spelling (a lookup by key
    # found the group's row again: "HELION" stayed "Helion")
    for sid, old in changes.get("series", []):
        series = db.get(Series, sid)
        pub = db.get(Publisher, series.publisher_id) if series is not None and series.publisher_id else None
        if pub is not None and pub.name == fix.name and old:
            back = db.scalar(select(Publisher).where(Publisher.name == old))
            if back is None:
                back = Publisher(name=old)
                db.add(back)
                db.flush()
            series.publisher_id = back.id
    gone = declined(db)
    gone.add(fix.key)
    settings_store.set_setting(db, DECLINED, sorted(gone))
    fix.undone_at = utcnow()
    log.info("Publisher names: change %s (%s) undone by %s", fix.id, fix.name, by or "?")
    return {"comic_ids": comic_ids, "undone": fix.id}


def dismiss(db: Session, key: str) -> dict:
    gone = declined(db)
    gone.add(key[:600])
    settings_store.set_setting(db, DECLINED, sorted(gone))
    return {"comic_ids": [], "dismissed": key}


def _locked_rows(db: Session, strict: dict[str, Group]) -> list[tuple[str, Row, Group]]:
    gone = declined(db)
    out = []
    for k, group in strict.items():
        if f"auto:{k}" in gone:
            continue
        for row in group.locked():
            key = f"locked:{row.kind}:{row.id}:{row.name}"
            if key not in gone:
                out.append((key, row, group))
    return out


def _known(strict: dict[str, Group]) -> dict[str, str]:
    """{key: name} of the book publishers the library writes clearly (for an unclear name's proposal)."""
    return {k: g.display for k, g in strict.items() if k and g.display and review(g.display) is None}


def unclear(db: Session, strict: dict[str, Group] | None = None) -> list[tuple[str, Group, dict]]:
    """(key, group, {"reason", "proposal"}) of the names that stay unclear after cleaning: a place
    only ("Princeton"), a series name and cut places ("Routledge research series, Abingdon, New"). Never
    changed by the pass; listed until an admin applies a name or hides it."""
    strict = groups(db) if strict is None else strict
    gone = declined(db)
    known = _known(strict)
    out = []
    for k, group in sorted(strict.items()):
        key = f"place:{k}"[:255]
        if not k or key in gone:
            continue
        found = review(group.display, known)
        if found is not None:
            out.append((key, group, found))
    return out


def _apply_unclear(db: Session, key: str, name: str | None, by: str | None) -> dict:
    """An admin's click on an unclear name: the proposal (or the name typed) written into every book and Dump
    proposal of that name, locked ones too (their lock stays), and into their book series' publisher."""
    for k, group, found in unclear(db):
        if k != key:
            continue
        typed = " ".join((name or "").split())
        target = (canonical(db, typed, book=True) or typed) if typed else found["proposal"]
        if not target:
            err = ValueError("Type the publisher's name")
            err.status = 400  # type: ignore[attr-defined]
            raise err
        rows = [r for r in group.rows if r.name != target]
        pick = Group(set(group.keys) | {key_of(target)}, rows, owner=target)
        fix, comic_ids = apply_group(db, pick, key=key, kind="place", by=by, only=rows, series_too=True)
        return {"comic_ids": comic_ids, "fix_id": fix.id if fix else None}
    err = ValueError("This proposal changed meanwhile; show the list again")
    err.status = 409  # type: ignore[attr-defined]
    raise err


def approve(db: Session, key: str, by: str | None = None, name: str | None = None) -> dict:
    """An admin's click on a merge, a similar pair, a locked name or an unclear name (``name``: the publisher typed
    for it): applied as the panel showed it (409 when the proposal is gone)."""
    if key.startswith("place:"):
        return _apply_unclear(db, key, name, by)
    strict = groups(db)
    if key.startswith("locked:"):
        for k, row, group in _locked_rows(db, strict):
            if k == key:
                fix, comic_ids = apply_group(db, group, key=key, kind="locked", by=by, only=[row])
                return {"comic_ids": comic_ids, "fix_id": fix.id if fix else None}
    else:
        merges, similar = suggestions(db, strict)
        for s in merges + similar:
            if s["key"] == key:
                fix, comic_ids = apply_group(db, s["group"], key=key, kind=s["rule"], by=by)
                return {"comic_ids": comic_ids, "fix_id": fix.id if fix else None}
    err = ValueError("This proposal changed meanwhile; show the list again")
    err.status = 409  # type: ignore[attr-defined]
    raise err


def auto_groups(db: Session, strict: dict[str, Group] | None = None) -> list[tuple[str, Group]]:
    strict = groups(db) if strict is None else strict
    gone = declined(db)
    return [(f"auto:{k}", g) for k, g in sorted(strict.items()) if f"auto:{k}" not in gone and g.changes()]


def _group_out(key: str, group: Group, rule: str | None = None) -> dict:
    return {"key": key, "rule": rule, "name": group.display, "variants": group.variants(),
            "changes": len(group.changes()), "locked": len(group.locked())}


def pending(db: Session) -> bool:
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    waiting = db.scalar(select(Job.id).where(Job.type == PASS_JOB, Job.status.in_(("queued", "running"))).limit(1))
    return PASS_KEY not in done or waiting is not None


def plan(db: Session) -> dict:
    """Admin -> Tools -> Publisher names: what the pass would still change, the merges and similar names to approve,
    the locked names, and the changes made (newest first) with their undo."""
    strict = groups(db)
    merges, similar = suggestions(db, strict)
    fixes = []
    for fix in db.scalars(select(PublisherFix).order_by(PublisherFix.id.desc()).limit(200)):
        changes = json.loads(fix.changes_json or "{}")
        old = Counter(o for _, o in changes.get("comics", []) + changes.get("items", []))
        fixes.append({"id": fix.id, "key": fix.key, "kind": fix.kind, "name": fix.name,
                      "variants": [{"name": n, "count": c} for n, c in old.most_common()],
                      "comics": len(changes.get("comics", [])), "items": len(changes.get("items", [])),
                      "created_at": _iso(fix.created_at), "undone_at": _iso(fix.undone_at)})
    return {
        "pending": pending(db),
        "auto": [_group_out(k, g, "same") for k, g in auto_groups(db, strict)],
        "merges": [_group_out(m["key"], m["group"], m["rule"]) for m in merges],
        "similar": [_group_out(s["key"], s["group"], "similar") for s in similar],
        "locked": [{"key": k, "kind": r.kind, "id": r.id, "comic_id": r.comic_id, "label": r.label, "value": r.name,
                    "proposed": g.display} for k, r, g in _locked_rows(db, strict)],
        "unclear": [{"key": k, "name": g.display, "reason": found["reason"], "proposal": found["proposal"],
                     "variants": g.variants(), "books": len({r.comic_id for r in g.rows}),
                     "locked": sum(1 for r in g.rows if r.locked), "comic_id": g.rows[0].comic_id,
                     "label": g.rows[0].label} for k, g, found in unclear(db, strict)],
        "fixes": fixes,
        "listed_comics": listed_comics(db),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def fix_all(db: Session, by: str | None = None, after_each=None, ctx=None) -> dict:
    """Applies every same-name group (``auto_groups``), a commit per group (``after_each(comic_ids)`` after it). The
    job (``ctx``) steps aside between two groups; its next run finds those that are left by itself."""
    from .. import jobs, locks

    out = {"groups": 0, "comics": 0, "items": 0}
    keys = [key for key, _group in auto_groups(db)]
    for i, key in enumerate(keys):
        jobs.yield_point(ctx, keys[i:], db, done=out)
        with locks.background_hold():
            db.expire_all()
            group = groups(db).get(key.removeprefix("auto:"))
            if group is None or not group.changes():
                continue
            fix, comic_ids = apply_group(db, group, key=key, kind="same", by=by)
            db.commit()
        if fix is None:
            continue
        changes = json.loads(fix.changes_json)
        out["groups"] += 1
        out["comics"] += len(changes["comics"])
        out["items"] += len(changes["items"])
        if after_each:
            after_each(comic_ids)
    return out


def write_sidecars(db: Session, comic_ids: list[int]) -> None:
    from pathlib import Path

    from .library import save_sidecar

    for comic in db.scalars(select(Comic).where(Comic.id.in_(comic_ids), Comic.missing.is_(False))
                            .execution_options(populate_existing=True)):
        if Path(comic.path).exists():
            save_sidecar(db, comic)


def run_pass(db: Session, ctx, params: dict | None = None) -> str:
    """The job ``publisher_names_pass`` (main lane, background tier, AUTO_RESUME): every same-name group applied, the
    pass marked done (``PASS_KEY``); what needs an admin stays in Admin -> Tools -> Publisher names."""
    from .. import jobs

    db.commit()
    by = f"job {PASS_JOB}"
    result = fix_all(db, by=by, after_each=lambda ids: write_sidecars(db, ids), ctx=ctx)
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    if PASS_KEY not in done:
        settings_store.set_setting(db, "_startup_passes_done", done + [PASS_KEY])
    db.commit()
    strict = groups(db)
    merges, similar = suggestions(db, strict)
    n = jobs.tally(ctx, groups=result["groups"], comics=result["comics"], items=result["items"],
                   merges=len(merges) + len(similar), locked=len(_locked_rows(db, strict)),
                   unclear=len(unclear(db, strict)))
    message = (f"Publisher names: {n['groups']} names made one on {n['comics']} books and {n['items']} Dump "
               f"proposals, {n['merges']} merges, {n['locked']} locked names and {n['unclear']} unclear names to "
               f"review in Admin -> Tools -> Publisher names")
    log.info(message)
    return message
