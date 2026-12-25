"""Corrections of stored languages, and of the descriptions written in the wrong one (services/corrections.py), judged
from what the database and the full-text index keep: no file is opened, no page is read again.

``language``: one proposal per file whose language today's order of evidence (``language.decide``) reads differently: the
book's text (the full-text index has the words of EPUB and text PDF books, of any one format), its title, ISBN and
publisher where its metadata only says "English", the name it arrived with, its folders, the page texts of a collected
edition. A language that came from a word of the title ("Learn Japanese") gives way to the catalogue's, the other
formats' or none: a scan has files without a language read by OCR. A catalogue that says another language than OCR, the
AI or the metadata is only a hint (its record may be the original's), as is a comic's publisher; a record of another book
says nothing. A language the user set is never questioned.

``description_language``: a description the AI wrote in another language than the publication, for libraries that ask
for the publication's own ("Language of the descriptions"). Cleared, so that the normal filling writes it again; that
costs AI requests, so none is ticked."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..models import FMT_ATTACHMENT, FMT_BOOK, Comic, ContentsText, IsbnCache
from . import corrections, description_language, fulltext, language
from .contents_text import kept as page_texts
from .isbn_match import own_records
from .library import locked_fields

DECLARED = ("epub", "mobi", "fb2")  # ``language_source`` of what an e-book's metadata says
UNREAD = ("ocr", "ai", *DECLARED)  # answers a catalogue may doubt
SAMPLE = 10  # pieces of a book's text that are read (about 3,000 characters each), after its first fifth

OTHER = "Another format of the book is in this language"
CATALOGUE = "The book catalogue says this language"
TITLE_WORD = "The language came from a word of the title"
OTHER_LANGUAGE = "The AI wrote it in another language than the publication"
# why, and what ``language_source`` becomes
REASONS = {"The book's text is in this language": "epub_text", "The PDF's text is in this language": "pdf_text",
           "The pages of the book are in this language": "ocr", "The file name says the language": "filename",
           "The folder says the language": "folder", "The title is in this language": "title",
           "The ISBN is of a country with this language": "isbn_group", "The publisher prints in this language": "publisher",
           "The file's own data say this language": "comicinfo"}
SOURCES = REASONS | {OTHER: language.FORMAT, CATALOGUE: "isbn", TITLE_WORD: None}
_REASON = {source: reason for reason, source in REASONS.items()} | {f"{kind}_text": next(iter(REASONS)) for kind in DECLARED}
LABELS = ("filename", "folder")


def label(comic: Comic) -> str:
    number = f" #{comic.number}" if comic.number else ""
    title = f" - {comic.title}" if comic.title and comic.title != comic.series_name else ""
    return f"{comic.series_name or ''}{number}{title}".strip(" -") or comic.file_name


class _Texts:
    """The language of the books' text in the full-text index, a verdict per file and per book."""

    @fulltext.renews
    def __init__(self, formats: dict[int, int]):
        self.found: dict[int, str] = {}
        self.books: dict[int, str] = {}
        if not fulltext.db_path().exists():
            return
        conn = fulltext.connect()
        try:
            for comic_id, pieces in conn.execute(
                    "SELECT d.comic_id, (SELECT COUNT(*) FROM chunk_text c WHERE c.comic_id = d.comic_id) "
                    "FROM docs d WHERE d.status = 'ok'").fetchall():
                sample = conn.execute("SELECT body FROM chunk_text WHERE comic_id = ? ORDER BY id LIMIT ? OFFSET ?",
                                      (comic_id, SAMPLE, pieces // 5))
                if verdict := language.from_book_text(" ".join(body for body, in sample)):
                    self.found[comic_id] = verdict
        finally:
            conn.close()
        self.books = {formats.get(cid, cid): verdict for cid, verdict in self.found.items()}


def catalogue_records(db: Session, field: str) -> dict[str, list[dict]]:
    """ISBN -> its catalogue records that say ``field``."""
    out: dict[str, list[dict]] = {}
    for row in db.scalars(select(IsbnCache)):
        try:
            record = json.loads(row.payload)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get(field):
            out.setdefault(row.key.partition(":")[2], []).append(record)
    return out


def _said(comic: Comic, catalogue: dict[str, list[dict]]) -> str | None:
    """The language the records of the item's own book agree on (its ISBN may be another book's: ``isbn_match``)."""
    langs = {language.normalize(r["language"]) for r in own_records(comic, catalogue.get(comic.isbn or "", []))} - {None}
    return langs.pop() if len(langs) == 1 else None


def _read(db: Session, comic: Comic, texts: _Texts, pages: set[int],
          stored: language.Found | None = None) -> language.Found | None:
    """The language by today's rules. ``pages``: the comics whose page texts are kept; ``stored``: if this were the answer
    it has."""
    (now, source), book = stored or (comic.language, comic.language_source), comic.format == FMT_BOOK
    folders = ()
    try:
        folders = Path(comic.path).relative_to(comic.library.path).parts[:-1]
    except ValueError:
        pass
    seen = page_texts(db.get(ContentsText, comic.id)) if not book and comic.id in pages else []
    kind = source if source in DECLARED else "pdf" if comic.file_ext == ".pdf" else "epub"
    found = language.decide(
        declared=[now] if source in DECLARED else [], kind=kind, text=texts.found.get(comic.id),
        comicinfo=now if source == "comicinfo" else None,
        name=Path(comic.original_name or comic.file_name).stem, folders=folders, library=comic.library.name,
        pdf_text="\n".join(seen), title=comic.title if book else None, isbn=comic.isbn,
        publisher=comic.publisher_name, earlier=[(now, source)])
    if found and found[1] == "pdf_text" and seen:
        return found[0], "ocr"
    return found


def _judge(db: Session, comic: Comic, texts: _Texts, pages: set[int],
           catalogue: dict[str, list[dict]]) -> tuple[str | None, str, bool] | None:
    """(language, reason, sure) when it is not the stored one; None: nothing to correct."""
    stored, book = comic.language, comic.format == FMT_BOOK
    found = _read(db, comic, texts, pages)
    own = texts.found.get(comic.id)
    other = texts.books.get(comic.book_id or comic.id) if book and not own else None
    said = _said(comic, catalogue)
    if other and (found is None or found[1] not in LABELS):  # one book is in one language
        found, reason = (other, None), OTHER
    elif found is None or found[1] in language.WEAK:
        better = (said, "isbn") if said else language.guess(db, comic)
        if found is None or found[1] == language.DEFAULT and better:
            found = better or (None, None)
        reason = CATALOGUE if found[1] == "isbn" else TITLE_WORD if found[0] is None else _REASON.get(found[1], OTHER)
    else:
        reason = _REASON.get(found[1], OTHER)
    if found[0] != stored:
        return found[0], reason, book or found[1] != language.PUBLISHER  # a comic's may be its translation's or not
    if said and said != stored and not own and not other and comic.language_source in UNREAD \
            and _read(db, comic, texts, pages, (said, "isbn"))[0] == said:  # else its name would correct it back
        return said, CATALOGUE, False
    return None


def _items(db: Session, *where) -> Iterator[Comic]:
    rows = select(Comic).where(Comic.missing.is_(False), Comic.trashed.is_(False), Comic.format != FMT_ATTACHMENT, *where)
    yield from corrections.in_portions(db, rows.options(joinedload(Comic.library)), Comic.id)


def _languages(db: Session) -> Iterator[corrections.Fix]:
    formats = dict(db.execute(select(Comic.id, Comic.book_id).where(Comic.book_id.is_not(None))).all())
    texts, catalogue = _Texts(formats), catalogue_records(db, "language")
    pages = set(db.scalars(select(ContentsText.comic_id).where(ContentsText.data.is_not(None))))
    for comic in _items(db):
        if comic.language_source == language.MANUAL or "language" in locked_fields(comic):
            continue
        if judged := _judge(db, comic, texts, pages, catalogue):
            new, reason, sure = judged
            yield corrections.Fix("comic", comic.id, label(comic), {"language": comic.language}, {"language": new}, reason,
                                  sure)


def _apply_language(db: Session, fix: corrections.Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    kept = {"source": comic.language_source}
    comic.language, comic.language_source = fix.new["language"], SOURCES.get(fix.reason)
    return kept


def _undo_language(db: Session, fix: corrections.Fix) -> None:
    comic = db.get(Comic, fix.entity_id)
    comic.language, comic.language_source = fix.old["language"], (fix.kept or {}).get("source")


def _from_catalogue(comic: Comic) -> bool:
    """A book catalogue wrote the description: the note of the lookup says so (``isbn_lookup._note``)."""
    try:
        note = json.loads(comic.isbn_meta_json or "{}")
    except ValueError:
        return False
    return isinstance(note, dict) and "summary" in (note.get("fields") or {})


def _descriptions(db: Session) -> Iterator[corrections.Fix]:
    if not description_language.publication_mode(db):
        return
    for comic in _items(db, Comic.meta_source.like("ai:%"), Comic.summary.is_not(None), Comic.summary != ""):
        if language.replaceable(comic) or "summary" in locked_fields(comic) or _from_catalogue(comic):
            continue
        wanted = description_language.normalize(comic.language)
        written = language.from_text(comic.summary)
        if wanted and written and written != wanted:
            yield corrections.Fix("comic", comic.id, label(comic), {"summary": comic.summary}, {"summary": None},
                                  OTHER_LANGUAGE, False)


corrections.register(corrections.Kind(
    "language", "Languages",
    "What the text, the metadata, the file names and the book catalogues say of the language today. A file that is left "
    "without one is read by OCR at the next scan, when language detection is on. A language you set stays.",
    _languages, _apply_language, _undo_language, order=60))
corrections.register(corrections.Kind(
    "description_language", "Descriptions in another language than the item",
    "Descriptions the AI wrote in another language than the publication's own, which you chose for descriptions. They are "
    "cleared; the next filling of missing descriptions writes them again, which uses AI requests.", _descriptions,
    order=61))
