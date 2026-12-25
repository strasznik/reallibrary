"""0.52 ("series names"): one display name per series key.

The grouping already ignores punctuation, case and a leading article (``filename_parser.series_key``), so
"Marvel-Verse - Guardians of the Galaxy" and "Marvel-Verse: Guardians of the Galaxy" are one series; but every
file showed the spelling it came with. This module picks the name a key is shown under.

Priority (``resolve``), strongest first:

1. ``owner`` - a name the user set: a library series they renamed or merged into (``Series.name_locked_by`` a user
   or merge), or their own edit of a Dump file's series. Never changed by anything here.
2. ``dictionary`` - ``series_dictionary.CANONICAL`` for the key.
3. ``comicvine`` - the ComicVine volume name of a matched series (or Dump file), when it is a spelling of the
   same key (``clean_cv_series``: no "Omnibus", no year, no Epic Collection subtitle).
4. ``library`` - the Dump only: the name the library series of the key has now (the Dump follows the library;
   the library's own spelling is tidied by the user's click in Admin -> Libraries -> Tidy series names).
5. ``style`` - the best written variant (``rank``): never an all-lowercase or squashed one ("kingspawn") when a
   spaced one exists; keeps "?", "!", "..." of an official title; ": " before " - " before no separator; title case
   with small words lower; "&" and a team-up "/" when a variant has them; dotted acronyms (U.S.A.).
6. ``common`` - the spelling most files have.

Every candidate first goes through ``normalize`` (``tidy_punctuation`` plus the dictionary's shapes: "Dr." ->
"Doctor" before the known names, S.H.I.E.L.D., team-up slashes, collection lines): the written form only, the key
stays the same (tests check it on a long list of real series names). The style rules choose between spellings; they never
invent a word.

What the dictionary learns: the user's names and merges and the ComicVine names are read from the tables that
hold them already (``series`` pins and links, ``cv_cache`` volumes), so an Undo or a rename is followed at once;
nothing is copied into a table of its own.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from . import series_dictionary as dic
from .filename_parser import (DOCTOR_ALIAS, bare_line, clean_cv_series, parse_filename, plain_key, series_key,
                              split_collection_line, strip_omnibus, tidy_punctuation)

OWNER, DICTIONARY, COMICVINE, LIBRARY, STYLE, COMMON = "owner", "dictionary", "comicvine", "library", "style", "common"
NAMED_KINDS = ("comic", "manga")  # books and artbooks are named after their titles: left alone

SMALL_WORDS = {"of", "the", "by", "and", "in", "on", "at", "to", "a", "an", "vs", "vs.", "for", "from", "with"}

_CANONICAL = {series_key(name): name for name in dic.CANONICAL}
_TEAM_TAIL = r"(?=$|\s*(?::|\s[-–—]|[-–—]\s)|\s+(?:modern\s+era\s+epic|epic\s+collection|omnibus|by)\b)"


def _loose(name: str) -> str:
    """A pattern of a name whose hyphens and spaces may be written either way ("Spider-Man", "Spider Man")."""
    return r"[-\s]?".join(re.escape(part) for part in re.split(r"[-\s]+", name))


_TEAM_UPS = [(re.compile(rf"^(?:the\s+)?{_loose(a)}\s*(?:/|[-–—]|\s)\s*{_loose(b)}{_TEAM_TAIL}", re.I), f"{a}/{b}")
             for a, b in dic.TEAM_UPS]
_SHIELD = (re.compile(r"\b(agents?\s+of\s+)S\.?H\.?I\.?E\.?L\.?D\b\.?", re.I), re.compile(r"\bSHIELD\b"))
_MS_MARVEL = re.compile(r"\bms\.?\s+marvel\b", re.I)
_COLON_LINES = [(re.compile(rf"^{_loose(line)}\b\s*(?::|[-–—])?\s*(?=\S)", re.I), line) for line in dic.COLON_LINES]
_SEPARATOR = re.compile(r"^\s*(?::|[-–—])\s*")
_WORDS = re.compile(r"[\s\-–—/:,]+")


def normalize(name: str, publisher: str | None = None) -> str:
    """The written form of a name with the dictionary's shapes; ``series_key`` of the result is the name's.
    0.56: "Daredevil Masterworks" -> "Marvel Masterworks: Daredevil" unless ``publisher`` is known and not Marvel."""
    text = tidy_punctuation(name)
    text = DOCTOR_ALIAS.sub("Doctor ", text)
    text = _SHIELD[0].sub(lambda m: m.group(1) + dic.SHIELD, text)
    text = _SHIELD[1].sub(dic.SHIELD, text)
    text = _MS_MARVEL.sub(dic.MS_MARVEL, text)
    for rx, pair in _TEAM_UPS:
        if m := rx.match(text):
            rest = text[m.end():]
            sep = _SEPARATOR.match(rest)
            text = f"{pair}: {rest[sep.end():]}" if sep and rest[sep.end():] else f"{pair}{rest}"
            break
    for rx, line in _COLON_LINES:
        if m := rx.match(text):
            text = f"{line}: {text[m.end():]}"
    line, number, title = split_collection_line(text, publisher)
    if line and number is None and title is None and series_key(line) == series_key(text):
        text = line  # "Marvel Masterworks - Captain America" -> "Marvel Masterworks: Captain America"
    return " ".join(text.split())


_ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.I)


def _words(name: str) -> int:
    """Words as written, without a leading article (the key ignores it): "kingspawn" 1, "King Spawn" 2."""
    return len([w for w in _WORDS.split(_ARTICLE.sub("", name.strip())) if w])


def _case_errors(name: str) -> int:
    """Title case: the first word and the first after ": ", " - " or "/" capitalised, the small words lower, the
    other words capitalised (digits and marks do not count)."""
    errors, first = 0, True
    for word in name.split(" "):
        if word in ("-", "–", "—"):
            first = True
            continue
        core = word.lstrip("\"'([{")
        if not core or not core[0].isalpha():
            first = word.endswith(":")
            continue
        bare = core.lower().rstrip(":,!?")
        if first:
            errors += core[0].islower()
        elif bare in SMALL_WORDS:
            errors += core[0].isupper() and (len(core.rstrip(".:,")) == 1 or not core.isupper())
        else:
            errors += core[0].islower()
        first = word.endswith(":") or word.endswith("/")
    return errors


def _marks(name: str) -> int:
    return name.count("?") + name.count("!") + name.count("...")


def _dots(name: str) -> int:
    return name.replace("...", "").count(".")


def english(languages, names) -> bool:
    """Whether the English casing rules apply to a key ("28 dni później" is Polish and keeps its
    spelling): its files are in English (one known language "en" is enough), or no file's language is known and
    every spelling is plain ASCII. Another language: the most common spelling decides the case."""
    known = {(lang or "").strip().lower() for lang in languages or ()} - {""}
    if known:
        return "en" in known
    return all(ch.isascii() for n in names for ch in n if ch.isalpha())


def rank(name: str, everyone: list[str], english_case: bool = True) -> tuple:
    """Lower is better. ``everyone``: the candidates it is compared with (an all-lowercase or squashed spelling
    loses only to a better written one). ``english_case`` False (another language): neither the title case nor the
    all-lowercase rule counts."""
    most_words = max(_words(n) for n in everyone)
    some_upper = english_case and any(any(ch.isupper() for ch in n) for n in everyone)
    unfit = (_words(name) < most_words) + (some_upper and not any(ch.isupper() for ch in name))
    # separators: ": " first, then " - ", then none ("Thor - God of Thunder" over "Thor God of Thunder")
    return (unfit, -_marks(name), -name.count(": "), -len(re.findall(r"\s[-–—]\s", name)),
            _case_errors(name) if english_case else 0, -name.count("&"), -name.count("/"), -_dots(name))


_DOTTED = re.compile(r"\b((?:[A-Za-z]\.){2,})")


def other_title(a: str, b: str) -> bool:
    """Two names of one key that are different titles: a dotted acronym in one is a plain word in the other
    ("W.E.B. of Spider-Man" and "Web of Spider-Man"); "U.S.A." and "USA" are one (the plain one is capitals)."""
    for x, y in ((a, b), (b, a)):
        for m in _DOTTED.finditer(x):
            letters = m.group(1).replace(".", "")
            if re.search(rf"\b{letters}\b", y, re.I) and not re.search(rf"\b{letters.upper()}\b", y):
                return True
    return False


@dataclass
class Choice:
    name: str
    why: str


def best(candidates: Counter, english_case: bool = True) -> Choice | None:
    """The style and count levels over normalised candidates."""
    if not candidates:
        return None
    names = list(candidates)
    # another language on a tie: the spelling with fewer capitals (most languages write titles in sentence case:
    # "28 dni później"), never the alphabetical order (capitals sort first)
    order = sorted(names, key=lambda n: (rank(n, names, english_case), -candidates[n],
                                         0 if english_case else sum(ch.isupper() for ch in n), -len(n), n))
    if len(order) > 1 and rank(order[0], names, english_case) == rank(order[1], names, english_case):
        return Choice(order[0], COMMON)
    return Choice(order[0], STYLE)


def resolve(variants: Counter, *, owner: list[str] | None = None, cv: list[str] | None = None,
            library: list[str] | None = None, languages=None, publisher: str | None = None) -> Choice | None:
    """The name of one key: ``variants`` = spellings -> files, ``owner`` = names the user set (first wins),
    ``cv`` = ComicVine volume names of matched files/series, ``library`` = names of the key's library series (the
    Dump's level 4), ``languages`` = the languages of its files (``english``: the casing rules or not),
    ``publisher`` (0.56) = the files' publisher when known ("X Masterworks" of another publisher keeps its name)."""
    spellings = [v for v in variants if v and v.strip()]
    keys = {series_key(v) for v in spellings} | {series_key(n) for n in owner or ()}
    if owner:
        return Choice(owner[0], OWNER)
    if not spellings:
        return None
    key = series_key(max(spellings, key=lambda v: variants[v]))
    if key in _CANONICAL:
        return Choice(_CANONICAL[key], DICTIONARY)
    pool: Counter = Counter()
    for v in spellings:
        pool[normalize(v, publisher)] += variants[v]
    fixed = [normalize(n, publisher) for n in cv or () if n and series_key(n) in keys]
    if fixed:
        return Choice(Counter(fixed).most_common(1)[0][0], COMICVINE)
    shelf = [normalize(n, publisher) for n in library or () if n and series_key(n) in keys]
    case = english(languages, [*pool, *shelf])
    if shelf:
        everyone = list(pool) + shelf
        fit = [n for n in shelf if rank(n, everyone, case)[0] == 0]
        if fit:
            return Choice(min(fit, key=lambda n: (rank(n, everyone, case), -pool.get(n, 0), n)), LIBRARY)
        for n in shelf:
            pool.setdefault(n, 0)
    return best(pool, case)


