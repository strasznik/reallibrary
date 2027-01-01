"""Which book an e-reader means: the ids kept for the files (services/kosync.py), a file edited or replaced since the
device got its copy, a book finished on the device in another format. Made-up names only."""

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update

from app import jobs
from app.api import kosync as api
from app.db import session_scope
from app.models import (
    Comic,
    Highlight,
    KoSyncProgress,
    Library,
    QueueItem,
    ReadProgress,
    SyncDeviceProgress,
    SyncDocument,
    SyncItem,
    User,
    utcnow,
)
from app.services import crosspoint, highlight_parsers, kosync, scanner
from tests.test_file_safety_0_26 import _books_lib
from tests.test_regressions_0_04 import _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


@pytest.fixture
def reader(libs):  # noqa: F811
    uid = _user("ids-reader", "ids-reader-pass")
    yield uid
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zk%"))):
            c.missing = True
        for model in (ReadProgress, KoSyncProgress, SyncDeviceProgress, SyncDocument, SyncItem, Highlight):
            db.execute(delete(model).where(model.user_id == uid))


def _add(db, lib: Library, name: str, title: str | None = None) -> Comic:
    path = Path(lib.path) / "Zk Writer" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name.endswith(".epub"):
        bookfiles.make_epub(path, title or Path(name).stem, ["Zk Writer"], chapters=4)
    else:
        path.write_bytes(name.encode() * 3000)
    comic = scanner.process_file(db, lib, path, path.stat())
    db.flush()
    return comic


def _put(db, uid: int, document: str, pct: float) -> dict:
    item = crosspoint.clean_progress({"document": document, "percentage": pct, "device": "Zk", "device_id": "zk"},
                                     with_timestamp=False)
    out = crosspoint.store_progress(db, db.get(User, uid), item)
    db.flush()
    return out


def _get(db, uid: int, document: str) -> dict:
    return json.loads(api.get_progress(document, db, db.get(User, uid)).body)


def _place(db, uid: int, comic: Comic) -> ReadProgress | None:
    return db.get(ReadProgress, (uid, comic.id))


# --- the ids are read with the file -----------------------------------------------------------------------------------

