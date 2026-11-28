"""0.46: the AI with its web search fills new comics first; ComicVine (its candidates, the
AI picking the book) only when the AI left a key field (year, publisher, writer) empty or was unsure, and only with
``comicvine_auto``. "comicvine_first" keeps the order before 0.46. The 0.29 per-format ``metadata_source`` keys
became ``metadata_order`` (migrations._metadata_order). No AI or ComicVine is called: ``ai.suggest`` /
``ai._send``, the AI's pick and ComicVine are faked. Made-up names only."""

import json

import pytest
from sqlalchemy import select, text

from app import jobs, migrations, settings_store
from app.api.admin import put_settings
from app.db import get_engine, session_scope
from app.models import Comic, User
from app.services import ai, ai_comicvine, ai_fill, comicvine
from tests.test_ai_comicvine import Ctx, FakeCv
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_web_search import web  # noqa: F401 (fixture)

REAL_SUGGEST = ai.suggest  # the fixture fakes it; the web search test needs the real one
COMPLETE = {"title": "AI Title", "year": 2007, "month": None, "publisher": "Marvel", "summary": "The AI's text.",
            "writer": ["Daniel Way"], "artist": [], "confidence": 0.8}


@pytest.fixture
def cv(monkeypatch):
    """ComicVine faked (FakeCv: two "Spirit Rider" volumes, 1990 and 2007), the AI's pick names the 2007 one; every
    ComicVine search and the order of the AI fill's questions are recorded. The AI's answer: ``state["answer"]``
    (a dict, or a function of the comic)."""
    state: dict = {"answer": dict(COMPLETE), "order": [], "searches": [], "described": []}

    def search(self, name):
        state["order"].append("cv")
        state["searches"].append(name)
        return list(FakeCv.vols.values())

    def pick(s, prompt, cover, system, schema):
        cands = json.loads(prompt.split("ComicVine candidates:\n", 1)[1])
        return {"choice": next(c["key"] for c in cands if str(c["start_year"]) == "2007"), "use_issue": True,
                "confidence": 0.9, "reason": "the 2007 trade"}

    def suggest(s, comic):
        state["order"].append("ai")
        answer = state["answer"]
        return dict(answer(comic) if callable(answer) else answer)

    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
    monkeypatch.setattr(FakeCv, "search_volumes", search)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(ai_comicvine, "_ask", pick)
    monkeypatch.setattr(ai_comicvine, "describe",
                        lambda s, context, what, cover=None: state["described"].append(1) or "From the facts.")
    monkeypatch.setattr("app.services.ai.suggest", suggest)
    made: list[int] = []
    real_query = ai_fill.candidates_query
    # only this test's comics: other tests leave comics waiting in the shared test database
    monkeypatch.setattr(ai_fill, "candidates_query",
                        lambda auto, first=(): real_query(auto, first).where(Comic.id.in_(made)))
    with session_scope() as db:
        # the automatic AI fill on (another test file may leave it off): "ComicVine first" with an AI is the AI fill's
        put_settings({"comicvine_api_key": "ai-first-key-0001", "comicvine_auto": True, "auto_ai_fill": True}, db,
                     db.scalar(select(User)))
        assert settings_store.get_setting(db, "metadata_order") == "ai_first"  # the default
    state["made"] = made
    yield state
    with session_scope() as db:
        put_settings({"comicvine_api_key": "", "comicvine_auto": True, "metadata_order": "ai_first"}, db,
                     db.scalar(select(User)))
        for cid in made:  # nothing left waiting or marked for the other tests' runs
            c = db.get(Comic, cid)
            c.cv_pending = False
            if c.meta_status == "pending":
                c.meta_status = "skipped"


def _pending(libs, state, name: str, **fields) -> int:  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Spirit Rider" / name))
        c.series_name, c.number, c.number_value, c.year, c.format = "Spirit Rider", "2", 2.0, None, "tpb"
        c.meta_status, c.summary, c.publisher_name, c.creators_json, c.title = "pending", None, None, "{}", None
        for k, v in fields.items():
            setattr(c, k, v)
        db.commit()
        state["made"].append(c.id)
        return c.id


def test_no_comicvine_request_while_the_ai_answer_is_complete(libs, cv):  # noqa: F811
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) complete.cbz")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["searches"] == [] and cv["order"] == ["ai"]
    assert "ComicVine" not in msg
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.meta_status == "ai" and c.meta_source == "ai:local" and c.cv_volume_id is None
        assert (c.year, c.publisher_name, c.summary) == (2007, "Marvel", "The AI's text.")
        assert c.cv_pending is False


