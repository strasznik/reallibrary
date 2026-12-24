"""0.70: CrossPoint Sync for readers with CrossPoint firmware (e.g. an Xteink X4 Pro), under RealLibrary's KOSync base
(``/kosync``): the crosspoint-sync contract (github.com/crosspoint-reader/crosspoint-sync, docs/API.md), the parts a
reader uses: per-device progress with CrossPoint's CompactPosition, the progress change feed, bookmarks and
clippings (delta sync with tombstones), reading stats (snapshots per device, summed on read), document metadata.
Connectors, profile, sleep images and imports are not offered (404, like servers without them).

Documents are KOReader's MD5 ids, matched to a library book as the stock KOSync does (``services/kosync.find_comics``).
The newest progress of a matched book also becomes RealLibrary's reading progress (``api.kosync._to_reading``); live
clippings are mirrored into the user's highlights (source "crosspoint"). Validation follows the contract's limits;
an invalid body is ``api.kosync.KoError`` 403/2003 (a batch: all or nothing)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Highlight, KoSyncProgress, ReadProgress, SyncDeviceProgress, SyncDocument, SyncItem, SyncStats, User

BOOKMARK, CLIPPING = "bookmark", "clipping"
MAX_BATCH = 50
MAX_STATS_BATCH = 20
MAX_PROGRESS_BATCH = 20
PAGE_DEFAULT, PAGE_MAX = 50, 100
PROGRESS_BYTES = 4096
META_CHARS = 512
YEAR_2000 = 946684800
LAST_SECOND = 253402300799  # of the year 9999: a later one is no date
ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
LANGUAGE = re.compile(r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FINISHED = 0.98


class Invalid(ValueError):
    """An invalid request body or field: 403 / 2003 (``code`` 2004 for a document id)."""

    def __init__(self, message: str = "Invalid request body", code: int = 2003):
        super().__init__(message)
        self.code = code


def now_s() -> int:
    return int(time.time())


def _bytes(value: str) -> int:
    return len(value.encode("utf-8"))


def _int(value, lo: int, hi: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        return None
    return value


def document_id(value) -> str:
    from ..api.kosync import KoError, check_document

    try:
        return check_document(value if isinstance(value, str) else None)
    except KoError as exc:
        raise Invalid(exc.message, exc.code) from None


# --- progress ---------------------------------------------------------------------------------------------------

def clean_position(value) -> dict | None:
    """CrossPoint's CompactPosition, or None when it is not valid (then it is ignored, the kosync fields still sync)."""
    if not isinstance(value, dict):
        return None
    out = {}
    pct = _int(value.get("pctQ"), 0, 1_000_000)
    if pct is None:
        return None
    out["pctQ"] = pct
    for key in ("spine", "page", "pages"):
        v = _int(value.get(key), 0, 65535)
        if v is None:
            return None
        out[key] = v
    for key in ("para", "li"):
        if value.get(key) is not None:
            v = _int(value.get(key), 0, 65535)
            if v is None:
                return None
            out[key] = v
    for key, limit in (("anchor", 48), ("xpath", 120)):
        if value.get(key) is not None:
            if not isinstance(value[key], str) or _bytes(value[key]) > limit:
                return None
            out[key] = value[key]
    return out


def clean_metadata(value) -> dict:
    """The metadata fields a reader may send (strings up to 512 characters); others and wrong types are left out."""
    out: dict = {}
    if not isinstance(value, dict):
        return out
    for key in ("filename", "title", "authors", "author", "language"):
        v = value.get(key)
        if isinstance(v, str) and v.strip() and len(v) <= META_CHARS:
            out["authors" if key == "author" else key] = v.strip()
    if "language" in out and not LANGUAGE.match(out["language"]):
        del out["language"]
    if _int(value.get("filesize"), 0, 2**53) is not None:
        out["filesize"] = value["filesize"]
    return out


def clean_progress(body, *, with_timestamp: bool) -> dict:
    """One progress body (``PUT /syncs/progress``, ``PUT /api/v1/progress``, a batch item) as stored, or Invalid."""
    if not isinstance(body, dict):
        raise Invalid()
    document = document_id(body.get("document"))
    pct = body.get("percentage", 0)
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        raise Invalid("percentage must be a number")
    progress = body.get("progress") or ""
    if not isinstance(progress, str) or _bytes(progress) > PROGRESS_BYTES:
        raise Invalid("progress must be a string of at most 4096 bytes")
    device = body.get("device") or ""
    device_id = body.get("device_id") or ""
    if not isinstance(device, str) or not isinstance(device_id, str) or len(device) > 100 or len(device_id) > 100:
        raise Invalid("device and device_id must be short strings")
    ts = now_s()
    if with_timestamp and isinstance(body.get("timestamp"), int) and not isinstance(body["timestamp"], bool):
        if body["timestamp"] >= YEAR_2000:
            ts = min(body["timestamp"], ts)  # read earlier (a later sync); a future time is capped at now
    return {"document": document, "percentage": max(0.0, min(1.0, float(pct))), "progress": progress,
            "device": device, "device_id": device_id, "timestamp": ts, "position": clean_position(body.get("position")),
            "metadata": clean_metadata(body.get("metadata"))}


