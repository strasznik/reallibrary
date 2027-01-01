"""The corrections review (services/corrections.py, services/correction_writes.py, api/corrections.py) with made-up
kinds, one per entity: the list, what is ticked, applying, refusing, undoing, the jobs. Names are invented."""

import json
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import (Audiobook, Comic, Correction, CorrectionRun, Job, Library, Series, Tag, User, VideoCourse, utcnow)
from app.services import audiobooks, book_titles, correction_writes, corrections, library, sidecar, upgrades, videos
from app.services.corrections import Fix, Kind
from tests.test_fast_accept import H, _admin_client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

URL = "/api/admin/corrections"
APP = Path(__file__).resolve().parents[1] / "app"
WORDS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "locales" / "pl.ts"


@pytest.fixture(autouse=True)
def _own_kinds(monkeypatch):
    """No kind but a test's own, an empty list and log."""
    monkeypatch.setattr(corrections, "KINDS", {})
    monkeypatch.setattr(corrections, "PROVIDERS", ())
    monkeypatch.setattr(jobs, "queue_comicinfo", _no_archive)
    _empty()
    with session_scope() as db:
        before = set(db.scalars(select(Comic.id)))
    yield
    _empty()
    with session_scope() as db:  # rows without a file: another test's search or duplicates would find them
        for comic in db.scalars(select(Comic).where(Comic.id.not_in(before)).order_by(Comic.id.desc())).all():
            db.delete(comic)
    with session_scope() as db:  # a video library that is not on disk would take the next file's Dump courses
        db.execute(delete(Library).where(Library.path.like("/nowhere/%")))


def _no_archive(*_a, **_kw):
    raise AssertionError("a correction never writes into the archives of the collection")


def _empty():
    with session_scope() as db:
        db.execute(delete(Correction))
        db.execute(delete(CorrectionRun))
        db.execute(delete(Job).where(Job.type.in_(corrections.JOBS)))
        settings_store.set_setting(db, corrections.STATE, None)
        settings_store.set_setting(db, upgrades.DISMISSED, [])


@pytest.fixture
def client(libs):  # noqa: F811
    from app.main import app

    client = _admin_client(app)
    yield client
    client.__exit__(None, None, None)


def _lib(db, kind: str, name: str, dump: bool = False) -> Library:
    row = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(dump), Library.name == name))
    if row is None:
        row = Library(name=name, path=f"/nowhere/{name}", kind=kind, is_dump=dump)
        db.add(row)
        db.flush()
    return row


def _comic(db, name: str, series: str | None = None, lib: Library | None = None, **fields) -> Comic:
    lib = lib or _lib(db, "comic", "Corrected comics")
    comic = Comic(path=f"{lib.path}/{name}.cbz", library_id=lib.id, file_name=f"{name}.cbz", file_ext=".cbz",
                  title=name, series_name=series or name, format="issue", tags_defaulted=True, **fields)
    db.add(comic)
    db.flush()
    library.assign_series(db, comic, lib)
    db.flush()
    return comic


def _kind(fixes, key: str = "fake", **more) -> Kind:
    """Registers a kind that proposes these fixes: a list, or a function of the session."""
    return corrections.register(Kind(key, f"Label of {key}", f"Hint of {key}",
                                     fixes if callable(fixes) else lambda db: list(fixes), **more))


def _title_fix(cid: int, old: str, new: str, **more) -> Fix:
    return Fix("comic", cid, old, {"title": old}, {"title": new}, "because", **more)


def _open(key: str = "fake") -> list[dict]:
    with session_scope() as db:
        return corrections.listing(db, key, corrections.OPEN, 0, 200)["items"]


def _apply(ids: list[int], key: str = "fake") -> dict:
    with session_scope() as db:
        return corrections.apply(db, corrections.start_run(db, key, by="tester"), ids)


def _undo(run_id: int) -> dict:
    with session_scope() as db:
        return corrections.undo(db, run_id, corrections.to_undo(db, run_id))


def _all_of(key: str = "fake") -> dict:
    corrections.scan()
    return _apply([r["id"] for r in _open(key)], key)


# --- the list -------------------------------------------------------------------------------------------------------

def test_the_list_keeps_what_stays_and_ticks_only_what_is_sure(libs):  # noqa: F811
    with session_scope() as db:
        plain, doubtful, held, same, trashed = (_comic(db, f"Qzlist {n}").id for n in range(5))
        library.lock(db.get(Comic, held), "title")
        db.get(Comic, trashed).trashed = True
    fixes = [_title_fix(plain, "Qzlist 0", "Zero"), _title_fix(doubtful, "Qzlist 1", "One", sure=False),
             _title_fix(held, "Qzlist 2", "Two"), _title_fix(same, "Qzlist 3", "Qzlist 3"),
             _title_fix(trashed, "Qzlist 4", "Four"), _title_fix(same, "Stored otherwise", "Three")]
    _kind(lambda db: fixes)
    assert corrections.scan() == {"open": 3, "new": 3, "failed": 0}
    rows = {r["entity_id"]: r for r in _open()}
    assert {cid: r["sure"] for cid, r in rows.items()} == {plain: True, doubtful: False, held: False}
    assert rows[held]["locked"] == ["title"] and rows[plain]["locked"] == []
    fixes[:] = [fixes[0], _title_fix(doubtful, "Qzlist 1", "Another one")]
    assert corrections.scan() == {"open": 2, "new": 1, "failed": 0}
    again = {r["entity_id"]: r for r in _open()}
    assert again[plain]["id"] == rows[plain]["id"] and again[doubtful]["new"] == {"title": "Another one"}
    assert again[doubtful]["id"] > max(r["id"] for r in rows.values())
    corrections.KINDS.clear()
    assert corrections.scan()["open"] == 0  # a kind this version no longer has


