"""0.53 ("tag cleanup"): names that are no tags, kept out at import, and slugs that name a known character.

A library can collect many user tags (kind "tag"), most of them kebab slugs the app itself made from series
names (``filename_parser.default_tags``: "Wedrowiec 01 - Noc w miescie (Polish comic ebook)" gave
"wedrowiec-01-noc-w-miescie-polish-comic-ebook") and markers of other tools written into ComicInfo.xml
(<Tags>HYBRID, CVDBSKIP</Tags>, <Genre>CVDB12345</Genre>). ``junk_reason`` names what is no tag at all:

* ``marker``: a technical marker (CVDB<number>, CVDBSKIP, an all-capitals word such as HYBRID or NOADS, kind "tag"
  or "genre" only: "LGBTQ" as a ComicVine genre stays);
* ``numbered``: an issue or a scan written into the name (a zero-padded or 3+ digit number, a range, v02, a
  release date, "c2c", "ebook", a year next to other words; a bare number);
* ``collection``: a collected edition or a creator's run ("...-epic-collection", "daredevil-by-chip-zdarsky",
  "judge-dredd-the-complete-case-files", "...-facsimile-edition").

Automatic sources skip these (``library.set_tags`` without ``manual``, ``library.apply_default_tags``,
``filename_parser.default_tags``); the user's own edits never pass through here. ``proper_for_slug`` turns a slug
equal to a character, team or location the library knows ("iron-man") into that tag ("Iron Man") at import (also a
user tag or genre written properly, e.g. after the cleanup turned "transformers" into "Transformers"). "Tidy tags"
(services/universe_cleanup.py) uses the same rules on the tags already stored. ``generic_words`` (plain words that name
nothing alone) keep such a word from becoming a tag suggestion (services/autotag.py) or a one-word alias of the shared
universe list (a test); ``title_case`` spells a slug the user keeps as a tag.
"""

import re
import unicodedata

MARKER, NUMBERED, COLLECTION = "marker", "numbered", "collection"


def generic_words() -> frozenset[str]:
    """Plain words that name nothing by themselves (seen as slugs of series name parts):
    ``app/data/tag_stop_words.json`` + the install's ``extra_tag_stop_words``."""
    from .data_lists import merged_set

    return merged_set("tag_stop_words")


# characters named by a plain word: a title starting with it is rarely about them ("death-note", "blade-runner")
COMMON_NAMES = {"death", "blade", "storm", "shadow", "night", "dark", "ghost", "time", "life", "star", "stars", "sun",
                "moon", "fire", "ice", "doom", "wolf", "angel", "devil", "hope", "rage", "war", "dream", "sleep",
                "chaos", "order", "light", "power", "magic", "spirit", "hunter", "hunters", "bishop", "king", "queen",
                "wonder", "batman beyond"}
SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "vs"}


def title_case(name: str) -> str:
    """"usagi-yojimbo" -> "Usagi Yojimbo", "curse-of-the-spawn" -> "Curse of the Spawn"."""
    parts = [w for w in re.split(r"[-_\s]+", name.strip()) if w]
    return " ".join(w if i and w in SMALL else w[:1].upper() + w[1:] for i, w in enumerate(parts))


def known_markers() -> frozenset[str]:
    """Markers of other tools (``app/data/tag_markers.json`` + the install's ``extra_tag_markers``)."""
    from .data_lists import merged_set

    return merged_set("tag_markers")


_CVDB = re.compile(r"^CVDB\d*$", re.I)
_ALL_CAPS = re.compile(r"^[A-Z]{4,}$")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def scan_words() -> frozenset[str]:
    """Scan and release words that only a file name carries (``app/data/scan_words.json`` + the install's
    ``extra_scan_words``)."""
    from .data_lists import merged_set

    return merged_set("scan_words")


# a collected edition, a special printing or a creator's run: never what a story is about
COLLECTION_WORDS = {"collection", "collections", "complete", "omnibus", "omnibuses", "compendium", "masterworks",
                    "essential", "essentials", "archives", "treasury", "tpb", "hc", "vol", "volume", "volumes",
                    "deluxe", "edition", "epic", "facsimile", "anniversary", "sketchbook", "companion", "giant",
                    "exclusive", "annual", "annuals", "library", "visionaries", "reedycja", "wydanie", "tom"}
YEAR_MIN, YEAR_MAX = 1930, 2035


def words(text: str) -> list[str]:
    """Lower-case ASCII words of a name ("Spider-Man: Noir" -> ["spider", "man", "noir"]); diacritics dropped."""
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return [w for w in re.split(r"[^0-9a-z]+", ascii_text.lower()) if w]


def fold(text: str) -> str:
    """One key for spellings of one name: case, diacritics, spaces, hyphens and dots ignored ("Iron Man",
    "iron-man", "IronMan"; "Wiedźmin" == "wiedzmin")."""
    return "".join(words(text))