def _next_seq(db: Session) -> int:
    return (db.scalar(select(func.max(SyncDeviceProgress.seq))) or 0) + 1


def _newest(rows: list[SyncDeviceProgress]) -> SyncDeviceProgress | None:
    return max(rows, key=lambda r: (r.timestamp, r.seq)) if rows else None


def device_rows(db: Session, user_id: int, document: str) -> list[SyncDeviceProgress]:
    return list(db.scalars(select(SyncDeviceProgress).where(SyncDeviceProgress.user_id == user_id,
                                                            SyncDeviceProgress.document == document)))


def store_progress(db: Session, user: User, item: dict, books: dict | None = None) -> dict:
    """Stores one cleaned progress (``clean_progress``): the device's row (a missing position keeps the stored one),
    the stock newest row and, when it is the newest of the book, RealLibrary's reading progress. The caller
    commits. ``books`` = ``kosync.find_comics`` of the documents, looked up before the first write (None: here).
    {"document", "timestamp"}."""
    from .kosync import find_comics

    document, ts = item["document"], item["timestamp"]
    if books is None:
        books = find_comics(db, [document], user.id)
    key = (item["device_id"] or item["device"] or "")[:100]
    row = db.get(SyncDeviceProgress, (user.id, document, key))
    if row is None:
        row = SyncDeviceProgress(user_id=user.id, document=document, device_key=key)
        db.add(row)
    row.device, row.device_id = item["device"][:100], item["device_id"][:100]
    row.progress, row.percentage, row.timestamp = item["progress"], item["percentage"], ts
    if item["position"] is not None:
        row.position_json = json.dumps(item["position"])
    row.seq = _next_seq(db)
    db.flush()
    if item["metadata"]:
        store_document(db, user, document, item["metadata"], books)
    newest = _newest(device_rows(db, user.id, document))
    if newest is row:
        when = datetime.fromtimestamp(ts, UTC).replace(tzinfo=None)
        rec = db.get(KoSyncProgress, (user.id, document))
        if rec is None:
            rec = KoSyncProgress(user_id=user.id, document=document)
            db.add(rec)
        comic = books.get(document)
        rec.progress, rec.percentage = item["progress"][:2000], item["percentage"]
        rec.device, rec.device_id, rec.updated_at = row.device, row.device_id, when
        if comic is not None:
            _meets(db, user, rec, comic)
        else:  # a saved article's EPUB (services/articles.py): the reading state of the article
            from .articles import sync_progress

            sync_progress(db, user, document, item["percentage"])
    return {"document": document, "timestamp": ts}


def _meets(db: Session, user: User, rec: KoSyncProgress, comic) -> None:
    """The document is this book: linked, and its newest progress is the book's reading progress."""
    from ..api.kosync import _epoch, _to_reading

    rec.comic_id = comic.id
    _link_document(db, user, rec.document, comic.id)
    ts, p = _epoch(rec.updated_at), db.get(ReadProgress, (user.id, comic.id))
    if ts < now_s() - 2 and p is not None and p.updated_at and _epoch(p.updated_at) > ts + 2:
        return  # read earlier and synced later: the place read in the app since then stays
    _to_reading(db, user, comic, rec.percentage, rec.updated_at)


def link_found(db: Session, hashes: dict[int, str]) -> None:
    """The ids of these library files (``Comic.id`` -> id) are known now (services/kosync.run): what the users' devices
    sent for them before goes to the books."""
    from ..models import Comic

    comics = {hashed: comic_id for comic_id, hashed in sorted(hashes.items(), reverse=True)}  # of two copies the older
    for rec in db.scalars(select(KoSyncProgress).where(KoSyncProgress.document.in_(comics),
                                                       KoSyncProgress.comic_id.is_(None))).all():
        _meets(db, db.get(User, rec.user_id), rec, db.get(Comic, comics[rec.document]))
    for doc in db.scalars(select(SyncDocument).where(SyncDocument.document.in_(comics),
                                                     SyncDocument.comic_id.is_(None))).all():
        doc.comic_id = comics[doc.document]
    for row in db.scalars(select(SyncItem).where(SyncItem.kind == CLIPPING, SyncItem.document.in_(comics))).all():
        _mirror_highlight(db, db.get(User, row.user_id), row.document, row, comics[row.document])


