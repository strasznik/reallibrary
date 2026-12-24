"""The page texts the collected-issues reader saw, kept per comic (table ``contents_texts``).

Reading a book's pages with OCR costs seconds of disk and minutes of processor time; the rules that find the list in
the text (``collected_text``) keep getting better. With the texts kept, a better reader (a higher
``collected_text.VERSION``) goes over them again without opening a file.

Admin -> Updates counts the collected editions no reader of this version has looked at (``unread``) and its job
``contents_reread`` reads them (``read_again``): the kept texts first, the file only when they are not enough. A list a
user made or corrected is never touched, and neither is one from ComicVine or the AI."""

import json
import logging
import zlib
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import COLLECTED_FORMATS, Comic, ContentsText, Library, utcnow
from . import collected_text, fan_made, page_contents
from .collected import PAGES, find_in_file, langs_for, own_name, ranges_to_json
from .collected_text import CERTAIN, SENTENCE, Reading

log = logging.getLogger(__name__)

CUT = (400, SENTENCE)  # characters of the passage kept with a list, by the versions before 1.12 and since: more is lost
LONGEST_PAGE = 6000  # characters kept of one page; no page of print in a comic has more to say here
PRINTED = ("ocr", "pdf_text")  # the sources of a list read from the text of the pages
READ_FROM_FILE = (*PRINTED, PAGES)  # ... or made by this reader at all


def keep(db: Session, comic: Comic, texts: list[str], *, whole: bool = True) -> None:
    """Stores what was read of ``comic`` and that this reader has seen it. ``whole``: the pages of the file, not only
    the passage an older version kept."""
    data = zlib.compress(json.dumps([t[:LONGEST_PAGE] for t in texts if t.strip()], ensure_ascii=False).encode(), 6)
    row = db.get(ContentsText, comic.id)
    if row is None:
        row = ContentsText(comic_id=comic.id)
        db.add(row)
    row.data, row.whole, row.reader, row.read_at = data, whole, collected_text.VERSION, utcnow()


def kept(row: ContentsText | None) -> list[str]:
    try:
        return json.loads(zlib.decompress(row.data)) if row is not None and row.data else []
    except (ValueError, zlib.error):
        return []


def _unread_where():
    seen = select(ContentsText.comic_id).where(ContentsText.reader >= collected_text.VERSION)
    return (
        Comic.missing.is_(False), Comic.trashed.is_(False), Comic.format.in_(COLLECTED_FORMATS),
        or_(Comic.collected_status == "failed",
            (Comic.collected_status == "found") & Comic.collected_source.in_(READ_FROM_FILE)),
        Comic.error.is_(None), Comic.read_stamp.is_(None), Comic.id.not_in(seen),
        Comic.library_id.not_in(select(Library.id).where(or_(Library.enabled.is_(False), Library.is_dump.is_(True)))),
        func.instr(func.coalesce(Comic.locked_fields_json, ""), '"collected"') == 0)


def unread(db: Session) -> list[int]:
    """Collected editions in the libraries, without a list or with one an older reader made, in the order of their
    folders (the disk reads one folder after another)."""
    return list(db.scalars(select(Comic.id).where(*_unread_where()).order_by(Comic.path)))


def with_text(db: Session, ids: list[int]) -> set[int]:
    """Those of ``ids`` with a text to read before their file: kept pages, or the passage of the present list."""
    out: set[int] = set()
    for start in range(0, len(ids), 900):
        part = ids[start: start + 900]
        out.update(db.scalars(select(Comic.id).outerjoin(ContentsText, ContentsText.comic_id == Comic.id).where(
            Comic.id.in_(part), or_(ContentsText.data.is_not(None),
                                    Comic.collected_source.in_(PRINTED) & (func.coalesce(Comic.collected_raw, "") != "")))))
    return out


def best(texts: list[str], own: str) -> Reading:
    return max((collected_text.read(t, own) for t in texts), key=lambda r: r.rank, default=Reading())


def _is_cut(text: str) -> bool:
    return any(full - 5 <= len(text) <= full for full in CUT)


class Outcome:
    """What ``read_again`` found: the list (or none), its source, the texts to keep and whether they are the file's."""

    def __init__(self, reading: Reading, source: str | None, texts: list[str], whole: bool):
        self.reading, self.source, self.texts, self.whole = reading, source, texts, whole


def read_again(comic: Comic, row: ContentsText | None, page_names: list[str], settings: dict, *,
               open_file: bool = True) -> Outcome | None:
    """The list of ``comic`` by this reader. The file is opened only when neither the kept pages nor the passage of its
    present list give a certain one (kept pages of the whole file are never read from the disk twice), or when that
    passage was cut: the end of a long list is only in the file. ``open_file`` False: None then, the caller comes back
    for it."""
    own = own_name(comic)
    texts = kept(row)
    printed = comic.collected_source if comic.collected_source in PRINTED else "ocr"
    whole = row is not None and bool(row.whole) and bool(texts)
    known, cut = best(texts, own), False
    if comic.collected_source in PRINTED and comic.collected_raw and not (whole and known.ranges):
        known = best([*texts, comic.collected_raw], own)
    if not whole:
        cut = any(_is_cut(t) for t in (*texts, comic.collected_raw or ""))
    named = page_contents.from_names(page_names, own)
    if named and (known.score < CERTAIN or fan_made.named(own)):
        return Outcome(Reading(named, page_contents.sentence(named), CERTAIN), PAGES, texts, whole)
    if known.score >= CERTAIN and not cut or whole:
        return Outcome(known, printed, texts or [comic.collected_raw or ""], whole)
    if not open_file:
        return None
    seen: list[str] = []
    ranges, sentence, source = find_in_file(Path(comic.path), page_names, comic.page_count,
                                            langs_for(comic, settings["ocr_langs"]), bool(settings["ocr_enabled"]), seen,
                                            own=own)
    fresh = collected_text.read(sentence, own) if ranges else Reading()
    if ranges and (fresh.score >= known.score or not known.ranges or cut and len(ranges) >= len(known.ranges)):
        return Outcome(Reading(ranges, sentence, fresh.score), source, seen, True)
    return Outcome(known, printed, seen or texts or [comic.collected_raw or ""], bool(seen))


def store(db: Session, comic: Comic, found: Outcome) -> str | None:
    """Writes the outcome: "new" (the comic had no list), "better" (another one), "none" (a list this reader sees was no
    list is taken away), or None when nothing changed."""
    keep(db, comic, found.texts, whole=found.whole)
    had = json.loads(comic.collected_json or "[]") if comic.collected_status == "found" else []
    now = ranges_to_json(found.reading.ranges)
    if not now:
        if not had:
            return None
        comic.collected_status, comic.collected_json = "failed", "[]"
        comic.collected_raw = comic.collected_source = None
        return "none"
    if now == had:
        return None
    comic.collected_status, comic.collected_json = "found", json.dumps(now, ensure_ascii=False)
    comic.collected_raw, comic.collected_source = found.reading.sentence, found.source
    return "better" if had else "new"