def test_a_broken_kind_is_shown_and_keeps_its_list(libs, client):  # noqa: F811
    with session_scope() as db:
        a, b = _comic(db, "Qzbroken a").id, _comic(db, "Qzbroken b").id

    _kind([_title_fix(a, "Qzbroken a", "A")], "first", order=2)
    _kind([_title_fix(b, "Qzbroken b", "B")], "second", order=1)
    corrections.scan()

    def broken(db):
        yield _title_fix(a, "Qzbroken a", "Other")
        raise RuntimeError("no such rule")

    _kind(broken, "first", order=2)
    assert corrections.scan() == {"open": 2, "new": 0, "failed": 1}
    kinds = client.get(URL).json()["kinds"]
    assert [k["key"] for k in kinds] == ["second", "first"]
    assert kinds[0]["error"] is None and "no such rule" in kinds[1]["error"] and kinds[1]["count"] == 1
    # a provider's mistake is an error of its kind too: a field that is no column, a column that says where a file is
    for old, new in (({"tags": ["x"]}, {"tags": []}), ({"path": "/a"}, {"path": "/b"}), ({"title": "a"}, {"year": 1})):
        _kind([Fix("comic", a, "x", old, new, "")], "first")
        assert corrections.scan()["failed"] == 1
    _kind([], "first")
    assert corrections.scan() == {"open": 1, "new": 0, "failed": 0}


def test_a_module_that_cannot_be_loaded_hides_no_other(monkeypatch):
    monkeypatch.setattr(corrections, "PROVIDERS", ("no_such_module_at_all",))
    _kind([])
    assert list(corrections.load()) == ["fake"]


# --- writing: every entity -----------------------------------------------------------------------------------------

def test_a_comic_follows_its_number_format_and_series_and_comes_back(libs):  # noqa: F811
    path = make_cbz(Path(libs) / "Comics" / "Qzwrite" / "Qzwrite 001.cbz")
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False),
                                              Library.name == "Comics"))
        comic = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".cbz", title="Old",
                      series_name="Qzwrite old", number="1", number_value=1.0, number_kind="vol", format="issue",
                      isbn_lookup="done", tags_defaulted=True)
        db.add(comic)
        db.flush()
        library.assign_series(db, comic, lib)
        db.get(Series, comic.series_id).description = "kept"
        cid, sid = comic.id, comic.series_id
    before = path.read_bytes()
    old = {"series_name": "Qzwrite old", "number": "1", "format": "issue", "isbn": None}
    new = {"series_name": "Qzwrite new", "number": "2.5", "format": "tpb", "isbn": "9788300000012"}
    _kind([Fix("comic", cid, "Qzwrite", old, new, "")])
    done = _all_of()
    assert done["done"] == 1 and done["skipped"] == []
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.series.name, comic.number_value, comic.number_kind) == ("Qzwrite new", 2.5, "vol")
        assert (comic.collected_status, comic.isbn_lookup, library.locked_fields(comic)) == ("pending", None, set())
        assert db.get(Series, sid) is None or db.get(Series, sid).name == "Qzwrite new"  # the old one is empty: gone
        row = db.scalar(select(Correction))
        assert (row.status, row.by, row.run_id) == ("applied", "tester", done["run_id"]) and row.decided_at
    assert sidecar.read(path)["series"] == "Qzwrite new"
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.series_name, comic.number, comic.number_value) == ("Qzwrite old", "1", 1.0)
        assert (comic.series.name, comic.series.description) == ("Qzwrite old", "kept")
        assert (comic.format, comic.collected_status, comic.isbn, comic.isbn_lookup) == ("issue", "na", None, "done")
        assert db.scalar(select(Correction)).undone_at
        assert db.scalar(select(Series.id).where(Series.name == "Qzwrite new")) is None
    assert sidecar.read(path)["series"] == "Qzwrite old" and path.read_bytes() == before


