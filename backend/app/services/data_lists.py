"""Shipped name-recognition lists (``app/data/*.json``) and the per-install overlays on top of them.

Each data file holds one list (or, for ``source_tags``, one small table) plus an ``_about`` text that says what it is
for and how to contribute. The files are read and checked once at start (``load_all``, called by
``main.bootstrap``): a broken file stops the start with a message naming the file and the problem, instead of the
app quietly recognising less.

Every name-recognition list has an overlay setting (``extra_*``, Admin -> Files and disks -> Own words for file names and tags): entries one install
needs on top of the shipped list. A consumer always uses ``merged(name)`` = shipped + overlay, so a fresh install
behaves by the shipped lists and an install with an overlay keeps its own additions. The overlays are kept in
memory and read again after a settings save (``invalidate``, also called by ``settings_store`` when one is written).
The default book types (``book_types_<language>``) have none: they are only the default of the ``book_types`` setting,
which is itself the install's editable list.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
MAX_ENTRY = 120  # characters of one entry (overlay or shipped)
MAX_OVERLAY = 2000  # entries of one overlay


class DataFileError(RuntimeError):
    """A shipped data file is missing, is not JSON, or has the wrong shape."""


@dataclass(frozen=True)
class Spec:
    file: str
    overlay: str | None  # the setting with this install's additions
    case: str = "keep"  # how entries compare and are stored: "lower", "upper" or "keep" (case-insensitive)
    # "words" (a list of strings), "source" (source_tags), "publishers" (publisher_aliases), "sections" (named lists
    # of strings: non_publishers), "universes" (universe_tags: services/universe_tags.py), "magazines"
    # (magazine_titles: titles with a flag, codes, publishers), "editions" (edition_words: two sets of words),
    # "genres" (genre_names: the names of one genre per language), "video" (video_words: services/video_names.py),
    # "isbn_words" (services/isbn_pages.py: named lists of phrases), "numbering" (volume_words: words per language, the
    # places where ordinary words count, counters), "magazine_words" (the words of cover dates and issue numbers per
    # language), "groups" (named lists of words: ``groups`` names them), "languages" (languages.json: services/language.py),
    # "numbers" (number_words: units, words per number)
    shape: str = "words"
    groups: tuple[str, ...] = ()


SPECS: dict[str, Spec] = {
    "shop_suffixes": Spec("shop_suffixes.json", "extra_shop_suffixes", "lower"),
    "tag_stop_words": Spec("tag_stop_words.json", "extra_tag_stop_words", "lower"),
    "tag_markers": Spec("tag_markers.json", "extra_tag_markers", "upper"),
    "scan_words": Spec("scan_words.json", "extra_scan_words", "lower"),
    "source_tags": Spec("source_tags.json", "extra_source_tags", "keep", "source"),
    "publisher_aliases": Spec("publisher_aliases.json", "extra_publisher_aliases", "keep", "publishers"),
    "non_publishers": Spec("non_publishers.json", "extra_non_publishers", "keep", "sections"),
    # the starter book tags of each install language; one overlay for the install's own language
    "book_tags_en": Spec("book_tags_en.json", "extra_book_tags"),
    "book_tags_pl": Spec("book_tags_pl.json", "extra_book_tags"),
    # the default book types of each install language: the starting value of the ``book_types`` setting, which is
    # the install's own list once saved (Admin -> Libraries -> Book types), so no overlay
    "book_types_en": Spec("book_types_en.json", None),
    "book_types_pl": Spec("book_types_pl.json", None),
    # the universes tags name (services/universe_tags.py): structured entries, no overlay yet (an install's own tags
    # are its own vocabulary: a tag the user writes is kept and matched like a listed one)
    "universe_tags": Spec("universe_tags.json", None, "keep", "universes"),
    # words of a bracket that say how a file was made, not who made it (services/release_tags.py)
    "release_markers": Spec("release_markers.json", None, "lower"),
    # lines of thick paperbacks (services/formats.py ``collection_line``)
    "collection_lines": Spec("collection_lines.json", None, "lower"),
    # the English and Polish names of genres (services/genre_names.py)
    "genre_names": Spec("genre_names.json", None, "keep", "genres"),
    # words of an edition (services/tag_filter.py, services/universe_tags.py)
    "edition_words": Spec("edition_words.json", None, "lower", "editions"),
    # "volume" and "chapter" in other languages and scripts (services/volume_words.py)
    "volume_words": Spec("volume_words.json", None, "lower", "numbering"),
    # endings that make another form of a short word (services/word_forms.py)
    "word_endings": Spec("word_endings.json", None, "lower"),
    # the search box: words that only introduce a number, little words not looked for (services/search_index.py)
    "search_number_words": Spec("search_number_words.json", None, "lower"),
    "search_skip_words": Spec("search_skip_words.json", None, "lower"),
    # blocks of a saved page that are no text: cookie banners, share bars and the like (services/article_shape.py)
    "article_banner_words": Spec("article_banner_words.json", None, "lower"),
    "article_extra_words": Spec("article_extra_words.json", None, "lower"),
    # periodicals (services/magazines.py); an overlay title is always a magazine, whatever follows it
    "magazine_titles": Spec("magazine_titles.json", "extra_magazine_titles", "keep", "magazines"),
    # course platforms, chapter words, folder names and languages of video courses (services/video_names.py)
    "video_words": Spec("video_words.json", None, "keep", "video"),
    # what an imprint page and an advert say around an ISBN (services/isbn_pages.py): phrases, no overlay
    "isbn_words": Spec("isbn_words.json", None, "keep", "isbn_words"),
    # month names, seasons, "nr", "Heft", "Sonderheft": what a magazine's file name is read by, in every language of
    # the list (no overlay: a language is worth a pull request)
    "magazine_words": Spec("magazine_words.json", None, "lower", "magazine_words"),
    # the names of audiobook and podcast files (services/audio_names.py, services/podcast_names.py)
    "audio_words": Spec("audio_words.json", None, "lower", "groups", (
        "disc", "part", "of", "chapter", "front_track", "back_track", "reader", "reader_nobody", "reader_cast",
        "audiobook", "edition_note", "nobody", "company", "speech_synthesis", "no_title", "front_cover", "back_cover",
        "episode", "season", "bonus_episode", "first_episode")),
    # names of people and what programs write in their place (services/person_names.py)
    "given_names": Spec("given_names.json", None, "lower", "groups", ("names", "surnames", "words")),
    "author_words": Spec("author_words.json", None, "lower", "groups",
                         ("placeholders", "logins", "collectives", "degrees", "honorifics", "articles", "function_words")),
    "junk_titles": Spec("junk_titles.json", None, "lower"),
    # the names of languages in file names and the common words of a text (services/language.py)
    "languages": Spec("languages.json", None, "lower", "languages"),
    # "Book Two", "część druga" in the names of books (services/dump_book_frames.py)
    "number_words": Spec("number_words.json", None, "lower", "numbers"),
}
OVERLAY_KEYS = tuple(dict.fromkeys(s.overlay for s in SPECS.values() if s.overlay))
SOURCE_KEYS = ("groups", "patterns", "sites", "editions")
EDITION_KEYS = ("collection", "behind")
NON_PUBLISHER_KEYS = ("placeholders", "self_publishing", "shops")
ISBN_WORD_KEYS = ("adverts", "not_adverts", "ebook", "print", "sets", "volume_marks", "title_words",
                  "series_words")
PUBLISHER_FIELDS = {"name", "aliases", "parent", "country", "kinds", "adult", "source"}

_lock = threading.Lock()
_shipped: dict[str, object] = {}
_overlays: dict[str, tuple[str, ...]] = {}
_merged: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {}


# --- shipped files ------------------------------------------------------------------------------------------------

def _problem(spec: Spec, text: str) -> DataFileError:
    return DataFileError(f"app/data/{spec.file}: {text}")


def _norm(spec: Spec, value: str) -> str:
    value = " ".join(value.split())
    return value.lower() if spec.case == "lower" else value.upper() if spec.case == "upper" else value


def _strings(spec: Spec, items, where: str) -> tuple[str, ...]:
    if not isinstance(items, list):
        raise _problem(spec, f"'{where}' must be a list of texts")
    out: list[str] = []
    seen: set[str] = set()
    for i, item in enumerate(items):
        if not isinstance(item, str) or not item.strip():
            raise _problem(spec, f"'{where}' entry {i + 1} must be a non-empty text")
        if len(item) > MAX_ENTRY:
            raise _problem(spec, f"'{where}' entry {i + 1} is longer than {MAX_ENTRY} characters")
        value = _norm(spec, item)
        if value.casefold() in seen:
            raise _problem(spec, f"'{where}' lists {item!r} twice")
        seen.add(value.casefold())
        out.append(value)
    return tuple(out)


def _parse(spec: Spec, data) -> object:
    if not isinstance(data, dict):
        raise _problem(spec, "the file must hold one JSON object")
    if not isinstance(data.get("_about"), str) or not data["_about"].strip():
        raise _problem(spec, "'_about' (what the list is for and how to contribute) is missing")
    if spec.shape == "words":
        return _strings(spec, data.get("items"), "items")
    if spec.shape == "publishers":
        return _publishers(spec, data.get("publishers"))
    if spec.shape == "editions":
        return {key: frozenset(_strings(spec, data.get(key), key)) for key in EDITION_KEYS}
    if spec.shape == "magazines":
        return _magazines(spec, data)
    if spec.shape == "genres":
        from .genre_names import TableError, parse

        try:
            return parse(data.get("genres"))
        except TableError as exc:
            raise _problem(spec, str(exc)) from None
    if spec.shape == "isbn_words":
        return _isbn_words(spec, data)
    if spec.shape == "numbering":
        return _numbering(spec, data)
    if spec.shape == "magazine_words":
        return _magazine_words(spec, data)
    if spec.shape == "languages":
        return _languages(spec, data)
    if spec.shape == "numbers":
        return _number_words(spec, data)
    if spec.shape == "universes":
        from .universe_tags import ListError, parse

        try:
            return parse(data.get("universes"))
        except ListError as exc:
            raise _problem(spec, str(exc)) from None
    if spec.shape == "video":
        from .video_names import parse_words

        try:
            return parse_words(data)
        except ValueError as exc:
            raise _problem(spec, str(exc)) from None
    if spec.shape == "groups":
        unknown = sorted(set(data) - {"_about", *spec.groups})
        if unknown:
            raise _problem(spec, f"unknown group {unknown[0]!r}")
        for key in spec.groups:
            if not data.get(key):
                raise _problem(spec, f"'{key}' is missing")
        return {key: _strings(spec, data[key], key) for key in spec.groups}
    if spec.shape == "sections":
        out_words: list[str] = []
        for key in NON_PUBLISHER_KEYS:
            if key not in data:
                raise _problem(spec, f"'{key}' is missing")
            out_words.extend(_strings(spec, data[key], key))
        return _unique_keys(spec, out_words)
    out: dict[str, object] = {}
    for key in SOURCE_KEYS:
        if key not in data:
            raise _problem(spec, f"'{key}' is missing")
    out["groups"] = _strings(spec, data["groups"], "groups")
    out["sites"] = _strings(spec, data["sites"], "sites")
    out["editions"] = _strings(spec, data["editions"], "editions")
    patterns = []
    if not isinstance(data["patterns"], list):
        raise _problem(spec, "'patterns' must be a list of {regex, meaning}")
    for i, entry in enumerate(data["patterns"]):
        if not isinstance(entry, dict) or not isinstance(entry.get("regex"), str) \
                or not isinstance(entry.get("meaning"), str) or not entry["meaning"].strip():
            raise _problem(spec, f"'patterns' entry {i + 1} needs a 'regex' and a 'meaning'")
        try:
            patterns.append(re.compile(entry["regex"]))
        except re.error as exc:
            raise _problem(spec, f"'patterns' entry {i + 1}: not a valid regular expression ({exc})") from None
    out["patterns"] = tuple(patterns)
    return out


@dataclass(frozen=True)
class MagazineTable:
    titles: tuple[tuple[str, bool], ...]  # (title, "specials": every name that begins with it is a magazine)
    codes: dict[str, str]  # a short code in a file name (lower case) -> the title
    publishers: tuple[str, ...]


def _magazines(spec: Spec, data: dict) -> MagazineTable:
    """The periodicals: titles ({"title", "specials"}), codes that name one of them, publishers."""
    items = data.get("titles")
    if not isinstance(items, list) or not items:
        raise _problem(spec, "'titles' must be a list of titles ({\"title\": ...})")
    for i, item in enumerate(items):
        if not isinstance(item, dict) or set(item) - {"title", "specials"} \
                or not isinstance(item.get("specials", False), bool):
            raise _problem(spec, f"'titles' entry {i + 1} needs a 'title' and may have 'specials' (true or false)")
    names = _strings(spec, [item.get("title") for item in items], "titles")
    codes = data.get("codes")
    if not isinstance(codes, dict):
        raise _problem(spec, "'codes' must be an object (code: title)")
    for code, title in codes.items():
        if not re.fullmatch(r"[a-z]{2,4}", code) or title not in names:
            raise _problem(spec, f"code {code!r} must be 2 to 4 lower-case letters and name one of the titles")
    return MagazineTable(tuple((n, bool(item.get("specials"))) for n, item in zip(names, items)), dict(codes),
                         _strings(spec, data.get("publishers"), "publishers"))


def _isbn_words(spec: Spec, data: dict) -> dict:
    """The phrases around an ISBN: ``signs`` (kind of sign -> its phrases) and the plain lists of ``ISBN_WORD_KEYS``."""
    signs = data.get("signs")
    if not isinstance(signs, dict) or not signs:
        raise _problem(spec, "'signs' must be an object (kind of sign: its phrases)")
    out: dict = {"signs": {kind: _strings(spec, items, f"signs.{kind}") for kind, items in signs.items()}}
    for key in ISBN_WORD_KEYS:
        out[key] = _strings(spec, data.get(key), key)
    return out


@dataclass(frozen=True)
class NumberingTable:
    volume: tuple[str, ...]
    chapter: tuple[str, ...]
    ordinary: tuple[tuple[str, tuple[str, ...]], ...]  # (word, the places where it counts: WORD_PLACES)
    ordinal: tuple[str, ...]
    total: tuple[str, ...]
    # the signs after a number, after a number with an ordinal sign before it, before a number
    volume_counters: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
    chapter_counters: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]


WORD_PLACES = ("dash", "short", "range")


def _numbering(spec: Spec, data: dict) -> NumberingTable:
    """The volume and chapter words per language, the ordinary words with the places where they count, the counters."""
    words: dict[str, tuple[str, ...]] = {}
    for key in ("volume", "chapter"):
        if not isinstance(data.get(key), dict) or not data[key]:
            raise _problem(spec, f"'{key}' must be an object (language: words)")
        for lang in data[key]:
            if not re.fullmatch(r"[a-z]{2}", lang):
                raise _problem(spec, f"'{key}': {lang!r} is no two-letter language code")
        words[key] = _strings(spec, [w for lang in data[key] for w in _strings(spec, data[key][lang], f"{key}.{lang}")],
                              key)
    ordinary = data.get("ordinary")
    if not isinstance(ordinary, dict):
        raise _problem(spec, "'ordinary' must be an object (word: places)")
    for word, places in ordinary.items():
        if word not in words["volume"] + words["chapter"]:
            raise _problem(spec, f"'ordinary': {word!r} is no volume or chapter word")
        if not places or set(_strings(spec, places, f"ordinary.{word}")) - set(WORD_PLACES):
            raise _problem(spec, f"'ordinary': the places of {word!r} must be some of {', '.join(WORD_PLACES)}")
    counters = data.get("counters")
    if not isinstance(counters, dict):
        raise _problem(spec, "'counters' must be an object")

    def signs(table, key: str, where: str) -> tuple[str, ...]:
        found = _strings(spec, table.get(key) if isinstance(table, dict) else None, where)
        if any(len(sign) != 1 or sign.isascii() for sign in found):
            raise _problem(spec, f"'{where}' must list single signs")
        return found

    def triple(kind: str):
        return tuple(signs(counters.get(kind), key, f"counters.{kind}.{key}")
                     for key in ("after", "after_ordinal", "before"))

    return NumberingTable(words["volume"], words["chapter"],
                          tuple((w, tuple(p)) for w, p in ordinary.items()), signs(counters, "ordinal", "counters.ordinal"),
                          signs(counters, "total", "counters.total"), triple("volume"), triple("chapter"))


@dataclass(frozen=True, eq=False)
class MagazineWords:
    """The words of every language together, as written in the file (``magazines`` folds them)."""
    months: dict[str, int]  # a form of a month's name -> 1 to 12
    seasons: tuple[str, ...]
    numbers: tuple[str, ...]  # before an issue number
    weekdays: tuple[str, ...]
    specials: tuple[str, ...]  # phrases that make a special anywhere in a name
    extras: tuple[str, ...]  # phrases that do so straight after the title or as the last words
    magazine: tuple[str, ...]  # what a magazine calls itself, also after a title known without it
    periodical: tuple[str, ...]  # the other last words of a periodical's title


def _magazine_words(spec: Spec, data: dict) -> MagazineWords:
    """The words of cover dates and issue numbers, one block per language. Checked: the fields, twelve months, one word
    per month whatever the language."""
    languages = data.get("languages")
    if not isinstance(languages, dict) or not languages:
        raise _problem(spec, "'languages' must be an object (language code: its words)")
    months: dict[str, int] = {}
    words: dict[str, dict[str, None]] = {k: {} for k in ("seasons", "numbers", "weekdays", "magazine", "periodical")}
    phrases: dict[str, dict[str, None]] = {k: {} for k in ("specials", "extras")}
    for code, block in languages.items():
        if not re.fullmatch(r"[a-z]{2}", code) or not isinstance(block, dict) \
                or set(block) - {"months", *words, *phrases}:
            raise _problem(spec, f"language {code!r} needs a two-letter code and only the fields that '_about' explains")
        names = block.get("months")
        if not isinstance(names, list) or len(names) != 12 or not all(isinstance(n, str) and n.split() for n in names):
            raise _problem(spec, f"{code}: 'months' must be twelve texts, January to December")
        for number, forms in enumerate(names, 1):
            for form in forms.lower().split():
                if months.setdefault(form, number) != number:
                    raise _problem(spec, f"{code}: {form!r} is already month {months[form]}")
        for key, out in words.items():
            text = block.get(key, "")
            if not isinstance(text, str):
                raise _problem(spec, f"{code}: '{key}' must be one text of words")
            out.update(dict.fromkeys(text.lower().split()))
        for key, out in phrases.items():
            out.update(dict.fromkeys(_strings(spec, block.get(key, []), f"{code}.{key}")))
    return MagazineWords(months, **{k: tuple(v) for k, v in (words | phrases).items()})


@dataclass(frozen=True)
class LanguageWords:
    """languages.json (what each part is for: its _about). A dict of words gives the language each is listed for."""
    names: dict[str, str]
    in_brackets: frozenset[str]
    own_words: dict[str, str]
    in_titles: dict[str, str]
    before: frozenset[str]
    after: frozenset[str]
    media: frozenset[str]
    characters: dict[str, str]
    common: dict[str, frozenset[str]]  # language -> its words
    publishers: dict[str, str]
    publisher_words: dict[str, str]
    countries: dict[str, str]
    isbn_groups: dict[str, str]
    isbn_guess: dict[str, str]


def _languages(spec: Spec, data: dict) -> LanguageWords:
    """The words of languages.json; no word of one part is listed for two languages."""
    def table(key: str) -> dict[str, tuple[str, ...]]:
        value = data.get(key)
        if not isinstance(value, dict) or not value or not all(re.fullmatch(r"[a-z]{2}", code) for code in value):
            raise _problem(spec, f"'{key}' must be an object (a two-letter language code: a list of words)")
        return {code: _strings(spec, words, f"{key}.{code}") for code, words in value.items()}

    def by_word(key: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for code, words in table(key).items():
            for word in words:
                if word in out:
                    raise _problem(spec, f"'{key}': {word!r} is listed for {out[word]!r} and {code!r}")
                out[word] = code
        return out

    words = {key: by_word(key) for key in ("names", "own_words", "in_titles", "characters", "publishers",
                                           "publisher_words", "countries", "isbn_groups", "isbn_guess")}
    lists = {key: frozenset(_strings(spec, data.get(key), key)) for key in ("in_brackets", "before", "after", "media")}
    if unknown := sorted(lists["in_brackets"] - set(words["names"])):
        raise _problem(spec, f"'in_brackets': {unknown[0]!r} is not one of the 'names'")
    by_word("common")
    return LanguageWords(common={code: frozenset(ws) for code, ws in table("common").items()}, **words, **lists)


@dataclass(frozen=True)
class NumberWords:
    units: tuple[str, ...]  # "book", "tom": a number word counts next to one of them only
    numbers: dict[str, int]  # "two", "druga" -> 2


def _number_words(spec: Spec, data: dict) -> NumberWords:
    """The words of a volume's number: one meaning per word."""
    units = _strings(spec, data.get("units"), "units")
    table = data.get("numbers")
    if not isinstance(table, dict) or not table or not all(n.isdecimal() and int(n) for n in table):
        raise _problem(spec, "'numbers' must be an object (number: its words)")
    numbers: dict[str, int] = {}
    for number, words in table.items():
        for word in _strings(spec, words, f"numbers.{number}"):
            if word in numbers or word in units:
                raise _problem(spec, f"'numbers.{number}': {word!r} has another meaning already")
            numbers[word] = int(number)
    return NumberWords(units, numbers)