def newest_progress(db: Session, user_id: int, document: str) -> dict | None:
    """The newest progress across the user's devices (rows before 0.70: the stock row), as the kosync GET sends it."""
    row = _newest(device_rows(db, user_id, document))
    if row is not None:
        return {"document": document, "progress": row.progress or "", "percentage": row.percentage,
                "device": row.device or "", "device_id": row.device_id or "", "timestamp": row.timestamp}
    rec = db.get(KoSyncProgress, (user_id, document))
    if rec is None:
        return None
    return {"document": document, "progress": rec.progress or "", "percentage": rec.percentage,
            "device": rec.device or "", "device_id": rec.device_id or "",
            "timestamp": int(rec.updated_at.replace(tzinfo=UTC).timestamp())}


def _position(row: SyncDeviceProgress) -> dict | None:
    return json.loads(row.position_json) if row.position_json else None


def devices_of(db: Session, user_id: int, document: str) -> list[dict]:
    rows = sorted(device_rows(db, user_id, document), key=lambda r: (r.timestamp, r.seq), reverse=True)
    out = [{"device_id": r.device_id or "", "device": r.device or "", "percentage": r.percentage,
            "progress": r.progress or "", "position": _position(r), "timestamp": r.timestamp} for r in rows]
    if not out and (legacy := newest_progress(db, user_id, document)) is not None:
        out.append({k: legacy[k] for k in ("device_id", "device", "percentage", "progress", "timestamp")}
                   | {"position": None})
    return out


def _parse_cursor(cursor: str | None) -> tuple[int, str] | None:
    if not cursor:
        return None
    ts, sep, doc = cursor.partition(":")
    if not sep or not ts.isdecimal() or not doc:
        raise Invalid("Malformed cursor")
    return int(ts), doc


def progress_list(db: Session, user: User, limit: int, cursor: str | None) -> dict:
    """``GET /api/v1/progress``: every synced document, newest first, with its metadata; ``next`` = "ts:document"."""
    from ..api.common import cover_url
    from ..models import Comic

    after = _parse_cursor(cursor)
    limit = max(1, min(int(limit or 100), 500))
    rows = list(db.scalars(select(SyncDeviceProgress).where(SyncDeviceProgress.user_id == user.id)))
    newest: dict[str, SyncDeviceProgress] = {}
    for r in rows:
        if r.document not in newest or (r.timestamp, r.seq) > (newest[r.document].timestamp, newest[r.document].seq):
            newest[r.document] = r
    items = sorted(newest.values(), key=lambda r: (-r.timestamp, r.document))
    if after is not None:
        items = [r for r in items if (-r.timestamp, r.document) > (-after[0], after[1])]
    page, more = items[:limit], len(items) > limit
    docs = {d.document: d for d in db.scalars(select(SyncDocument).where(
        SyncDocument.user_id == user.id, SyncDocument.document.in_([r.document for r in page])))}
    out = []
    for r in page:
        d = docs.get(r.document)
        comic = db.get(Comic, d.comic_id) if d is not None and d.comic_id else None
        out.append({"document": r.document, "title": d.title if d else None, "author": d.authors if d else None,
                    "filename": d.filename if d else None, "percentage": r.percentage, "progress": r.progress or "",
                    "device_id": r.device_id or "", "device": r.device or "", "timestamp": r.timestamp,
                    "status": "finished" if r.percentage >= FINISHED else "reading", "status_at": None,
                    "cover_url": cover_url(comic) if comic is not None else None,
                    "page_count": comic.print_pages if comic is not None and comic.print_pages else None})
    return {"items": out, "next": f"{page[-1].timestamp}:{page[-1].document}" if more and page else None}