def test_a_book_goes_through_the_book_names_tool(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        book = Comic(path=f"{lib.path}/qzbook.epub", library_id=lib.id, file_name="qzbook.epub", file_ext=".epub",
                     title="qzbook", series_name="qzbook", format="book", tags_defaulted=True, year=1999)
        db.add(book)
        db.flush()
        library.assign_series(db, book, lib)
        pdf = Comic(path=f"{lib.path}/qzbook.pdf", library_id=lib.id, file_name="qzbook.pdf", file_ext=".pdf",
                    title="qzbook", series_name="qzbook", format="book", book_id=book.id, tags_defaulted=True)
        db.add(pdf)
        db.flush()
        bid, pid, sid = book.id, pdf.id, book.series_id
    _kind([Fix("comic", bid, "qzbook", {"title": "qzbook", "year": 1999},
               {"title": "A proper title", "year": 2001}, ""),
           _title_fix(pid, "qzbook", "A proper title")])
    done = _all_of()
    assert [s["reason"] for s in done["skipped"]] == [corrections.ALREADY]  # its other format had followed
    with session_scope() as db:
        book = db.get(Comic, bid)
        assert (book.title, book.year, book.series_name) == ("A proper title", 2001, "A proper title")
        assert (book.series_id, book.series.name) == (sid, "A proper title")  # its series is renamed with it
        assert db.get(Comic, pid).title == "A proper title"  # so is its other format
    with session_scope() as db:
        library.lock(db.get(Comic, bid), "edition")
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        book = db.get(Comic, bid)
        assert (book.title, book.year, book.series_name, book.series.name) == ("qzbook", 1999, "qzbook", "qzbook")
        assert db.get(Comic, pid).title == "qzbook"
        assert library.locked_fields(book) == {"edition"}  # the user's own lock; the undo leaves none
        assert corrections.offer_again(db, [db.scalar(select(Correction.id).where(Correction.entity_id == bid))]) == 1
    assert _apply([r["id"] for r in _open()])["done"] == 1  # so it can be applied again


def test_the_undo_marks_a_guessed_name_as_a_guess_again(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)

        def book(name: str, **more) -> Comic:
            row = Comic(path=f"{lib.path}/{name}", library_id=lib.id, file_name=name, file_ext=Path(name).suffix,
                        title="qzguess", format="book", tags_defaulted=True,
                        creators_json=json.dumps({"author": ["Qzann"]}), **more)
            db.add(row)
            db.flush()
            library.mark_unsure(row, {"title", "creators"})
            return row

        main = book("qzguess.epub", series_name="qzguess")
        library.assign_series(db, main, lib)
        bid = main.id
        pid, tid = (book(f"qzguess.{ext}", series_name="qzguess", book_id=bid, file_role="format").id for ext in ("pdf", "mobi"))
    _kind([_title_fix(bid, "qzguess", "A proper title")])
    done = _all_of()
    with session_scope() as db:
        assert [library.unsure_fields(db.get(Comic, i)) for i in (bid, pid, tid)] == [{"creators"}] * 3
        third = db.get(Comic, tid)
        third.title = "Typed since"
        library.lock(third, "title")
        db.get(Comic, bid).creators_json = json.dumps({"author": ["Ann Typed"]})
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        main, second, third = (db.get(Comic, i) for i in (bid, pid, tid))
        assert (main.title, second.title, third.title) == ("qzguess", "qzguess", "Typed since")
        assert library.unsure_fields(main) == {"title"}  # the author got a better value meanwhile
        assert library.unsure_fields(second) == {"title", "creators"} and library.unsure_fields(third) == {"creators"}


def test_the_undo_brings_the_end_of_a_range_back(libs):  # noqa: F811
    with session_scope() as db:
        comic = _comic(db, "Qzrange", number="1", number_value=1.0, number_kind="chapter", number_last="10")
        cid = comic.id
    _kind([Fix("comic", cid, "Qzrange", {"number": "1"}, {"number": "2"}, "")])
    done = _all_of()
    with session_scope() as db:
        assert (db.get(Comic, cid).number, db.get(Comic, cid).number_last) == ("2", None)
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.number, comic.number_value, comic.number_last) == ("1", 1.0, "10")


def test_a_book_name_taken_back_stays_when_the_file_is_read_again(libs):  # noqa: F811
    """The undo leaves no lock, and the scanner would read the same cycle out of the title once more."""
    from app.services.scanner import process_file
    from tests.test_trash_and_dump import import_file

    title = "Qzharbour 02 - Qzstorm"
    with session_scope() as db:
        lib = _books_lib(db, libs)
        book = import_file(db, bookfiles.make_epub(Path(lib.path) / f"{title}.epub", title, ["Jan Zorn"]))
        assert (book.title, book.series_name, book.number) == ("Qzstorm", "Qzharbour", "2")
        book.title = book.series_name = title  # as an older version stored it
        book.number = book.number_value = None
        library.assign_series(db, book, lib)
        library.save_sidecar(db, book)
        bid = book.id
    _kind([Fix("comic", bid, title, {"title": title, "series_name": title, "number": None},
               {"title": "Qzstorm", "series_name": "Qzharbour", "number": "2"}, "")])
    done = _all_of()

    def read_again() -> tuple:
        with session_scope() as db:
            book = db.get(Comic, bid)
            path = Path(book.path)
            path.write_bytes(path.read_bytes() + b"\n")
            process_file(db, book.library, path, path.stat())
            return book.title, book.series_name, book.number, library.locked_fields(book)

    assert read_again() == ("Qzstorm", "Qzharbour", "2", set())
    assert _undo(done["run_id"])["done"] == 1
    assert read_again() == (title, title, None, set())
    with session_scope() as db:  # another book under the id of one that is gone was never renamed
        assert book_titles.declined(db, bid) == {bid} <= book_titles.declined(db)
        db.get(Comic, bid).added_at = utcnow()
        assert bid not in book_titles.declined(db) | book_titles.declined(db, bid)


def test_a_series_name_takes_its_key_and_its_comics_along(libs):  # noqa: F811
    with session_scope() as db:
        one, two = _comic(db, "Qzser 1", "Qzser wrong"), _comic(db, "Qzser 2", "Qzser wrong")
        library.lock(two, "series_name")  # typed by the user
        sid, one_id, two_id = one.series_id, one.id, two.id
        db.get(Series, sid).year = 1999
    _kind([Fix("series", sid, "Qzser wrong", {"name": "Qzser wrong", "year": 1999},
               {"name": "Qzser right", "year": 2003}, "")])
    done = _all_of()
    with session_scope() as db:
        series = db.get(Series, sid)
        assert (series.name, series.key, series.year) == ("Qzser right", "qzserright", 2003)
        assert not series.name_locked and not series.year_locked
        assert (db.get(Comic, one_id).series_name, db.get(Comic, two_id).series_name) == ("Qzser right", "Qzser wrong")
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        series = db.get(Series, sid)
        assert (series.name, series.key, series.year) == ("Qzser wrong", "qzserwrong", 1999)
        assert db.get(Comic, one_id).series_name == "Qzser wrong"
        series.name_locked, series.name_locked_by = True, "owner"
        series.year_locked, series.year_locked_by = True, "rule"
        assert correction_writes.locked("series", series, ["name", "year"]) == ["name"]  # the run rule is no user


