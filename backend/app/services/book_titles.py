"""Proper names for books whose title or series is still a shop slug (a slug such as
"historia-polski-dla-kazdego-jan-nowak-ebookpoint" should read "Historia Polski dla każdego"), Helion's ". eBook. ePub"
tail (it does not belong in a title), or a whole Anna's Archive file name.

Sources of a slug-named book's name, best first:

1. the book's own metadata (EPUB/PDF title and authors) when it is a real title (``books.junk_meta_title``: not the
   slug, not all lower case; "Untitled" / "Microsoft Word - ..." never reach it, ``books.read_pdf``) - the scanner;
2. a sibling format of the same book (same file name, another type, Dump or Books) that has a real title;
3. the ISBN catalogue's answer already in ``isbn_cache`` (Biblioteka Narodowa first: Polish titles);
4. the AI (job ``book_titles_ai``, AI lane, background tier: steps aside for the user's AI requests, held by "Pause
   background work"): slug, ISBN, the file's own metadata and the first page's text of a PDF; its answers are kept
   in the setting ``_book_titles_ai`` (per comic, with the file name they were given for);
5. the file name itself (``books.slug_reading``: shop, copy marker, edition and trailing authors out).

Every title from metadata, a sibling, a catalogue or the AI goes through ``books.clean_book_title`` (the ". eBook.
Pdf" tail out, a trailing "Wydanie II" into ``Comic.edition``). Books only: comics keep their names.

Who may change what: never a name the user typed. A Dump proposal's title or series in its ``edited_json`` stays, and so
does a comic field in ``locked_fields``. A library book (Books) whose name is unlocked is renamed automatically
(``rename``: the book's title, its series renamed in place when it holds only this book, else the book moves to the
series of its new name; its other formats' titles follow; one ``BookRename`` row so Admin -> Tools -> Book names can
undo it). A locked name may be the user's typing or a value the user applied from an AI suggestion: the app cannot
tell, so such a book is only listed there (``plan``) and renamed on the user's click. Folders follow by the existing
rules (Tidy up folders), the file names stay.
"""

from __future__ import annotations

import json
import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import (FMT_BOOK, KIND_BOOK, AuthorAlias, BookRename, Comic, IsbnCache, Library, OrganizeItem, Series,
                      tidy_name, utcnow)
from . import series_row
from .books import (_annas_archive, clean_book_title, cycle_pattern, file_stem, fix_mojibake, fold_chars, fold_words,
                    junk_meta_title, parse_book_filename, read_slug, slug_cycle, slug_like, spelled_like)

log = logging.getLogger(__name__)

JOB = "book_titles_ai"
AI_ANSWERS = "_book_titles_ai"  # {comic id: {"stem", "title", "series", "number", "authors"}}
PASS_KEY = "book_titles_2026_11_17"
SEP = " -- "
EMBEDDED = ("opf", "epub", "mobi", "fb2", "azw", "azw3", "docx", "odt")  # meta_source of a title from the file itself
WAITING = ("proposed", "error", "new")  # a file still in the Dump
MIN_CONFIDENCE = 0.6
CHANGED = "The proposal changed since the list was shown; reload it"
NOT_FOUND = "Book not found"
ALREADY_UNDONE = "This rename was already undone"
RENAMED_SINCE = "The book was renamed again since; nothing undone"
YIELDED = "Stepped aside for the owner's AI request; continues right after it"


# --- sources ------------------------------------------------------------------------------------------------------

def known_authors(db: Session) -> set[str]:
    """``authors.author_key`` of every author spelling the library knows (books' authors)."""
    return set(db.scalars(select(AuthorAlias.key)))


def base_stem(file_name: str) -> str:
    """The file name without its type and a copy marker (" (1)")."""
    return re.sub(r"\s*\(\d{1,3}\)$", "", file_stem(file_name or "")).strip()


def _clean(title: str | None) -> tuple[str | None, str | None]:
    if not isinstance(title, str) or not title.strip():
        return None, None
    return clean_book_title(" ".join(title.split()))


def _keys(names: list[str]) -> set[str]:
    from .authors import author_key

    return {author_key(n) for n in names if n}


def sibling_name(db: Session, comic: Comic) -> dict | None:
    """Another file of the same book (same name, another type or a copy, in the Dump or Books, not trashed) with a
    real title: its title (cleaned), its cycle and number when it has one, its authors."""
    from .book_authors import book_names
    from .book_cycles import has_cycle

    base = base_stem(comic.file_name)
    if not base:
        return None
    rows = db.scalars(select(Comic).join(Library, Library.id == Comic.library_id)
                      .where(Comic.file_name.like(base.replace("%", "") + "%"), Comic.trashed.is_(False),
                             Comic.format == FMT_BOOK, Comic.id != (comic.id or 0))
                      .where((Library.kind == KIND_BOOK) | Library.is_dump.is_(True)).order_by(Comic.id))
    for other in rows:
        if base_stem(other.file_name) != base or not other.title:
            continue
        if slug_like(other.title, base) or junk_meta_title(other.title, base) or SEP in other.title:
            continue
        title, edition = _clean(other.title)
        cycle = has_cycle(other) and not slug_like(other.series_name, base)
        return {"title": title, "series": other.series_name if cycle else None,
                "number": other.number if cycle else None, "authors": book_names(other),
                "edition": other.edition or edition, "source": "sibling"}
    return None


def _catalogue_title(text: str) -> str:
    """"Matematyka : zbiór zadań /" -> "Matematyka. Zbiór zadań"."""
    text = re.sub(r"\s*[/:;,.]\s*$", "", " ".join(text.split()))
    return re.sub(r"\s+:\s+(\w)", lambda m: ". " + m.group(1).upper(), text)


def catalogue_name(db: Session, comic: Comic) -> dict | None:
    """The title an ISBN catalogue gave for the book's ISBN (only what ``isbn_cache`` already holds; Biblioteka
    Narodowa first: Polish titles with Polish letters), unless it is another book's."""
    from .isbn_lookup import cycle_of
    from .isbn_match import against

    if not comic.isbn:
        return None
    for source in ("bn", "openlibrary", "google"):
        row = db.get(IsbnCache, f"{source}:{comic.isbn}")
        try:
            payload = json.loads(row.payload) if row is not None else None
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or payload.get("none") or not payload.get("title"):
            continue
        if comic.isbn_source != "manual" and against(comic, payload):
            continue
        title, edition = _clean(_catalogue_title(str(payload["title"])))
        if not title or slug_like(title, base_stem(comic.file_name)):
            continue
        cycle = cycle_of(db, payload.get("series"), payload.get("volume"), comic.id)
        return {"title": title, "series": cycle, "number": str(payload["volume"]) if cycle and payload.get("volume") else None,
                "authors": [a for a in payload.get("authors") or [] if isinstance(a, str)], "edition": edition,
                "source": source}
    return None


def ai_name(db: Session, comic: Comic) -> dict | None:
    """The AI's answer for this book (job ``book_titles_ai``), when it was given for its current file name."""
    answer = (settings_store.get_setting(db, AI_ANSWERS) or {}).get(str(comic.id))
    if not isinstance(answer, dict) or answer.get("stem") != base_stem(comic.file_name) or not answer.get("title"):
        return None
    title, edition = _clean(answer["title"])
    return {"title": title, "series": answer.get("series") or None, "number": answer.get("number") or None,
            "authors": answer.get("authors") or [], "edition": answer.get("edition") or edition, "source": "ai"}


def file_name_reading(comic: Comic, known: set[str] | None = None) -> dict:
    from .book_authors import book_names

    names = book_names(comic)
    named = parse_book_filename(base_stem(comic.file_name), (known or set()) | _keys(names))
    return {"title": named["title"], "series": named["series"], "number": named["number"],
            "authors": named["authors"], "edition": named.get("edition"), "source": "filename"}


def better_name(db: Session, comic: Comic, known: set[str] | None = None) -> dict | None:
    """The best name of a slug-named book after its own metadata: sibling > catalogue > AI > file name. None for a
    book whose file name is no slug."""
    if read_slug(fix_mojibake(base_stem(comic.file_name))) is None:
        return None
    fallback = file_name_reading(comic, known)
    for source in (sibling_name, catalogue_name, ai_name):
        found = source(db, comic)
        if found and found.get("title"):
            found["authors"] = found.get("authors") or fallback["authors"]
            found["edition"] = found.get("edition") or fallback["edition"]
            return found
    return fallback


# --- what a book's name should be ---------------------------------------------------------------------------------

def real_cycle(comic: Comic) -> bool:
    """The book already is in a cycle of its own (a series name that is more than its title and no junk)."""
    from .book_cycles import has_cycle

    series = comic.series_name or ""
    return has_cycle(comic) and SEP not in series and not slug_like(series, base_stem(comic.file_name)) \
        and clean_book_title(series)[0] == series.strip()


