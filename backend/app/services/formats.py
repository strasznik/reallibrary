"""Decides whether a file is a single issue, one-shot, annual, TPB, omnibus or manga volume.

Signals, strongest first: ComicInfo <Format>, explicit words in the file name
(omnibus/TPB/HC/one-shot), a name that says "chapter" (a single issue whatever its length), ComicVine (one-issue
volumes), then page count.
In a manga library a collected book is a tankobon volume ("manga"), not a TPB.
"""

import re
from pathlib import Path

from ..models import FMT_ANNUAL, FMT_ISSUE, FMT_MANGA, FMT_OMNIBUS, FMT_ONE_SHOT, FMT_STORY_ARC, FMT_TPB

OMNIBUS_MIN_PAGES = 450
COLLECTED_MIN_PAGES = 90
# a "v03" this long is a collected volume; anything shorter numbered as an issue is a single issue
VOLUME_MIN_PAGES = COLLECTED_MIN_PAGES * 0.66

SINGLE = "single"
COLLECTED = "collected"
_CLASS = {FMT_ISSUE: SINGLE, FMT_ONE_SHOT: SINGLE, FMT_ANNUAL: SINGLE, FMT_TPB: COLLECTED, FMT_OMNIBUS: COLLECTED, FMT_STORY_ARC: COLLECTED,
          FMT_MANGA: COLLECTED}

# "Story Arc", "story-arc", "StoryArc", "story_arc" in the name of a CBZ/CBR: the only way a file
# becomes a story arc on its own; page count, ComicInfo.xml, ComicVine and the AI never make one
_STORY_ARC_WORDS = re.compile(r"(?<![a-z])story[\s_-]*arcs?(?![a-z])", re.I)
STORY_ARC_EXTS = (".cbz", ".cbr")


def is_story_arc_name(name: str | Path | None) -> bool:
    """A .cbz or .cbr whose file name says "story arc"."""
    if not name:
        return False
    path = Path(str(name))
    return path.suffix.lower() in STORY_ARC_EXTS and bool(_STORY_ARC_WORDS.search(path.stem))


def format_class(fmt: str | None) -> str | None:
    """"single" (issue, one-shot, annual), "collected" (TPB, omnibus, manga volume) or None (book, artbook, unknown)."""
    return _CLASS.get(fmt or "")


def name_format(file_name: str | None) -> str | None:
    """0.70: the format a file's own name states ("Omnibus", "TPB", "HC", "One-Shot"; ``parse_filename``'s hint), or
    None. The user's word on the file: a series' other volumes never turn it into another format."""
    if not file_name:
        return None
    from .filename_parser import parse_filename

    return parse_filename(Path(str(file_name)).name).format_hint


def collection_line(file_name: str | None) -> bool:
    """The name holds a line of thick paperbacks ("Example Epic Collection", ``app/data/collection_lines.json``) and
    does not say "Omnibus": such a book is a TPB however many pages it has."""
    from .data_lists import merged

    words = " ".join(re.sub(r"[\W_]+", " ", Path(str(file_name or "")).stem.lower()).split())
    return "omnibus" not in words and any(f" {line} " in f" {words} " for line in merged("collection_lines"))


NAME_DECIDES = (None, "", "unknown", FMT_TPB)  # stored formats a name saying "Omnibus" wins over (``own_format``)


def own_format(fmt: str | None, file_name: str | None) -> str | None:
    """0.70 ("the omnibus is another format, not a better version of the TPB"): the format a file is compared
    by: ``fmt``, except that a name saying "Omnibus" is an omnibus whatever a page count, a "TPB" in ComicInfo.xml or
    a series lead made of it (a TPB, unknown or no format)."""
    if fmt in NAME_DECIDES and name_format(file_name) == FMT_OMNIBUS:
        return FMT_OMNIBUS
    return fmt


def evident_class(fmt: str | None, *, page_count: int, number_kind: str, filename_hint: str | None) -> str | None:
    """Whether the file's own evidence already says single issue or collected edition, as detect_format read
    it: a format word in the name, a collected format (detect_format never falls back to one: ComicInfo, the
    name, ComicVine or the page count said so), a file named as a chapter, or an issue-numbered file too short to
    collect anything ("X 001 (2001)", 22 pages). None: only the fallback decided (a 70-page "X 003", a "v02" of a few
    pages, an unread file), so a series' other volumes may decide."""
    if filename_hint:
        return format_class(filename_hint)
    cls = format_class(fmt)
    if cls == COLLECTED:
        return cls
    if cls == SINGLE and (number_kind == "chapter" or number_kind != "vol" and 0 < page_count < VOLUME_MIN_PAGES):
        return cls
    return None