def test_audiobooks_and_courses(libs, monkeypatch):  # noqa: F811
    drawn = []
    monkeypatch.setattr(videos, "store_cover", lambda c, data: drawn.append((c.id, c.title, data)))
    with session_scope() as db:
        book = Audiobook(library_id=_lib(db, "audiobook", "Corrected listening").id, path="/nowhere/qzaudio",
                         title="qzaudio", series_index=2.0)
        course = VideoCourse(library_id=_lib(db, "video", "Corrected courses").id, path="/nowhere/qzcourse",
                             title="qzcourse")
        db.add_all([book, course])
        db.flush()
        audiobooks.lock(book, ["title"])
        aid, vid = book.id, course.id
    _kind([Fix("audiobook", aid, "qzaudio", {"title": "qzaudio", "series_index": 2.0},
               {"title": "Heard", "series_index": 3.0}, ""),
           Fix("course", vid, "qzcourse", {"title": "qzcourse"}, {"title": "Seen"}, "")])
    corrections.scan()
    assert {r["entity"]: r["sure"] for r in _open()} == {"audiobook": False, "course": True}
    done = _apply([r["id"] for r in _open()])
    with session_scope() as db:
        assert (db.get(Audiobook, aid).title, db.get(Audiobook, aid).series_index) == ("Heard", 3.0)
        assert db.get(VideoCourse, vid).title == "Seen"
    assert _undo(done["run_id"])["done"] == 2
    with session_scope() as db:
        assert (db.get(Audiobook, aid).title, db.get(VideoCourse, vid).title) == ("qzaudio", "qzcourse")
    assert drawn == [(vid, "Seen", None), (vid, "qzcourse", None)]


def test_a_kind_with_its_own_writing(libs):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzown").id
        db.get(Comic, cid).tags = [Tag(kind="tag", name=n) for n in ("qz-a", "qz-b")]

    def tags(db, fix):
        return {"tags": sorted(t.name for t in db.get(Comic, fix.entity_id).tags)}

    def write(db, fix):
        comic = db.get(Comic, fix.entity_id)
        gone = [t.id for t in comic.tags if t.name not in fix.new["tags"]]
        comic.tags = [t for t in comic.tags if t.id not in gone]
        return {"gone": gone, "comic_ids": [comic.id]}

    def back(db, fix):
        db.get(Comic, fix.entity_id).tags += [db.get(Tag, i) for i in fix.kept["gone"]]

    _kind([Fix("comic", cid, "Qzown", {"tags": ["qz-a", "qz-b"]}, {"tags": ["qz-a"]}, "")], apply=write, undo=back,
          current=tags)
    done = _all_of()
    with session_scope() as db:
        assert tags(db, Fix("comic", cid, "", {}, {}, "")) == {"tags": ["qz-a"]}
    assert _undo(done["run_id"])["done"] == 1
    with session_scope() as db:
        assert tags(db, Fix("comic", cid, "", {}, {}, "")) == {"tags": ["qz-a", "qz-b"]}
    # the user's lock on the tags has two names
    with session_scope() as db:
        for name in ("tags", "default_tags"):
            comic = Comic(locked_fields_json=json.dumps([name]))
            assert correction_writes.locked("comic", comic, ["tags", "title"]) == ["tags"]
    # a kind that is gone cannot undo what only it can write
    with session_scope() as db:
        assert corrections.offer_again(db, [db.scalar(select(Correction.id))]) == 1
    done = _apply([r["id"] for r in _open()])
    corrections.KINDS.clear()
    assert _undo(done["run_id"])["skipped"][0]["reason"] == corrections.NO_KIND


# --- what is left alone --------------------------------------------------------------------------------------------

def test_changed_locked_and_gone_values_are_skipped_and_reported(libs):  # noqa: F811
    with session_scope() as db:
        good, changed, locked, gone, odd = (_comic(db, f"Qzskip {n}").id for n in range(5))
    _kind([_title_fix(cid, f"Qzskip {n}", f"New {n}") for n, cid in enumerate((good, changed, locked, gone))]
          + [Fix("comic", odd, "Qzskip 4", {"format": "issue"}, {"format": "book"}, "")])
    corrections.scan()
    ids = {r["entity_id"]: r["id"] for r in _open()}
    with session_scope() as db:
        db.get(Comic, changed).title = "The user's"
        library.lock(db.get(Comic, locked), "title")
        db.delete(db.get(Comic, gone))
    done = _apply([ids[c] for c in (changed, locked, gone, odd, good)])
    assert done["done"] == 1
    reasons = {s["id"]: s["reason"] for s in done["skipped"]}
    assert reasons == {ids[changed]: corrections.CHANGED, ids[locked]: corrections.LOCKED, ids[gone]: corrections.GONE,
                       ids[odd]: "This format is not used in this library"}
    assert {r["entity_id"] for r in _open()} == {locked, odd}  # out of date: off the list
    corrections.scan()
    assert {r["entity_id"]: r["sure"] for r in _open()} == {locked: False, odd: True}
    # the administrator ticks the locked one
    again = _apply([r["id"] for r in _open() if r["entity_id"] == locked])
    assert again["done"] == 1
    # an undo only takes back its own values
    with session_scope() as db:
        db.get(Comic, good).title = "The user's"
        library.lock(db.get(Comic, good), "title")
        notes = {r["id"]: r for r in corrections.runs(db)}
        assert len(notes[done["run_id"]]["notes"]) == 4 and notes[done["run_id"]]["applied"] == 1
    assert _undo(done["run_id"])["skipped"][0]["reason"] == corrections.LOCKED_SINCE
    with session_scope() as db:
        db.get(Comic, good).locked_fields_json = "[]"
    assert _undo(done["run_id"])["skipped"][0]["reason"] == corrections.CHANGED_SINCE
    assert _undo(again["run_id"])["done"] == 1  # its lock is as old as the correction