def target(db: Session, comic: Comic, known: set[str] | None = None, cycle: dict | None = None) -> dict | None:
    """{"title", "series", "number", "edition", "authors", "source"} this book should have, None when its name is fine.
    ``cycle``: what ``cycles`` found for it (else the AI's answer may name one). Ignores locks and edits (the callers
    decide what they may write)."""
    from .book_cycles import stand_in

    stem = base_stem(comic.file_name)
    title, series = (comic.title or "").strip(), (comic.series_name or "").strip()
    follows = not series or stand_in(series, title) or slug_like(series, stem) or SEP in series
    new = {"title": title, "series": series, "number": comic.number, "edition": comic.edition, "authors": [],
           "source": None}
    # "<slug>. eBook. Pdf" is the slug once its tail is out (it was proposed as the bare slug)
    bare_title = clean_book_title(title)[0] or title
    bare_series = clean_book_title(series)[0] or series

    def sluggish(text: str) -> bool:
        return not text or slug_like(text, stem) or junk_meta_title(text, stem)

    if (SEP in title or SEP in series) and _annas_archive(fix_mojibake(file_stem(comic.file_name))) is not None:
        named = parse_book_filename(file_stem(comic.file_name))  # 0.74's reading; the 0.74 pass left library series
        if SEP in title or not title:
            new["title"] = named["title"]
        new["source"] = "filename"
    elif read_slug(fix_mojibake(stem)) and (sluggish(bare_title) or slug_like(bare_series, stem)):
        follows = follows or slug_like(bare_series, stem)
        best = better_name(db, comic, known)
        if best is not None:
            if sluggish(bare_title):
                new["title"] = best["title"]
            if best.get("series") and (follows or slug_like(bare_series, stem)):
                new["series"], new["number"] = best["series"], best.get("number") or comic.number
                follows = False
            new["authors"] = best.get("authors") or []
            new["edition"] = comic.edition or best.get("edition")
            new["source"] = best["source"]
    cleaned, edition = clean_book_title(new["title"])
    if cleaned and cleaned != new["title"]:
        new["title"], new["source"] = cleaned, new["source"] or "clean"
    new["edition"] = new["edition"] or edition
    cycle = cycle or ai_cycle(db, comic)
    numbered = bool(cycle and cycle.get("series") and cycle.get("number") and not comic.number
                    and _fold_key(cycle["series"]) == _fold_key(series))  # the AI's number for a cycle's member
    if cycle and cycle.get("series") and (not real_cycle(comic) or numbered):
        new["series"], follows = cycle["series"], False
        new["number"] = cycle.get("number") or comic.number
        if cycle.get("title"):
            new["title"] = clean_book_title(cycle["title"])[0] or new["title"]
        new["source"] = new["source"] or cycle.get("source") or "cycle"
    if follows:
        from .filename_parser import series_key
        from .library import locked_fields

        # a user's series spelled like the title but for punctuation ("Python - Podstawy" / "Python. Podstawy.")
        # stays: no rename to offer for a comma
        if not (series and "series_name" in locked_fields(comic) and SEP not in series
                and not slug_like(series, stem) and series_key(series) == series_key(new["title"])):
            new["series"] = new["title"]
    elif series:
        s_clean, _ = clean_book_title(new["series"])
        if s_clean and s_clean != new["series"]:
            new["series"], new["source"] = s_clean, new["source"] or "clean"
    if not new["title"]:
        return None
    if (new["title"], new["series"], new["edition"], new["number"]) == (title, series, comic.edition, comic.number) \
            and not _adds_authors(comic, new):
        return None
    return new


def ai_cycle(db: Session, comic: Comic) -> dict | None:
    """The cycle the AI named for this book (job ``book_titles_ai``), when it named one for its current file name."""
    answer = ai_name(db, comic)
    if not answer or not answer.get("series"):
        return None
    return {"series": answer["series"], "number": answer.get("number"), "title": answer["title"], "source": "ai"}


# --- cycles across books ------------------------------------------------------------------------------------------

def _fold_key(name: str | None) -> str:
    return fold_words(name or "")


def _author_key(comic: Comic) -> str:
    return _author_key_of(comic.creators_json)


def _author_key_of(creators_json: str | None) -> str:
    """The first author's ``authors.author_key`` from a ``creators_json`` ("" without one)."""
    from .authors import author_key
    from .book_authors import book_names

    names = book_names(Comic(creators_json=creators_json))
    return author_key(names[0]) if names else ""


_MARK_ONLY = re.compile(r"^(?:tom|t\.?|część|cz\.?|vol\.?|volume|book|#)?\s*(?:\d{1,3}|[ivxlc]{1,6})\.?$", re.I)


# 0.79: "<Cycle> <Title>" joins a cycle the same author already has. Words that never make a cycle's
# name distinctive on their own: a cycle of only these ("The", "Księga", "Tom") would catch other works.
CYCLE_STOP_WORDS = frozenset({
    "a", "an", "the", "of", "and", "or", "in", "on", "at", "to", "for", "from", "with", "by", "my", "your", "our",
    "his", "her", "its", "their", "this", "that", "new", "old", "big", "little", "great", "last", "first", "book",
    "books", "part", "volume", "vol", "tome", "saga", "series", "cycle", "story", "stories", "tales", "tale",
    "w", "z", "i", "o", "u", "na", "do", "po", "za", "od", "ze", "we", "dla", "nad", "pod", "przed", "przez", "bez",
    "oraz", "lub", "albo", "ale", "czyli", "jak", "nie", "to", "ten", "ta", "te", "mój", "moja", "moje", "nasz",
    "księga", "księgi", "tom", "tomy", "część", "cykl", "saga", "seria", "opowieść", "opowieści", "historia",
    "historie", "kroniki", "kronika", "nowy", "nowa", "nowe", "stary", "stara", "wielki", "wielka", "mały", "mała",
    "ostatni", "ostatnia", "pierwszy", "pierwsza", "der", "die", "das", "le", "la", "les", "el", "los",
    # what a number is counted in: "Chapter 02 - Tides" names no cycle
    "chapter", "lesson", "unit", "module", "section", "season", "year", "edition", "issue", "number", "rozdział", "lekcja",
    "moduł", "sekcja", "sezon", "rok", "wydanie", "numer", "band", "buch", "teil", "kapitel", "chapitre", "tomo", "livre",
    "libro", "capítulo",
})


def distinctive_cycle(name: str | None) -> bool:
    """A cycle name with at least one word of 3+ letters that is no stop word ("Valdor", "Wiedźmin"; not "The Book")."""
    words = re.findall(r"[^\W\d_]+", (name or "").casefold())
    return any(len(w) >= 3 and w not in CYCLE_STOP_WORDS and fold_chars(w) not in CYCLE_STOP_WORDS for w in words)


def cycle_prefix(text: str | None, spellings: list[str]) -> tuple[str, str] | None:
    """(cycle, rest) when ``text`` is "<Cycle> <Title>" for one of the author's known cycles: the cycle's name, then a
    space or a separator, then a title of its own without a number ("Valdor Szary port" -> ("Valdor",
    "Szary port")). The longest matching cycle wins. None for a numbered rest (the patterns read those), a
    rest that is only a volume mark, or a cycle name without a distinctive word (``distinctive_cycle``)."""
    if not text:
        return None
    for spelling in sorted(spellings, key=len, reverse=True):
        if not distinctive_cycle(spelling):
            continue
        spelled = spelled_like(spelling, text)
        if spelled is None or not spelled[1]:
            continue
        rest = spelled[1].strip()
        if re.search(r"\d", rest) or _MARK_ONLY.match(rest) or not re.search(r"[^\W\d_]{2}", rest):
            continue
        return spelling, rest
    return None


def established_cycles(db: Session, author_keys: set[str] | None = None) -> dict[str, dict[str, str]]:
    """{author key: {folded cycle name: its spelling}} of the cycles that hold a numbered book (Books libraries and
    the Dump; never a trashed one). ``author_keys``: only these authors (None: all)."""
    out: dict[str, dict[str, str]] = {}
    rows = db.execute(select(Comic.series_name, Comic.title, Comic.creators_json)
                      .join(Library, Library.id == Comic.library_id)
                      .where((Library.kind == KIND_BOOK) | Library.is_dump.is_(True), Comic.format == FMT_BOOK,
                             Comic.number.is_not(None), Comic.trashed.is_(False), Comic.series_name.is_not(None)))
    for series, title, creators in rows:
        if not series or SEP in series:
            continue
        from .book_cycles import stand_in

        if stand_in(series, title):
            continue
        author = _author_key_of(creators)
        if not author or (author_keys is not None and author not in author_keys):
            continue
        out.setdefault(author, {}).setdefault(_fold_key(series), series.strip())
    return out


_OWN_YEAR = re.compile(r"(?<=\S)\s*[\[(](?:1[5-9]|2[01])\d\d[\])]$")  # "Sketchbook Vol. 2 (2019)"