def changes(db: Session, user: User, since: int, limit: int, device: str | None) -> dict:
    """``GET /api/v1/progress/changes``: per document its newest row, when that row changed after ``since`` (the
    server-wide sequence); a document whose newest row came from ``device`` is left out (the cursor moves past it).
    A page stops at ``limit`` (max 50) or before its body passes 8 KB, with at least one change."""
    limit = max(0, min(int(limit), 50))
    rows = list(db.scalars(select(SyncDeviceProgress).where(SyncDeviceProgress.user_id == user.id)))
    top = db.scalar(select(func.max(SyncDeviceProgress.seq))) or 0
    if limit == 0:
        return {"cursor": max(top, since), "more": False, "changes": []}
    newest: dict[str, SyncDeviceProgress] = {}
    for r in rows:
        if r.document not in newest or (r.timestamp, r.seq) > (newest[r.document].timestamp, newest[r.document].seq):
            newest[r.document] = r
    pending = sorted((r for r in newest.values() if r.seq > since), key=lambda r: r.seq)
    out, size, cursor, more = [], 0, since, False
    for i, r in enumerate(pending):
        if device and (r.device_id or r.device) == device:
            cursor = r.seq
            continue
        entry = {"document": r.document, "aliases": [], "percentage": r.percentage, "progress": r.progress or "",
                 "position": _position(r), "device": r.device or "", "device_id": r.device_id or "",
                 "timestamp": r.timestamp}
        length = len(json.dumps(entry))
        if out and (len(out) >= limit or size + length > 8000):
            more = True
            break
        out.append(entry)
        size += length
        cursor = r.seq
    if not more:
        cursor = max(cursor, top)  # rows that are no document's newest move the cursor too
    return {"cursor": cursor, "more": more, "changes": out}


# --- documents ----------------------------------------------------------------------------------------------------

def _link_document(db: Session, user: User, document: str, comic_id: int) -> None:
    row = db.get(SyncDocument, (user.id, document))
    if row is None:
        row = SyncDocument(user_id=user.id, document=document, updated_at=now_s())
        db.add(row)
    row.comic_id = comic_id


def store_document(db: Session, user: User, document: str, meta: dict, books: dict) -> SyncDocument:
    """Metadata for a document: fields the client omits never overwrite stored values; ``language`` only fills a
    blank. The library book it names is matched once (``books`` = ``kosync.find_comics``)."""
    row = db.get(SyncDocument, (user.id, document))
    if row is None:
        row = SyncDocument(user_id=user.id, document=document)
        db.add(row)
    for key in ("title", "authors", "filename", "filesize"):
        if meta.get(key) is not None:
            setattr(row, key, meta[key])
    if meta.get("language") and not row.language:
        row.language = meta["language"]
    if row.comic_id is None and (comic := books.get(document)) is not None:
        row.comic_id = comic.id
    row.updated_at = now_s()
    return row


def _linked(db: Session, user: User, document: str) -> int | None:
    """The library book this user's document is matched to already."""
    row = db.get(SyncDocument, (user.id, document))
    return row.comic_id if row is not None else None


def documents_put(db: Session, user: User, body) -> dict:
    from .kosync import find_comics

    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
        raise Invalid("items: 1 to 50 documents")
    cleaned = []
    for it in items:
        if not isinstance(it, dict):
            raise Invalid()
        cleaned.append((document_id(it.get("document")), clean_metadata(it)))
    books = find_comics(db, {document for document, _ in cleaned if _linked(db, user, document) is None}, user.id)
    for document, meta in cleaned:
        store_document(db, user, document, meta, books)
    return {"accepted": len(cleaned)}


def _doc_dict(d: SyncDocument) -> dict:
    return {"document": d.document, "title": d.title, "authors": d.authors, "filename": d.filename,
            "language": d.language, "filesize": d.filesize, "comic_id": d.comic_id, "updated_at": d.updated_at}


def documents_list(db: Session, user: User, cursor: str | None, limit: int = 500) -> dict:
    after = _parse_cursor(cursor)
    rows = sorted(db.scalars(select(SyncDocument).where(SyncDocument.user_id == user.id)),
                  key=lambda d: (-d.updated_at, d.document))
    if after is not None:
        rows = [d for d in rows if (-d.updated_at, d.document) > (-after[0], after[1])]
    page, more = rows[:limit], len(rows) > limit
    return {"items": [_doc_dict(d) for d in page],
            "next": f"{page[-1].updated_at}:{page[-1].document}" if more and page else None}


# --- bookmarks and clippings --------------------------------------------------------------------------------------

def _next_revision(db: Session) -> int:
    return (db.scalar(select(func.max(SyncItem.revision))) or 0) + 1


def _clean_bookmark(it: dict) -> dict:
    out = {}
    if it.get("xpath") is not None:
        if not isinstance(it["xpath"], str) or len(it["xpath"]) > 512:
            raise Invalid("bookmark xpath: at most 512 characters")
        out["xpath"] = it["xpath"]
    if it.get("summary") is not None:
        if not isinstance(it["summary"], str) or len(it["summary"]) > 256:
            raise Invalid("bookmark summary: at most 256 characters")
        out["summary"] = it["summary"]
    if it.get("percentage") is not None:
        if isinstance(it["percentage"], bool) or not isinstance(it["percentage"], (int, float)):
            raise Invalid("percentage must be a number")
        out["percentage"] = max(0.0, min(1.0, float(it["percentage"])))
    for key in ("si", "pc", "pp"):
        if it.get(key) is not None:
            if _int(it[key], 0, 65535) is None:
                raise Invalid(f"{key} must be a small whole number")
            out[key] = it[key]
    return out


