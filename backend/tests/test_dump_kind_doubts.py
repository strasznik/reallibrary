"""Which Dump files the AI is asked about in the "unsure" mode (services/dump_kind_check.py ``asks_when_unsure``): the ones
whose own evidence leaves a doubt, one question per series, never a text or a plain comic archive; and "The Art of ..." in
a name next to the votes (services/organizer.py ``proposed_kind``, services/kind_evidence.py). Invented names."""

import sys
from pathlib import Path

import pytest

from app import settings_store
from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import dump_kind_check, kind_evidence as ke, organizer
from tests.test_dump_kind_evidence import ISBN, _forget_rows, _run, _setup_sources  # noqa: F401 (autouse fixture)
from tests.test_dump_kind_rules import _manga_lib, _paper, _volume
from tests.test_dump_text_pdf import _dump, _kind, _novel, _propose, _record, _scanned
from tests.test_publisher_of_the_run import _library, _shelf
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

GREY, COLOUR = (120, 120, 120), (220, 120, 30)


def _asks(db, comic) -> bool:
    return dump_kind_check.asks_when_unsure(db, comic, ke.decide(db, comic))


@pytest.mark.parametrize("name, make, asks", [
    ("Zq Avery - Tin Lanterns.pdf", _novel, False),  # full of text
    ("zq-tin-lanterns-ebookpoint.pdf", _scanned, False),  # a shop's name
    ("Zq Tin Paper.pdf", _paper, False),  # a scanned book's paper
    ("Zq Tin Rangers.pdf", _scanned, True),  # pages of pictures
    ("Zq Tin Rangers 001 (2019).cbz", make_cbz, False),  # a plain comic archive
    ("Zq Tin Rangers v01 (2019).cbz", lambda p: _volume(p, COLOUR), False),
    ("Zq Tin Rangers v02 (2019).cbz", lambda p: _volume(p, GREY), True),  # perhaps a manga
])
def test_the_ai_is_asked_only_about_a_doubt(libs, name, make, asks):  # noqa: F811
    path = _dump(libs, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    make(path)
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, _item = _propose(db, path)
        assert _asks(db, comic) is asks


@pytest.mark.parametrize("chars, asks", [(400_000, False), (300, True), (None, True)])
def test_an_epub_is_asked_about_when_its_pages_are_pictures(libs, chars, asks):  # noqa: F811
    path = bookfiles.make_epub(_dump(libs, "Zq Quill - Starboard.epub"), "Starboard", ["Zq Quill"])
    with session_scope() as db:
        comic, _item = _propose(db, path)
        comic.text_chars = chars
        assert _asks(db, comic) is asks


def test_a_single_source_and_the_pages_that_contradict_it(libs):  # noqa: F811
    text, scan = _novel(_dump(libs, "Zq Panels and Pages.pdf")), _scanned(_dump(libs, "Zq Tin Album.pdf"))
    grey = _volume(_dump(libs, "Zq Quiet Port v01 (2019).cbz"), GREY)
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, text)
        ke.store(comic, comicvine={"kind": "comic", "strong": True, "volume": 1, "name": "x"})
        assert not _asks(db, comic)  # a volume of ComicVine is not doubted because of text
        ke.store(comic, comicvine=None)
        comic.isbn = ISBN
        _record(db, ISBN, "google", {"title": "x", "subjects": ["Comics & Graphic Novels / General"]})
        assert ke.decide(db, comic).kind == "comic" and _asks(db, comic)  # a book about comics?
        organizer.propose(db, comic)
        assert _kind(db, item) == "comic"  # the record still decides
        ke.store(comic, ai={"kind": "book", "confidence": 0.95})  # the second opinion differs: the user picks
        assert ke.decide(db, comic).conflict

        comic, _item = _propose(db, scan)
        comic.isbn = ISBN
        _record(db, ISBN, "google", {"title": "x", "subjects": ["Fiction"]})
        assert ke.decide(db, comic).kind == "book" and _asks(db, comic)  # comics are filed under their genre only

        comic, _item = _propose(db, grey)
        comic.cv_issue_id = 990031
        assert ke.decide(db, comic).kind == "comic" and _asks(db, comic)  # a manga of a house nobody knows for it?


def test_one_question_per_series(libs, monkeypatch):  # noqa: F811
    paths = [_volume(_dump(libs, f"Zq Paper Port v{n:02d} (2019).cbz"), GREY) for n in (1, 2, 3)]
    other = _volume(_dump(libs, "Zq Paper Pier v01 (2019).cbz"), GREY)
    with session_scope() as db:
        _manga_lib(db, libs)
        _setup_sources(db, mode="unsure", cv=False)
        ids = [_propose(db, p)[0].id for p in (*paths, other)]
    _result, asked = _run(monkeypatch, None, [{"kind": "comic", "confidence": 0.95}] * 4, ids=ids)
    assert len(asked) == 2 and all(a["inside_pages"] == "black and white" for a in asked)
    with session_scope() as db:
        assert all(db.get(Comic, i).kind_checked for i in ids)
        comic = db.get(Comic, ids[1] if "ai" in ke.stored(db.get(Comic, ids[0])) else ids[0])
        assert not _asks(db, comic)