# --- the database side ---------------------------------------------------------------------------------------

def cv_name(db: Session, volume_id: int | None) -> str | None:
    """A ComicVine volume's name from the cache (a database read, never an API call), as a series name here."""
    from .comicvine import _cached_volume

    volume = _cached_volume(db, volume_id)
    return _volume_name((volume or {}).get("name") if isinstance(volume, dict) else None)


def _volume_name(name) -> str | None:
    return clean_cv_series(name.strip()) if isinstance(name, str) and name.strip() else None


PINS_TTL = 30.0  # seconds a session keeps the user's names (a Dump pass proposes thousands of files)


def _pins(db: Session) -> dict[str, list[tuple[int, str]]]:
    """key of the name -> [(library id, name)] of every library series the user renamed or merged into. Pins are
    few: one query, kept in the session for PINS_TTL (a user's rename meanwhile is seen by the next pass)."""
    import time

    from ..models import LOCK_MERGE, LOCK_OWNER, Library, Series

    cached = db.info.get("series_names_pins")
    if cached is not None and time.monotonic() - cached[0] < PINS_TTL:
        return cached[1]
    out: dict[str, list[tuple[int, str]]] = {}
    for name, lib in db.execute(select(Series.name, Series.library_id).join(Library, Library.id == Series.library_id)
                                .where(Series.name_locked.is_(True),
                                       func.coalesce(Series.name_locked_by, LOCK_OWNER).in_((LOCK_OWNER, LOCK_MERGE)),
                                       Library.kind.in_(NAMED_KINDS), Library.is_dump.is_(False))):
        if name:
            out.setdefault(series_key(name), []).append((lib, name))
    db.info["series_names_pins"] = (time.monotonic(), out)
    return out