CLIP_INTS = ("spine", "start_page", "end_page", "pages", "start_word", "end_word", "words", "para", "start_offset",
             "end_offset")


def _clean_clipping(it: dict) -> dict:
    out = {}
    for key in CLIP_INTS:
        if it.get(key) is not None:
            if _int(it[key], 0, 2**31 - 1) is None:
                raise Invalid(f"{key} must be a whole number")
            out[key] = it[key]
    if ("start_offset" in out) != ("end_offset" in out):
        raise Invalid("start_offset and end_offset go together")
    for key, limit, unit in (("text", 4096, "bytes"), ("note", 4096, "bytes"), ("chapter", 64, "chars"),
                             ("color", 32, "chars"), ("layout_signature", 128, "chars")):
        if it.get(key) is not None:
            v = it[key]
            if not isinstance(v, str) or (_bytes(v) if unit == "bytes" else len(v)) > limit:
                raise Invalid(f"{key}: at most {limit} {unit}")
            out[key] = v
    if it.get("created_at") is not None:
        if _int(it["created_at"], 0, LAST_SECOND) is None:
            raise Invalid("created_at must be unix seconds")
        out["created_at"] = it["created_at"]
    return out


def items_put(db: Session, user: User, kind: str, document: str, body) -> dict:
    """A batch upsert (max 50): ``{"id", ...}`` or ``{"id", "deleted": 1}``; server-clock ``updated_at``. A
    clipping keeps ``note`` / ``color`` when an update omits them; a deleted clipping is never brought back."""
    from .kosync import find_comic

    document = document_id(document)
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
        raise Invalid("items: 1 to 50")
    cleaned = []
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not ITEM_ID.match(it["id"]):
            raise Invalid("each item needs an id")
        deleted = it.get("deleted") in (1, True)
        data = {} if deleted else (_clean_bookmark(it) if kind == BOOKMARK else _clean_clipping(it))
        cleaned.append((it["id"], deleted, data))
    comic_id = None
    if kind == CLIPPING:  # looked up before the first write (kosync.find_comics)
        comic_id = _linked(db, user, document) or getattr(find_comic(db, document, user.id), "id", None)
    now = now_s()
    revision = _next_revision(db)
    for item_id, deleted, data in cleaned:
        row = db.get(SyncItem, (user.id, kind, document, item_id))
        if row is None:
            row = SyncItem(user_id=user.id, kind=kind, document=document, item_id=item_id, data_json="{}")
            db.add(row)
        elif row.deleted and kind == CLIPPING and not deleted:
            continue  # a delayed upload never resurrects a deleted clipping
        if deleted:
            row.deleted = True
        else:
            old = json.loads(row.data_json or "{}")
            keep = {k: old[k] for k in ("note", "color") if k in old and k not in data} if kind == CLIPPING else {}
            row.data_json = json.dumps(data | keep, ensure_ascii=False)
            row.deleted = False
        row.updated_at, row.revision = now, revision
        revision += 1
        if kind == CLIPPING:
            _mirror_highlight(db, user, document, row, comic_id)
    db.flush()
    return {"until": now, "accepted": len(cleaned)}


def _item_dict(row: SyncItem, *, reader: bool = False) -> dict:
    data = json.loads(row.data_json or "{}")
    if reader:
        data.pop("note", None)
        data.pop("color", None)
    return {"id": row.item_id, **data, "deleted": 1 if row.deleted else 0, "updated_at": row.updated_at,
            "revision": row.revision}