def test_a_new_and_a_changed_book_get_their_id_while_they_are_read(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        book = _add(db, lib, "Zk Fresh.epub")
        first = book.ko_hash
        assert first == kosync.partial_md5(book.path)
        book = _add(db, lib, "Zk Fresh.epub", title="Zk Fresh, corrected")
        assert book.ko_hash == kosync.partial_md5(book.path) != first


@pytest.mark.parametrize(("kind", "is_dump", "name", "wanted"), [
    ("book", False, "a.epub", True), ("book", False, "a.CBZ", True), ("book", False, "a.zip", False),
    ("comic", False, "a.cbz", False), ("comic", False, "a.pdf", False),
    ("comic", True, "a.epub", True), ("comic", True, "a.pdf", True), ("comic", True, "a.cbz", False),
])
def test_only_what_a_device_may_ask_for_is_read(tmp_path, kind, is_dump, name, wanted):
    (tmp_path / name).write_bytes(b"x")
    assert bool(kosync.id_for(Library(kind=kind, is_dump=is_dump), tmp_path / name)) is wanted


# --- the device's copy is an older one --------------------------------------------------------------------------------

def test_a_book_edited_since_goes_on_syncing(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        old = _add(db, lib, "Zk Edited.epub").ko_hash
        _put(db, reader, old, 0.2)
        book = _add(db, lib, "Zk Edited.epub", title="Zk Edited, second edition")
        assert book.ko_hash != old
        _put(db, reader, old, 0.6)
        assert _place(db, reader, book).percentage == 0.6
        _place(db, reader, book).percentage, _place(db, reader, book).updated_at = 0.8, utcnow() + timedelta(minutes=1)
        assert _get(db, reader, old)["percentage"] == 0.8
        _put(db, reader, old, 1.0)
        assert _place(db, reader, book).completed


def test_a_link_lost_before_is_found_again(libs, reader):  # noqa: F811
    with session_scope() as db:
        book = _add(db, _books_lib(db, libs), "Zk Lost.epub")
        db.add(SyncDocument(user_id=reader, document="0123zklost", comic_id=book.id, updated_at=1))
        db.add(KoSyncProgress(user_id=reader, document="0123zklost", comic_id=None, percentage=0.1))
        db.flush()
        _put(db, reader, "0123zklost", 0.5)
        assert _place(db, reader, book).percentage == 0.5
        assert db.get(KoSyncProgress, (reader, "0123zklost")).comic_id == book.id


def test_the_other_file_of_the_book_stands_for_one_that_is_gone(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        gone, book = _add(db, lib, "Zk Copy.epub"), _add(db, lib, "Zk Original.epub")
        _put(db, reader, gone.ko_hash, 0.2)
        gone.trashed, gone.book_id = True, book.id
        db.flush()
        _put(db, reader, gone.ko_hash, 0.4)
        assert _place(db, reader, book).percentage == 0.4


def test_the_file_itself_wins_over_what_the_document_meant_before(libs, reader):  # noqa: F811
    other = _user("ids-other", "ids-other-pass")
    with session_scope() as db:
        lib = _books_lib(db, libs)
        before, now = _add(db, lib, "Zk Before.epub"), _add(db, lib, "Zk Now.epub")
        db.add(KoSyncProgress(user_id=reader, document=now.ko_hash, comic_id=before.id, percentage=0.1))
        db.flush()
        assert kosync.find_comic(db, now.ko_hash, reader) is now
        db.add(KoSyncProgress(user_id=reader, document="0123zkmine", comic_id=before.id, percentage=0.1))
        db.flush()
        assert kosync.find_comic(db, "0123zkmine", reader) is before
        assert kosync.find_comic(db, "0123zkmine", other) is None  # another user's document


# --- read to the end on the device ------------------------------------------------------------------------------------

def test_a_book_finished_in_another_format_is_read(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        book, other = _add(db, lib, "Zk Finished.epub"), _add(db, lib, "Zk Finished.mobi")
        other.book_id, other.file_role = book.id, "format"
        db.add(QueueItem(user_id=reader, kind="comic", comic_id=book.id, position=1, added_at=utcnow()))
        db.flush()
        _put(db, reader, other.ko_hash, 0.7)
        assert _place(db, reader, book) is None
        _put(db, reader, other.ko_hash, 1.0)
        assert _place(db, reader, book).completed and _place(db, reader, book).completed_at
        assert db.scalar(select(QueueItem).where(QueueItem.user_id == reader, QueueItem.comic_id == book.id)) is None
        _put(db, reader, other.ko_hash, 0.1)  # begun again on the device
        assert _place(db, reader, book).completed and not _place(db, reader, other).completed


# --- the e-books that were there before -------------------------------------------------------------------------------

class Ctx:
    def __init__(self):
        self.said = []

    def update(self, **values):
        self.said.append(values)


@pytest.fixture
def backlog(libs, reader, monkeypatch):  # noqa: F811
    """Books of a library from before the ids were kept; which files were read since."""
    monkeypatch.setattr(kosync, "AT_ONCE", 2)
    monkeypatch.setattr(kosync, "PORTION", 2)
    monkeypatch.setattr(kosync, "_looked", None)
    read = []
    file_id = kosync.file_id
    monkeypatch.setattr(kosync, "file_id", lambda path: read.append(Path(path).name) or file_id(path))
    with session_scope() as db:
        lib = _books_lib(db, libs)
        books = [_add(db, lib, f"Zk Old {n}.epub") for n in range(5)]
        ids = {b.id: kosync.partial_md5(b.path) for b in books}
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(ko_hash=None))
        db.execute(update(Comic).where(Comic.id.not_in(ids), Comic.ko_hash.is_(None)).values(ko_hash="-"))
    read.clear()
    yield ids, read
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.ko_hash == "-").values(ko_hash=None))


def test_a_request_reads_a_few_files_only(backlog, reader):
    ids, read = backlog
    with session_scope() as db:
        assert kosync.find_comic(db, "0123zknobody", reader) is None
        assert read == ["Zk Old 4.epub", "Zk Old 3.epub"]  # the newest


def test_the_first_sign_in_asks_for_the_rest_once(backlog, reader, monkeypatch):
    asked = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **k: asked.append(job_type) or 7)
    with session_scope() as db:
        assert kosync.queue_if_due(db) == 7 and kosync.queue_if_due(db) is None
        monkeypatch.setattr(kosync, "_looked", None)
        db.execute(update(Comic).where(Comic.id.in_(backlog[0])).values(ko_hash="-"))
        assert kosync.queue_if_due(db) is None
    assert asked == ["reader_ids"] and jobs.lane_of("reader_ids") == "main" and "reader_ids" in jobs.AUTO_RESUME