def test_a_key_field_left_empty_asks_comicvine_after_the_ai(libs, cv):  # noqa: F811
    cv["answer"] = COMPLETE | {"publisher": None, "writer": []}
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) gaps.cbz")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["order"] == ["ai", "cv"] and cv["searches"] == ["Spirit Rider"]
    assert "ComicVine after the AI: 1 of 1 matched" in msg
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id == 2007 and c.meta_source == "comicvine+ai:local"
        # the AI's values stay; ComicVine fills what the AI left empty
        assert (c.title, c.year, c.summary) == ("AI Title", 2007, "The AI's text.")
        assert c.publisher_name == "Marvel" and "Daniel Way" in json.loads(c.creators_json)["writer"]
        assert c.cv_pending is False
    assert cv["described"] == []  # the AI's summary is there: no second description


def test_an_unsure_ai_asks_comicvine(libs, cv):  # noqa: F811
    cv["answer"] = COMPLETE | {"confidence": 0.2}  # under MIN_CONFIDENCE: the AI fills nothing
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) unsure.cbz")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["order"] == ["ai", "cv"]
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id == 2007 and c.publisher_name == "Marvel"
        assert c.summary == "From the facts."  # empty after the AI: written from ComicVine's facts


def test_key_fields_the_file_or_the_owner_gave_count(libs, cv):  # noqa: F811
    """What counts is the comic once the AI's answer is in: a publisher the file gave, or a locked empty field
    (the owner's), needs no ComicVine."""
    cv["answer"] = COMPLETE | {"publisher": None}
    has = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) file.cbz", publisher_name="Marvel")
    locked = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) owner.cbz",
                      locked_fields_json=json.dumps(["publisher_name"]))
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["searches"] == []
    with session_scope() as db:
        assert db.get(Comic, has).meta_status == "ai" and db.get(Comic, locked).publisher_name is None
    assert ai_fill.needs_comicvine(Comic(meta_status="ai", year=None, publisher_name="X",
                                         creators_json=json.dumps({"author": ["A"]}))) == ["year"]
    assert ai_fill.needs_comicvine(Comic(meta_status="ai_unsure", year=2000)) == ["unsure"]


def test_a_comicvine_pause_makes_no_difference_to_the_ai_fill(libs, cv):  # noqa: F811
    cv["answer"] = lambda comic: COMPLETE | ({"publisher": None} if "gap" in comic.file_name else {})
    complete = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) paused full.cbz")
    gap = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) paused gap.cbz")
    comicvine.pause(3600, "blocked")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["searches"] == [] and not msg.startswith("Stopped")
    with session_scope() as db:
        full, open_ = db.get(Comic, complete), db.get(Comic, gap)
        # both filled by the AI exactly as without the pause
        assert full.meta_status == open_.meta_status == "ai" and full.summary == open_.summary == "The AI's text."
        assert full.cv_pending is False  # ComicVine was not wanted: not marked
        assert open_.cv_pending is True and open_.publisher_name is None  # wanted, could not be asked: marked


def test_a_ban_during_the_run_marks_and_stops_asking(libs, cv, monkeypatch):  # noqa: F811
    cv["answer"] = COMPLETE | {"publisher": None}
    a = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) ban a.cbz")
    b = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) ban b.cbz")

    def banned(self, name):
        cv["searches"].append(name)
        raise comicvine.ComicVineBlocked()

    monkeypatch.setattr(FakeCv, "search_volumes", banned)
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert len(cv["searches"]) == 1 and not msg.startswith("Stopped")  # never asked again for the next comic
    with session_scope() as db:
        for cid in (a, b):
            c = db.get(Comic, cid)
            assert c.meta_status == "ai" and c.summary == "The AI's text." and c.cv_pending is True


def test_auto_ai_comicvine_off_never_asks_comicvine(libs, cv):  # noqa: F811
    cv["answer"] = COMPLETE | {"publisher": None, "writer": [], "confidence": 0.2}
    with session_scope() as db:
        put_settings({"comicvine_auto": False}, db, db.scalar(select(User)))
    unsure = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) off unsure.cbz")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    cv["answer"] = COMPLETE | {"publisher": None}
    gap = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) off gap.cbz")
    comicvine.pause(3600, "blocked")  # a pause changes nothing: ComicVine was never wanted
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["searches"] == []
    with session_scope() as db:
        assert db.get(Comic, unsure).meta_status == "ai_unsure" and db.get(Comic, gap).meta_status == "ai"
        assert db.get(Comic, unsure).cv_pending is False and db.get(Comic, gap).cv_pending is False


def test_comicvine_first_keeps_the_old_order(libs, cv):  # noqa: F811
    with session_scope() as db:
        put_settings({"metadata_order": "comicvine_first"}, db, db.scalar(select(User)))
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) cvfirst.cbz")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert cv["order"] == ["cv"] and "with ComicVine facts" in msg  # a confident pick: the AI alone never asked
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id == 2007 and c.summary == "From the facts."