def items_get(db: Session, user: User, kind: str, document: str, *, since: int = 0, limit: int = PAGE_DEFAULT,
              cursor: int | None = None, reader: bool = False) -> dict:
    """Items changed after ``since`` (updated_at) or ``cursor`` (revision), oldest first, tombstones included."""
    document = document_id(document)
    limit = max(1, min(int(limit or PAGE_DEFAULT), PAGE_MAX))
    q = select(SyncItem).where(SyncItem.user_id == user.id, SyncItem.kind == kind, SyncItem.document == document)
    if cursor is not None:
        rows = list(db.scalars(q.where(SyncItem.revision > cursor).order_by(SyncItem.revision).limit(limit + 1)))
        page, more = rows[:limit], len(rows) > limit
        out = {"document": document, "sync_version": 2, "cursor": page[-1].revision if page else cursor,
               "until": max((r.updated_at for r in page), default=since), "more": more,
               "items": [_item_dict(r, reader=reader) for r in page]}
        return out
    rows = list(db.scalars(q.where(SyncItem.updated_at > since).order_by(SyncItem.updated_at, SyncItem.item_id)))
    page = rows[:limit]
    # never split one second between pages: "since = until" would skip the rest of it
    while page and len(page) < len(rows) and rows[len(page)].updated_at == page[-1].updated_at:
        page.append(rows[len(page)])
    more = len(page) < len(rows)
    until = page[-1].updated_at if page else since
    return {"document": document, "until": until, "more": more, "items": [_item_dict(r, reader=reader) for r in page]}


def all_clippings(db: Session, user: User) -> dict:
    rows = db.scalars(select(SyncItem).where(SyncItem.user_id == user.id, SyncItem.kind == CLIPPING,
                                             SyncItem.deleted.is_(False)).order_by(SyncItem.updated_at.desc())
                      .limit(5000))
    out = []
    for r in rows:
        d = json.loads(r.data_json or "{}")
        out.append({"document": r.document, "id": r.item_id, **{k: d.get(k) for k in (
            "spine", "para", "start_offset", "chapter", "text", "note", "created_at")}})
    out.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return {"items": out}


def _fingerprint(document: str, item_id: str) -> str:
    return hashlib.sha1(f"crosspoint:{document}:{item_id}".encode()).hexdigest()


def _mirror_highlight(db: Session, user: User, document: str, row: SyncItem, comic_id: int | None) -> None:
    """A live clipping is the user's highlight of the matched book ``comic_id`` (source "crosspoint"); a deleted one
    goes."""
    fp = _fingerprint(document, row.item_id)
    hl = db.scalar(select(Highlight).where(Highlight.user_id == user.id, Highlight.fingerprint == fp))
    data = json.loads(row.data_json or "{}")
    if row.deleted or not data.get("text"):
        if hl is not None:
            db.delete(hl)
        return
    doc = db.get(SyncDocument, (user.id, document))
    from ..models import Comic

    comic = db.get(Comic, comic_id) if comic_id else None
    if comic is not None and comic.book_id:
        comic_id = comic.book_id  # a format file's highlight goes to its book (as the imports do)
    if hl is None:
        hl = Highlight(user_id=user.id, fingerprint=fp, source="crosspoint")
        db.add(hl)
    hl.comic_id = comic_id
    hl.book_title = ((doc.title or doc.filename) if doc is not None else None) or (comic.title if comic else "") \
        or (comic.series_name if comic else "") or document
    hl.book_author = doc.authors if doc is not None else None
    hl.text, hl.note, hl.chapter = data.get("text") or "", data.get("note"), data.get("chapter")
    hl.position = json.dumps({k: data[k] for k in ("spine", "para", "start_offset", "end_offset") if k in data})
    if data.get("created_at"):
        hl.created_at = datetime.fromtimestamp(data["created_at"], UTC).replace(tzinfo=None)


# --- reading stats ------------------------------------------------------------------------------------------------

def _device(body) -> tuple[str, str]:
    if not isinstance(body, dict):
        raise Invalid()
    device_id = body.get("device_id")
    if not isinstance(device_id, str) or not 1 <= len(device_id) <= 100:
        raise Invalid("device_id is required")
    device = body.get("device") if isinstance(body.get("device"), str) else None
    return device_id, (device or "")[:100]


def _stats_row(db: Session, user: User, device_id: str, kind: str, document: str = "") -> SyncStats:
    row = db.get(SyncStats, (user.id, device_id, kind, document))
    if row is None:
        row = SyncStats(user_id=user.id, device_id=device_id, kind=kind, document=document, data_json="{}")
        db.add(row)
    return row


GLOBAL_INTS = ("v", "sessions", "seconds", "pages", "completed", "anchor_day", "streak")