def evidence(comic: Comic) -> dict | None:
    """What a book's title or file name says about a cycle (``books.cycle_pattern``, ``books.slug_cycle``,
    ``book_readings``), spelled as its title writes it ("Mroczny_las_6._Krag_cieni" + title "Mroczny Las Krąg cieni" ->
    "Mroczny Las", 6, "Krąg cieni"). {"series": None, "ai": True}: a volume number without a cycle name the app can trust
    ("Wiedzmin Ostatnie zyczenie Opowiesci o wiedzminie Tom 1" with the title "Ostatnie życzenie")."""
    from .book_authors import book_names
    from .book_readings import Seen

    title = _OWN_YEAR.sub("", clean_book_title(comic.title)[0]) if comic.title else None
    stem = base_stem(comic.file_name)
    found = cycle_pattern(title)
    if found is None and SEP not in stem:  # an Anna's Archive name's parts are no title
        from_stem = slug_cycle(stem)
        if from_stem is None:  # the name without its author
            named = parse_book_filename(stem, seen=Seen(tuple(book_names(comic)), (title,) if title else ()))
            from_stem = {"series": named["series"], "number": named["number"], "title": named["title"],
                         "strong": not named.get("bare")} if named["series"] else cycle_pattern(named["title"])
        if from_stem is None or not from_stem.get("series"):
            return found
        found = dict(from_stem)
        if title and not slug_like(title, stem) and not junk_meta_title(title, stem):
            names = [found["series"]] + [found["series"].split(" - ", i)[-1] for i in range(1, found["series"].count(" - ") + 1)]
            spelled = next((sp for name in names if (sp := spelled_like(name, title)) is not None), None)
            if spelled is not None:
                found["series"], found["title"] = spelled[0], spelled[1]
            elif _fold_key(title) and _fold_key(title) in _fold_key(found["series"]):
                return {"series": None, "number": found["number"], "title": title, "strong": False, "ai": True}
            elif f"{_fold_key(found['title'])} ".startswith(f"{_fold_key(title)} "):
                found["title"] = title
            elif not found["strong"]:
                return None  # a weak reading of a name the title does not confirm
            else:
                found["title"] = title
    if found and found.get("title") and _MARK_ONLY.match(found["title"].strip()):
        found["title"] = None  # "T2", "Tom 2": no title of its own
    return found


def unnumbered(db: Session, comics: list[Comic]) -> set[int]:
    """Books in a cycle without a number while another book of that cycle (same series name) has one: the AI may know
    which volume it is ("Miasto Z: Pierwszy dzień")."""
    from collections import defaultdict

    by_series: dict[str, list[Comic]] = defaultdict(list)
    for comic in comics:
        if real_cycle(comic):
            by_series[f"{comic.library_id}:{_fold_key(comic.series_name)}"].append(comic)
    out: set[int] = set()
    for members in by_series.values():
        if any(m.number for m in members):
            out.update(m.id for m in members if not m.number)
    return out


def cycles(db: Session, comics: list[Comic], protected: set[int] = frozenset()) -> tuple[dict[int, dict], set[int]]:
    """Cycles of books that are not in one yet: {comic id: {"series", "number", "title", "source"}} and the ids the AI
    should be asked about (a cycle's member without a number; books by one author named "<Name> NNNN" or "<Name>.
    ..."). A title pattern with a volume mark counts alone; "<Name> N. <Title>", "<name> N <title>" and "<Name> III"
    only when a second book of the same author has the same cycle name, or the library has that cycle already (a
    numbered book of the same author in it). A book by the same author whose title starts with the cycle's name and a
    separator ("Miasto Z: Pierwszy dzień", "Chłopaki. Ostatni mecz") joins it without a number (the AI is asked
    for it); the bare name ("Borsuk") is volume 1 when no other book is. ``protected``: books whose series the user
    set (never in a cycle here). Linear in the books per author (each book's author key, evidence and
    cleaned title worked out once; a large library has thousands of books)."""
    from collections import Counter, defaultdict

    free = [c for c in comics if c.id not in protected and c.format == FMT_BOOK and not real_cycle(c)]
    author_of = {c.id: _author_key(c) for c in free}
    by_author: dict[str, list[Comic]] = defaultdict(list)
    for comic in free:
        by_author[author_of[comic.id]].append(comic)
    titles = {c.id: clean_book_title(c.title)[0] or "" for c in free if c.title}
    groups: dict[tuple[str, str], list[tuple[Comic, dict]]] = defaultdict(list)
    ai: set[int] = set()
    for comic in free:
        found = evidence(comic)
        if found and found.get("ai"):
            ai.add(comic.id)
        elif found and found.get("series") and _fold_key(found["series"]):
            groups[(author_of[comic.id], _fold_key(found["series"]))].append((comic, found))
    existing: dict[tuple[str, str], set[str]] = defaultdict(set)  # the volumes each cycle has, Books and Dump
    for name, stored, number, creators in db.execute(
            select(Series.name, Comic.series_name, Comic.number, Comic.creators_json)
            .outerjoin(Series, Series.id == Comic.series_id).join(Library, Library.id == Comic.library_id)
            .where((Library.kind == KIND_BOOK) | Library.is_dump.is_(True), Comic.number.is_not(None),
                   Comic.trashed.is_(False))):
        existing[(_author_key_of(creators), _fold_key(name or stored))].add(number)
    out: dict[int, dict] = {}
    known_cycles: dict[str, dict[str, str]] = {}  # 0.79: the cycles each author has, for "<Cycle> <Title>"
    for (author, key), members in groups.items():
        # the formats of one book (same number) are one member: a weak reading needs two volumes
        if not (any(f["strong"] for _, f in members)
                or len({f["number"] for _, f in members} | existing.get((author, key), set())) >= 2):
            continue
        spelling = Counter(f["series"] for _, f in members).most_common(1)[0][0]
        known_cycles.setdefault(author, {})[key] = spelling
        for comic, found in members:
            out[comic.id] = {"series": spelling, "number": found["number"], "title": found.get("title"),
                             "source": "cycle"}
        numbers = {f["number"] for _, f in members}
        for comic in by_author[author]:
            if comic.id in out or comic.id not in titles:
                continue
            title = titles[comic.id]
            if _fold_key(title) == key:
                out[comic.id] = {"series": spelling, "number": None if "1" in numbers else "1", "title": None,
                                 "source": "cycle"}
                continue
            spelled = spelled_like(spelling, title)
            if spelled is not None and spelled[1] and re.match(r"^\s*(?:\.|:|\s-)", title[len(spelled[0]):] + " "):
                out[comic.id] = {"series": spelling, "number": None, "title": spelled[1], "source": "cycle"}
                ai.add(comic.id)
    # 0.79 (so that "Valdor Szary port" joins a cycle "Valdor" whose books are numbered, not a series of its own): a
    # book whose title (or series) is "<Cycle> <Title>" for a cycle the SAME author already has (a numbered book in it,
    # Books or Dump, or one found above) joins it with the rest as its title; its number comes from the AI
    authors = {author_of[c.id] for c in free if c.id not in out and author_of[c.id]}
    for author, names in established_cycles(db, authors).items():
        for key, spelling in names.items():
            known_cycles.setdefault(author, {}).setdefault(key, spelling)
    for comic in free:
        author = author_of[comic.id]
        if comic.id in out or not author or author not in known_cycles:
            continue
        spellings = list(known_cycles[author].values())
        hit = next((h for text in dict.fromkeys((titles.get(comic.id), (comic.series_name or "").strip()))
                    if (h := cycle_prefix(text, spellings)) is not None), None)
        if hit is not None:
            out[comic.id] = {"series": hit[0], "number": None, "title": hit[1], "source": "cycle"}
            ai.add(comic.id)
    # "Metro 2033", "Metro 2034": one author, one leading name and a number the patterns do not take: the AI decides
    lead: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for comic in free:
        m = re.match(r"^(?P<name>\D*\w\D*?)\s+(?P<n>\d{1,4})$", titles.get(comic.id, ""))
        if m and comic.id not in out:
            lead[(author_of[comic.id], _fold_key(m.group("name")))].append((comic.id, m.group("n")))
    for found_ids in lead.values():
        if len({n for _, n in found_ids}) >= 2:
            ai.update(cid for cid, _ in found_ids)
    return out, ai


def _adds_authors(comic: Comic, new: dict) -> bool:
    from .book_authors import book_names

    return bool(new.get("authors")) and not book_names(comic)


# --- the scan ----------------------------------------------------------------------------------------------------