def test_the_job_reads_every_file_once_and_what_waited_goes_to_its_book(backlog, reader):
    ids, read = backlog
    first, second = sorted(ids)[:2]
    with session_scope() as db:
        _put(db, reader, ids[first], 0.3)
        crosspoint.items_put(db, db.get(User, reader), "clipping", ids[first],
                             {"items": [{"id": "one", "text": "a sentence of the old book"}]})
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(ko_hash=None))
        assert db.get(ReadProgress, (reader, first)) is None
        path = Path(db.get(Comic, second).path)
    read.clear()
    kept = path.read_bytes()
    path.unlink()  # away when its turn comes
    ctx = Ctx()
    try:
        assert kosync.run(ctx, {}) == "E-books e-readers can sync: 4, failed: 1"
    finally:
        path.write_bytes(kept)
    assert sorted(read) == [f"Zk Old {n}.epub" for n in range(5)]
    assert ctx.said[0] == {"total": 5} and ctx.said[-1] == {"progress": 5}
    with session_scope() as db:
        assert {i: db.get(Comic, i).ko_hash for i in ids} == ids | {second: None}
        assert db.get(ReadProgress, (reader, first)).percentage == 0.3
        assert db.get(KoSyncProgress, (reader, ids[first])).comic_id == first
        note = db.scalar(select(Highlight).where(Highlight.user_id == reader, Highlight.comic_id == first))
        assert note.text == "a sentence of the old book"


def test_what_was_read_in_the_app_since_stays(backlog, reader):
    ids, _read = backlog
    first = min(ids)
    with session_scope() as db:
        _put(db, reader, ids[first], 0.3)
        db.get(KoSyncProgress, (reader, ids[first])).updated_at = utcnow() - timedelta(hours=2)
        db.add(ReadProgress(user_id=reader, comic_id=first, page=3, percentage=0.9, updated_at=utcnow() - timedelta(hours=1)))
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(ko_hash=None))
    kosync.run(Ctx(), {})
    with session_scope() as db:
        assert db.get(ReadProgress, (reader, first)).percentage == 0.9
        assert db.get(KoSyncProgress, (reader, ids[first])).comic_id == first


# --- small ones -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("at", "fine"), [(0, True), (253402300799, True), (253402300800, False), (2**40, False)])
def test_a_time_no_calendar_has_is_refused_with_the_batch(libs, reader, at, fine):  # noqa: F811
    with session_scope() as db:
        body = {"items": [{"id": "when", "text": "said some time", "created_at": at}]}
        if fine:
            assert crosspoint.items_put(db, db.get(User, reader), "clipping", "0123zkwhen", body)["accepted"] == 1
        else:
            with pytest.raises(crosspoint.Invalid):
                crosspoint.items_put(db, db.get(User, reader), "clipping", "0123zkwhen", body)
        db.rollback()


@pytest.mark.parametrize(("said", "places"), [
    ("1701-1702", (1701, 1702)), ("1701-02", (1701, 1702)), ("1701-2", (1701, 1702)), ("1701", (1701, 1701)),
    ("99-102", (99, 102)), ("1708-02", (1708, 1708)), ("xii", None), ("", None), (None, None),
])
def test_the_places_of_a_clipping(said, places):
    assert highlight_parsers._range(said) == places


def test_a_note_on_a_short_range_joins_its_highlight():
    clippings = "".join(f"A Zk Book (Zk Writer)\n- Your {kind} on Page 12 | Loc. {loc}  | Added on Monday, May 5, 2014\n\n{text}\n"
                        "==========\n" for kind, loc, text in (("Highlight", "1701-02", "a sentence"), ("Note", "1702", "my note")))
    (book,) = highlight_parsers.parse("My Clippings.txt", clippings)
    assert [(e.text, e.note) for e in book.entries] == [("a sentence", "my note")]


def test_a_book_that_cannot_be_read_is_not_opened_on_every_question(libs, reader, monkeypatch):  # noqa: F811
    opened = []
    read = kosync.file_id
    monkeypatch.setattr(kosync, "file_id", lambda path: opened.append(Path(path).name) or read(path))
    clock = [1000.0]
    monkeypatch.setattr(kosync, "_unread", {}, raising=False)
    monkeypatch.setattr(kosync.time, "monotonic", lambda: clock[0])
    with session_scope() as db:
        lib = _books_lib(db, libs)
        broken, later = _add(db, lib, "Zk Broken.epub"), _add(db, lib, "Zk Later.epub")
        broken.ko_hash, here = None, Path(broken.path)
        here.rename(here.with_suffix(".away"))
        db.flush()
        opened.clear()
        for _ in range(3):
            assert kosync.find_comics(db, ["0" * 32], reader) == {}
        assert opened.count("Zk Broken.epub") == 1
        later.ko_hash = None  # another one without an id is read all the same
        db.flush()
        assert kosync.find_comics(db, [kosync.partial_md5(later.path)], reader)
        # some time later the file is there again and gets its id
        here.with_suffix(".away").rename(here)
        clock[0] += kosync.UNREAD_REST + 1
        assert kosync.find_comics(db, [kosync.partial_md5(here)], reader)
        assert broken.ko_hash and not kosync._unread