def stats_global_put(db: Session, user: User, body) -> dict:
    device_id, device = _device(body)
    data = {}
    for key in GLOBAL_INTS:
        if body.get(key) is not None:
            if _int(body[key], 0, 2**40) is None:
                raise Invalid(f"{key} must be a whole number")
            data[key] = body[key]
    for key, n in (("tod", 4), ("dow", 7)):
        if body.get(key) is not None:
            v = body[key]
            if not isinstance(v, list) or len(v) != n or any(_int(x, 0, 2**40) is None for x in v):
                raise Invalid(f"{key} must be {n} whole numbers")
            data[key] = v
    if body.get("history_b64") is not None:
        try:
            raw = base64.b64decode(body["history_b64"], validate=True)
        except (ValueError, TypeError):
            raise Invalid("history_b64 must be base64") from None
        if len(raw) > 92:
            raise Invalid("history_b64: at most 92 bytes")
        data["history_b64"] = body["history_b64"]
    if isinstance(body.get("daily"), list):
        data["daily"] = _daily(body["daily"], {})
    row = _stats_row(db, user, device_id, "global")
    row.device, row.data_json, row.updated_at = device, json.dumps(data), now_s()
    return {"until": row.updated_at}


def _daily(items, old: dict) -> list[dict]:
    """``[{"date": "YYYY-MM-DD", "seconds": n}]`` (up to 20), merged into ``old`` {date: seconds} keeping the larger."""
    if not isinstance(items, list) or len(items) > 20:
        raise Invalid("daily: at most 20 days")
    days = dict(old)
    for d in items:
        if not isinstance(d, dict) or not isinstance(d.get("date"), str) or not DATE.match(d["date"]) \
                or _int(d.get("seconds"), 0, 86400) is None:
            raise Invalid("daily: {date: YYYY-MM-DD, seconds}")
        days[d["date"]] = max(days.get(d["date"], 0), d["seconds"])
    return [{"date": k, "seconds": v} for k, v in sorted(days.items())]


BOOK_FIELDS = ("v", "sessions", "seconds", "pages", "avg_fwd", "pace_n", "eta", "start_date", "finished_date")


def stats_books_put(db: Session, user: User, body) -> dict:
    device_id, device = _device(body)
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STATS_BATCH:
        raise Invalid("items: 1 to 20 books")
    cleaned = []
    for it in items:
        if not isinstance(it, dict):
            raise Invalid()
        document = document_id(it.get("document"))
        data = {}
        for key in BOOK_FIELDS:
            if it.get(key) is not None:
                if _int(it[key], 0, 2**40) is None:
                    raise Invalid(f"{key} must be a whole number")
                data[key] = it[key]
        for key in ("completed", "start_manual", "finish_manual"):
            if it.get(key) is not None:
                if not isinstance(it[key], bool):
                    raise Invalid(f"{key} must be true or false")
                data[key] = it[key]
        for key, n in (("tod", 4), ("dow", 7)):
            if it.get(key) is not None:
                v = it[key]
                if not isinstance(v, list) or len(v) != n or any(_int(x, 0, 2**40) is None for x in v):
                    raise Invalid(f"{key} must be {n} whole numbers")
                data[key] = v
        cleaned.append((document, data, it.get("daily")))
    accepted_daily = 0
    now = now_s()
    for document, data, daily in cleaned:
        row = _stats_row(db, user, device_id, "book", document)
        old = {d["date"]: d["seconds"] for d in json.loads(row.data_json or "{}").get("daily", [])}
        if daily is not None:
            data["daily"] = _daily(daily, old)
            accepted_daily += len(daily)
        elif old:
            data["daily"] = [{"date": k, "seconds": v} for k, v in sorted(old.items())]
        row.device, row.data_json, row.updated_at = device, json.dumps(data), now
    return {"until": now, "accepted": len(cleaned), "accepted_daily": accepted_daily}


def stats_sessions_put(db: Session, user: User, body) -> dict:
    """Measured reading sessions (1-20): a checkpoint may grow ``seconds`` and ``ended_at``; an equal or older one
    is acknowledged without lowering anything; another book or start for a known id, or a checkpoint that grows one
    and lowers the other, rejects the batch."""
    device_id, device = _device(body)
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STATS_BATCH:
        raise Invalid("items: 1 to 20 sessions")
    now = now_s()
    planned = []
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("session_id"), str) \
                or not SESSION_ID.match(it["session_id"]):
            raise Invalid("session_id: 1-64 letters, digits, _ or -")
        if not isinstance(it.get("document"), str) or not HEX32.match(it["document"]):
            raise Invalid("document: a 32-hex reader document id", 2004)
        started, ended, seconds = it.get("started_at"), it.get("ended_at"), it.get("seconds")
        offset = it.get("utc_offset_minutes", 0)
        if any(_int(v, 0, 2**40) is None for v in (started, ended, seconds)) or _int(offset, -1440, 1440) is None:
            raise Invalid("started_at, ended_at, seconds: unix seconds")
        span = ended - started
        if seconds < 10 or span < seconds or span > 7 * 86400 or ended > now + 300:
            raise Invalid("a session lasts at least 10 seconds, within its span, at most 7 days, not in the future")
        row = db.get(SyncStats, (user.id, device_id, "session", it["session_id"]))
        if row is not None:
            old = json.loads(row.data_json)
            if old["document"] != it["document"].lower() or old["started_at"] != started:
                raise Invalid("a session id keeps its book and start")
            grow = (seconds > old["seconds"], ended > old["ended_at"])
            shrink = (seconds < old["seconds"], ended < old["ended_at"])
            if any(grow) and any(shrink):
                raise Invalid("a checkpoint may only grow")
            if not any(grow):
                planned.append((it["session_id"], None))
                continue
        planned.append((it["session_id"], {"document": it["document"].lower(), "started_at": started,
                                           "ended_at": ended, "seconds": seconds, "utc_offset_minutes": offset}))
    for session_id, data in planned:
        if data is not None:
            row = _stats_row(db, user, device_id, "session", session_id)
            row.device, row.data_json, row.updated_at = device, json.dumps(data), now
    return {"until": now, "accepted_session_ids": [sid for sid, _ in planned]}