def test_an_answer_that_moves_a_file_proposes_its_series_again(libs, monkeypatch):  # noqa: F811
    from app import jobs

    paths = [_volume(_dump(libs, f"Zq Paper Quay v{n:02d} (2019).cbz"), GREY) for n in (1, 2)]
    refreshed: list = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids: refreshed.append(list(ids)))
    with session_scope() as db:
        _manga_lib(db, libs)
        _setup_sources(db, mode="unsure", cv=False)
        ids = [_propose(db, p)[0].id for p in paths]
    _result, asked = _run(monkeypatch, None, [{"kind": "manga", "confidence": 0.95}], ids=ids)
    assert len(asked) == 1 and len(refreshed[0]) == 1
    with session_scope() as db:
        for comic_id in ids:  # what the queued proposals do: the volume that was not asked follows
            organizer.propose(db, db.get(Comic, comic_id))
        kinds = [_kind(db, db.query(OrganizeItem).filter_by(comic_id=i).one()) for i in ids]
        assert kinds == ["manga", "manga"]


def test_the_series_follows_an_answer_got_before_the_job_stepped_aside(libs, monkeypatch):  # noqa: F811
    """The rest of the series was proposed again only at the end of the last run, and only after the answers of that
    one: those before a pause or a restart left their series in two libraries."""
    from app import jobs

    refreshed: list = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids: refreshed.append(list(ids)))

    def step_aside(_ctx, rest, _db=None, before=None, _done=None, **_kw):
        if len(rest) == 1:
            if before is not None:
                before()
            raise jobs.JobYielded({jobs.REST_IDS: rest}, jobs.PAUSED_STOP)

    monkeypatch.setattr(jobs, "yield_point", step_aside)
    paths = [_volume(_dump(libs, f"Zq Paper {name} v01 (2019).cbz"), GREY) for name in ("Weir", "Wharf")]
    with session_scope() as db:
        _manga_lib(db, libs)
        _setup_sources(db, mode="unsure", cv=False)
        ids = [_propose(db, p)[0].id for p in paths]
    with pytest.raises(jobs.JobYielded):
        _run(monkeypatch, None, [{"kind": "manga", "confidence": 0.95}], ids=ids)
    assert refreshed == [ids[:1]]


def test_a_volume_its_library_series_leads_is_not_asked_about(libs):  # noqa: F811
    with session_scope() as db:
        _library(db, libs, "manga")
        _shelf(db, libs, "Zq Paper Dock v01 (2018).cbz", "Zq House")
        comic, item = _propose(db, _volume(_dump(libs, "Zq Paper Dock v02 (2019).cbz"), GREY))
        assert _kind(db, item) == "comic" and not _asks(db, comic)


# --- artbook words ------------------------------------------------------------------------------------------------------

def test_artbook_words_decide_where_no_strong_vote_does(libs):  # noqa: F811
    path = make_cbz(_dump(libs, "The Art of Zq Tidewatch (2019).cbz"))
    with session_scope() as db:
        _library(db, libs, "artbook")
        comic, item = _propose(db, path)
        assert _kind(db, item) == "artbook"
        assert ke.Vote("name", "artbook", ke.WEAK, ke.NAME_ARTBOOK) in ke.votes(db, comic)
        for vote, kind in (({"kind": "comic", "confidence": 0.95}, "comic"), ({"kind": "comic", "confidence": 0.5}, "artbook"),
                           ({"kind": "artbook", "confidence": 0.95}, "artbook")):
            ke.store(comic, ai=vote)
            organizer.propose(db, comic)
            assert _kind(db, item) == kind, vote
        ke.store(comic, ai=None)
        comic.cv_issue_id = 990032  # a story arc of that name on ComicVine
        organizer.propose(db, comic)
        assert _kind(db, item) == "comic"


def test_a_catalogue_has_no_word_for_an_artbook(libs):  # noqa: F811
    path = _scanned(_dump(libs, "The Art of Zq Lanterns.pdf"))
    with session_scope() as db:
        _library(db, libs, "artbook")
        comic, item = _propose(db, path)
        comic.isbn = ISBN
        _record(db, ISBN, "google", {"title": "The Art of Zq Lanterns", "subjects": ["Art / Techniques"]})
        organizer.propose(db, comic)
        assert ke.Vote("isbn", "book", ke.WEAK, ke.ISBN_SUBJECTS) in ke.votes(db, comic)
        assert _kind(db, item) == "artbook"


def test_always_asks_about_every_such_file(libs, monkeypatch):  # noqa: F811
    path = make_cbz(_dump(libs, "Zq Tin Rangers 007 (2019).cbz"))
    with session_scope() as db:
        _setup_sources(db, mode="always", cv=False)
        comic_id = _propose(db, path)[0].id
        assert settings_store.get_setting(db, "ai_kind_vote") == "always"
    _result, asked = _run(monkeypatch, None, [{"kind": "comic", "confidence": 0.95}], ids=[comic_id])
    assert len(asked) == 1