_ANNUAL_WORD = re.compile(r"(?<![\w-])annual(?![\w-])", re.I)


def _from_text(value: str | None) -> str | None:
    if not value:
        return None
    v = value.lower()
    if "omnibus" in v:
        return FMT_OMNIBUS
    if any(w in v for w in ("tpb", "trade", "hardcover", "hard cover", "graphic novel", "deluxe", "compendium", "collect")):
        return FMT_TPB
    if v.strip() in ("hc", "gn", "ogn", "tp"):
        return FMT_TPB
    if "one-shot" in v or "one shot" in v or "oneshot" in v:
        return FMT_ONE_SHOT
    if _ANNUAL_WORD.search(v):  # 1.7: ComicInfo <Format>Annual, a ComicVine volume "X Annual" ("Annuals": a collection)
        return FMT_ANNUAL
    if v.strip() in ("series", "issue", "single issue", "comic"):
        return FMT_ISSUE
    return None


def detect_format(
    *,
    page_count: int,
    filename_hint: str | None,
    comicinfo_format: str | None,
    number: str | None,
    number_kind: str,
    cv_volume_issue_count: int | None = None,
    cv_volume_name: str | None = None,
    manga: bool = False,
    line: bool = False,
    pack: bool = False,
) -> str:
    """``line``: the name holds a line of thick paperbacks (``collection_line``). ``pack``: the file holds a range of
    numbers ("v01-03", ``Comic.number_last``)."""
    fmt = _detect(page_count=page_count, filename_hint=filename_hint, comicinfo_format=comicinfo_format,
                  number=number, number_kind=number_kind, cv_volume_issue_count=cv_volume_issue_count,
                  cv_volume_name=cv_volume_name, manga=manga, line=line, pack=pack)
    return manga_format(fmt, manga)


def manga_format(fmt: str | None, manga: bool) -> str | None:
    """A TPB in a manga library (or a sidecar/ComicInfo saying "TPB" for a manga) is a tankobon volume."""
    return FMT_MANGA if manga and fmt == FMT_TPB else fmt


def _detect(*, page_count: int, filename_hint: str | None, comicinfo_format: str | None, number: str | None,
            number_kind: str, cv_volume_issue_count: int | None, cv_volume_name: str | None, manga: bool,
            line: bool = False, pack: bool = False) -> str:
    if fmt := _from_text(comicinfo_format):
        # "Omnibus" in the name refines a generic "Trade Paper Back" from ComicInfo.xml
        if fmt == FMT_TPB and filename_hint == FMT_OMNIBUS:
            return FMT_OMNIBUS
        return fmt
    if line and filename_hint in (None, FMT_TPB) and page_count >= OMNIBUS_MIN_PAGES:
        return FMT_TPB
    if filename_hint:
        if filename_hint == "tpb" and page_count >= OMNIBUS_MIN_PAGES * (1 if manga else 1.5):
            # e.g. "Deluxe/Compendium" with 1000+ pages; a "Deluxe" manga this thick binds several of the volumes
            return FMT_OMNIBUS
        return filename_hint
    if fmt := _from_text(cv_volume_name):
        if fmt != FMT_ISSUE:
            return fmt
    if number_kind == "chapter":
        return FMT_ISSUE  # a chapter is one however long: a webtoon's has more than a hundred image slices
    if manga and pack and number_kind == "vol":
        return FMT_TPB  # "v01-03": the volumes 1 to 3 in one file, not an edition that binds them
    if page_count >= OMNIBUS_MIN_PAGES:
        return FMT_OMNIBUS
    if page_count >= COLLECTED_MIN_PAGES:
        return FMT_TPB
    if number_kind == "vol" and (manga or page_count >= VOLUME_MIN_PAGES):
        return FMT_TPB  # a manga "v01" is a tankobon volume
    if cv_volume_issue_count == 1:
        return FMT_ONE_SHOT
    if number is None and page_count > 0:
        return FMT_ONE_SHOT
    return FMT_ISSUE
