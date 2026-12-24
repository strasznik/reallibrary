"""1.4: one evidence model for what a Dump file is (services/kind_evidence.py): every source votes, strong votes that
agree decide with a certainty, strong votes that disagree are a conflict that keeps the proposal where it is, weak
votes leave the 1.3 rules in charge, and the user's choice always wins. The network sources (the ISBN lookup of every
Dump file, the ComicVine search of a book-looking file, the AI's question; services/dump_kind_check.py) are mocked.
All files, names, ISBNs and answers are invented here."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, IsbnCache, Job, Library, OrganizeItem, Series, Setting
from app.services import dump_kind_check, isbn_lookup, kind_evidence as ke, organizer
from tests.test_dump_text_pdf import _dump, _kind, _novel, _propose, _record, _scanned
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

ISBN = "9780306406157"  # a valid invented test ISBN
NOT_STORED = object()
S, W = ke.STRONG, ke.WEAK


@pytest.fixture(autouse=True)
def _forget_rows(libs):  # noqa: F811
    """The rows, files, cache rows and settings these tests made go again (the test database is shared)."""
    with session_scope() as db:
        last = db.scalar(select(func.max(Comic.id))) or 0
        last_of = {model: db.scalar(select(func.max(model.id))) or 0 for model in (Series, Library)}
        last_job = db.scalar(select(func.max(Job.id))) or 0
        before = {k: (settings_store.get_setting(db, k) if settings_store.is_stored(db, k) else NOT_STORED)
                  for k in ("ai_kind_vote", "ai_providers", "comicvine_api_key", "comicvine_auto", "manga_publishers",
                            "auto_ai_fill", dump_kind_check.USED, dump_kind_check.AT)}
    dump_kind_check.forget_mode()
    yield
    dump_kind_check.forget_mode()
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id > last)):
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)):
                db.delete(item)
            Path(comic.path).unlink(missing_ok=True)
            db.delete(comic)
        for model, last_id in last_of.items():
            db.flush()
            for row in db.scalars(select(model).where(model.id > last_id)):
                db.delete(row)
        for job in db.scalars(select(Job).where(Job.id > last_job, Job.type == "dump_analyze", Job.status == "queued")):
            job.status = "done"  # never run in tests: its files are gone and their ids come back for others
        for row in db.scalars(select(IsbnCache).where(IsbnCache.key.like(f"%:{ISBN}"))):
            db.delete(row)
        for key, value in before.items():
            if value is NOT_STORED:
                row = db.get(Setting, key)
                if row is not None:
                    db.delete(row)
            else:
                settings_store.set_setting(db, key, value)


def v(source, kind, strength=S, reason="r"):
    return ke.Vote(source, kind, strength, reason)


# --- the combination rules ------------------------------------------------------------------------------------------

def test_strong_votes_that_agree_decide_with_their_certainty():
    assert ke.combine([v("comicvine", "comic")]) == ke.Decision("comic", 1, sources=("comicvine",))
    two = ke.combine([v("comicvine", "comic"), v("isbn", "comic"), v("file", "book", W)])
    assert two.kind == "comic" and two.certainty == 2 and not two.conflict
    three = ke.combine([v("comicvine", "comic"), v("isbn", "comic"), v("ai", "comic")])
    assert three.certainty == 3 and three.as_dict() == {"kind": "comic", "certainty": 3, "of": 3, "conflict": False,
                                                        "kinds": []}


def test_comic_and_manga_agree_and_manga_wins():
    d = ke.combine([v("comicvine", "comic"), v("isbn", "manga")])
    assert d.kind == "manga" and d.certainty == 2 and not d.conflict


def test_strong_votes_of_different_kinds_are_a_conflict():
    d = ke.combine([v("isbn", "book"), v("comicvine", "manga"), v("ai", "comic")])
    assert d.conflict and d.kind is None and d.certainty == 0 and d.kinds == ("book", "manga")


def test_weak_votes_alone_decide_nothing():
    assert ke.combine([v("file", "book", W), v("ai", "comic", W), v("isbn", None, W)]) == ke.Decision()
    assert ke.combine([]) == ke.Decision()


def test_a_catalogue_book_is_weak_for_a_comic_archive(libs):  # noqa: F811
    with session_scope() as db:
        _record(db, ISBN, "openlibrary", {"title": "x", "subjects": ["Fiction", "Adventure"]})
        assert ke.isbn_vote(db, ISBN, ".cbz") == v("isbn", "book", W, ke.ISBN_SUBJECTS)
        assert ke.isbn_vote(db, ISBN, ".pdf") == v("isbn", "book", S, ke.ISBN_SUBJECTS)
        _record(db, ISBN, "google", {"title": "x", "subjects": ["Comics & Graphic Novels / General"]})
        assert ke.isbn_vote(db, ISBN, ".cbz") == v("isbn", "comic", S, ke.ISBN_SUBJECTS)  # a comic subject stays strong


def test_a_record_without_subjects_is_a_weak_vote_of_no_kind(libs):  # noqa: F811
    with session_scope() as db:
        assert ke.isbn_vote(db, ISBN, ".pdf") is None
        _record(db, ISBN, "openlibrary", {"title": "x", "subjects": []})
        assert ke.isbn_vote(db, ISBN, ".pdf") == v("isbn", None, W, ke.ISBN_NO_SUBJECTS)


# --- the sources on a Dump file -------------------------------------------------------------------------------------

def test_a_comicvine_link_is_a_strong_comic_or_manga_vote(libs):  # noqa: F811
    path = make_cbz(_dump(libs, "Tidewatch 004 (2022).cbz"))
    with session_scope() as db:
        comic, _item = _propose(db, path)
        assert ke.comicvine_vote(db, comic) is None
        comic.cv_issue_id = 990001
        assert ke.comicvine_vote(db, comic) == v("comicvine", "comic", S, ke.CV_ISSUE)
        comic.publisher_name = "Invented Manga House"
        db.add(_cv_volume(db, 990002, "Invented Manga House"))
        comic.cv_volume_id = 990002
        settings_store.set_setting(db, "manga_publishers", ["Invented Manga House"])
        assert ke.comicvine_vote(db, comic).kind == "manga"


def _cv_volume(db, volume_id, publisher):
    from app.models import CvCache, utcnow
    from app.services.comicvine import volume_cache_key

    key = volume_cache_key(volume_id)
    row = db.get(CvCache, key)
    if row is not None:
        db.delete(row)
        db.flush()
    return CvCache(key=key, payload=json.dumps({"id": volume_id, "name": "Tidewatch", "publisher": {"name": publisher}}),
                   fetched_at=utcnow())


def test_strong_votes_decide_over_the_text_layer(libs):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Harbour Lanterns.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"  # the 1.3 rule: text on its pages
        ke.store(comic, comicvine={"kind": "comic", "strong": True, "volume": 1, "name": "Harbour Lanterns"})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic" and item.format != "book"
        card = ke.card(db, item, comic)
        assert card["decision"] == {"kind": "comic", "certainty": 1, "of": 3, "conflict": False, "kinds": [],
                                    "followed": True}
        assert {"source": "file", "kind": "book", "strength": "weak", "reason": "file_text"} in card["votes"]


def test_a_conflict_keeps_the_current_library_and_shows_the_choice(libs):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Quiet Moorings.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"
        comic.isbn = ISBN
        _record(db, ISBN, "bn", {"title": "Quiet Moorings", "subjects": ["Powieść"]})  # catalogue: book
        ke.store(comic, ai={"kind": "comic", "confidence": 0.95})  # AI: comic
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "book"  # kept where it was
        card = ke.card(db, item, comic)
        assert card["decision"]["conflict"] and card["decision"]["kinds"] == ["book", "comic"]
        # a proposal already in Comics stays there under the same conflict
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        item.library_id = comics.id
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic"


def test_the_users_choice_wins_and_hides_the_votes(libs):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Salt Letters.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        ke.store(comic, comicvine={"kind": "comic", "strong": True}, ai={"kind": "comic", "confidence": 0.9})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic"
        books = _books_lib(db, libs)
        organizer.update_item(db, item, {"library_id": books.id})  # the conflict button: an ordinary edit
        db.flush()
        organizer.propose(db, comic)
        db.flush()
        assert item.library_id == books.id
        assert ke.card(db, item, comic) is None and ke.owner_chose(item)


def test_an_epub_outside_the_hint_folders_follows_strong_comic_votes(libs):  # noqa: F811
    path = bookfiles.make_epub(_dump(libs, "Dana Quill - Starboard Kids.epub"), "Starboard Kids", ["Dana Quill"])
    in_books = bookfiles.make_epub(_dump(libs, "Books/Dana Quill - Port Stories.epub"), "Port Stories", ["Dana Quill"])
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"
        ke.store(comic, ai={"kind": "comic", "confidence": 0.9})
        comic.isbn = ISBN
        _record(db, ISBN, "google", {"title": "Starboard Kids", "subjects": ["Comics & Graphic Novels / Humor"]})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic" and item.format != "book"
        assert not organizer.evident_book(db, comic)  # no longer an evident book: Books does not pull it back
        assert ke.card(db, item, comic)["decision"]["certainty"] == 2
        # Dump/Books decides: the hint folder keeps its priority, the votes are not shown
        other, other_item = _propose(db, in_books)
        ke.store(other, ai={"kind": "comic", "confidence": 0.99})
        organizer.propose(db, other)
        db.flush()
        assert _kind(db, other_item) == "book" and ke.card(db, other_item, other) is None


def test_a_book_only_file_type_is_never_decided_by_votes(libs):  # noqa: F811
    path = bookfiles.make_mobi(_dump(libs, "Dana Quill - Harbour Atlas.mobi"), "Harbour Atlas", "Dana Quill")
    with session_scope() as db:
        comic, item = _propose(db, path)
        ke.store(comic, ai={"kind": "comic", "confidence": 0.99})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "book" and not ke.applies(comic)


def test_a_strong_ai_vote_alone_decides_and_a_weak_one_does_not(libs):  # noqa: F811
    path = _scanned(_dump(libs, "Garden Rangers Annual.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "comic"
        ke.store(comic, ai={"kind": "book", "confidence": 0.5})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic"
        ke.store(comic, ai={"kind": "book", "confidence": 0.9})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "book"


# --- the ISBN lookup of every Dump file ---------------------------------------------------------------------------

def test_the_isbn_lookup_asks_for_a_dump_comic_and_fills_nothing(libs, monkeypatch):  # noqa: F811
    from tests.test_v0_56_isbn_lookup import Ctx

    path = make_cbz(_dump(libs, "Copper Coast v01 (2020).cbz"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        comic.isbn = ISBN
        comic.summary = None
        db.flush()
        assert comic.format != "book"
        assert comic.id in isbn_lookup.kind_waiting(db)
        assert comic.id not in set(db.scalars(isbn_lookup.dump_books_query().with_only_columns(Comic.id)))
        cid, item_id = comic.id, item.id
    record = {"title": "Copper Coast", "subjects": ["Comics & Graphic Novels / Fantasy"],
              "description": "An invented blurb that must not be filled into a Dump comic."}

    def fetched(db, source, isbn, *, fresh=False):
        if source != "openlibrary":
            return None
        _record(db, isbn, source, record)
        return record

    monkeypatch.setattr(isbn_lookup, "record", fetched)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.isbn_lookup is None and not comic.summary  # nothing filled, the library's lookup still to come
        assert ke.stored(comic)["isbn_checked"] == ISBN and cid not in isbn_lookup.kind_waiting(db)
        assert ke.isbn_vote(db, comic.isbn, ".cbz").kind == "comic"
        assert _kind(db, db.get(OrganizeItem, item_id)) == "comic"


def test_the_kind_lookup_skips_files_the_votes_cannot_decide(libs):  # noqa: F811
    in_comics = make_cbz(_dump(libs, "Comics/Copper Coast v02 (2021).cbz"))
    chosen = make_cbz(_dump(libs, "Copper Coast v03 (2022).cbz"))
    with session_scope() as db:
        a, _ = _propose(db, in_comics)
        b, item = _propose(db, chosen)
        a.isbn = b.isbn = ISBN
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        organizer.update_item(db, item, {"library_id": comics.id})
        db.flush()
        waiting = isbn_lookup.kind_waiting(db)
        assert a.id not in waiting and b.id not in waiting


# --- the ComicVine search and the AI (dump_kind_check) --------------------------------------------------------------

class FakeCV:
    def __init__(self, volumes, issue=None):
        self.volumes, self.issue, self.searches = volumes, issue, []

    def search_volumes(self, query, limit=20):
        self.searches.append(query)
        return self.volumes

    def find_issue(self, volume_id, number):
        return self.issue


def _vol(name, publisher, year=2019, count=12):
    return {"id": 4242, "name": name, "start_year": year, "publisher": {"name": publisher}, "count_of_issues": count}


def test_a_comicvine_name_alone_is_weak_a_confirmed_volume_strong(libs):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Lantern Bay.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        answer = dump_kind_check.probe(db, FakeCV([_vol("Lantern Bay", "Invented Comics")]), comic, item)
        assert answer["kind"] == "comic" and not answer["strong"]  # the title alone: novels share titles
        item.publisher = "Invented Comics"
        answer = dump_kind_check.probe(db, FakeCV([_vol("Lantern Bay", "Invented Comics")]), comic, item)
        assert answer["strong"]
        item.publisher, item.number, item.year = "", "2", 2020
        issue = {"id": 1, "cover_date": "2020-05-01"}
        assert dump_kind_check.probe(db, FakeCV([_vol("Lantern Bay", "X")], issue), comic, item)["strong"]
        assert dump_kind_check.probe(db, FakeCV([_vol("Other Name", "X")]), comic, item) == {
            "kind": None, "name": item.series}


def _setup_sources(db, *, mode="unsure", cv=True):
    settings_store.set_setting(db, "ai_kind_vote", mode)
    settings_store.set_setting(db, "ai_providers", [{"id": "local-t", "kind": "local", "label": "Local",
                                                     "base_url": "http://127.0.0.1:9/v1", "model": "m",
                                                     "enabled": True}])
    settings_store.set_setting(db, "comicvine_api_key", "test-key" if cv else "")
    settings_store.set_setting(db, "comicvine_auto", cv)
    settings_store.set_setting(db, "auto_ai_fill", False)  # not needed: ai_kind_vote alone decides


class JobCtx:
    job_type = dump_kind_check.JOB

    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))

    def yield_point(self, *a, **k):
        pass


def _run(monkeypatch, cv: FakeCV | None, answers: list | None = None, params=None, ids=None):
    from app.services import comicvine

    asked = []

    def ask(settings, about):
        asked.append(about)
        return answers.pop(0) if answers else {"kind": None, "confidence": 0}

    monkeypatch.setattr(dump_kind_check, "ask", ask)
    monkeypatch.setattr(comicvine, "ComicVine", lambda key, manual=False: cv)
    with session_scope() as db:
        # the files of this test only (the shared test database keeps other tests' Dump files)
        result = dump_kind_check.run(db, JobCtx(), params or {"comic_ids": ids or []})
    return result, asked


def test_the_job_searches_a_book_looking_file_and_asks_the_ai_when_still_unsure(libs, monkeypatch):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Coral Streets.pdf"))
    with session_scope() as db:
        _setup_sources(db, mode="unsure")
        comic, item = _propose(db, path)
        cid, item_id = comic.id, item.id
        assert _kind(db, item) == "book" and cid in dump_kind_check.candidates(db)
    cv = FakeCV([_vol("Coral Streets", "Invented Comics")])  # the name only: weak
    result, asked = _run(monkeypatch, cv, [{"kind": "comic", "confidence": 0.92}], ids=[cid])
    assert cv.searches == ["Coral Streets"] and len(asked) == 1, result
    assert asked[0]["file_name"] == "Nell Avery - Coral Streets.pdf"
    assert asked[0]["comicvine_volume_of_this_name"]["name"] == "Coral Streets"  # ComicVine's find goes to the AI
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.kind_checked and ke.stored(comic)["ai"]["kind"] == "comic"
        assert _kind(db, db.get(OrganizeItem, item_id)) == "comic"  # re-proposed: the AI's strong vote decides
        assert cid not in dump_kind_check.candidates(db)
        assert settings_store.get_setting(db, dump_kind_check.USED)["n"] == 1


def test_a_confirmed_comicvine_volume_saves_the_ai_question(libs, monkeypatch):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Reef Patrol.pdf"))
    with session_scope() as db:
        _setup_sources(db, mode="unsure")
        comic, item = _propose(db, path)
        item.publisher = "Invented Comics"
        cid = comic.id
    _result, asked = _run(monkeypatch, FakeCV([_vol("Reef Patrol", "Invented Comics")]), ids=[cid])
    assert asked == []  # decided by ComicVine: the AI is not asked when unsure only
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert ke.stored(comic)["comicvine"]["strong"] and comic.kind_checked
        assert ke.decide(db, comic).kind == "comic"


def test_a_paused_comicvine_leaves_the_file_for_a_later_run(libs, monkeypatch):  # noqa: F811
    from app.services import comicvine

    path = _novel(_dump(libs, "Nell Avery - Glass Pier.pdf"))
    with session_scope() as db:
        _setup_sources(db, mode="off")
        comic, _item = _propose(db, path)
        cid = comic.id
    monkeypatch.setattr(comicvine, "paused_until", lambda: 9e18)
    cv = FakeCV([_vol("Glass Pier", "Invented Comics")])
    _result, asked = _run(monkeypatch, cv, ids=[cid])
    assert cv.searches == [] and asked == []
    with session_scope() as db:
        assert not db.get(Comic, cid).kind_checked  # ComicVine is wanted: asked once the pause is over


def test_the_scheduler_looks_at_most_hourly(libs, monkeypatch):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Kite Hill.pdf"))
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, params=None, **kw: queued.append(job) or 5)
    with session_scope() as db:
        _setup_sources(db, mode="unsure", cv=False)
        _propose(db, path)
        settings_store.set_setting(db, dump_kind_check.AT, 0)
    assert dump_kind_check.queue_if_due(now=10_000) == 5 and queued == [dump_kind_check.JOB]
    assert dump_kind_check.queue_if_due(now=10_000 + 60) is None  # within the hour
    with session_scope() as db:
        settings_store.set_setting(db, "ai_kind_vote", "off")
    dump_kind_check.forget_mode()
    assert dump_kind_check.queue_if_due(now=20_000) is None  # no source may be asked
    assert queued == [dump_kind_check.JOB]


def test_the_modes_of_the_ai_question(libs, monkeypatch):  # noqa: F811
    decided = make_cbz(_dump(libs, "Reef Patrol 001 (2019).cbz"))
    with session_scope() as db:
        _setup_sources(db, mode="always", cv=False)
        comic, _item = _propose(db, decided)
        comic.cv_issue_id = 990003  # decided already by ComicVine
        cid = comic.id
    _result, asked = _run(monkeypatch, None, [{"kind": "comic", "confidence": 0.9}], ids=[cid])
    assert [a["file_name"] for a in asked] == ["Reef Patrol 001 (2019).cbz"]  # "always": asked anyway
    for mode in ("click", "off"):
        with session_scope() as db:
            settings_store.set_setting(db, "ai_kind_vote", mode)
            db.get(Comic, cid).kind_checked = False
            ke.store(db.get(Comic, cid), ai=None)
        dump_kind_check.forget_mode()
        _result, asked = _run(monkeypatch, None, ids=[cid])
        assert asked == [], mode
    with session_scope() as db:  # the setting alone decides, also with the automatic AI fill off
        settings_store.set_setting(db, "ai_kind_vote", "always")
        settings_store.set_setting(db, "auto_ai_fill", False)
        assert dump_kind_check.ai_mode(db) == "always"
    with session_scope() as db:  # no provider: off whatever is stored
        settings_store.set_setting(db, "ai_kind_vote", "always")
        settings_store.set_setting(db, "ai_providers", [])
        assert dump_kind_check.ai_mode(db) == "off"
        assert not dump_kind_check._any_source(db)


def test_the_cards_button_asks_the_ai_again(libs, monkeypatch):  # noqa: F811
    path = make_cbz(_dump(libs, "Moss Harbour 002 (2018).cbz"))
    with session_scope() as db:
        _setup_sources(db, mode="click", cv=False)
        comic, item = _propose(db, path)
        ke.store(comic, ai={"kind": "comic", "confidence": 0.5})
        cid, item_id = comic.id, item.id
        queued = []
        with monkeypatch.context() as m:
            m.setattr(jobs, "enqueue", lambda job, params=None, **kw: queued.append((job, params, kw)) or 77)
            assert dump_kind_check.queue_click(db, [cid]) == 77
        assert queued == [(dump_kind_check.JOB, {"comic_ids": [cid], "force_ai": True},
                           {"by_owner": True, "dedupe": False})]
        from app.api.manage import _item_dict

        assert _item_dict(item, comic, db)["kind_evidence"]["ask_ai"] is True
    _result, asked = _run(monkeypatch, None, [{"kind": "book", "confidence": 0.85}],
                          {"comic_ids": [cid], "force_ai": True})
    assert len(asked) == 1
    with session_scope() as db:
        assert ke.stored(db.get(Comic, cid))["ai"]["kind"] == "book"
        assert not settings_store.is_stored(db, dump_kind_check.USED)  # the user's click is not counted
        assert _kind(db, db.get(OrganizeItem, item_id)) == "book"


def test_the_daily_ai_limit_holds_background_questions(libs, monkeypatch):  # noqa: F811
    from datetime import date

    path = _scanned(_dump(libs, "Nell Avery - Tin Gardens.pdf"))  # pages of pictures: a doubt
    with session_scope() as db:
        _setup_sources(db, mode="unsure", cv=False)
        comic, _item = _propose(db, path)
        cid = comic.id
        settings_store.set_setting(db, dump_kind_check.USED, {"day": date.today().isoformat(),
                                                               "n": dump_kind_check.AI_DAILY})
    result, asked = _run(monkeypatch, None, ids=[cid])
    assert asked == [] and "daily limit" in result
    with session_scope() as db:
        assert not db.get(Comic, cid).kind_checked  # asked another day


def test_saving_the_setting_checks_it_and_looks_at_the_dump_again(libs):  # noqa: F811
    from fastapi import HTTPException

    from app.api import admin

    path = make_cbz(_dump(libs, "Moss Harbour 003 (2019).cbz"))
    with session_scope() as db:
        comic, _item = _propose(db, path)
        comic.kind_checked = True
        cid = comic.id
    with session_scope() as db:
        with pytest.raises(HTTPException) as exc:
            admin.save_settings({"ai_kind_vote": "sometimes"}, db, None)
        assert exc.value.status_code == 400
    with session_scope() as db:
        before = admin.save_settings({"ai_kind_vote": "always"}, db, None)
        db.commit()
        admin.after_settings_saved(db, {"ai_kind_vote": "always"}, before)
        assert settings_store.get_setting(db, "ai_kind_vote") == "always"
        assert not db.get(Comic, cid).kind_checked


def test_the_job_is_registered_on_the_ai_lane():
    assert jobs.lane_of(dump_kind_check.JOB) == "ai"
    assert dump_kind_check.JOB in jobs.BACKGROUND_AI_JOBS and dump_kind_check.JOB in jobs.AUTO_RESUME
    assert dump_kind_check.JOB not in jobs.FILE_CHANGING


def test_a_paused_catalogue_is_asked_again_for_the_kind_vote(libs, monkeypatch):  # noqa: F811
    from tests.test_v0_56_isbn_lookup import Ctx

    path = make_cbz(_dump(libs, "Copper Coast v04 (2023).cbz"))
    with session_scope() as db:
        comic, _item = _propose(db, path)
        comic.isbn = ISBN
        cid = comic.id

    def ask(db, comic, *, fresh=False):
        return {"records": {}, "outcomes": {"openlibrary": "none", "bn": "unavailable"}, "wanted": [], "cover": None,
                "paused": ["bn"]}

    monkeypatch.setattr(isbn_lookup, "ask", ask)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        assert "isbn_checked" not in ke.stored(db.get(Comic, cid)) and cid in isbn_lookup.kind_waiting(db)


def test_the_card_claims_the_certainty_only_where_the_proposal_goes(libs):  # noqa: F811
    path = _novel(_dump(libs, "Nell Avery - Bell Harbour.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        ke.store(comic, ai={"kind": "comic", "confidence": 0.9})
        assert ke.card(db, item, comic)["decision"]["followed"] is False  # not proposed again yet: still Books
        organizer.propose(db, comic)
        db.flush()
        assert ke.card(db, item, comic)["decision"]["followed"] is True


def test_unsure_asks_about_pdfs_and_arguing_files_never_a_plain_comic_archive(libs, monkeypatch):  # noqa: F811
    plain = make_cbz(_dump(libs, "Moss Harbour 004 (2020).cbz"))
    arguing = make_cbz(_dump(libs, "Moss Harbour 005 (2021).cbz"))
    with session_scope() as db:
        _setup_sources(db, mode="unsure", cv=False)
        a, _ = _propose(db, plain)
        b, _ = _propose(db, arguing)
        b.isbn = ISBN  # a catalogue "book" for a comic archive: weak, but it argues with the archive's pictures
        _record(db, ISBN, "openlibrary", {"title": "x", "subjects": ["Fiction"]})
        assert not dump_kind_check.asks_when_unsure(db, a, ke.decide(db, a))
        assert ke.weak_disagree(ke.votes(db, b)) and dump_kind_check.asks_when_unsure(db, b, ke.decide(db, b))
        ids = [a.id, b.id]
    _result, asked = _run(monkeypatch, None, [{"kind": "comic", "confidence": 0.9}], ids=ids)
    assert [x["file_name"] for x in asked] == ["Moss Harbour 005 (2021).cbz"]
    with session_scope() as db:
        assert db.get(Comic, ids[0]).kind_checked and "ai" not in ke.stored(db.get(Comic, ids[0]))
        settings_store.set_setting(db, "ai_kind_vote", "always")
        db.get(Comic, ids[0]).kind_checked = False
    dump_kind_check.forget_mode()
    _result, asked = _run(monkeypatch, None, [{"kind": "comic", "confidence": 0.9}], ids=[ids[0]])
    assert len(asked) == 1  # "always" asks about every such file


def test_weak_votes_disagree():
    assert not ke.weak_disagree([v("file", "comic", W), v("ai", "manga", W), v("isbn", None, W)])
    assert ke.weak_disagree([v("file", "comic", W), v("isbn", "book", W)])
    assert not ke.weak_disagree([v("file", "comic", W), v("isbn", "book", S)])
