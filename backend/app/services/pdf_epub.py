"""A well-formatted EPUB copy of a book's PDF, made on the user's click ("Make an EPUB copy" on the book page and on a
PDF in the book's files). The PDF is only read: it is never changed, moved or deleted.

Where the copy goes: next to the PDF in the book's folder, named like the PDF ("Title.pdf" -> "Title.epub"; a taken
name gets " (2)"). It becomes another format of the same book (services/book_files.py); when the book already has an
EPUB, the user is asked first and the copy is added as another quality version of the EPUB format
(services/book_versions.py), never over the existing file. The book's own row (the PDF, or whichever file the user made
the main one) stays the book: both rows are locked as linked by hand, so the folder's name rules never swap them.

The work, as jobs (one book per job; "Stop" ends either, nothing is added to the library then):

* ``pdf_epub`` (main lane: it reads the PDF): refuses a PDF without a text layer (a scan; no OCR is attempted), reads
  every page (services/pdf_text.py, PDFium under its lock page by page), rebuilds the text (services/pdf_reflow.py),
  renders the cover, then writes the EPUB (services/epub_writer.py) in the data folder and files it in the book's folder;
* ``pdf_epub_ai`` (AI lane, only when the user ticked "Improve the structure with AI"): the main-lane job hands over
  the rebuilt text instead of filing it. The AI sees short excerpts of the blocks with their ids and answers only
  their roles (paragraph, heading level, "joins the paragraph before"): it cannot rewrite, add or remove text by
  construction. Every call is counted in the AI usage like any other (``ai_usage``, job "pdf_epub_ai"); at most
  ``MAX_AI_CALLS`` per book. A chunk the AI cannot answer keeps the rules' result.

Filing: ``FILES_LOCK`` and ``DUMP_LOCK`` for the short write (the trash and a scan of the same folder wait), the PDF row
checked again (still there, the same file), the room for the format or version checked again, then
``safe_move.move_file`` claims the name (never over a file), ``scanner.process_file`` reads the new file into its
row and ``book_files.link`` links it. A failure after the move removes the new file again (the app's own file), so a
failed or stopped job leaves nothing in the library. One audit line ``FILE pdf to epub``.
"""

from __future__ import annotations

import json
import logging
import shutil
import statistics
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, Comic, Job

log = logging.getLogger(__name__)

JOB = "pdf_epub"
AI_JOB = "pdf_epub_ai"
JOBS = (JOB, AI_JOB)

SCAN_CHARS = 60  # median characters of the sampled pages below this: no text layer (a scan)
MIN_TEXT = 300  # characters the whole book must give at least
MAX_AI_CALLS = 80  # AI questions per book at most
AI_CHUNK_BLOCKS = 60
AI_CHUNK_CHARS = 9000
AI_EXCERPT = 220  # characters of a block shown to the AI (its start, and its end for a long one)
COVER_WIDTH = 1200

# refusals and results (English; Polish in frontend/src/locales/pl.ts)
NOT_A_BOOK_PDF = "Only a PDF of a book in a Books library can be made into an EPUB"
NOT_HERE = "This library is read-only for RealLibrary (in place): no file can be added to it"
SCANNED = "This PDF is a scan without a text layer: it cannot be made into an EPUB"
NO_TEXT = "No text was found in this PDF: it cannot be made into an EPUB"
HAS_EPUB = "This book already has an EPUB: confirm to add the copy as another quality version"
RUNNING = "An EPUB copy of this book is being made already"
GONE = "The PDF changed or is gone since the job started; nothing was added"
NO_AI = "AI is not configured (Admin → Metadata and AI)"


class PdfEpubError(Exception):
    """A refusal or a failure with a message for the user (the job ends "failed" with it)."""


# --- what the book page shows (database only) ------------------------------------------------------------------------

def _book_of(db: Session, comic: Comic) -> Comic:
    return db.get(Comic, comic.book_id) if comic.book_id else comic


def ai_ready(db: Session) -> bool:
    from ..settings_store import enabled_ai_providers

    return bool(enabled_ai_providers(db))