def scan_fix(db: Session, comic: Comic, file_name: str, values: dict, authors: list[str], locked: set[str]) -> str | None:
    """The scanner's last step for a book (``scanner._read_book``): ``values`` (title, series_name, number as the file,
    its name and its sidecar gave them) get a real title (a slug or junk metadata title -> ``better_name``; the ". eBook.
    Pdf" tail out) and a cycle the title or file name shows (``evidence``: strong alone, weak when the library or the
    Dump has the cycle already). Never a locked field; a book whose rename the user took back (``declined``) keeps the
    names it has. Returns the edition found."""
    if comic.id and declined(db, comic.id):
        values.update(title=comic.title, series_name=comic.series_name, number=comic.number)
        return None
    stem = base_stem(file_name)
    title = values.get("title") if isinstance(values.get("title"), str) else None
    series = values.get("series_name") if isinstance(values.get("series_name"), str) else None
    follows = not series or series.strip() == (title or "").strip() or slug_like(series, stem) or SEP in (series or "")
    edition = None
    if "title" not in locked:
        if read_slug(fix_mojibake(stem)) and (not title or slug_like(title, stem) or junk_meta_title(title, stem)):
            probe = Comic(id=comic.id, file_name=file_name, isbn=comic.isbn, creators_json=json.dumps(
                {"author": authors}, ensure_ascii=False), edition=None, title=title, series_name=series)
            best = better_name(db, probe, known_authors(db) | _keys(authors))
            if best is not None:
                title, edition = best["title"], best.get("edition")
                if best.get("series") and "series_name" not in locked:
                    values["series_name"], values["number"], follows = best["series"], best.get("number"), False
        cleaned, ed = clean_book_title(title)
        title, edition = cleaned or title, edition or ed
        values["title"] = title
    if follows and "series_name" not in locked:
        values["series_name"] = values.get("title")
        probe = Comic(id=comic.id, file_name=file_name, title=values.get("title"), format=FMT_BOOK,
                      creators_json=json.dumps({"author": authors}, ensure_ascii=False))
        found = evidence(probe)
        if found and found.get("series") and (found["strong"] or _cycle_known(db, found, authors, comic.id)):
            values["series_name"] = found["series"]
            if "number" not in locked:
                values["number"] = found.get("number")
            if found.get("title") and "title" not in locked:
                values["title"] = found["title"]
        elif not found and "title" not in locked and (hit := _author_cycle_prefix(db, values.get("title"), authors,
                                                                                comic.id)):
            # 0.79: "Valdor Szary port" by an author with a numbered "Valdor": in it, number from the AI
            values["series_name"], values["title"] = hit
    return edition


def _author_cycle_prefix(db: Session, title: str | None, authors: list[str], own_id: int | None) -> tuple[str, str] | None:
    """``cycle_prefix`` against the cycles of the book's first author that hold a numbered book (Books or Dump)."""
    from .authors import author_key

    if not title or not authors:
        return None
    author = author_key(authors[0])
    word = max(authors[0].split(), key=len).replace("%", "")
    if not author or len(word) < 2:
        return None
    spellings: dict[str, str] = {}
    from .book_cycles import stand_in

    for other in db.scalars(select(Comic).join(Library, Library.id == Comic.library_id)
                            .where((Library.kind == KIND_BOOK) | Library.is_dump.is_(True), Comic.format == FMT_BOOK,
                                   Comic.trashed.is_(False), Comic.number.is_not(None), Comic.id != (own_id or 0),
                                   Comic.creators_json.like(f"%{word}%")).limit(500)):
        series = (other.series_name or "").strip()
        if series and SEP not in series and not stand_in(series, other.title) and _author_key(other) == author:
            spellings.setdefault(_fold_key(series), series)
    return cycle_prefix(title, list(spellings.values())) if spellings else None


def _cycle_known(db: Session, read: dict, authors: list[str], own_id: int | None) -> bool:
    """A weak cycle reading (``evidence``: "Valdor 7. ...") holds when a book of the same author already sits in that cycle,
    or another book of the author (Dump or Books) reads the same cycle name with another number (the same one: the other
    formats of this book)."""
    from .authors import author_key

    series, key = read["series"], _fold_key(read["series"])
    author = author_key(authors[0]) if authors else ""
    word = max(series.split(), key=len) if series.split() else series
    rows = db.scalars(select(Comic).join(Library, Library.id == Comic.library_id)
                      .where((Library.kind == KIND_BOOK) | Library.is_dump.is_(True), Comic.format == FMT_BOOK,
                             Comic.trashed.is_(False), Comic.id != (own_id or 0),
                             (Comic.series_name.like(f"%{word}%")) | (Comic.title.like(f"%{word}%"))
                             | (Comic.file_name.like(f"%{fold_chars(word)}%"))).limit(200))
    for other in rows:
        if _author_key(other) != author:
            continue
        if real_cycle(other) and _fold_key(other.series_name) == key:
            return True
        found = evidence(other)
        if found and found.get("series") and _fold_key(found["series"]) == key and found["number"] != read["number"]:
            return True
    return False


# --- Dump --------------------------------------------------------------------------------------------------------

def propose_cycle(db: Session, comic: Comic, auto: dict, edited: set[str]) -> None:
    """A Dump book read before the others of its cycle ("Valdor 1. ..." came first, alone it is no cycle) is proposed in
    it: ``auto`` (series, number, title) of ``organizer.propose`` changes, the comic's own fields stay. Never over the
    user's edit or lock."""
    from .book_authors import book_names
    from .book_cycles import stand_in
    from .library import locked_fields

    locked = locked_fields(comic)
    if comic.format != FMT_BOOK or comic.number or "series_name" in locked or "series" in edited \
            or not stand_in(auto.get("series") or "", auto.get("title")):
        return
    found = evidence(comic)
    if not found or not found.get("series") or not (found["strong"] or _cycle_known(db, found, book_names(comic), comic.id)):
        return
    auto["series"] = found["series"]
    if "number" not in locked:
        auto["number"] = found["number"]
    if found.get("title") and "title" not in locked:
        auto["title"] = found["title"]


def cycle_mates(db: Session, dump: Library, comic_ids: list[int]) -> set[int]:
    """Dump books waiting outside a cycle that one of ``comic_ids`` (files just read) may confirm (``propose_cycle``)."""
    from .book_cycles import stand_in

    waiting = OrganizeItem.status.in_(WAITING)
    new: dict[tuple[str, str], str] = {}  # (author, folded cycle) -> the part of its name SQL can search without folding
    for start in range(0, len(comic_ids), 500):
        for comic in db.scalars(select(Comic).where(Comic.id.in_(comic_ids[start:start + 500]), Comic.format == FMT_BOOK,
                                                    Comic.library_id == dump.id)):
            read = comic.series_name if comic.number and not stand_in(comic.series_name or "", comic.title) \
                else (evidence(comic) or {}).get("series")
            if read and (key := _fold_key(read)):
                new[(_author_key(comic), key)] = max(re.findall(r"[0-9A-Za-z]+", read), key=len, default="")
    out: set[int] = set()
    for (author, key), word in sorted(new.items())[:200]:  # a huge batch is left to the next full analysis
        for comic in db.scalars(select(Comic).join(OrganizeItem, OrganizeItem.comic_id == Comic.id).where(
                Comic.library_id == dump.id, Comic.format == FMT_BOOK, Comic.trashed.is_(False), Comic.missing.is_(False),
                Comic.number.is_(None), waiting, Comic.title.like(f"%{word}%")).limit(200)):
            found = evidence(comic) if _author_key(comic) == author else None
            if found and _fold_key(found.get("series")) == key:
                out.add(comic.id)
    return out


def _edited(item: OrganizeItem | None) -> set[str]:
    try:
        return set(json.loads(item.edited_json or "[]")) if item is not None else set()
    except ValueError:
        return set()


def fix_dump_book(db: Session, comic: Comic, item: OrganizeItem | None, known: set[str] | None = None,
                  cycle: dict | None = None) -> list[str]:
    """Writes ``target`` into a Dump book's own fields, never over the user's (the proposal's ``edited_json``, the
    comic's locks); the caller proposes it again. Returns the fields written."""
    from .book_authors import set_book_authors
    from .library import locked_fields

    edited, locked = _edited(item), locked_fields(comic)
    if {"title", "series"} & edited:
        return []  # the user named this file in the Dump: nothing here may change it any more
    new = target(db, comic, known, cycle)
    if new is None:
        return []
    done = []
    if new["title"] != comic.title and "title" not in edited and "title" not in locked:
        comic.title = new["title"]
        done.append("title")
    if new["series"] != comic.series_name and "series" not in edited and "series_name" not in locked:
        comic.series_name = new["series"]
        done.append("series")
    if new.get("number") and new["number"] != comic.number and "number" not in edited and "number" not in locked \
            and comic.series_name == new["series"] and "series" not in edited:
        from .filename_parser import number_value

        comic.number, comic.number_value, comic.number_kind = new["number"], number_value(new["number"]), "issue"
        done.append("number")
    if new.get("edition") and new["edition"] != comic.edition and "edition" not in locked:  # 0.77: user's edit
        comic.edition = new["edition"]
        done.append("edition")
    if new.get("authors") and "author" not in edited and set_book_authors(db, comic, new["authors"],
                                                                         new["source"] or "filename"):
        done.append("authors")
    return done