def test_web_search_first_then_no_comicvine(libs, cv, web, monkeypatch):  # noqa: F811
    """The real ai.suggest: step 1 leaves the publisher and summary open, the web search (step 2) fills them, so
    ComicVine is not asked; the cited pages are kept with the comic."""
    monkeypatch.setattr("app.services.ai.suggest", REAL_SUGGEST)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [settings_store.provider_settings(db, "azure")])
    web["first"] = {"series": "Spirit Rider", "number": "2", "year": 2007, "title": None, "publisher": None,
                    "summary": None, "writer": ["Daniel Way"], "artist": [], "confidence": 0.8}
    web["second"] = {"series": "Spirit Rider", "number": "2", "publisher": "Marvel", "summary": "From the web.",
                     "confidence": 0.9}
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) web.cbz")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert len(web["posts"]) == 1 and cv["searches"] == []
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.publisher_name, c.summary, c.meta_status) == ("Marvel", "From the web.", "ai")
        assert set(json.loads(c.web_sources_json)["fields"]) == {"publisher_name", "summary"}


def test_the_manual_match_is_untouched(libs, cv, monkeypatch):  # noqa: F811
    """"Match on ComicVine" works whatever the order and with the automatic ComicVine off."""
    from app.main import app
    from tests.test_duplicates_bulk import _client
    from tests.test_file_safety_0_26 import H

    monkeypatch.setattr("app.api.comics.ComicVine", FakeCv)
    with session_scope() as db:
        put_settings({"comicvine_auto": False}, db, db.scalar(select(User)))
    cid = _pending(libs, cv, "Spirit Rider Vol. 02 (2007) manual.cbz", meta_status="ai")
    client = _client(app, "ai-first-admin", admin=True)
    try:
        res = client.post(f"/api/comics/{cid}/match", json={"issue_id": 2007 * 100 + 2}, headers=H)
        assert res.status_code == 200, res.text
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_issue_id == 2007 * 100 + 2 and c.cv_volume_id == 2007 and c.meta_status == "matched"


# --- the 0.29 settings become metadata_order ---------------------------------------------------------------------

def _stored(**values) -> dict:
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key IN ('metadata_source', 'metadata_order', 'book_source')"))
        for k, v in values.items():
            conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, :v)"), {"k": k, "v": json.dumps(v)})
    for _ in range(2):  # idempotent: the second run changes nothing
        with get_engine().begin() as conn:
            migrations._metadata_order(conn)
    with get_engine().begin() as conn:
        rows = {k: json.loads(v) for k, v in conn.execute(
            text("SELECT key, value FROM settings WHERE key IN ('metadata_source', 'metadata_order')"))}
    with get_engine().begin() as conn:  # 0.74: then the books' choice moves to book_source, the old row goes
        migrations._retire_renamed_settings(conn)
    with session_scope() as db:
        rows["_order"] = ai_fill.metadata_order(db)
        rows["_book"] = settings_store.get_setting(db, "book_source")
    return rows


OLD = dict(migrations.OLD_METADATA_SOURCE)


@pytest.mark.parametrize("stored, order, stored_order", [
    (None, "ai_first", None),  # a fresh install, or never saved
    (OLD | {"book": "filename_ai"}, "ai_first", None),  # the 0.29 default, saved with the books' choice
    ({"book": "filename"}, "ai_first", None),  # only the books' choice (0.46 shape)
    (OLD | {"tpb": "comicvine"}, "comicvine_first", "comicvine_first"),  # ComicVine for a format the AI had
    ({k: "comicvine" for k in OLD}, "comicvine_first", "comicvine_first"),  # ComicVine for everything
    (OLD | {"issue": "ai"}, "ai_first", None),  # the AI for single issues too
    (OLD | {"issue": "ai", "tpb": "comicvine"}, "ai_first", None),  # the issues (the bulk) decide
])
def test_the_old_settings_become_metadata_order(stored, order, stored_order):
    rows = _stored(**({"metadata_source": stored} if stored is not None else {}))
    try:
        assert rows["_order"] == order and rows.get("metadata_order") == stored_order
        # only the books' own choice stays stored (none stored: the default)
        assert rows.get("metadata_source") == ({"book": stored["book"]} if stored and "book" in stored else None)
        assert rows["_book"] == (stored or {}).get("book", "filename_ai")
    finally:
        _stored()


def test_an_order_already_chosen_is_kept():
    rows = _stored(metadata_source=OLD | {"tpb": "comicvine", "book": "filename"}, metadata_order="ai_first")
    try:
        assert rows["metadata_order"] == "ai_first" and rows["metadata_source"] == {"book": "filename"}
    finally:
        _stored()