def plan(db: Session, comic: Comic) -> dict:
    """What "Make an EPUB copy" would do for this PDF: {"ok", "reason", "book_id", "pdf_id", "as_version",
    "versions", "ai": an AI provider is switched on, "scan": the stored measure already says scan}. Database only."""
    from . import book_files, book_versions

    out = {"ok": False, "reason": None, "book_id": None, "pdf_id": comic.id, "as_version": False, "versions": 0,
           "ai": ai_ready(db), "scan": False}
    lib = comic.library
    if lib is None or lib.is_dump or lib.kind != KIND_BOOK or comic.file_ext != ".pdf" \
            or comic.file_role == ROLE_ATTACHMENT or comic.missing or comic.trashed or not book_files.applies(lib):
        out["reason"] = NOT_A_BOOK_PDF
        return out
    if lib.in_place:
        out["reason"] = NOT_HERE
        return out
    if comic.pdf_page_chars is not None and comic.pdf_page_chars < SCAN_CHARS:
        out["scan"] = True
        out["reason"] = SCANNED
        return out
    book = _book_of(db, comic)
    out["book_id"] = book.id
    files = book_versions.files_of(db, book)
    epubs = book_versions.by_family(files).get(book_versions.family_of_ext(".epub"), [])
    out["versions"] = len(epubs)
    out["as_version"] = bool(epubs)
    try:
        book_versions.check_room(files, ".epub")
    except ValueError as exc:
        out["reason"] = str(exc)
        return out
    out["ok"] = True
    return out


def _job_dict(job: Job | None) -> dict | None:
    from .. import jobs

    if job is None:
        return None
    live = jobs.live_state(job.id) or {}
    try:
        params = json.loads(job.params_json or "{}")
    except ValueError:
        params = {}
    return {"id": job.id, "type": job.type, "status": job.status,
            "progress": live.get("progress", job.progress or 0), "total": live.get("total", job.total or 0),
            "message": live.get("message") or job.message, "ai": bool(params.get("ai")),
            "result_id": params.get("result_id"),
            "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
            "stop_requested": jobs.stop_pending(job.id)}


def _jobs_of(db: Session, pdf_id: int, statuses: tuple[str, ...] | None = None, limit: int = 20) -> list[Job]:
    q = select(Job).where(Job.type.in_(JOBS)).order_by(Job.id.desc()).limit(limit)
    if statuses:
        q = q.where(Job.status.in_(statuses))
    return [j for j in db.scalars(q) if json.loads(j.params_json or "{}").get("comic_id") == pdf_id]


def state(db: Session, comic: Comic) -> dict:
    """The page's view: the plan, the job waiting or running for this PDF, and the last one that ended (its result:
    the new EPUB's id when it made one)."""
    active = _jobs_of(db, comic.id, ("queued", "running"))
    last = _jobs_of(db, comic.id, ("done", "failed", "stopped", "interrupted"), limit=40)
    done = last[0] if last else None
    if done is not None and done.type == JOB and done.status == "done" and _handed_over(done):
        done = None  # the AI job carries on; its own end is the result
    result = _result_id(done)
    return {"plan": plan(db, comic), "active": _job_dict(active[0]) if active else None,
            "last": (_job_dict(done) | {"result_id": result}) if done is not None else None}


def _handed_over(job: Job) -> bool:
    try:
        return bool(json.loads(job.result_json or "{}").get("handed_over"))
    except ValueError:
        return False


def _result_id(job: Job | None) -> int | None:
    if job is None or not job.result_json:
        return None
    try:
        value = json.loads(job.result_json).get("epub_id")
    except ValueError:
        return None
    return value if isinstance(value, int) else None


def start(db: Session, comic: Comic, *, ai: bool = False, provider: str | None = None, as_version: bool = False,
          by: str | None = None) -> int | None:
    """Queues the conversion (the user's tier). Raises PdfEpubError with the reason it cannot."""
    from .. import jobs

    p = plan(db, comic)
    if not p["ok"]:
        raise PdfEpubError(p["reason"] or NOT_A_BOOK_PDF)
    if p["as_version"] and not as_version:
        raise PdfEpubError(HAS_EPUB)
    if ai and not p["ai"]:
        raise PdfEpubError(NO_AI)
    if _jobs_of(db, comic.id, ("queued", "running")):
        raise PdfEpubError(RUNNING)
    params = {"comic_id": comic.id, "ai": bool(ai), "as_version": bool(p["as_version"]),
              "stamp": [int(comic.file_size or 0), int(comic.file_mtime or 0)]}
    if provider:
        params["provider"] = provider
    if by:
        params["by"] = by
    cleanup_stale(db)
    db.commit()
    return jobs.enqueue(JOB, params, dedupe=False, by_owner=True)


# --- the work --------------------------------------------------------------------------------------------------------