def _bits(b64: str | None) -> bytearray:
    try:
        return bytearray(base64.b64decode(b64 or ""))[:92].ljust(92, b"\0")
    except (ValueError, TypeError):
        return bytearray(92)


def stats_summary(db: Session, user: User) -> dict:
    """Every device's global snapshot together: scalars, tod, dow summed; the history bitmaps OR-ed after shifting
    each to the newest anchor day (730 days); ``streak`` = the longest run in it or any device's own, and
    ``current_streak`` = the run ending at the anchor day (which itself may be unset: today is not over)."""
    rows = list(db.scalars(select(SyncStats).where(SyncStats.user_id == user.id, SyncStats.kind == "global")))
    snaps = [(r, json.loads(r.data_json or "{}")) for r in rows]
    out = {k: sum(int(s.get(k) or 0) for _, s in snaps) for k in ("sessions", "seconds", "pages", "completed")}
    out["tod"] = [sum((s.get("tod") or [0] * 4)[i] for _, s in snaps) for i in range(4)]
    out["dow"] = [sum((s.get("dow") or [0] * 7)[i] for _, s in snaps) for i in range(7)]
    anchor = max((int(s.get("anchor_day") or 0) for _, s in snaps), default=0)
    days = [False] * 730
    for _, s in snaps:
        if "anchor_day" not in s:
            continue
        shift = anchor - int(s["anchor_day"])
        bits = _bits(s.get("history_b64"))
        for n in range(730):
            if bits[n // 8] >> (n % 8) & 1 and 0 <= n + shift < 730:
                days[n + shift] = True
    combined = bytearray(92)
    for n, on in enumerate(days):
        if on:
            combined[n // 8] |= 1 << (n % 8)
    longest = run = 0
    for on in reversed(days):  # oldest to newest
        run = run + 1 if on else 0
        longest = max(longest, run)
    current = 0
    for n, on in enumerate(days):
        if on:
            current += 1
        elif n > 0:
            break
    out.update({"anchor_day": anchor, "history_b64": base64.b64encode(bytes(combined)).decode(),
                "streak": max([longest] + [int(s.get("streak") or 0) for _, s in snaps]),
                "current_streak": current,
                "devices": [{"device_id": r.device_id, "device": r.device or "", "updated_at": r.updated_at}
                            for r, _ in snaps]})
    return out


def book_stats(db: Session, user_id: int, comic_ids: list[int]) -> dict | None:
    """Reading time the readers reported for a library book (the documents of its files, per-book snapshots of every
    device): {"seconds", "sessions", "pages", "devices"} or None. For the book page (a few small queries)."""
    docs = [d.document for d in db.scalars(select(SyncDocument).where(SyncDocument.user_id == user_id,
                                                                      SyncDocument.comic_id.in_(comic_ids)))]
    docs += [r.document for r in db.scalars(select(KoSyncProgress).where(KoSyncProgress.user_id == user_id,
                                                                         KoSyncProgress.comic_id.in_(comic_ids)))]
    if not docs:
        return None
    rows = list(db.scalars(select(SyncStats).where(SyncStats.user_id == user_id, SyncStats.kind == "book",
                                                   SyncStats.document.in_(sorted(set(docs))))))
    if not rows:
        return None
    snaps = [json.loads(r.data_json or "{}") for r in rows]
    return {"seconds": sum(int(s.get("seconds") or 0) for s in snaps),
            "sessions": sum(int(s.get("sessions") or 0) for s in snaps),
            "pages": sum(int(s.get("pages") or 0) for s in snaps), "devices": len({r.device_id for r in rows})}