def owner_names(db: Session, key: str, library_id: int | None = None) -> list[str]:
    """Names the user set for a key: library series they renamed or merged into whose name is of this key (a
    renamed series keeps its old key, so the name decides), the given library's first."""
    return [name for _, name in sorted((lib != library_id, name) for lib, name in _pins(db).get(key, ()))]


def dump_name(db: Session, item, comic, own: str | None) -> Choice | None:
    """0.52: the series name a Dump file is proposed with (``organizer.propose``; never over the user's edit,
    the caller checks): ``resolve`` over the spellings of the key among its Dump files (``own`` = this file's) and
    the library series of the key in the target library. Every file of a key sees the same files, so a frame
    gets one name in one pass."""
    from .organizer import _dump_siblings, _library, _library_runs

    own = (own or "").strip()
    library = _library(db, item.library_id)
    if not own or library is None or library.kind not in NAMED_KINDS:
        return None
    key = series_key(own)
    variants: Counter = Counter({own: 1})
    languages = [comic.language]
    owner: list[str] = []
    cv: list[str] = []
    if comic.cv_volume_id and (name := cv_name(db, comic.cv_volume_id)):
        cv.append(name)
    for sibling, other in _dump_siblings(db, comic, {key}):
        if "series" in _edited(sibling):
            if sibling.series and series_key(sibling.series) == key:
                owner.append(sibling.series)  # the user's spelling of the key (another frame: a language, a run)
            continue
        # 0.67: a file scanned before 0.67 still has "X Omnibus" as its own name: it spells "X"
        spelling = strip_omnibus(split_collection_line(other.series_name, other.publisher_name)[0]
                                 or sibling.series or "") or ""
        if spelling.strip() and series_key(spelling) == key:
            variants[spelling.strip()] += 1
        languages.append(other.language)
        if other.cv_volume_id and (name := cv_name(db, other.cv_volume_id)):
            cv.append(name)
    shelf = []
    for series in _library_runs(db, library.id, key):
        if series.cv_volume_id and (name := cv_name(db, series.cv_volume_id)):
            cv.append(name)
        shelf.append(series.name)
    return resolve(variants, owner=owner_names(db, key, library.id) + owner, cv=cv, library=shelf,
                   languages=languages + _series_languages(db, [s.id for s in _library_runs(db, library.id, key)]),
                   publisher=item.publisher or comic.publisher_name)