def _unique_keys(spec: Spec, values) -> tuple[str, ...]:
    """Entries that are one name for the publisher lists (case, diacritics, punctuation, legal form) only once."""
    from .publisher_list import publisher_key

    seen: dict[str, str] = {}
    for value in values:
        key = publisher_key(value)
        if key in seen:
            raise _problem(spec, f"{value!r} is the same name as {seen[key]!r}")
        seen[key] = value
    return tuple(values)


def _publishers(spec: Spec, items) -> tuple:
    """The publisher list: one object per publisher (see the file's _about). Checked: the fields and their types, no
    spelling (name or alias, compared as ``publisher_list.publisher_key``) that belongs to two publishers or twice to
    one, every parent a publisher of the list and no circle of parents."""
    from .publisher_list import KINDS, Entry, publisher_key

    if not isinstance(items, list) or not items:
        raise _problem(spec, "'publishers' must be a list of publishers ({\"name\": ..., \"aliases\": [...]})")
    entries: list[Entry] = []
    owner: dict[str, str] = {}  # key of a spelling -> the publisher it belongs to
    for i, item in enumerate(items):
        where = f"publisher {i + 1}"
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise _problem(spec, f"{where} needs a 'name'")
        name = " ".join(item["name"].split())
        where = f"publisher {name!r}"
        unknown = set(item) - PUBLISHER_FIELDS
        if unknown:
            raise _problem(spec, f"{where}: unknown field {sorted(unknown)[0]!r}")
        if len(name) > MAX_ENTRY:
            raise _problem(spec, f"{where}: the name is longer than {MAX_ENTRY} characters")
        aliases = _strings(spec, item.get("aliases", []), f"{name}.aliases")
        parent = item.get("parent")
        if parent is not None and (not isinstance(parent, str) or not parent.strip()):
            raise _problem(spec, f"{where}: 'parent' must be a publisher's name")
        country = item.get("country")
        if country is not None and (not isinstance(country, str) or not re.fullmatch(r"[A-Z]{2}", country)):
            raise _problem(spec, f"{where}: 'country' must be a two-letter code in capitals (ISO 3166-1, e.g. US)")
        kinds = item.get("kinds", [])
        if not isinstance(kinds, list) or not all(k in KINDS for k in kinds) or len(set(kinds)) != len(kinds):
            raise _problem(spec, f"{where}: 'kinds' must list some of {', '.join(KINDS)}")
        adult = item.get("adult", False)
        if not isinstance(adult, bool):
            raise _problem(spec, f"{where}: 'adult' must be true or false")
        source = item.get("source")  # the public page that confirms the entry: every entry has one
        if not isinstance(source, str) or not re.match(r"https://\S+$", source):
            raise _problem(spec, f"{where}: 'source' (an https:// page that confirms it) is missing")
        for spelling in (name, *aliases):
            key = publisher_key(spelling)
            if not key:
                raise _problem(spec, f"{where}: {spelling!r} has no letter or digit")
            if key in owner:
                other = owner[key]
                raise _problem(spec, f"{where}: {spelling!r} is already "
                               + ("listed for it" if other == name else f"a spelling of {other!r}"))
            owner[key] = name
        entries.append(Entry(name, aliases, " ".join(parent.split()) if parent else None, country, tuple(kinds),
                             adult, source))
    names = {publisher_key(e.name): e for e in entries}
    for e in entries:
        if e.parent is None:
            continue
        seen = {publisher_key(e.name)}
        parent = names.get(publisher_key(e.parent))
        if parent is None or parent.name != e.parent:
            raise _problem(spec, f"publisher {e.name!r}: the parent {e.parent!r} is not a publisher's name in the list")
        while parent is not None:
            if publisher_key(parent.name) in seen:
                raise _problem(spec, f"publisher {e.name!r}: its parents go round in a circle")
            seen.add(publisher_key(parent.name))
            parent = names.get(publisher_key(parent.parent)) if parent.parent else None
    return tuple(entries)


