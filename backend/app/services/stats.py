"""Admin -> Statistics per library kind (0.28: statistics count more than comics): Comics, Manga, Artbooks,
Books and the Dump apart, and the totals. A few grouped queries, database only (no disk access).

Counting rules:
* an item is what the lists show: one row per book (a book's other formats and attachments are files, not items);
* pages are page images (comics, manga, artbooks, PDFs and DJVU books); an EPUB's "pages" are its chapters and
  are counted apart, never added to pages; other e-books (MOBI, FB2, ...) have no countable pages;
* reading is the asking user's: read (finished), in progress (started, not finished; an e-book's progress or a
  KOReader sync counts), unread; pages read are the page-image pages of comics read or started.
"""

from datetime import timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import LIBRARY_KINDS, Comic, Library, ReadProgress, Series, utcnow

CHAPTER_EXTS = (".epub", ".kepub")
NO_PAGE_EXTS = (".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip", ".txt", ".rtf", ".docx", ".odt",
                ".html", ".htm")
DUMP = "dump"


def _blank() -> dict:
    return {"items": 0, "files": 0, "series": 0, "pages": 0, "chapters": 0, "size": 0, "read": 0, "in_progress": 0,
            "unread": 0, "pages_read": 0, "added_30d": 0, "missing": 0, "errors": 0}


def by_kind(db: Session, user_id: int) -> dict:
    """{"kinds": {comic|manga|artbook|book|dump: {...}}, "total": {...}}. Switched-off libraries count too (their
    files are still the user's); the Dump is its own row and not in the total's reading numbers."""
    kind = case((Library.is_dump.is_(True), DUMP), else_=Library.kind)
    alive = (Comic.missing.is_(False), Comic.trashed.is_(False))
    main = Comic.book_id.is_(None)
    since = utcnow() - timedelta(days=30)
    page_like = Comic.file_ext.not_in(CHAPTER_EXTS + NO_PAGE_EXTS) & (Comic.format != "attachment")
    out = {k: _blank() for k in (*LIBRARY_KINDS, DUMP)}

    rows = db.execute(
        select(kind,
               func.count(Comic.id),
               func.sum(case((main, 1), else_=0)),
               func.sum(func.coalesce(Comic.file_size, 0)),
               func.sum(case((main & page_like, func.coalesce(Comic.page_count, 0)), else_=0)),
               func.sum(case((main & Comic.file_ext.in_(CHAPTER_EXTS), func.coalesce(Comic.page_count, 0)), else_=0)),
               func.sum(case((main & (Comic.added_at >= since), 1), else_=0)),
               func.sum(case((Comic.error.is_not(None), 1), else_=0)))
        .join(Library, Library.id == Comic.library_id).where(*alive).group_by(kind))
    for k, files, items, size, pages, chapters, added, errors in rows:
        row = out.setdefault(k, _blank())
        row.update(files=files or 0, items=items or 0, size=size or 0, pages=pages or 0, chapters=chapters or 0,
                   added_30d=added or 0, errors=errors or 0)

    for k, n in db.execute(select(kind, func.count(Comic.id)).join(Library, Library.id == Comic.library_id)
                           .where(Comic.missing.is_(True), Comic.trashed.is_(False)).group_by(kind)):
        out.setdefault(k, _blank())["missing"] = n or 0

    for k, n in db.execute(select(kind, func.count(func.distinct(Series.id)))
                           .join(Comic, Comic.series_id == Series.id).join(Library, Library.id == Series.library_id)
                           .where(*alive).group_by(kind)):
        out.setdefault(k, _blank())["series"] = n or 0

    started = (ReadProgress.completed.is_(False)) & ((ReadProgress.page > 0) | (ReadProgress.percentage > 0)
                                                     | ReadProgress.location.is_not(None))
    read_pages = case((page_like & ReadProgress.completed.is_(True), func.coalesce(Comic.page_count, 0)),
                      (page_like, ReadProgress.page + 1), else_=0)
    for k, done, going, pages_read in db.execute(
            select(kind, func.sum(case((ReadProgress.completed.is_(True), 1), else_=0)),
                   func.sum(case((started, 1), else_=0)), func.sum(read_pages))
            .join(Comic, Comic.id == ReadProgress.comic_id).join(Library, Library.id == Comic.library_id)
            .where(ReadProgress.user_id == user_id, *alive, main).group_by(kind)):
        row = out.setdefault(k, _blank())
        row.update(read=done or 0, in_progress=going or 0, pages_read=pages_read or 0)
    for row in out.values():
        row["unread"] = max(0, row["items"] - row["read"] - row["in_progress"])

    total = _blank()
    for k, row in out.items():
        for key in total:
            if k == DUMP and key in ("read", "in_progress", "unread", "pages_read"):
                continue  # reading happens in the libraries
            total[key] += row[key]
    return {"kinds": out, "total": total}