_JOINERS = re.compile(r"&|\+|\b(?:and|the)\b", re.I)
_spellings: dict[int, tuple] = {}  # library -> (made from, {title without its joining words: {series key: name}})


def joined_key(name: str | None) -> str:
    """The key of a name without its joining words: "Example & Other - The Redeemer" and "Example and Other:
    Redeemer" are one title written two ways."""
    return series_key(_JOINERS.sub(" ", name or "")) or series_key(name or "")


def library_holds(db: Session, item) -> bool:
    """The item's library has a series of exactly this key."""
    from .organizer import _library_runs

    return bool(item.library_id and _library_runs(db, item.library_id, series_key(item.series or "")))


def library_spelling(db: Session, library_id: int | None, name: str | None) -> str | None:
    """How the comic library writes this title when it differs only in "and", "&" or "the" (one such title only):
    the file joins that series instead of starting a second one."""
    from ..models import KIND_COMIC, Library, Series

    library = db.get(Library, library_id) if library_id else None
    if library is None or library.is_dump or library.kind != KIND_COMIC or not (name or "").strip():
        return None
    made_from = (id(db.get_bind()), *db.execute(select(func.count(Series.id), func.max(Series.id)).where(
        Series.library_id == library.id)).one())
    kept = _spellings.get(library.id)
    if kept is None or kept[0] != made_from:
        known: dict[str, dict[str, str]] = {}
        for title in db.scalars(select(Series.name).where(Series.library_id == library.id).order_by(Series.id)):
            known.setdefault(joined_key(title), {}).setdefault(series_key(title or ""), title)
        kept = _spellings[library.id] = (made_from, known)
    found = kept[1].get(joined_key(name)) or {}
    return next(iter(found.values())) if len(found) == 1 and series_key(name) not in found else None


def _series_languages(db: Session, series_ids) -> list[str]:
    from ..models import Comic

    ids = list(series_ids)
    if not ids:
        return []
    return [lang for lang in db.scalars(select(Comic.language).where(Comic.series_id.in_(ids)).distinct()) if lang]


def _edited(item) -> list[str]:
    import json

    try:
        return json.loads(item.edited_json or "[]")
    except ValueError:
        return []


# --- Admin -> Libraries -> Tidy series names -----------------------------------------------------------------

def _cv_names(db: Session, volume_ids) -> dict[int, str]:
    """``cv_name`` of many volumes: SQLite takes the names out, the volumes (all their issues) stay where they are."""
    from ..models import CvCache
    from .comicvine import volume_cache_key

    keys = {volume_cache_key(v): v for v in volume_ids if v}
    volume = case((func.json_valid(CvCache.payload), CvCache.payload))  # never an error for one that is no JSON
    wanted, out = list(keys), {}
    for n in range(0, len(wanted), 900):
        for key, name in db.execute(select(CvCache.key, func.json_extract(volume, "$.name")).where(
                CvCache.key.in_(wanted[n:n + 900]), func.json_type(volume, "$.name") == "text")):
            if name := _volume_name(name):
                out[keys[key]] = name
    return out