def work_root() -> Path:
    from ..config import get_config

    return get_config().data_dir / "pdf-epub"


def _work_dir(job_id: int) -> Path:
    path = work_root() / f"job-{job_id}"
    path.mkdir(parents=True, exist_ok=True)
    (path / "pictures").mkdir(exist_ok=True)
    return path


def _authors(comic: Comic) -> list[str]:
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    out: list[str] = []
    for role in ("writer", "author"):
        out += [n for n in (creators.get(role) or []) if isinstance(n, str) and n.strip() and n not in out]
    return out[:6]


def _language(db: Session, comic: Comic) -> str:
    if comic.language:
        return comic.language
    from .. import install_language

    try:
        return install_language.current() or "en"
    except Exception:  # noqa: BLE001
        return "en"


def meta_of(db: Session, book: Comic, pdf: Comic) -> dict:
    from .books import file_stem

    return {"title": book.title or pdf.title or file_stem(pdf.file_name), "authors": _authors(book) or _authors(pdf),
            "language": _language(db, book), "isbn": book.isbn or pdf.isbn,
            "publisher": book.publisher_name or pdf.publisher_name, "year": book.year or pdf.year,
            "description": book.summary or None,
            "identifier": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'reallibrary-pdf-epub:{pdf.quick_hash or pdf.id}')}"}


def is_scan(pdf) -> bool:
    """A PDF whose sampled pages carry (almost) no text: page pictures only."""
    from . import pdf_text, text_pdf

    count = len(pdf)
    chars = []
    for index in text_pdf.sample_pages(count) or [0]:
        try:
            chars.append(pdf_text.page_text(pdf, index, None, keep_pictures=False).chars)
        except Exception:  # noqa: BLE001 - an unreadable page counts as empty
            chars.append(0)
    return statistics.median(chars) < SCAN_CHARS if chars else True


def read_pdf(path: Path, work: Path, *, cover_page: int = 0, ctx=None) -> tuple[list, bytes | None]:
    """(pages, cover JPEG) of the PDF at ``path``: every page's lines and pictures. Raises PdfEpubError for a scan."""
    import pypdfium2 as pdfium

    from .. import iostats, jobs
    from . import pdf_text
    from .archive import PDF_LOCK

    iostats.record("file_read")
    with PDF_LOCK:
        try:
            pdf = pdfium.PdfDocument(str(path))
        except Exception as exc:  # noqa: BLE001
            raise PdfEpubError(f"Cannot open PDF: {exc}") from exc
    try:
        if is_scan(pdf):
            raise PdfEpubError(SCANNED)
        count = len(pdf)
        pages = []
        for index in range(count):
            if ctx is not None:
                if index % 5 == 0:
                    jobs.check_stop(ctx)
                ctx.update(progress=index, total=count, message="Reading the pages of the PDF")
            pages.append(pdf_text.page_text(pdf, index, work / "pictures"))
        cover = None
        try:
            cover = pdf_text.render_jpeg(pdf, min(max(cover_page, 0), count - 1), COVER_WIDTH)
        except Exception as exc:  # noqa: BLE001 - a book without a cover image is still a book
            log.info("PDF -> EPUB: no cover rendered for %s: %s", path.name, exc)
        return pages, cover
    finally:
        with PDF_LOCK:
            pdf.close()


def build(pages: list, title: str):
    """The reflowed document; the first page leaves the text when it is the cover picture."""
    from . import pdf_reflow, pdf_text

    if pages and pdf_text.is_cover_page(pages[0]):
        pages = pages[1:]
    doc = pdf_reflow.reflow(pages, title=title)
    if doc.stats.get("chars", 0) < MIN_TEXT:
        raise PdfEpubError(NO_TEXT)
    return doc


