"""0.70: CrossPoint Sync (crosspoint-sync's extended API) under RealLibrary's KOSync base: ``/kosync/healthz``
and ``/kosync/api/v1/...`` (services/crosspoint.py). Same auth headers as KOSync (``x-auth-user``, ``x-auth-key`` =
MD5 of a device key or a LAN-only password), errors in the kosync shape. Connectors, profile, sleep images and imports
are not offered: those paths answer 404, as servers without them do."""

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from ..config import APP_VERSION
from ..db import get_db, saved_at_once
from ..models import User
from ..services import crosspoint as cp
from ..services.kosync import find_comics
from .kosync import KoError, _json, check_document, sync_user

router = APIRouter(prefix="/kosync", tags=["crosspoint"])
V1 = "/api/v1"


def _run(db: Session, work):
    """``work()`` with the contract's errors: an invalid body is 403 (2003, or 2004 for a document id); nothing is
    written then (a batch is all or nothing)."""
    try:
        out = work()
    except cp.Invalid as exc:
        db.rollback()
        raise KoError(403, exc.code, str(exc)) from None
    db.commit()
    return _json(out)


@router.get("/healthz")
def healthz():
    return _json({"status": "ok", "version": APP_VERSION})


# --- progress -------------------------------------------------------------------------------------------------

@router.put(f"{V1}/progress")
@saved_at_once
def put_progress(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.store_progress(db, user, cp.clean_progress(body, with_timestamp=True)))


@router.put(f"{V1}/progress/batch")
@saved_at_once
def put_progress_batch(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    def work():
        items = body.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= cp.MAX_PROGRESS_BATCH:
            raise cp.Invalid("items: 1 to 20")
        cleaned = [cp.clean_progress(it, with_timestamp=False) for it in items]  # all checked before any write
        books = find_comics(db, [it["document"] for it in cleaned], user.id)
        out = [cp.store_progress(db, user, it, books) for it in cleaned]
        return {"accepted": len(out), "items": out}

    return _run(db, work)


@router.get(f"{V1}/progress")
def list_progress(limit: int = Query(100, ge=1, le=500), cursor: str | None = None, db: Session = Depends(get_db),
                  user: User = Depends(sync_user)):
    return _run(db, lambda: cp.progress_list(db, user, limit, cursor))


@router.get(f"{V1}/progress/changes")
def progress_changes(since: int = Query(0, ge=0), limit: int = Query(20, ge=0, le=50), device: str | None = None,
                     db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.changes(db, user, since, limit, device))


@router.get(V1 + "/progress/{document}")
def progress_devices(document: str, db: Session = Depends(get_db), user: User = Depends(sync_user)):
    document = check_document(document)
    return _json({"document": document, "devices": cp.devices_of(db, user.id, document)})


# --- bookmarks and clippings ------------------------------------------------------------------------------------

@router.get(V1 + "/bookmarks/{document}")
def get_bookmarks(document: str, since: int = Query(0, ge=0), limit: int = Query(cp.PAGE_DEFAULT, ge=1, le=100),
                  db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.items_get(db, user, cp.BOOKMARK, document, since=since, limit=limit))


@router.put(V1 + "/bookmarks/{document}")
def put_bookmarks(document: str, body: dict = Body(...), db: Session = Depends(get_db),
                  user: User = Depends(sync_user)):
    return _run(db, lambda: cp.items_put(db, user, cp.BOOKMARK, document, body))


@router.get(f"{V1}/clippings")
def all_clippings(db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _json(cp.all_clippings(db, user))


@router.get(V1 + "/clippings/{document}")
def get_clippings(document: str, since: int = Query(0, ge=0), limit: int = Query(cp.PAGE_DEFAULT, ge=1, le=100),
                  cursor: int | None = Query(None, ge=0), format: str | None = None, db: Session = Depends(get_db),
                  user: User = Depends(sync_user)):
    return _run(db, lambda: cp.items_get(db, user, cp.CLIPPING, document, since=since, limit=limit, cursor=cursor,
                                         reader=format == "reader"))


@router.put(V1 + "/clippings/{document}")
def put_clippings(document: str, body: dict = Body(...), db: Session = Depends(get_db),
                  user: User = Depends(sync_user)):
    return _run(db, lambda: cp.items_put(db, user, cp.CLIPPING, document, body))


# --- reading stats ----------------------------------------------------------------------------------------------

@router.put(f"{V1}/stats/global")
def put_stats_global(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.stats_global_put(db, user, body))


@router.put(f"{V1}/stats/sessions")
def put_stats_sessions(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.stats_sessions_put(db, user, body))


@router.put(f"{V1}/stats/books")
def put_stats_books(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.stats_books_put(db, user, body))


@router.get(f"{V1}/stats/summary")
def stats_summary(db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _json(cp.stats_summary(db, user))


# --- documents --------------------------------------------------------------------------------------------------

@router.put(f"{V1}/documents")
def put_documents(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.documents_put(db, user, body))


@router.get(f"{V1}/documents")
def list_documents(cursor: str | None = None, db: Session = Depends(get_db), user: User = Depends(sync_user)):
    return _run(db, lambda: cp.documents_list(db, user, cursor))