def library_plan(db: Session) -> dict:
    """0.52: what "Tidy series names" offers for the comic and manga libraries. Nothing is changed here.

    * ``renames``: a library series shown under another spelling of its key than the key's name (``resolve``:
      the user's name of another series of the key, the dictionary, ComicVine, the best written or most common
      spelling over the library series and the Dump files of the key). Never a series the user named or merged
      into (a pin), never two different titles of one key ("W.E.B. of Spider-Man" / "Web of Spider-Man").
    * ``merges``: series of one library with one key (by name) and one start year that are separate rows (a "Dr."
      key from before 0.52, a renamed one, a second run of the same year without its own ComicVine volume), and a
      series named after a collection line's volume ("Thor Epic Collection - To Wake the Mangog") when the line's
      series is there ("Thor Epic Collection"). 0.56: Masterworks series of one line and one character that
      hold different volumes ("<Character> Masterworks" v02-v05 and "Marvel Masterworks: <Character>" v01, v07;
      "Iron Man Masterworks" and "Marvel Masterworks: The Invincible Iron Man", one name the end of the other),
      why "masterworks": only when no volume number is in two of them. Only ever proposed: the user merges (the
      Merge series path).
    * ``splits`` (0.56): a series named only after a line ("Marvel Masterworks") holding several characters' books:
      its comics by the character their file names give, each to the series of that name (found or made).
    * ``omnibus`` (0.67): series named "X Omnibus" to become "X" (``omnibus_names``; when an "X" series it would
      join is there, a ``merges`` row, why "omnibus", instead).
    * ``kept``: keys left as they are, with the reason."""
    from ..models import LOCK_MERGE, LOCK_OWNER, Comic, Library, OrganizeItem, Publisher, Series
    from . import series_rules

    libraries = {lib.id: lib for lib in db.scalars(select(Library).where(
        Library.kind.in_(NAMED_KINDS), Library.is_dump.is_(False)))}
    counts = dict(db.execute(select(Comic.series_id, func.count(Comic.id)).where(
        Comic.series_id.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None))
        .group_by(Comic.series_id)).all())
    rows = [s for s in db.scalars(select(Series).where(Series.library_id.in_(list(libraries))).order_by(Series.id))
            if counts.get(s.id)]
    groups: dict[str, list] = {}
    for s in rows:
        groups.setdefault(series_key(s.name or ""), []).append(s)
    dump: dict[str, Counter] = {}
    dump_cv: dict[str, list[int]] = {}
    dump_owner: dict[str, list[str]] = {}
    langs_of: dict[int, set[str]] = {}
    for series_id, lang in db.execute(select(Comic.series_id, Comic.language).where(
            Comic.series_id.is_not(None), Comic.language.is_not(None)).distinct()):
        langs_of.setdefault(series_id, set()).add(lang)
    dump_langs: dict[str, set[str]] = {}
    publishers = dict(db.execute(select(Publisher.id, Publisher.name)).all())
    dump_rows = db.execute(select(OrganizeItem.series, OrganizeItem.edited_json, Comic.series_name, Comic.cv_volume_id,
                                  Comic.language, Comic.publisher_name)
                           .join(Comic, Comic.id == OrganizeItem.comic_id)
                           .where(OrganizeItem.status.not_in(("applied", "trashed")), Comic.missing.is_(False),
                                  Comic.trashed.is_(False))).all()
    for proposed, edited_json, raw, vid, lang, pub in dump_rows:
        if proposed and '"series"' in (edited_json or ""):
            dump_owner.setdefault(series_key(proposed), []).append(proposed)
            continue
        name = strip_omnibus(split_collection_line(raw, pub)[0] if raw else proposed)  # 0.67: "X Omnibus" spells X
        if not name or not name.strip():
            continue
        key = series_key(name)
        dump.setdefault(key, Counter())[name.strip()] += 1
        if lang:
            dump_langs.setdefault(key, set()).add(lang)
        if vid:
            dump_cv.setdefault(key, []).append(vid)
    cv_of = _cv_names(db, [s.cv_volume_id for s in rows] + [v for vs in dump_cv.values() for v in vs])

    def brief(s) -> dict:
        return {"id": s.id, "name": s.name, "year": s.year, "comics": counts.get(s.id, 0),
                "library_id": s.library_id, "library": libraries[s.library_id].name}

    renames, merges, kept, splits = [], [], [], []
    names_of: dict[str, str] = {}
    for key, members in sorted(groups.items()):
        pinned = [s for s in members if series_rules.name_by(s) in (LOCK_OWNER, series_rules.MERGE)]
        variants = Counter(dump.get(key, Counter()))
        for s in members:
            variants[s.name] += counts.get(s.id, 0)
        owner = [s.name for s in sorted(pinned, key=lambda s: -counts.get(s.id, 0))] + dump_owner.get(key, [])
        cv = [cv_of[s.cv_volume_id] for s in members if s.cv_volume_id in cv_of]
        cv += [cv_of[v] for v in dump_cv.get(key, []) if v in cv_of]
        languages = set(dump_langs.get(key, ())).union(*(langs_of.get(s.id, set()) for s in members))
        publisher = next((publishers.get(s.publisher_id) for s in members if publishers.get(s.publisher_id)), None)
        choice = resolve(variants, owner=owner, cv=cv, languages=languages, publisher=publisher)
        if choice is None:
            continue
        names_of[key] = choice.name
        if len({s.name for s in pinned}) > 1:
            kept.append({"key": key, "names": sorted({s.name for s in members}), "reason": "owner_names"})
            continue
        for s in members:
            if s in pinned or s.name == choice.name:
                continue
            if other_title(s.name, choice.name):
                kept.append({"key": key, "names": sorted({s.name, choice.name}), "reason": "other_title"})
                continue
            renames.append({**brief(s), "to": choice.name, "why": choice.why})
        by_place: dict[tuple, list] = {}
        for s in members:
            if s.year is not None:
                by_place.setdefault((s.library_id, s.year), []).append(s)
        for same in by_place.values():
            if len(same) < 2:
                continue
            volumes = {s.cv_volume_id for s in same if s.cv_volume_id}
            if len(volumes) > 1:
                continue  # two ComicVine volumes of one year: two series
            target = max(same, key=lambda s: (s in pinned, s.name == choice.name, counts.get(s.id, 0), -s.id))
            sources = [s for s in same if s is not target and s not in pinned]
            if sources:
                merges.append({"target": brief(target), "sources": [brief(s) for s in sources], "why": "same_run",
                               "name": target.name if target in pinned else choice.name})
    # a series named after one volume of a collection line, next to the line's own series
    by_key: dict[tuple, object] = {}
    for s in rows:  # the first (oldest) series of a key
        by_key.setdefault((s.library_id, (s.key or "").split("@", 1)[0]), s)
    for s in rows:
        line, _number, title = split_collection_line(s.name)
        if not title or not line or line == s.name or series_rules.name_by(s) == LOCK_OWNER:
            continue
        target = by_key.get((s.library_id, series_key(line)))
        if target is not None and target.id != s.id:
            merges.append({"target": brief(target), "sources": [brief(s)], "why": "line", "name": target.name,
                           "title": title})
    merges += _masterworks_merges(db, rows, merges, names_of, brief)
    # 0.67: "X Omnibus" -> "X": a merge into the "X" it would join, else a rename (one click each, Undo)
    from . import omnibus_names

    taken = {s["id"] for m in merges for s in m["sources"]} | {m["target"]["id"] for m in merges}
    omnibus, omnibus_merges = omnibus_names.plan(db, rows, taken, brief)
    merges += omnibus_merges
    off = {r["id"] for r in omnibus} | {s["id"] for m in omnibus_merges for s in m["sources"]}
    renames = [r for r in renames if r["id"] not in off]
    for s in rows:
        if not bare_line(s.name):
            continue
        if series_rules.name_by(s) in (LOCK_OWNER, LOCK_MERGE):
            kept.append({"key": series_key(s.name), "names": [s.name], "reason": "line_pinned"})
            continue
        groups_of = split_groups(db, s)
        if groups_of:
            splits.append({**brief(s), "groups": groups_of})
    renames.sort(key=lambda r: (r["library"], r["to"].casefold(), r["year"] or 0))
    merges.sort(key=lambda m: (m["target"]["library"], m["target"]["name"].casefold()))
    return {"renames": renames, "merges": merges, "kept": kept, "splits": splits, "omnibus": omnibus}