def load(name: str, directory: Path | None = None) -> object:
    """One data file, read and checked (no cache): a tuple of strings, the publishers (``publisher_list.Entry``) or the
    source table."""
    spec = SPECS[name]
    path = (directory or DATA_DIR) / spec.file
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise _problem(spec, "the file is missing") from None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise _problem(spec, f"not readable JSON ({exc})") from None
    return _parse(spec, data)


def load_all(directory: Path | None = None) -> None:
    """Reads and checks every data file once (start). DataFileError names the first broken one."""
    loaded = {name: load(name, directory) for name in SPECS}
    with _lock:
        _shipped.clear()
        _shipped.update(loaded)
        _overlays.clear()
        _merged.clear()


def shipped(name: str):
    if name not in _shipped:
        value = load(name)
        with _lock:
            _shipped[name] = value
    return _shipped[name]


# --- overlays ------------------------------------------------------------------------------------------------------

def invalidate() -> None:
    """The overlays are read again at their next use (a settings save, a restore, tests)."""
    with _lock:
        _overlays.clear()
        _merged.clear()


def _overlay(name: str) -> tuple[tuple[str, ...], bool]:
    """(the overlay, whether it was read): no database yet (code run before the app's start, a migration before
    the settings table) gives an empty overlay that is asked again next time."""
    key = SPECS[name].overlay
    if key is None:
        return (), True
    hit = _overlays.get(key)
    if hit is not None:
        return hit, True
    from ..settings_store import read

    try:
        raw = read(key)
    except Exception:  # noqa: BLE001 - no usable database: the shipped list alone, read again at the next use
        log.debug("overlay %s not readable now", key, exc_info=True)
        return (), False
    try:
        value = tuple(clean_overlay(key, raw))
    except ValueError:
        log.warning("Setting %s has an unusable value: only the shipped list is used (Admin -> Settings)", key)
        value = ()
    with _lock:
        _overlays[key] = value
    return value, True