def test_a_value_the_library_reads_another_way_is_not_written(libs):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzodd").id
    _kind([Fix("comic", cid, "Qzodd", {"series_name": "Qzodd"}, {"series_name": "Qzodd  spaced"}, "")])
    assert _all_of()["skipped"][0]["reason"] == corrections.NOT_KEPT
    with session_scope() as db:
        assert db.get(Comic, cid).series_name == "Qzodd"


def test_an_id_given_to_another_item_is_not_touched(libs):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzreused").id
    _kind([_title_fix(cid, "Qzreused", "Right")])
    done = _all_of()
    with session_scope() as db:
        lib = db.get(Comic, cid).library
        db.delete(db.get(Comic, cid))
        db.flush()
        db.add(Comic(id=cid, path="/nowhere/other.cbz", library_id=lib.id, file_name="other.cbz", file_ext=".cbz",
                     title="Right", series_name="Other", tags_defaulted=True))
    assert _undo(done["run_id"])["skipped"][0]["reason"] == corrections.GONE


def test_a_book_whose_main_file_is_another_one_since_keeps_its_values(libs):  # noqa: F811
    from app.services import book_files

    with session_scope() as db:
        lib = _books_lib(db, libs)
        a, b = (Comic(path=f"{lib.path}/qzmain.{ext}", library_id=lib.id, file_name=f"qzmain.{ext}", file_ext=f".{ext}",
                      title="Qzmain", series_name="Qzmain", format="book", tags_defaulted=True, language="de",
                      language_source="ocr") for ext in ("pdf", "epub"))
        db.add_all([a, b])
        db.flush()
        library.assign_series(db, a, lib)
        book_files.link(db, b, a, "format", sidecar=False)
        aid, bid = a.id, b.id
    _kind([Fix("comic", cid, "Qzmain", {"language": "de"}, {"language": "en"}, "") for cid in (aid, bid)])
    done = _all_of()
    assert done["done"] == 2  # the book, and another format of it for itself
    with session_scope() as db:
        book_files.make_main(db, db.get(Comic, bid))
    undone = _undo(done["run_id"])
    assert undone["done"] == 1 and [s["reason"] for s in undone["skipped"]] == [corrections.NOT_MAIN]
    with session_scope() as db:  # the format was corrected for itself, and is the book now
        assert (db.get(Comic, aid).language, db.get(Comic, bid).language) == ("en", "de")
        book_files.make_main(db, db.get(Comic, aid))
    assert _undo(done["run_id"])["done"] == 1  # the main file again


def test_a_refused_correction_stays_away_until_its_value_differs(libs, client):  # noqa: F811
    with session_scope() as db:
        a, b = _comic(db, "Qzleft a").id, _comic(db, "Qzleft b").id
    fixes = [_title_fix(a, "Qzleft a", "A"), _title_fix(b, "Qzleft b", "B")]
    _kind(lambda db: fixes)
    corrections.scan()
    ids = {r["entity_id"]: r["id"] for r in _open()}
    assert client.post(f"{URL}/leave", json={"kind": "fake", "ids": [ids[a]]}, headers=H).json() == {"left": 1}
    run = _apply([ids[b]])["run_id"]
    _undo(run)
    assert corrections.scan() == {"open": 0, "new": 0, "failed": 0}  # left, and undone
    left = client.get(f"{URL}/items", params={"kind": "fake", "state": "left"}).json()
    assert {i["entity_id"]: i["status"] for i in left["items"]} == {a: "left", b: "undone"}
    assert client.get(URL).json()["kinds"][0]["left"] == 2
    body = {"kind": "fake", "every": True, "up_to": 2 ** 40}
    assert client.post(f"{URL}/leave", json=body, headers=H).status_code == 400  # nothing is waiting
    fixes[0] = _title_fix(a, "Qzleft a", "A better one")
    assert corrections.scan()["open"] == 1
    # offered again: the undone one as a new row, its run keeps the old one; the left one has another value by now
    res = client.post(f"{URL}/offer-again", json={"ids": [i["id"] for i in left["items"]]}, headers=H)
    assert res.json() == {"offered": 1}
    assert sorted(r["new"]["title"] for r in _open()) == ["A better one", "B"]
    assert client.get(f"{URL}/runs/{run}").json()["items"][0]["status"] == "undone"
    assert corrections.scan() == {"open": 2, "new": 0, "failed": 0}


# --- the API and the jobs -------------------------------------------------------------------------------------------