# --- 0.56: Masterworks (series_dictionary.MASTERWORKS) ---------------------------------------------------------

_MW_LINES = (("mightymarvelmasterworks", "Mighty Marvel Masterworks"), ("marvelmasterworks", "Marvel Masterworks"))


def _mw_words(name: str) -> tuple[str, tuple[str, ...]] | None:
    """(line, the character's words without a leading article) of a Masterworks series name, None for any other
    name or a line's own name: "Iron Man Masterworks" -> ("marvelmasterworks", ("iron", "man")),
    "Marvel Masterworks: The Invincible Iron Man" -> ("marvelmasterworks", ("invincible", "iron", "man"))."""
    key = series_key(name)
    line = next((k for k, _ in _MW_LINES if key.startswith(k)), None)
    if line is None or key == line or bare_line(name):
        return None
    written = split_collection_line(normalize(name))[0] or name
    prefix = dict(_MW_LINES)[line]
    if not written.lower().startswith(prefix.lower()):
        return None
    x = re.sub(r"^\s*(?::|[-–—])?\s*(?:the\s+)?", "", written[len(prefix):], flags=re.I)
    words = tuple(w for w in (plain_key(part) for part in _WORDS.split(x)) if w)
    return (line, words) if words else None


def _tail_of(short: tuple, long: tuple) -> bool:
    return len(short) < len(long) and long[-len(short):] == short