def dump_candidates(db: Session) -> list[tuple[Comic, OrganizeItem | None]]:
    """Dump books waiting for an accept; never a magazine issue (an EPUB in ``Dump/Magazines`` or one proposed for a
    Magazines library: ``magazines`` names those)."""
    from ..models import KIND_MAGAZINE
    from .magazines import is_magazine

    rows = db.execute(select(Comic, OrganizeItem).join(Library, Library.id == Comic.library_id)
                      .outerjoin(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                      .where(Library.is_dump.is_(True), Comic.format == FMT_BOOK, Comic.book_id.is_(None),
                             Comic.trashed.is_(False), Comic.missing.is_(False)).order_by(Comic.id)).all()
    magazine_libraries = set(db.scalars(select(Library.id).where(Library.kind == KIND_MAGAZINE)))
    return [(c, it) for c, it in rows if (it is None or it.status in WAITING) and not is_magazine(c)
            and not (it is not None and it.library_id in magazine_libraries)]


def owners_of(dump: list[tuple[Comic, OrganizeItem | None]]) -> set[int]:
    """Dump books whose name the user set (typed in the Dump, or a locked series): never put into a cycle."""
    from .library import locked_fields

    return {c.id for c, it in dump if {"series", "title"} & _edited(it) or "series_name" in locked_fields(c)}


def declined(db: Session, comic_id: int | None = None) -> set[int]:
    """Books whose automatic rename the user took back (an undone ``BookRename``): no automatic rename, not by the scanner
    either, no AI question and no proposal in the Admin list for them again. Not a book added since that has the id of one
    that is gone. ``comic_id``: only this one is asked about."""
    query = select(BookRename.comic_id).join(Comic, Comic.id == BookRename.comic_id).where(
        BookRename.undone_at.is_not(None), BookRename.created_at >= Comic.added_at)
    return set(db.scalars(query if comic_id is None else query.where(Comic.id == comic_id)))


# --- library: rename and undo ------------------------------------------------------------------------------------

def library_candidates(db: Session) -> list[Comic]:
    return list(db.scalars(select(Comic).join(Library, Library.id == Comic.library_id)
                           .where(Library.kind == KIND_BOOK, Library.is_dump.is_(False), Comic.format == FMT_BOOK,
                                  Comic.book_id.is_(None), Comic.trashed.is_(False), Comic.missing.is_(False))
                           .order_by(Comic.id)))


def blocked(comic: Comic, new: dict) -> list[str]:
    """The user-locked fields the rename would change (a locked name is only ever renamed on the user's click)."""
    from .library import locked_fields

    locked = locked_fields(comic)
    out = []
    if new["title"] != comic.title and "title" in locked:
        out.append("title")
    if new["series"] != comic.series_name and "series_name" in locked:
        out.append("series_name")
    return out


def _live_others(db: Session, series_id: int | None, comic_id: int) -> bool:
    """Another book's own row (not a format, not trashed) is in the series."""
    if series_id is None:
        return False
    return db.scalar(select(Comic.id).where(Comic.series_id == series_id, Comic.id != comic_id,
                                            Comic.book_id.is_(None), Comic.trashed.is_(False)).limit(1)) is not None


def _others_follow(db: Session, comic: Comic, row: BookRename, edition: str | None) -> list[list]:
    """The book's other formats take its new title where they had the old one, and its series and number where they had
    the old series or only their title for one: a file with the old name for a series would take the book out of its
    cycle when it becomes the main one. Returns what they had (``BookRename.others_json``)."""
    from .library import locked_fields

    others = []
    for other in db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.trashed.is_(False))):
        if other.format == "attachment":
            continue
        locked = locked_fields(other)
        named = "title" not in locked and (other.title in (None, "", row.old_title) or slug_like(
            other.title, base_stem(other.file_name)) or clean_book_title(other.title)[0] != other.title)
        filed = "series_name" not in locked and other.series_name != comic.series_name and (
            other.series_name == row.old_series_name or named and other.series_name == other.title)
        if named or filed:
            others.append([other.id, other.title, other.edition])
        if named:
            other.title = comic.title
            other.edition = other.edition or edition
        if filed:
            others[-1] += [other.series_name, other.number, other.number_value, other.number_kind]
            other.series_name = comic.series_name
            if comic.number and "number" not in locked:
                other.number, other.number_value, other.number_kind = comic.number, comic.number_value, comic.number_kind
    return others


def rename(db: Session, comic: Comic, new: dict, *, by: str | None, owner: bool = False,
           sidecar: bool = True) -> BookRename:
    """Renames a library book: title, edition, series (the series row in place when it holds only this book and the
    new key is free in the library and the series is not pinned, else the book moves to the series of the new name),
    authors when it names nobody; its other formats follow (``_others_follow``). ``owner``: the
    user's click, the new name is locked like an edit in the book editor. Logged in ``BookRename`` for the undo.
    ``sidecar`` False: the caller writes the sidecar after its commit (the one-time pass)."""
    from .book_authors import set_book_authors
    from .filename_parser import series_key
    from .library import assign_series, cleanup_empty_series, lock, locked_fields, save_sidecar

    new = new | {"series": tidy_name(new["series"])}  # as the comic stores it, or the undo takes it for another name
    row = BookRename(comic_id=comic.id, series_id=comic.series_id, old_title=comic.title,
                     old_series_name=comic.series_name, old_edition=comic.edition,
                     old_number=comic.number, old_number_value=comic.number_value, old_number_kind=comic.number_kind,
                     old_locks_json=comic.locked_fields_json, new_title=new["title"], new_series_name=new["series"],
                     source=new.get("source"), by=by)
    comic.title = new["title"]
    if "edition" not in locked_fields(comic):  # 0.77: the user's edit (also "none") stays
        comic.edition = comic.edition or new.get("edition")
    if new["series"] != comic.series_name:
        series = db.get(Series, comic.series_id) if comic.series_id else None
        key = series_key(new["series"])
        own = _live_others(db, comic.series_id, comic.id) if series is not None else False
        clash = db.scalar(select(Series.id).where(Series.library_id == comic.library_id, Series.key == key,
                                                  Series.id != (series.id if series else 0)).limit(1))
        comic.series_name = new["series"]
        if new.get("number") and "number" not in locked_fields(comic):
            from .filename_parser import number_value

            comic.number, comic.number_value, comic.number_kind = new["number"], number_value(new["number"]), "issue"
        if series is not None and not own and clash is None and not series.name_locked:
            row.old_series_row_name, row.old_series_key = series.name, series.key
            series.name, series.key = new["series"][:255], key
            row.new_series_key = key
        else:
            # a series left empty goes: what it held, for the undo
            left = series_row.whole(db, series) if series is not None and not own else {}
            if given := assign_series(db, comic, comic.library):
                left[series_row.GIVEN] = [comic.series_id, given]
            row.old_series_json = json.dumps(left, ensure_ascii=False) if left else None
            db.flush()
            cleanup_empty_series(db)
    row.others_json = json.dumps(_others_follow(db, comic, row, new.get("edition")), ensure_ascii=False)
    if new.get("authors"):
        set_book_authors(db, comic, new["authors"], new.get("source") or "filename")
    if owner:
        lock(comic, "title", "series_name")
    db.add(row)
    db.flush()
    if sidecar:
        save_sidecar(db, comic)
    log.info("Book %s renamed %r -> %r (series %r -> %r, source %s), by %s", comic.id, row.old_title, comic.title,
             row.old_series_name, comic.series_name, row.source, by)
    return row