def run(db: Session, ctx, params: dict) -> str:
    """The ``pdf_epub`` job."""
    from .. import jobs
    from . import pdf_reflow

    pdf = db.get(Comic, int(params.get("comic_id") or 0))
    if pdf is None or pdf.trashed or pdf.missing:
        raise PdfEpubError(GONE)
    p = plan(db, pdf)
    if not p["ok"]:
        raise PdfEpubError(p["reason"] or NOT_A_BOOK_PDF)
    book = _book_of(db, pdf)
    meta = meta_of(db, book, pdf)
    path = Path(pdf.path)
    cover_page = pdf.cover_page or 0
    db.commit()  # nothing held while the PDF is read
    work = _work_dir(ctx.job_id)
    handed = False
    try:
        pages, cover = read_pdf(path, work, cover_page=cover_page, ctx=ctx)
        jobs.check_stop(ctx)
        ctx.update(message="Rebuilding paragraphs and chapters")
        doc = build(pages, meta["title"])
        log.info("PDF -> EPUB: %s: %s", pdf.file_name, json.dumps(doc.stats, sort_keys=True))
        if cover:
            (work / "cover.jpg").write_bytes(cover)
        if params.get("ai"):
            (work / "document.json").write_text(json.dumps(pdf_reflow.document_json(doc)), encoding="utf-8")
            (work / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            next_params = {k: params[k] for k in ("comic_id", "as_version", "stamp", "provider", "by") if k in params}
            jobs.enqueue(AI_JOB, next_params | {"work": work.name, "ai": True, "from_job": ctx.job_id},
                         dedupe=False, by_owner=True)
            handed = True
            ctx.result_extra = {"handed_over": True}
            return f"Read {len(pages)} pages; the AI checks the structure next"
        result = finish(db, ctx, params, doc, meta, work)
        return result
    finally:
        if not handed:
            shutil.rmtree(work, ignore_errors=True)


def finish(db: Session, ctx, params: dict, doc, meta: dict, work: Path) -> str:
    """Writes the EPUB in the work folder and files it next to the PDF. Returns the result message."""
    from .. import jobs
    from . import epub_writer

    jobs.check_stop(ctx)
    ctx.update(message="Writing the EPUB")
    tmp = work / "book.epub"
    cover = (work / "cover.jpg").read_bytes() if (work / "cover.jpg").is_file() else None
    info = epub_writer.write_epub(tmp, doc, epub_writer.Meta(**meta), pictures_dir=work / "pictures", cover=cover)
    jobs.check_stop(ctx)
    new = place(db, int(params["comic_id"]), tmp, as_version=bool(params.get("as_version")),
                stamp=params.get("stamp"))
    ctx.result_extra = {"epub_id": new.id}
    chapters = sum(1 for b in doc.blocks if b.kind == "h" and not epub_writer.is_title(b, meta["title"]))
    msg = (f"EPUB made: {new.file_name} ({chapters} headings, {info['notes']} notes, {info['pictures']} pictures)")
    if params.get("as_version"):
        msg += "; added as another quality version"
    return msg


def place(db: Session, pdf_id: int, epub: Path, *, as_version: bool, stamp: list | None = None) -> Comic:
    """Files ``epub`` next to the PDF as a format (or a quality version) of its book; returns the new row."""
    from .. import audit, locks
    from ..models import Library
    from . import book_files, book_versions, safe_move, sidecar
    from .books import file_stem
    from .library import lock, locked_fields, save_sidecar
    from .scanner import process_file

    db.commit()  # locks before the first write
    with locks.FILES_LOCK, locks.DUMP_LOCK:
        db.expire_all()
        pdf = db.get(Comic, pdf_id)
        if pdf is None or pdf.trashed or pdf.missing or not Path(pdf.path).is_file():
            raise PdfEpubError(GONE)
        if stamp and [int(pdf.file_size or 0), int(pdf.file_mtime or 0)] != [int(x) for x in stamp]:
            raise PdfEpubError(GONE)
        library = db.get(Library, pdf.library_id)
        if library is None or library.in_place:
            raise PdfEpubError(NOT_HERE)
        book = _book_of(db, pdf)
        book_versions.check_room(book_versions.files_of(db, book), ".epub", version=True if as_version else None)
        dest = Path(pdf.path).with_name(file_stem(pdf.file_name) + ".epub")
        final = safe_move.move_file(epub, dest, db=db, unique=True)
        try:
            # the EPUB becomes the book's main file when the PDF was it by default (not the user's own "make main")
            switch = book.id == pdf.id and book_files.LOCK not in locked_fields(pdf)
            new = process_file(db, library, final, final.stat(), force=True, regroup=False)
            db.flush()
            book_files.link(db, new, book, ROLE_FORMAT)
            if switch:
                take_over(db, new, pdf)
                book_files.make_main(db, new)  # both rows locked: the folder's name rules keep the choice
                book = new
            else:
                lock(book, book_files.LOCK)  # the book stays the book: the folder's name rules never swap the two
                save_sidecar(db, book)
            db.commit()
        except Exception:
            db.rollback()
            for leftover in (final, sidecar.sidecar_path(final)):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning("PDF -> EPUB: could not remove %s after a failure: %s", leftover, exc)
            raise
    audit.record("pdf to epub", new.id, final.name, pdf.path, final, book=book.id)
    log.info("PDF -> EPUB: %s made from %s (book %s%s%s)", final.name, pdf.file_name, book.id,
             ", another quality version" if as_version else "", ", now the main file" if book.id == new.id else "")
    if book_versions.is_version(db, new):
        wanted = [c.id for c in book_versions.versions_of(db, new) if book_versions.needs_measure(c)]
        db.commit()
        if wanted:
            book_versions.queue_measure(wanted, by_owner=True)
    return new


# the book's own facts the new main file takes from the PDF row (the user's edits, the ISBN lookup, the AI fill live
# there); file facts (pages, size, quality, hashes) stay each file's own
TAKEN_OVER = ("title", "series_name", "number", "number_value", "volume", "year", "month", "publisher_name", "summary",
              "language", "language_source", "isbn", "isbn_source", "isbn_alternates", "isbn_meta_json",
              "creators_json", "edition", "book_type", "book_classified", "meta_status", "meta_source", "format",
              "unsure_fields_json")


def take_over(db: Session, new: Comic, old: Comic) -> None:
    """Before ``new`` becomes the book's main file: the book's metadata, locked fields and tags of ``old`` (the PDF
    row) move over, so the book keeps what the user and the lookups gave it."""
    from sqlalchemy import delete, insert

    from ..models import comic_tags
    from .library import lock, locked_fields

    for name in TAKEN_OVER:
        if hasattr(old, name):
            setattr(new, name, getattr(old, name))
    kept = [f for f in locked_fields(old) if f in TAKEN_OVER or f in ("tags",)]
    if kept:
        lock(new, *kept)
    links = list(db.execute(select(comic_tags.c.tag_id, comic_tags.c.source).where(comic_tags.c.comic_id == old.id)))
    db.flush()
    db.execute(delete(comic_tags).where(comic_tags.c.comic_id == new.id))
    if links:
        db.execute(insert(comic_tags), [{"comic_id": new.id, "tag_id": t, "source": src} for t, src in links])
    db.expire(new, ["tags"])
    db.flush()


# --- the AI pass -----------------------------------------------------------------------------------------------------

AI_SYSTEM = (
    "You check the structure of a book whose text was taken out of a PDF. The text is right and must stay as it is: "
    "you never rewrite, add, remove or reorder words. You only say what each block is. Roles: \"p\" a paragraph; "
    "\"h1\" a chapter title (or a part's); \"h2\" a section heading inside a chapter; \"h3\" a minor heading; "
    "\"join\" a paragraph that continues the block before it (it was cut by a page break: the block before ends in "
    "the middle of a sentence and this one goes on with it). List only the blocks whose role should change; an empty "
    "list when everything is right. Headings are short; never make a long passage of text a heading.")

AI_SCHEMA = {
    "type": "object",
    "properties": {"blocks": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "role": {"type": "string", "enum": ["p", "h1", "h2", "h3", "join"]}},
        "required": ["id", "role"], "additionalProperties": False}}},
    "required": ["blocks"], "additionalProperties": False,
}