def overlay(name: str) -> tuple[str, ...]:
    """The install's additions to the list ``name`` (memory; read from the settings at the first use)."""
    return _overlay(name)[0]


def _merge(name: str) -> tuple[tuple[str, ...], frozenset[str]]:
    hit = _merged.get(name)
    if hit is not None:
        return hit
    spec = SPECS[name]
    extra, read_ok = _overlay(name)
    out: list[str] = []
    seen: set[str] = set()
    for value in (*shipped(name), *(_norm(spec, v) for v in extra)):
        if value.casefold() not in seen:
            seen.add(value.casefold())
            out.append(value)
    hit = (tuple(out), frozenset(out))
    if read_ok:
        with _lock:
            _merged[name] = hit
    return hit


def merged(name: str) -> tuple[str, ...]:
    """Shipped entries, then the overlay's new ones (case-insensitive duplicates dropped)."""
    return _merge(name)[0]


def merged_set(name: str) -> frozenset[str]:
    return _merge(name)[1]


def clean_overlay(key: str, value) -> list[str]:
    """An overlay as stored: a list of one-line texts (a newline-separated text is split), trimmed, empty lines and
    case-insensitive repeats dropped. ValueError with a message for the admin panel on a bad value."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        raise ValueError(f"{key}: a list of texts is required")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{key}: a list of texts is required")
        item = " ".join(item.split())
        if not item:
            continue
        if len(item) > MAX_ENTRY:
            raise ValueError(f"{key}: an entry is longer than {MAX_ENTRY} characters")
        if key == "extra_publisher_aliases":
            aliases_line(item)  # "Name: alias, alias" or ValueError
        if key in ("extra_publisher_aliases", "extra_non_publishers"):
            from .publisher_list import publisher_key

            if not publisher_key(item.partition(":")[0] if key == "extra_publisher_aliases" else item):
                raise ValueError(f"{key}: an entry has no letter or digit")
        if item.casefold() not in seen:
            seen.add(item.casefold())
            out.append(item)
    if len(out) > MAX_OVERLAY:
        raise ValueError(f"{key}: at most {MAX_OVERLAY} entries")
    return out


# --- the structured lists ------------------------------------------------------------------------------------------

def aliases_line(line: str) -> tuple[str, list[str]]:
    """An overlay line of publisher aliases: "Name to use: other spelling, other spelling"."""
    name, sep, rest = line.partition(":")
    aliases = [a.strip() for a in rest.split(",") if a.strip()]
    if not sep or not name.strip() or not aliases:
        raise ValueError(
            "extra_publisher_aliases: write each line as “Name to use: other spelling, other spelling”")
    return name.strip(), aliases


def publisher_aliases() -> dict[str, tuple[str, ...]]:
    """Name to use -> its other spellings, in effect on this install: the shipped list with the overlay's lines
    (``publisher_list`` resolves names with it; imprints are publishers of their own, see ``publisher_list``)."""
    from .publisher_list import table

    out: dict[str, tuple[str, ...]] = {}
    for entry in table().entries.values():
        out[entry.name] = tuple(s for s in entry.spellings if s != entry.name)
    return out


@dataclass(frozen=True)
class SourceTags:
    words: tuple[str, ...]  # groups, sites and overlay entries, folded (lower case)
    patterns: tuple[re.Pattern, ...]
    sites: tuple[str, ...]
    editions: frozenset[str]

    def is_edition(self, text: str) -> bool:
        return _fold_words(text) in self.editions

    def is_source(self, text: str) -> bool:
        """A parenthesised part that names where the file came from (a group, a site, a quality marker), and is
        no edition or content information."""
        text = (text or "").strip()
        if not text or self.is_edition(text):
            return False
        if any(p.search(text) for p in self.patterns):
            return True
        folded = f" {_fold_words(text)} "
        return any(f" {w} " in folded for w in self.words)


def _fold_words(text: str) -> str:
    """Lower case words joined by one space ("Zone-Empire" -> "zone empire", "GetComics.INFO" -> "getcomics info")."""
    return " ".join(w for w in re.split(r"[^0-9a-z]+", (text or "").casefold()) if w)


_source_cache: tuple[tuple, SourceTags] | None = None


def source_tags() -> SourceTags:
    """The source-tag table in effect (shipped + overlay), rebuilt when the overlay changed."""
    global _source_cache
    extra = overlay("source_tags")
    if _source_cache is not None and _source_cache[0] == extra:
        return _source_cache[1]
    table = shipped("source_tags")
    words = tuple(dict.fromkeys(w for w in (_fold_words(x) for x in (*table["groups"], *table["sites"], *extra)) if w))
    value = SourceTags(words, table["patterns"], tuple(s.casefold() for s in table["sites"]),
                       frozenset(_fold_words(e) for e in table["editions"]))
    _source_cache = (extra, value)
    return value