def undo(db: Session, rename_id: int, *, by: str | None = None) -> dict:
    """Takes one rename back while the book still has the name it gave: old title, series name, number and edition.
    The series row gets its old name and key back when it was renamed in place, the key is free and no other book
    joined it since (else the book goes back to the series of its old name, the very one it left when that one was
    deleted: ``series_row.whole``). Locks the user set since stay; the old title and series name are locked (the
    user chose them: no scan, pass or AI renames the book again). What its other formats had comes back."""
    from .library import assign_series, cleanup_empty_series, lock, locked_fields, save_sidecar

    row = db.get(BookRename, rename_id)
    if row is None:
        raise LookupError("Rename not found")
    if row.undone_at is not None:
        raise ValueError(ALREADY_UNDONE)
    comic = db.get(Comic, row.comic_id)
    if comic is None:
        raise LookupError(NOT_FOUND)
    named = tidy_name(row.new_series_name)
    if comic.title != row.new_title or comic.series_name != named:
        raise ValueError(RENAMED_SINCE)
    comic.title, comic.edition = row.old_title, row.old_edition
    if comic.number != row.old_number and "number" not in locked_fields(comic):
        comic.number, comic.number_value = row.old_number, row.old_number_value
        comic.number_kind = row.old_number_kind or ("issue" if row.old_number else "none")
    if row.old_series_name != comic.series_name:
        left = json.loads(row.old_series_json or "{}")
        series_row.take_back(db, *left.get(series_row.GIVEN, (None, {})))
        comic.series_name = row.old_series_name
        series = db.get(Series, comic.series_id) if comic.series_id else None
        free = row.old_series_key and db.scalar(
            select(Series.id).where(Series.library_id == comic.library_id, Series.key == row.old_series_key,
                                    Series.id != (series.id if series else 0)).limit(1)) is None
        if series is not None and row.new_series_key and series.key == row.new_series_key and free \
                and not _live_others(db, series.id, comic.id):
            series.name, series.key = row.old_series_row_name, row.old_series_key
        elif left.get("library_id") == comic.library_id and comic.book_id is None:
            comic.series_id = series_row.bring_back(db, left, comic.series_id).id
            db.flush()
            cleanup_empty_series(db)
        else:
            assign_series(db, comic, comic.library)
            db.flush()
            cleanup_empty_series(db)
            _give_back(db, comic, left)
    lock(comic, "title", "series_name")  # the user's choice now (after the move); every other lock stays
    for cid, old, *more in json.loads(row.others_json or "[]"):  # (older rows do not say the edition and the series)
        other = db.get(Comic, cid)
        if other is not None and other.title == row.new_title:
            other.title = old
            if more and "edition" not in locked_fields(other):
                other.edition = more[0]
        if len(more) > 1 and other is not None and other.book_id == comic.id and other.series_name == named \
                and "series_name" not in locked_fields(other):
            other.series_name = more[1]
            if "number" not in locked_fields(other):
                other.number, other.number_value, other.number_kind = more[2:]
    row.undone_at = utcnow()
    db.flush()
    save_sidecar(db, comic)
    log.info("Book rename %s undone: book %s back to %r, by %s", row.id, comic.id, comic.title, by)
    return {"rename_id": row.id, "comic_id": comic.id, "title": comic.title, "series": comic.series_name,
            "comic_ids": [comic.id] + [other[0] for other in json.loads(row.others_json or "[]")]}


def _give_back(db: Session, comic: Comic, left: dict) -> None:
    """A rename of an older version kept only some fields of the series the book left (``left``): the series the undo
    put the book in gets them, where it holds nothing of its own (one somebody filled since keeps its values)."""
    series = db.get(Series, comic.series_id) if comic.series_id else None
    if series is None or "id" in left or _live_others(db, series.id, comic.id):
        return
    for field, value in left.items():
        if getattr(series, field, "") in (None, False):
            setattr(series, field, value)


# --- the one-time pass, the Admin list ----------------------------------------------------------------------------

class Steps:
    """How ``fix_all`` goes through its books: all of them in the caller's transaction (a test, a direct call). The
    job's ``JobSteps`` commits them in batches instead. ``sidecar``: a renamed library book whose sidecar is written
    after the commit (``flush``), never inside the transaction (a crash would roll the name back but keep it there)."""

    def __init__(self, db: Session):
        self.db = db
        self.sidecars: dict[int, Comic] = {}
        self.out: dict[str, list[int]] = {}  # ``fix_all``'s lists while it runs

    def each(self, phase: str, ids: list[int]):
        yield from ids

    def sidecar(self, comic: Comic) -> None:
        self.sidecars[comic.id] = comic

    def flush(self) -> None:
        """The sidecars of what is committed (the caller commits before; ``fix_all``'s own caller after it)."""
        from .library import save_sidecar

        for comic in self.sidecars.values():
            if not comic.missing and not comic.trashed:
                save_sidecar(self.db, comic)
        self.sidecars.clear()


def fix_all(db: Session, *, by: str = "update", steps: Steps | None = None) -> dict:
    """The one-time pass after the update (also safe to run again: a fixed name has no ``target``). Dump books get
    their names and cycles (never over the user's edits) and are proposed again by the caller (``dump``); unlocked
    library books are renamed (``library``); locked ones wait for an admin in the Admin list (``review``); books the
    AI should be asked about (a slug whose best name is still the file name's, a cycle's member without a number) are
    ``ai_wanted``; ``cycles``: books put into a cycle. Books whose rename the user took back (``declined``) are left
    alone. Sidecars of renamed books: ``steps.flush()`` after the commit (``run_pass``, or the caller)."""
    steps = steps or Steps(db)
    known = known_authors(db)
    out = steps.out
    out.update({"dump": [], "library": [], "review": [], "ai_wanted": [], "cycles": []})
    skip = declined(db)

    def note(key: str, cid: int) -> None:
        if cid not in out[key]:
            out[key].append(cid)

    def candidates() -> tuple[list[tuple[Comic, OrganizeItem | None]], list[Comic]]:
        # one query each (it also refreshes the rows a batch commit expired: no query per book)
        return ([(c, it) for c, it in dump_candidates(db) if c.id not in skip],
                [c for c in library_candidates(db) if c.id not in skip])

    def item_of(cid: int) -> OrganizeItem | None:
        return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))

    def library_step(comic: Comic, cycle: dict | None) -> None:
        new = target(db, comic, known, cycle)
        if new is None:
            return
        if blocked(comic, new):
            note("review", comic.id)
            return
        rename(db, comic, new, by=by, sidecar=False)
        steps.sidecar(comic)
        note("library", comic.id)
        if cycle is not None:
            note("cycles", comic.id)

    dump, library = candidates()
    in_dump = {c.id for c, _ in dump}
    for cid in steps.each("names", [c.id for c, _ in dump] + [c.id for c in library]):
        comic = db.get(Comic, cid)
        if comic is None or comic.trashed:
            continue
        if cid in in_dump:
            if fields := fix_dump_book(db, comic, item_of(cid), known):
                note("dump", cid)
                log.info("Book name: Dump book %s got %s", cid, ", ".join(fields))
        else:
            library_step(comic, None)
    db.flush()
    dump, library = candidates()  # the names above are in: cycles are read from them
    in_dump = {c.id for c, _ in dump}
    owners = owners_of(dump)
    found, ask_ai = cycles(db, [c for c, _ in dump] + library, owners)
    order = [c.id for c, _ in dump if c.id in found] + [c.id for c in library if c.id in found]
    for cid in steps.each("cycles", order):
        comic = db.get(Comic, cid)
        if comic is None or comic.trashed:
            continue
        if cid in in_dump:
            if fix_dump_book(db, comic, item_of(cid), known, found[cid]):
                note("cycles", cid)
                note("dump", cid)
        else:
            library_step(comic, found[cid])
    db.flush()
    for comic, item in dump:
        if comic.id not in owners and (comic.id in ask_ai or wants_ai(db, comic, item, known)) \
                and ai_name(db, comic) is None:
            out["ai_wanted"].append(comic.id)
    for comic in library:
        if (comic.id in ask_ai or wants_ai(db, comic, None, known)) and ai_name(db, comic) is None:
            out["ai_wanted"].append(comic.id)
    return out


def wants_ai(db: Session, comic: Comic, item: OrganizeItem | None, known: set[str] | None = None) -> bool:
    """A slug-named book whose best name is only the file name's (nothing better than ``books.slug_reading``), not
    asked yet for this file name, and whose name the user did not type in the Dump."""
    stem = base_stem(comic.file_name)
    if read_slug(fix_mojibake(stem)) is None or {"title", "series"} & _edited(item):
        return False
    title = clean_book_title(comic.title)[0] if comic.title else comic.title  # "<slug>. eBook. Pdf" is the slug
    if title and not slug_like(title, stem) and not junk_meta_title(title, stem):
        return False
    if comic.meta_source in EMBEDDED and title and title.casefold() != stem.casefold() \
            and not junk_meta_title(title, stem):
        return False  # the EPUB's own title (no Polish letters in it, but the book's word)
    if ai_name(db, comic) is not None:
        return False
    best = better_name(db, comic, known)
    return best is not None and best["source"] == "filename"


def ai_candidates(db: Session) -> list[int]:
    """The books the AI should be asked about now (as ``fix_all`` decides them, read only)."""
    known = known_authors(db)
    skip = declined(db)
    dump = [(c, it) for c, it in dump_candidates(db) if c.id not in skip]
    library = [c for c in library_candidates(db) if c.id not in skip]
    owners = owners_of(dump)
    _, ask_ai = cycles(db, [c for c, _ in dump] + library, owners)
    ask_ai |= unnumbered(db, [c for c, _ in dump if c.id not in owners] + library)
    out = [c.id for c, it in dump if c.id not in owners and (c.id in ask_ai or wants_ai(db, c, it, known))
           and ai_name(db, c) is None]
    out += [c.id for c in library if (c.id in ask_ai or wants_ai(db, c, None, known)) and ai_name(db, c) is None]
    return out


CYCLE_ASKED = "_book_cycle_numbers_asked"  # 0.79: {comic id: stem} queued once for their cycle number