def _numbers(db: Session, series_ids) -> dict[int, set]:
    from ..models import Comic

    out: dict[int, set] = {}
    for sid, value, lang in db.execute(select(Comic.series_id, Comic.number_value, Comic.language).where(
            Comic.series_id.in_(list(series_ids)), Comic.number_value.is_not(None), Comic.missing.is_(False),
            Comic.trashed.is_(False), Comic.book_id.is_(None))):
        out.setdefault(sid, set()).add((value, (lang or "").lower()))  # one volume in two languages is no clash
    return out


def _disjoint(numbers: dict[int, set], ids) -> bool:
    seen: set = set()
    for sid in ids:
        mine = numbers.get(sid, set())
        if seen & mine:
            return False
        seen |= mine
    return True


def _masterworks_merges(db: Session, rows, merges: list[dict], names_of: dict[str, str], brief) -> list[dict]:
    """Masterworks series of one library and line whose character is the same ("Ghost Rider Masterworks" and
    "Marvel Masterworks: Ghost Rider", another start year each) or one's name ends the other's ("Iron Man" and "The
    Invincible Iron Man"), when no volume number is in two of them. A character whose name ends two others'
    ("Spider-Man": "Amazing" and "Spectacular") is left alone. Never one already proposed, never into a pin's
    neighbour by force: a pinned series is the one that stays."""
    from . import series_rules
    from ..models import LOCK_MERGE, LOCK_OWNER

    taken = {s["id"] for m in merges for s in m["sources"]} | {m["target"]["id"] for m in merges}
    families: dict[tuple, list] = {}
    for s in rows:
        if s.id in taken or (shape := _mw_words(s.name or "")) is None:
            continue
        families.setdefault((s.library_id, *shape), []).append(s)
    if not families:
        return []
    numbers = _numbers(db, [s.id for members in families.values() for s in members])
    counts = {s.id: brief(s)["comics"] for members in families.values() for s in members}

    def pinned(s) -> bool:
        return series_rules.name_by(s) in (LOCK_OWNER, LOCK_MERGE)

    def target_of(members):  # the longer name ("The Invincible Iron Man"), then the key's own name, then size
        return max(members, key=lambda s: (len(_mw_words(s.name)[1]), s.name == names_of.get(series_key(s.name)),
                                           counts.get(s.id, 0), -s.id))

    def proposal(group) -> dict | None:
        if not _disjoint(numbers, [s.id for s in group]) or sum(pinned(s) for s in group) > 1:
            return None
        target = next((s for s in group if pinned(s)), None) or target_of(group)
        return {"target": brief(target), "sources": [brief(s) for s in group if s is not target],
                "why": "masterworks",
                "name": target.name if pinned(target) else names_of.get(series_key(target.name), target.name)}

    def related(fam, shorter: bool) -> list:
        lib, line, words = fam
        return [k for k in families if k[0] == lib and k[1] == line
                and (_tail_of(k[2], words) if shorter else _tail_of(words, k[2]))]

    out, used = [], set()
    for fam in families:  # "Iron Man" into "The Invincible Iron Man": each the other's only partner
        longer = related(fam, shorter=False)
        if len(longer) != 1 or len(related(longer[0], shorter=True)) != 1 or {fam, longer[0]} & used:
            continue  # "Spider-Man" ends "Amazing" and "Spectacular Spider-Man": the user decides
        if (made := proposal(families[fam] + families[longer[0]])) is not None:
            out.append(made)
            used |= {fam, longer[0]}
    for fam, members in families.items():  # one character under two spellings or start years
        if fam not in used and len(members) > 1 and (made := proposal(members)) is not None:
            out.append(made)
    return out