def test_applying_every_ticked_one_and_undoing_one(libs, client):  # noqa: F811
    with session_scope() as db:
        ids = [_comic(db, f"Qztick {n}").id for n in range(4)]
    fixes = [_title_fix(cid, f"Qztick {n}", f"T{n}", sure=n != 3) for n, cid in enumerate(ids)]
    _kind(lambda db: fixes[:3] + fixes[4:] if len(fixes) > 4 else fixes[1:])
    corrections.scan()
    kind = client.get(URL).json()["kinds"][0]
    assert (kind["count"], kind["sure"], kind["label"]) == (3, 2, "Label of fake")
    page = client.get(f"{URL}/items", params={"kind": "fake", "offset": 1, "limit": 1}).json()
    assert page["total"] == 3 and [i["label"] for i in page["items"]] == ["Qztick 2"]
    rows = {r["entity_id"]: r["id"] for r in _open()}
    fixes.append(_title_fix(ids[0], "Qztick 0", "Came later"))
    fixes[3] = _title_fix(ids[3], "Qztick 3", "T3", sure=False)
    _kind(lambda db: [*fixes[1:4], fixes[4]])
    corrections.scan()  # one more ticked row the page does not know about
    body = {"kind": "fake", "ticked": True, "without": [rows[ids[1]]], "up_to": kind["newest"]}
    done = client.post(f"{URL}/apply", json=body, headers=H).json()
    assert done["done"] == 1 and done["skipped"] == []
    log = client.get(f"{URL}/runs").json()["items"][0]
    assert (log["applied"], log["undone"], log["by"]) == (1, 0, "fast-admin")
    item = client.get(f"{URL}/runs/{log['id']}").json()["items"][0]
    assert item["new"] == {"title": "T2"} and item["status"] == "applied"
    assert client.post(f"{URL}/{item['id']}/undo", headers=H).json()["done"] == 1
    assert client.post(f"{URL}/{item['id']}/undo", headers=H).status_code == 400
    assert client.post(f"{URL}/runs/{log['id']}/undo", headers=H).status_code == 400
    with session_scope() as db:
        assert [db.get(Comic, cid).title for cid in ids] == [f"Qztick {n}" for n in range(4)]


def test_applying_the_whole_list_takes_the_doubtful_ones_too(libs, client):  # noqa: F811
    with session_scope() as db:
        ids = [_comic(db, f"Qzall {n}").id for n in range(4)]
    fixes = [_title_fix(cid, f"Qzall {n}", f"A{n}", sure=n == 0) for n, cid in enumerate(ids)]
    _kind(lambda db: fixes[:shown])
    shown = 3
    corrections.scan()
    newest = client.get(URL).json()["kinds"][0]["newest"]
    rows = {r["entity_id"]: r["id"] for r in _open()}
    shown = 4
    corrections.scan()  # one more row the page does not know about
    body = {"kind": "fake", "every": True, "without": [rows[ids[1]]], "up_to": newest}
    done = client.post(f"{URL}/apply", json=body, headers=H).json()
    assert done["done"] == 2 and done["skipped"] == []
    with session_scope() as db:
        assert [db.get(Comic, cid).title for cid in ids] == ["A0", "Qzall 1", "A2", "Qzall 3"]


def test_every_run_can_be_reached_however_many_there_are(client):
    with session_scope() as db:
        ids = [corrections.start_run(db, "fake", by="tester") for _ in range(corrections.SHOWN_RUNS * 2 + 3)]
    seen, before = [], 0
    while page := client.get(f"{URL}/runs", params={"before": before}).json()["items"]:
        seen += [r["id"] for r in page]
        before = seen[-1]
        assert len(page) <= corrections.SHOWN_RUNS
    assert seen == ids[::-1]
    assert client.get(f"{URL}/runs").json()["total"] == len(ids)
    assert client.get(f"{URL}/runs", params={"before": -1}).status_code == 400