def is_slug(name: str) -> bool:
    """A kebab slug as ``filename_parser.tag_slug`` writes it ("iron-man", "transformers")."""
    return bool(SLUG.match(name or ""))


def _numbered(tokens: list[str]) -> bool:
    scan = scan_words()
    numbers = [t for t in tokens if t.isdecimal()]
    if numbers and len(numbers) == len(tokens):
        return True  # "001", "1776" alone is a number, not a subject
    for i, t in enumerate(tokens):
        if t in scan:
            return True
        if re.fullmatch(r"0\d+", t) or re.fullmatch(r"\d{5,}", t) or re.fullmatch(r"v\d+", t) \
                or re.fullmatch(r"\d+(?:p|pg|au)", t) or re.fullmatch(r"\d{3}", t):
            return True
        if t == "polish" and i + 1 < len(tokens) and tokens[i + 1] in ("comic", "comics", "ebook", "ebooks"):
            return True  # "...-polish-comic-ebook": a scan's release note
        if t == "no" and i + 1 < len(tokens) and tokens[i + 1].isdecimal():
            return True
        if re.fullmatch(r"\d{4}", t) and YEAR_MIN <= int(t) <= YEAR_MAX and len(tokens) > 1:
            return True  # "joker-2011", "judge-death-2025-mega-special"
        if re.fullmatch(r"[a-z]+\d{2,}", t) and t[:3] in {"feb", "jan", "mar", "apr", "may", "jun", "jul", "aug",
                                                        "sep", "oct", "nov", "dec"}:
            return True  # "nov1943"
    return len(numbers) >= 2  # "harley-quinn-23-36", "blade-0-5-wizard"


def _collection(tokens: list[str]) -> bool:
    if len(tokens) < 2:
        return False  # one word alone ("Sketchbook" as a series) is a name, not an edition of something
    if "by" in tokens[1:]:
        return True  # "daredevil-by-chip-zdarsky", "x-23-by-mariko-tamaki"
    if any(t in COLLECTION_WORDS for t in tokens):
        return True
    return "case" in tokens and "files" in tokens


def junk_reason(name: str, kind: str = "tag") -> str | None:
    """Why ``name`` is no tag (MARKER, NUMBERED, COLLECTION), or None. Only markers for kinds other than "tag"
    (ComicVine's characters, teams and arcs carry numbers and edition words in real names); the number and
    collection rules only for slugs and lower-case names (a name the user wrote with capitals is theirs)."""
    name = (name or "").strip()
    if not name:
        return None
    if _CVDB.match(name) or name.upper() in known_markers() and name.isupper():
        return MARKER
    if kind not in ("tag", "genre"):
        return None
    if kind == "tag" and _ALL_CAPS.match(name):
        return MARKER
    if kind != "tag" or not (is_slug(name) or name == name.lower()):
        return None
    tokens = words(name)
    if not tokens:
        return None
    if _numbered(tokens):
        return NUMBERED
    if _collection(tokens):
        return COLLECTION
    return None


PROPER_KINDS = ("character", "team", "location", "concept", "genre", "tag")


def proper_for_slug(db, name: str) -> tuple[str, str] | None:
    """(kind, name) of the tag of a proper spelling the slug ``name`` names ("iron-man" -> ("character", "Iron Man");
    "transformers" -> ("tag", "Transformers")), or None (not a slug, or nothing of that name). Characters, teams and
    locations first, then the most used. One query (no index: a few thousand short rows)."""
    if not is_slug(name):
        return None
    from sqlalchemy import func, select

    from ..models import Tag, comic_tags

    key = fold(name)
    if len(key) < 3:
        return None
    flat = func.lower(func.replace(func.replace(func.replace(func.replace(Tag.name, "-", ""), " ", ""), ".", ""),
                                   "'", ""))
    rows = db.execute(select(Tag.kind, Tag.name, func.count(comic_tags.c.comic_id))
                      .outerjoin(comic_tags, comic_tags.c.tag_id == Tag.id)
                      .where(Tag.kind.in_(PROPER_KINDS), flat == key).group_by(Tag.id)).all()
    # a proper spelling only: another slug ("iron-man" itself) is no target; a user tag or a genre counts when the
    # user (or the cleanup) wrote it properly ("Transformers", "What If")
    rows = [r for r in rows if fold(r[1]) == key and not is_slug(r[1]) and r[1] != r[1].lower()]
    if not rows:
        return None
    kind, proper, _ = max(rows, key=lambda r: (PROPER_KINDS[::-1].index(r[0]) > 2, r[2],
                                               PROPER_KINDS[::-1].index(r[0]), r[1]))
    return kind, proper