def cycle_numbers_wanted(db: Session, comic_ids: list[int] | None = None) -> list[int]:
    """0.79: Dump books in a cycle without a number while the same author has a numbered book in that
    cycle (Books or Dump): the AI is asked which volume they are (job ``book_titles_ai``). Never a book the user named
    in the Dump or whose number is locked, one the AI answered for this file name, or one already queued for it
    (``CYCLE_ASKED``: an unsure answer is not asked again). ``comic_ids``: only these (a watcher batch)."""
    from .library import locked_fields

    wanted = set(comic_ids) if comic_ids is not None else None
    dump = [(c, it) for c, it in dump_candidates(db) if wanted is None or c.id in wanted]
    owners = owners_of(dump)
    asked = settings_store.get_setting(db, CYCLE_ASKED) or {}
    todo = [c for c, it in dump if c.id not in owners and not c.number and real_cycle(c)
            and "number" not in locked_fields(c) and not ({"title", "series", "number"} & _edited(it))
            and asked.get(str(c.id)) != base_stem(c.file_name)]
    if not todo:
        return []
    authors = {_author_key(c) for c in todo} - {""}
    cycles_of = established_cycles(db, authors)
    return [c.id for c in todo if _fold_key(c.series_name) in cycles_of.get(_author_key(c), {})
            and ai_name(db, c) is None]


def queue_cycle_numbers(db: Session, comic_ids: list[int] | None = None) -> int | None:
    """Queues ``cycle_numbers_wanted`` for the AI (only when an AI is available) and remembers them; commits."""
    from .ai_fill import ai_available

    if not ai_available(db):
        return None
    ids = cycle_numbers_wanted(db, comic_ids)
    if not ids:
        return None
    asked = dict(settings_store.get_setting(db, CYCLE_ASKED) or {})
    for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))):
        asked[str(comic.id)] = base_stem(comic.file_name)
    settings_store.set_setting(db, CYCLE_ASKED, asked)
    db.commit()  # enqueue() uses its own connection
    return queue_ai(ids)


def _proposals(db: Session) -> tuple[dict[int, dict], set[int]]:
    """The cycles ``plan`` and ``apply_owner`` read (the same books, the same user-named books: a row shown is a row
    applied) and the books whose rename the user took back."""
    skip = declined(db)
    dump = dump_candidates(db)
    found, _ = cycles(db, [c for c, _ in dump] + library_candidates(db), owners_of(dump))
    return found, skip


def plan(db: Session) -> dict:
    """Admin -> Tools -> Book names: library books whose name is a slug, an ". eBook" tail or an Anna's Archive name
    but locked (``review``: the proposed name, its source, the locked fields; never a book whose rename the user took
    back), and the renames that can be undone (``renames``, newest first)."""
    known = known_authors(db)
    review = []
    found, skip = _proposals(db)
    for comic in library_candidates(db):
        if comic.id in skip:
            continue
        new = target(db, comic, known, found.get(comic.id))
        if new is None or not (locks := blocked(comic, new)):
            continue
        review.append({"comic_id": comic.id, "series_id": comic.series_id, "file_name": comic.file_name,
                       "title": comic.title, "series": comic.series_name, "new_title": new["title"],
                       "new_series": new["series"], "edition": new.get("edition"), "source": new["source"],
                       "locked": locks})
    renames = [{"id": r.id, "comic_id": r.comic_id, "old_title": r.old_title, "new_title": r.new_title,
                "old_series": r.old_series_name, "new_series": r.new_series_name, "source": r.source, "by": r.by,
                "at": r.created_at.isoformat() + "Z" if r.created_at else None}
               for r in db.scalars(select(BookRename).where(BookRename.undone_at.is_(None))
                                   .order_by(BookRename.id.desc()).limit(200))]
    return {"review": review, "renames": renames, "ai": ai_status(db)}


def apply_owner(db: Session, comic_id: int, title: str, series: str, *, by: str | None) -> dict:
    """The admin's click on a row of ``plan``: renames the book to what the row showed (409 when the proposal changed)
    and locks the new name."""
    comic = db.get(Comic, comic_id)
    if comic is None:
        raise LookupError(NOT_FOUND)
    found, _ = _proposals(db)
    new = target(db, comic, known_authors(db), found.get(comic.id))
    if new is None or new["title"] != title or new["series"] != series:
        error = ValueError(CHANGED)
        error.status = 409  # type: ignore[attr-defined]
        raise error
    row = rename(db, comic, new, by=by, owner=True)
    return {"rename_id": row.id, "comic_id": comic.id, "title": comic.title, "series": comic.series_name,
            "comic_ids": [comic.id] + [other[0] for other in json.loads(row.others_json or "[]")]}


# --- the one-time pass as a job ------------------------------------------------------------------------------------

PASS_JOB = "book_titles_pass"
PASS_BATCH = 25
PHASES = ("names", "cycles")


class JobSteps(Steps):
    """``fix_all`` in the job ``book_titles_pass``: ``PASS_BATCH`` books per commit, each batch's writes under
    DUMP_LOCK after any user action waiting for it (``locks.background_hold``), the sidecars after the commit; steps
    aside between two batches for a more urgent job (the phase and the books it had left go into its params: it
    continues there; everything it did is committed and idempotent)."""

    def __init__(self, db: Session, ctx, params: dict, before=None):
        super().__init__(db)
        self.ctx, self.params = ctx, params
        self.start = params.get("phase") if params.get("phase") in PHASES else PHASES[0]
        self.before = before

    def each(self, phase: str, ids: list[int]):
        from .. import jobs, locks

        if PHASES.index(phase) < PHASES.index(self.start):
            return  # done before it stepped aside
        if phase == self.start:
            ids = jobs.rest_only(self.params, ids)
        self.start = phase  # a later phase lists all of its books
        self.ctx.update(total=len(ids), progress=0, message=f"Book names: {phase}")
        for at in range(0, len(ids), PASS_BATCH):
            try:
                jobs.yield_point(self.ctx, ids[at:], self.db, before=self.before,
                                 done={k: len(v) for k, v in self.out.items() if k != "ai_wanted"})
            except jobs.JobYielded as exc:
                exc.params["phase"] = phase
                raise
            batch = ids[at:at + PASS_BATCH]
            with locks.background_hold():
                yield from batch
                self.db.commit()
            self.flush()
            self.ctx.update(progress=min(at + PASS_BATCH, len(ids)))


def run_pass(db: Session, ctx, params: dict | None = None) -> str:
    """The job ``book_titles_pass`` (main lane, background tier, AUTO_RESUME): the one-time pass (``fix_all``) after
    the update, queued by ``main._book_titles_once``. At its end: the Dump books it named are proposed again, the AI
    is asked about what is left (job ``book_titles_ai``, only with the automatic AI fill on) and the pass is marked
    done (``PASS_KEY``)."""
    from .. import jobs
    from .ai_fill import ai_available

    params = params or {}
    reproposed: list[int] = []

    def repropose() -> None:
        # not queue_dump_analysis: a file it asked for in the last hour would be left out (jobs.queue_dump_refresh)
        ids = [cid for cid in out.get("dump", []) if cid not in reproposed]
        if ids:
            reproposed.extend(ids)
            jobs.queue_dump_refresh(ids)

    steps = JobSteps(db, ctx, params, before=repropose)
    out = steps.out
    db.commit()
    result = fix_all(db, steps=steps)
    db.commit()
    steps.flush()
    repropose()
    ask = ai_available(db) and result["ai_wanted"]
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    if PASS_KEY not in done:
        settings_store.set_setting(db, "_startup_passes_done", done + [PASS_KEY])
    db.commit()
    if ask:
        queue_ai(result["ai_wanted"])
    n = jobs.tally(ctx, dump=len(result["dump"]), library=len(result["library"]), cycles=len(result["cycles"]),
                   review=len(result["review"]))
    message = (f"Book names: {n['dump']} Dump books named, {n['library']} library books renamed, {n['cycles']} put "
               f"into a cycle, {n['review']} locked names to review in Admin -> Tools -> Book names, "
               f"{len(result['ai_wanted'])} books for the AI")
    log.info(message)
    return message


# --- the AI job ----------------------------------------------------------------------------------------------------

SYSTEM = (
    "You identify Polish and English e-books from a shop's file name. The file name is the URL slug of the book's page "
    "in an online shop (ebookpoint, Helion, Lingo, Muza, ...): every Polish letter was turned into a plain one, all "
    "capitals and punctuation were removed, the author(s) usually come last, then the shop's name; 'wydanie-2' or "
    "'wydanie-ii' is the edition, 'tom-2' a volume. Give the book's real title as the publisher writes it, with Polish "
    "letters, capitals and punctuation restored (e.g. 'zrozumiec-fizyke-poradnik-ucznia' -> 'Zrozumieć fizykę. "
    "Poradnik ucznia'), without the edition, without the author and without the shop. 'series' and 'number' "
    "only for a real series of books (a cycle with numbered volumes), else null. 'authors': full names with Polish "
    "letters, given name first. Use the ISBN, the file's own metadata and the first page's text when given. When you "
    "do not recognise the book, restore the Polish letters of the words you are sure of and give a low confidence. "
    "When the book is a volume of a cycle (e.g. 'Ostatnie życzenie' is volume 1 of 'Wiedźmin', 'Metro 2034' volume 2 "
    "of 'Metro'), give the cycle's name in 'series', the volume's number in 'number' (digits) and the volume's own "
    "title in 'title' (without the cycle's name and number; the whole title when the volume has none of its own); "
    "cycle_hints lists other books of the same author in the library.")

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "series", "number", "authors", "confidence"],
    "properties": {
        "title": {"type": "string"},
        "series": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "number": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "authors": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
}