def test_many_corrections_are_written_and_undone_by_a_job(libs, client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(corrections, "INLINE_MAX", 1)
    with session_scope() as db:
        ids = [_comic(db, f"Qzjob {n}").id for n in range(3)]
    _kind([_title_fix(cid, f"Qzjob {n}", f"J{n}") for n, cid in enumerate(ids)])
    corrections.scan()
    body = {"kind": "fake", "ids": [r["id"] for r in _open()]}
    res = client.post(f"{URL}/apply", json=body, headers=H).json()
    assert res["queued"] == 3
    ctx = jobs.JobContext(res["job_id"])
    params = {"run_id": res["run_id"], "ids": body["ids"]}
    assert client.get(URL).json()["writing"] is True
    assert jobs.HANDLERS["corrections_apply"](ctx, params) == "Corrections applied: 3, left out: 0"
    # after a restart it goes through the list again and writes nothing twice
    assert jobs.HANDLERS["corrections_apply"](ctx, params) == "Corrections applied: 0, left out: 0"
    undo = client.post(f"{URL}/runs/{res['run_id']}/undo", headers=H).json()
    assert undo["queued"] == 3
    with session_scope() as db:
        params = json.loads(db.get(Job, undo["job_id"]).params_json)
        assert params["ids"] == sorted(body["ids"], reverse=True)  # the last one first
    assert jobs.HANDLERS["corrections_undo"](ctx, params) == "Corrections undone: 3, left out: 0"
    with session_scope() as db:
        assert [db.get(Comic, cid).title for cid in ids] == [f"Qzjob {n}" for n in range(3)]
    assert set(corrections.JOBS) <= jobs.AUTO_RESUME and not set(corrections.JOBS) & jobs.FILE_CHANGING


def test_a_busy_dump_is_an_answer_not_an_empty_run(libs, client, monkeypatch):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzbusy").id
    _kind([_title_fix(cid, "Qzbusy", "Free")])
    corrections.scan()
    monkeypatch.setattr(corrections, "acquire_for_owner", lambda wait: False)
    body = {"kind": "fake", "ids": [r["id"] for r in _open()]}
    assert client.post(f"{URL}/apply", json=body, headers=H).status_code == 409
    assert client.get(f"{URL}/runs").json() == {"total": 0, "items": []} and len(_open()) == 1


def test_only_administrators_and_only_sound_requests(libs, client):  # noqa: F811
    from fastapi.testclient import TestClient

    from app.main import app
    from app.security import hash_password

    _kind([])
    corrections.scan()
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "qzreader")) is None:
            db.add(User(username="qzreader", password_hash=hash_password("qzreader-pass-1"), is_admin=False))
    reader = TestClient(app)
    calls = [("get", ""), ("get", "/items?kind=fake"), ("get", "/runs/1"), ("post", "/run"), ("post", "/apply"),
             ("post", "/leave"), ("post", "/offer-again"), ("post", "/runs/1/undo"), ("post", "/1/undo")]
    for method, path in calls:
        assert reader.request(method, URL + path, headers=H).status_code == 401
    reader.post("/api/auth/login", json={"username": "qzreader", "password": "qzreader-pass-1"}, headers=H)
    for method, path in calls:
        assert reader.request(method, URL + path, headers=H).status_code == 403
    assert reader.get("/api/auth/status").json()["corrections_pending"] == 0
    for path in ("/items", "/items?kind=fake&limit=0", "/items?kind=fake&limit=201", "/items?kind=fake&offset=-1",
                 "/items?kind=fake&state=applied", "/runs/0", f"/runs/{2 ** 70}"):
        assert client.get(URL + path).status_code in (400, 422), path
    assert client.get(f"{URL}/items?kind=nothing").status_code == 404
    assert client.get(f"{URL}/runs/999999").status_code == 404
    for path, body, status in (("/apply", {"kind": "fake"}, 400), ("/apply", {"kind": "nothing", "ids": [1]}, 404),
                               ("/apply", {"kind": "fake", "ids": [0]}, 400), ("/apply", {}, 400),
                               ("/apply", {"kind": "fake", "ids": ["x"]}, 400), ("/leave", {"kind": "fake"}, 400),
                               ("/apply", {"kind": "fake", "ids": [999999]}, 400),
                               ("/offer-again", {"ids": [-1]}, 400), ("/runs/999999/undo", {}, 404),
                               ("/999999/undo", {}, 404)):
        assert client.post(URL + path, json=body, headers=H).status_code in (status, 422 if status == 400 else status), \
            (path, body)


def test_an_update_looks_once_and_tells_the_administrators(libs, client, monkeypatch):  # noqa: F811
    assert corrections.queue_if_new() is None  # nothing to ask
    with session_scope() as db:
        cid = _comic(db, "Qznews").id
    fixes = [_title_fix(cid, "Qznews", "News")]
    _kind(lambda db: fixes)
    assert corrections.queue_if_new() and corrections.queue_if_new() is None  # one is waiting
    assert client.post(f"{URL}/run", headers=H).json() == {"already": True}
    with session_scope() as db:
        assert db.scalar(select(Job.priority).where(Job.type == "corrections_scan")) == jobs.TIER_BACKGROUND
        db.execute(delete(Job).where(Job.type == "corrections_scan"))
    assert jobs.HANDLERS["corrections_scan"](jobs.JobContext(1), {}) == "Corrections to look through: 1, new: 1"
    assert corrections.queue_if_new() is None
    status = client.get("/api/auth/status").json()
    assert status["corrections_pending"] == 1 and status["upgrades_pending"] >= 1
    task = next(t for t in client.get("/api/admin/upgrades").json() if t["key"] == "corrections")
    assert task["count"] == 1 and task["review"] == "/admin/tools#corrections"
    client.post("/api/admin/upgrades/corrections/dismiss", headers=H)
    assert client.get("/api/auth/status").json()["corrections_pending"] == 0
    corrections.scan()
    assert client.get("/api/auth/status").json()["corrections_pending"] == 0  # nothing new
    monkeypatch.setattr(corrections, "APP_VERSION", "999.0")
    fixes[0] = _title_fix(cid, "Qznews", "Fresh news")
    assert corrections.queue_if_new()
    corrections.scan()
    assert client.get("/api/auth/status").json()["corrections_pending"] == 1


# --- cut off and stopped --------------------------------------------------------------------------------------------

class Killed(BaseException):
    """The process ends here: nothing after it runs."""


def _job(kind: str) -> Job:
    with session_scope() as db:
        return db.scalars(select(Job).where(Job.type == kind).order_by(Job.id.desc())).first()