def _excerpt(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= AI_EXCERPT + 80:
        return text
    return text[:AI_EXCERPT] + " … " + text[-80:]


def chunks(doc) -> list[list]:
    """The text blocks (paragraphs and headings) in groups for one AI question each."""
    out: list[list] = []
    cur: list = []
    size = 0
    for b in doc.blocks:
        if b.kind not in ("p", "h"):
            continue
        piece = len(_excerpt(b.text))
        if cur and (len(cur) >= AI_CHUNK_BLOCKS or size + piece > AI_CHUNK_CHARS):
            out.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += piece
    if cur:
        out.append(cur)
    return out


def ai_prompt(blocks: list) -> str:
    items = [{"id": b.id, "role": (f"h{b.level}" if b.kind == "h" else "p"), "text": _excerpt(b.text)} for b in blocks]
    return ("The blocks of a part of the book, in order, with the role the layout gave them:\n"
            + json.dumps(items, ensure_ascii=False, indent=0))


def apply_roles(doc, answer: dict, allowed: set[int]) -> int:
    """Applies the AI's roles to ``doc`` (only blocks of ``allowed``; text never changes). Returns how many changed."""
    from . import pdf_reflow

    roles: dict[int, str] = {}
    for item in (answer or {}).get("blocks") or []:
        if not isinstance(item, dict):
            continue
        bid, role = item.get("id"), item.get("role")
        if isinstance(bid, int) and bid in allowed and role in ("p", "h1", "h2", "h3", "join"):
            roles[bid] = role
    changed = 0
    out: list = []
    for b in doc.blocks:
        role = roles.get(b.id)
        if role is None:
            out.append(b)
            continue
        if role == "join":
            prev = out[-1] if out else None
            if b.kind == "p" and prev is not None and prev.kind == "p":
                pdf_reflow._append(prev.runs, b.runs, None, None)
                changed += 1
                continue
        elif role == "p" and b.kind == "h":
            b.kind, b.level, b.parts = "p", 0, None
            changed += 1
        elif role in ("h1", "h2", "h3") and len(b.text) <= pdf_reflow.MAX_HEADING:
            level = int(role[1])
            if b.kind != "h" or b.level != level:
                b.kind, b.level = "h", level
                for r in b.runs:
                    r.bold = r.italic = False
                changed += 1
        out.append(b)
    doc.blocks = out
    return changed


def run_ai(db: Session, ctx, params: dict) -> str:
    """The ``pdf_epub_ai`` job: the AI's roles over the rebuilt text, then the EPUB is written and filed."""
    from .. import jobs, settings_store
    from . import pdf_reflow
    from .ai import AIError, ProviderUnavailable, _ask, with_fallback

    work = work_root() / str(params.get("work") or "")
    if not params.get("work") or not (work / "document.json").is_file():
        raise PdfEpubError("The rebuilt text of the PDF is gone; start the EPUB copy again")
    try:
        doc = pdf_reflow.document_from_json(json.loads((work / "document.json").read_text(encoding="utf-8")))
        meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
        try:
            chain = settings_store.provider_chain(db, params.get("provider"))
        except Exception as exc:  # noqa: BLE001 - no provider any more: the rules' result is filed
            chain = []
            log.info("PDF -> EPUB: no AI provider (%s); the layout rules' structure is kept", exc)
        db.commit()
        groups = chunks(doc)[:MAX_AI_CALLS]
        changed = asked = failed = 0
        errors_in_row = 0
        note = ""
        for n, group in enumerate(groups):
            if not chain:
                break
            jobs.check_stop(ctx)
            ctx.update(progress=n, total=len(groups), message="Asking the AI about the structure")
            prompt = ai_prompt(group)
            try:
                answer, _used = with_fallback(chain, lambda s: _ask(s, prompt, None, AI_SYSTEM, AI_SCHEMA),
                                              job=AI_JOB, comic_id=int(params["comic_id"]))
            except ProviderUnavailable as exc:
                note = f"; stopped asking: {exc}"
                break
            except AIError as exc:
                failed += 1
                errors_in_row += 1
                log.info("PDF -> EPUB: the AI did not answer part %s: %s", n + 1, exc)
                if errors_in_row >= 3:
                    note = "; stopped asking after 3 errors in a row"
                    break
                continue
            errors_in_row = 0
            asked += 1
            changed += apply_roles(doc, answer, {b.id for b in group})
        ctx.update(progress=len(groups), total=len(groups))
        log.info("PDF -> EPUB: the AI checked %s of %s parts (%s failed), %s blocks changed", asked, len(groups),
                 failed, changed)
        msg = finish(db, ctx, params, doc, meta, work)
        return msg + f"; AI: {asked} parts checked, {changed} blocks changed" + note
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cleanup_stale(db: Session, max_age_hours: float = 24) -> int:
    """Work folders left by jobs that did not end normally (an application stop in the middle): removed when older
    than ``max_age_hours`` and no waiting or running job of this kind uses them. Returns how many went."""
    import time

    root = work_root()
    if not root.is_dir():
        return 0
    live = set()
    for job in db.scalars(select(Job).where(Job.type.in_(JOBS), Job.status.in_(("queued", "running")))):
        params = json.loads(job.params_json or "{}")
        live.add(params.get("work") or f"job-{job.id}")
    n = 0
    for entry in root.iterdir():
        try:
            if entry.is_dir() and entry.name not in live and time.time() - entry.stat().st_mtime > max_age_hours * 3600:
                shutil.rmtree(entry, ignore_errors=True)
                n += 1
        except OSError:
            continue
    return n