def _first_page_text(comic: Comic, limit: int = 1500) -> str | None:
    if (comic.file_ext or "").lower() != ".pdf":
        return None
    try:
        from .archive import PdfContainer

        with PdfContainer(comic.path) as pdf:
            text = " ".join((pdf.page_text(0) or "").split())
        return text[:limit] or None
    except Exception:  # noqa: BLE001 - the text is optional evidence
        return None


def same_author_titles(db: Session, comic: Comic, limit: int = 20) -> list[str]:
    """Titles (with their cycle and number) of other books of the book's first author: the AI's cycle hints."""
    from .book_authors import book_names

    names = book_names(comic)
    if not names:
        return []
    word = max(names[0].split(), key=len)
    key = _author_key(comic)
    out = []
    for other in db.scalars(select(Comic).where(Comic.creators_json.like(f"%{word.replace('%', '')}%"),
                                                Comic.format == FMT_BOOK, Comic.book_id.is_(None),
                                                Comic.trashed.is_(False), Comic.id != comic.id).limit(200)):
        if _author_key(other) != key or not other.title:
            continue
        cycle = " ".join(x for x in (other.series_name, other.number) if x) if real_cycle(other) else ""
        out.append(f"{other.title} [{cycle}]" if cycle else other.title)
        if len(out) >= limit:
            break
    return out


def ask(settings: dict, comic: Comic, known: set[str] | None = None, hints: list[str] | None = None) -> dict:
    from .ai import _ask
    from .book_authors import book_names

    reading = file_name_reading(comic, known)
    book = {"file_name": comic.file_name, "file_name_reading": {k: v for k, v in reading.items() if v and k != "source"},
            "isbn": comic.isbn, "metadata": {"title": comic.title, "authors": book_names(comic),
                                              "publisher": comic.publisher_name, "year": comic.year,
                                              "language": comic.language}}
    if (text := _first_page_text(comic)):
        book["first_page_text"] = text
    if hints:
        book["cycle_hints"] = hints
    prompt = "Give the real title and author(s) of this e-book.\n\n" + json.dumps(book, ensure_ascii=False, indent=1)
    return _ask(settings, prompt, None, SYSTEM, SCHEMA)


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _text(value, size: int) -> str | None:
    """A string field of the AI's answer: control characters out, at most ``size`` characters."""
    if not isinstance(value, str):
        return None
    text = " ".join(_CONTROL.sub(" ", value).split())[:size].strip()
    return text or None


def clean_answer(data, stem: str) -> dict | None:
    """The AI's answer kept when it is sure enough and gives a real title (not the slug back). Every field capped and
    without control characters (series 255, each author 128, number 32)."""
    if not isinstance(data, dict):
        return None
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    raw = data.get("title")
    if not isinstance(raw, str) or len(raw.strip()) > 300:
        return None
    title, edition = _clean(_text(raw, 300))
    if confidence < MIN_CONFIDENCE or not title or slug_like(title, stem):
        return None
    series = _text(data.get("series"), 255)
    number = _text(data.get("number"), 32)
    authors = [a for a in (_text(a, 128) for a in (data.get("authors") or [])[:20]) if a][:4] \
        if isinstance(data.get("authors"), list) else []
    return {"stem": stem, "title": title, "series": _clean(series)[0] if series else None,
            "number": number if series and number else None, "authors": authors, "edition": edition}


def ai_status(db: Session) -> dict:
    from ..models import Job

    job = db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                    .order_by(Job.id.desc()).limit(1))
    return {"job": job, "answers": len(settings_store.get_setting(db, AI_ANSWERS) or {})}


def queue_ai(ids: list[int], *, by_owner: bool = False) -> int | None:
    from .. import jobs

    return jobs.enqueue(JOB, {"comic_ids": sorted(set(ids))}, by_owner=by_owner) if ids else None


def apply_answer(db: Session, comic: Comic, known: set[str]) -> str | None:
    """After an AI answer: a Dump book gets it (never over the user's edits; "dump"), an unlocked library book is
    renamed ("renamed"); a locked one keeps it as its proposal in the Admin list ("review")."""
    if comic.library.is_dump:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        if item is not None and item.status not in WAITING:
            return None
        return "dump" if fix_dump_book(db, comic, item, known) else None
    new = target(db, comic, known)
    if new is None:
        return None
    if blocked(comic, new):
        return "review"
    rename(db, comic, new, by=f"job {JOB}")
    return "renamed"


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs, locks
    from . import ai_usage
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import providers_for
    from .coverage_recalc import owner_ai_waiting

    params = params or {}
    providers = providers_for(db)
    if not providers:
        return "No AI configured or switched on (Admin -> Metadata and AI)"
    chain = ProviderChain(providers)
    known = known_authors(db)
    ids = jobs.rest_only(params, [int(i) for i in params.get("comic_ids") or []])
    db.commit()
    ctx.update(total=len(ids), progress=0)
    asked = named = dump = renamed = review = unsure = failed = 0
    reproposed: list[int] = []

    def summary() -> str:
        c = jobs.tally(ctx, asked=asked, named=named, dump=dump, renamed=renamed, review=review, unsure=unsure,
                       failed=failed)
        return (f"Book names: {c['asked']} books asked, {c['named']} got a name from the AI"
                + (f" ({c['dump']} in the Dump" if c["dump"] else " (")
                + (f", {c['renamed']} renamed in the library" if c["renamed"] else "")
                + (f", {c['review']} to review in Admin" if c["review"] else "") + ")"
                + (f", {c['unsure']} unsure" if c["unsure"] else "") + (f", {c['failed']} failed" if c["failed"] else "")
                + chain.summary()).replace(" ()", "")

    def finish() -> None:
        # before: queue_dump_analysis left out the books the pass had asked for a minute before (its
        # hour's wait for files without a proposal): their Dump cards kept the slug names (jobs.queue_dump_refresh)
        if reproposed:
            jobs.queue_dump_refresh(reproposed)

    for i, cid in enumerate(ids):
        if owner_ai_waiting(db):
            finish()
            jobs.enqueue(JOB, {"comic_ids": ids[i:], jobs.DONE_BEFORE: jobs.tally(
                ctx, asked=asked, named=named, dump=dump, renamed=renamed, review=review, unsure=unsure,
                failed=failed)}, dedupe=False)
            return f"{YIELDED}. {summary()}"
        jobs.yield_point(ctx, ids[i:], db, finish, {"asked": asked, "named": named, "dump": dump, "renamed": renamed,
                                                    "review": review, "unsure": unsure, "failed": failed})
        comic = db.get(Comic, cid)
        if comic is None or comic.trashed or comic.missing:
            continue
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid)) if comic.library.is_dump else None
        if {"title", "series"} & _edited(item) or ai_name(db, comic) is not None:
            continue  # the user named it in the Dump meanwhile, or it was answered already
        ctx.update(progress=i, message=comic.file_name)
        stem = base_stem(comic.file_name)
        hints = same_author_titles(db, comic)
        ai_usage.tag(comic_id=cid)
        chain.end_detour()
        db.commit()
        data = None
        while True:
            try:
                data = ask(chain.settings, comic, known, hints)
                chain.ok()
                break
            except AIError as exc:
                if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                        and not chain.has_fallback():
                    chain.failed(exc)
                    finish()
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(cid, chain.item_error(exc))
                chain.end_detour()
                failed += 1
                if action == "stop":
                    finish()
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if data is None:
            continue
        asked += 1
        answer = clean_answer(data, stem)
        if answer is None:
            unsure += 1
            continue
        result: list[str | None] = [None]

        def write() -> None:
            fresh = db.get(Comic, cid, populate_existing=True)
            stored = dict(settings_store.get_setting(db, AI_ANSWERS) or {})
            stored[str(cid)] = answer
            settings_store.set_setting(db, AI_ANSWERS, stored)
            result[0] = apply_answer(db, fresh, known) if fresh is not None and not fresh.trashed else None
            db.flush()

        db.commit()
        with locks.background_hold():
            jobs.write_retrying(db, write)
            db.commit()
        named += 1
        if result[0] == "dump":
            dump += 1
            reproposed.append(cid)
        elif result[0] == "renamed":
            renamed += 1
        elif result[0] == "review":
            review += 1
    ctx.update(progress=len(ids))
    finish()
    return summary()