def test_a_search_that_was_cut_off_goes_on_with_the_kind_it_was_at(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzcut").id
    asked, die = [], [True]

    def kind(key: str, order: int, new: str):
        def propose(_db):
            asked.append(key)
            if key == "second" and die:
                raise Killed()
            yield _title_fix(cid, "Qzcut", new)
        _kind(propose, key, order=order)

    kind("first", 1, "One"), kind("second", 2, "Two"), kind("third", 3, "Three")

    def start_and_die() -> None:
        job_id = jobs.enqueue(corrections.JOB_SCAN, by_owner=True)
        with session_scope() as db:
            db.get(Job, job_id).status = "running"
        with pytest.raises(Killed):
            corrections.scan(jobs.JobContext(job_id, corrections.JOB_SCAN, jobs.TIER_OWNER), {})

    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda: None)
    start_and_die()
    jobs._recover()  # the next start
    again = _job(corrections.JOB_SCAN)
    assert again.status == "queued" and again.retry_of
    die.clear()
    jobs._run(again.id)
    assert _job(corrections.JOB_SCAN).message == "Corrections to look through: 3, new: 3"  # the first kind's counts too
    assert asked == ["first", "second", "second", "third"]
    # cut off by an update: every kind is asked by the new rules
    asked.clear(), die.append(True)
    start_and_die()
    monkeypatch.setattr(corrections, "APP_VERSION", "999.0")
    jobs._recover()
    die.clear()
    jobs._run(_job(corrections.JOB_SCAN).id)
    assert asked == ["first", "second", "first", "second", "third"]


def test_a_kind_reads_its_items_in_portions_and_hears_a_stop(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(corrections, "CHUNK", 2)
    with session_scope() as db:
        ids = [_comic(db, f"Qzportion {i}").id for i in range(5)]
    seen: list[tuple[int, bool]] = []

    def propose(db):
        for comic in corrections.in_portions(db, select(Comic).where(Comic.id.in_(ids)), Comic.id):
            if seen and len(seen) % 2 == 0:
                assert pauses, "nothing between two portions"
            seen.append(comic.id)
            yield _title_fix(comic.id, comic.title, f"New {comic.id}")

    pauses = []
    real = corrections.pause
    monkeypatch.setattr(corrections, "pause", lambda db: (pauses.append(len(seen)), real(db)))
    _kind(propose)
    assert corrections.scan() == {"open": 5, "new": 5, "failed": 0}
    assert seen == ids and pauses == [2, 4]  # and the read of the database ended there
    seen.clear(), pauses.clear()
    job_id = jobs.enqueue(corrections.JOB_SCAN, by_owner=True)

    def stop_there(db):
        pauses.append(len(seen))
        assert db.commit() is None and not db.in_transaction()
        jobs._stop.set()
        real(db)

    monkeypatch.setattr(corrections, "pause", stop_there)
    try:
        jobs._run(job_id)
    finally:
        jobs._stop.clear()
    row = _job(corrections.JOB_SCAN)
    assert row.status == "queued" and json.loads(row.params_json)[jobs.REST_IDS] == ["fake"] and len(seen) == 2
    assert len(_open()) == 5  # the list it had


def test_an_apply_that_steps_aside_before_its_first_correction_keeps_its_run(libs):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qzaside").id
    _kind([_title_fix(cid, "Qzaside", "Later")])
    corrections.scan()
    ids = [r["id"] for r in _open()]
    with session_scope() as db:
        run_id = corrections.start_run(db, "fake", by="tester")
    job_id = jobs.enqueue(corrections.JOB_APPLY, {"run_id": run_id, "ids": ids}, by_owner=True)
    jobs._stop.set()
    try:
        jobs._run(job_id)  # the app stops as the job begins
    finally:
        jobs._stop.clear()
    assert _job(corrections.JOB_APPLY).status == "queued"
    jobs._run(job_id)
    assert _job(corrections.JOB_APPLY).message == "Corrections applied: 1, left out: 0"
    with session_scope() as db:
        assert db.get(Comic, cid).title == "Later" and corrections.runs(db)[0]["applied"] == 1


def test_an_apply_stopped_by_the_user_before_its_first_correction_leaves_no_run(libs):  # noqa: F811
    with session_scope() as db:
        cid = _comic(db, "Qznorun").id
    _kind([_title_fix(cid, "Qznorun", "Never")])
    corrections.scan()
    with session_scope() as db:
        run_id = corrections.start_run(db, "fake", by="tester")
        job = Job(type=corrections.JOB_APPLY, status="running")
        db.add(job)
        db.flush()
        ctx = jobs.JobContext(job.id, corrections.JOB_APPLY)
    with session_scope() as db:
        jobs._stop_requests.add(ctx.job_id)
        try:
            with pytest.raises(jobs.JobStopped):
                corrections.apply(db, run_id, [r["id"] for r in _open()], ctx)
        finally:
            jobs._stop_requests.discard(ctx.job_id)
        assert corrections.runs(db) == []


# --- plugging in a kind ---------------------------------------------------------------------------------------------

def test_every_module_that_registers_a_kind_is_listed(monkeypatch):
    monkeypatch.undo()
    named = {str(p.relative_to(APP / "services").with_suffix("")).replace("/", ".")
             for p in (APP / "services").rglob("*.py")
             if p.stem != "corrections"
             and re.search(r"\bcorrections\.register\(|\bregister\(\s*Kind\(", p.read_text("utf-8"))}
    assert named == set(corrections.PROVIDERS)


def test_every_kind_has_polish_words(monkeypatch):
    monkeypatch.undo()
    words = WORDS.read_text("utf-8")
    for kind in corrections.load().values():
        for text in (kind.label, kind.hint):
            keys = (json.dumps(text, ensure_ascii=False), text)  # prettier writes a one-word key without quotes
            assert any(f"\n  {key}:" in words for key in keys), f"no Polish for {text!r}"