def split_groups(db: Session, series) -> list[dict]:
    """0.56: the comics of a series named only after a line ("Marvel Masterworks") by the character their file
    names give ("Marvel Masterworks - Iron Man v1", "Marvel Masterworks - The Amazing Spider-Man v20"): [{"name",
    "key", "comic_ids", "joins": the library series of that key or None}]. Comics whose names give no character stay.
    Database only."""
    from ..models import Comic
    from .organizer import _library_runs

    line_key = series_key(series.name or "")
    found: dict[str, dict] = {}
    for cid, file_name, original, publisher in db.execute(
            select(Comic.id, Comic.file_name, Comic.original_name, Comic.publisher_name).where(
                Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False),
                Comic.book_id.is_(None)).order_by(Comic.id)):
        raw = parse_filename(original or file_name or "").series
        name = split_collection_line(raw, publisher)[0] or raw
        if not name or bare_line(name) or not (key := series_key(name)).startswith(line_key) or key == line_key:
            continue
        entry = found.setdefault(key, {"key": key, "spellings": Counter(), "comic_ids": [], "publisher": publisher})
        entry["spellings"][normalize(name, publisher)] += 1
        entry["comic_ids"].append(cid)
    out = []
    for key, entry in sorted(found.items()):
        runs = [s for s in _library_runs(db, series.library_id, key) if s.id != series.id]
        joins = runs[0] if runs else None
        name = joins.name if joins else resolve(entry["spellings"], publisher=entry["publisher"]).name
        out.append({"name": name, "key": key, "comic_ids": entry["comic_ids"],
                    "joins": {"id": joins.id, "name": joins.name} if joins else None})
    return out


SPLIT_CHANGED = "The comics of this series changed since the list was shown: show the proposals again"
SPLIT_PINNED = "You named or merged this series: it is not split"


def apply_split(db: Session, series_id: int, expected: list[list[int]]) -> dict:
    """0.56 (user's click in Tidy series names): moves every group of ``split_groups`` into its series (the
    library series of the key, else a new one named so), ``series_name`` with them (a rescan keeps them there).
    ``expected``: the comic ids of the groups the list showed; another plan now moves nothing (ValueError 409)."""
    from ..models import LOCK_MERGE, LOCK_OWNER, Comic, Series
    from . import series_rules
    from .library import cleanup_empty_series

    series = db.get(Series, series_id)
    if series is None:
        raise LookupError("Series not found")
    if series_rules.name_by(series) in (LOCK_OWNER, LOCK_MERGE):
        raise ValueError(SPLIT_PINNED)
    groups = split_groups(db, series) if bare_line(series.name) else []
    if not groups or sorted(sorted(g["comic_ids"]) for g in groups) != sorted(sorted(g) for g in expected):
        error = ValueError(SPLIT_CHANGED)
        error.status = 409  # type: ignore[attr-defined]
        raise error
    made, moved = [], []
    for group in groups:
        comics = list(db.scalars(select(Comic).where(Comic.id.in_(group["comic_ids"]))))
        target = db.get(Series, group["joins"]["id"]) if group["joins"] else None
        if target is None:
            years = [c.year for c in comics if c.year]
            target = Series(library_id=series.library_id, key=group["key"], name=group["name"],
                            year=min(years) if years else series.year, publisher_id=series.publisher_id)
            db.add(target)
            db.flush()
        for comic in comics:
            comic.series_id = target.id
            comic.series_name = target.name
            moved.append(comic.id)
        made.append({"id": target.id, "name": target.name, "count": len(comics)})
    db.flush()
    cleanup_empty_series(db)
    return {"series": made, "comic_ids": moved}


def apply_renames(db: Session, wanted: list[tuple[int, str]]) -> dict:
    """Renames the series the user clicked, each only when the plan still proposes that very name (the list they
    saw may be old). A tidy is a spelling, not a decision about the series' comics: the name is not pinned, so
    runs, splits and joins work on it as before (``series_rules``); nothing renames a series by itself later, so
    the name stays. Files and folders stay where they are (Tidy up folders moves them)."""
    from ..models import Series

    plan = {r["id"]: r["to"] for r in library_plan(db)["renames"]}
    applied, skipped = [], []
    keys: set[str] = set()
    for series_id, name in wanted:
        s = db.get(Series, series_id)
        if s is None or plan.get(series_id) != name:
            skipped.append(series_id)
            continue
        s.name = name
        applied.append(series_id)
        keys.update({(s.key or "").split("@", 1)[0], series_key(name)})
    db.commit()
    return {"applied": applied, "skipped": skipped, "dump_ids": dump_ids_of(db, keys)}


def dump_ids_of(db: Session, keys) -> list[int]:
    """The Dump files of these series keys still waiting (not accepted): their proposals take a renamed library
    series' name on the next proposal pass (``api.admin.series_names_apply`` queues it), not only on the daily one."""
    from ..models import OrganizeItem

    keys = sorted(k for k in keys if k)
    if not keys:
        return []
    return list(db.scalars(select(OrganizeItem.comic_id).where(
        OrganizeItem.series_key.in_(keys), OrganizeItem.status.not_in(("applied", "queued", "trashed")))))
