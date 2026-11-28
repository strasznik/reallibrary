"""0.37 (B3): a search sentence becomes the existing /comics filters. The AI's answer is checked against a
whitelist; a slow or busy AI never holds the search (short timeout, a local model is skipped while an AI job runs)
and the page falls back to the plain search. The AI is mocked; the timeout test talks to a local mock server
that answers too late. Made-up names only."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import AiUsage, Job, Publisher, ReadProgress, User
from app.services import ai, ai_search
from app.services.authors import comic_ids_by_person, person_matches
from tests.test_delete_tag import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]


@pytest.fixture
def provider():
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def test_the_answer_is_whitelisted(libs):  # noqa: F811
    with session_scope() as db:
        db.add(Publisher(name="Searchy Comics"))
        db.flush()
        out = ai_search.clean(db, {
            "series": "  Batman  ", "writer": "Snyder", "year_from": 2011, "year_to": None, "status": "unread",
            "format": "omnibus", "language": "pl", "publisher": "searchy comics", "tag": "No Such Tag Anywhere",
            "library_id": 5, "sort": "x; DROP TABLE comics", "artist": 12, "text": None,
        }, "q")
        assert out == {"series": "Batman", "writer": "Snyder", "year_from": 2011, "status": "unread",
                       "format": "omnibus", "language": "pl", "publisher_id": out["publisher_id"],
                       "publisher": "Searchy Comics"}
        bad = ai_search.clean(db, {"status": "deleted", "format": "attachment", "language": "klingon",
                                   "year_from": 1200, "year_to": "abc", "series": "%_%"}, "q")
        assert bad == {}
        swapped = ai_search.clean(db, {"year_from": 2020, "year_to": 2010}, "q")
        assert swapped == {"year_from": 2010, "year_to": 2020}
        assert ai_search.clean(db, "not a dict", "q") == {}
        assert ai_search.clean(db, {"text": "just words"}, "just words") == {}  # an echo is the plain search


def test_polish_sentence_to_filters_and_usage(libs, provider, monkeypatch):  # noqa: F811
    seen = []

    def send(settings, prompt, cover, system=None, schema=None):
        seen.append((settings, prompt, cover))
        ai._got_usage("openai", {"prompt_tokens": 420, "completion_tokens": 60})
        return {"text": None, "series": "Batman", "writer": "Snyder", "artist": None, "publisher": None,
                "tag": None, "year_from": 2011, "year_to": None, "status": "unread", "format": None,
                "language": None}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        out = ai_search.parse(db, "nieprzeczytane Batmany Snydera po 2011", None, "pl")
    assert out["filters"] == {"series": "Batman", "writer": "Snyder", "year_from": 2011, "status": "unread"}
    assert out["notice"] is None and out["provider"] == "Mock AI"
    settings, prompt, cover = seen[0]
    assert settings["_timeout"] == 20 and cover is None and "Batmany Snydera" in prompt
    with session_scope() as db:
        row = db.scalars(select(AiUsage).where(AiUsage.job == "manual:search").order_by(AiUsage.id.desc())).first()
        assert row is not None and row.input_tokens == 420 and row.ok


def test_no_ai_or_unavailable_ai_falls_back(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])
        out = ai_search.parse(db, "anything", None, "en")
    assert out["filters"] is None and out["notice"]
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)

    def down(*a, **kw):
        raise ai.ProviderUnavailable("Cannot reach http://127.0.0.1:9/v1: refused")

    monkeypatch.setattr(ai, "_send", down)
    with session_scope() as db:
        out = ai_search.parse(db, "anything", None, "en")
        assert out == {"filters": None, "notice": ai_search.NO_ANSWER, "provider": None}
        settings_store.set_setting(db, "ai_providers", [])


def test_a_local_model_busy_with_an_ai_job_is_not_asked(libs, provider, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai, "_send", lambda *a, **kw: pytest.fail("the busy local model was asked"))
    with session_scope() as db:
        job = Job(type="ai_fill", params_json="{}", status="running")
        db.add(job)
        db.flush()
        jid = job.id
    try:
        with session_scope() as db:
            out = ai_search.parse(db, "anything", None, "en")
        assert out == {"filters": None, "notice": ai_search.BUSY, "provider": None}
    finally:
        with session_scope() as db:
            db.get(Job, jid).status = "done"


class _Slow(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server API
        time.sleep(3)  # longer than the search waits
        body = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # the client gave up already

    def log_message(self, *args):
        pass


def test_a_slow_local_server_is_not_waited_for(libs):  # noqa: F811
    server = HTTPServer(("127.0.0.1", 0), _Slow)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [MOCK[0] | {
                "base_url": f"http://127.0.0.1:{server.server_port}/v1"}])
            settings_store.set_setting(db, "ai_search_timeout", 1)  # clamped to the 3 s floor
        with session_scope() as db:
            chain, _ = ai_search.chain_for(db, None, "en")
            assert chain[0]["_timeout"] == 3.0
        # 3 s floor vs. a 3 s answer is too close for a test: shorten the wait in the settings handed out
        real = ai_search.chain_for
        ai_search_chain = lambda db, p, lang: ([s | {"_timeout": 0.5} for s in real(db, p, lang)[0]], None)  # noqa: E731
        ai_search.chain_for = ai_search_chain
        try:
            start = time.monotonic()
            with session_scope() as db:
                out = ai_search.parse(db, "anything", None, "en")
            assert time.monotonic() - start < 2.5
        finally:
            ai_search.chain_for = real
        assert out["filters"] is None and out["notice"] == ai_search.NO_ANSWER
    finally:
        server.shutdown()
        server.server_close()
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])
            settings_store.set_setting(db, "ai_search_timeout", 20)


def test_person_matching_uses_the_author_key():
    assert person_matches("Snyder", "Scott Snyder")
    assert person_matches("scott snyder", "Snyder, Scott")
    assert person_matches("Gaiman", "Neil Gaiman")
    assert not person_matches("Snyder", "Scott Snider")
    assert not person_matches("Scott Snyder", "Scott Lobdell")
    assert person_matches("Zażółć", "Jan Zazolc")  # diacritics folded


def test_comics_filters_for_the_parsed_search(libs):  # noqa: F811
    from app.main import app

    folder = libs / "Comics" / "Searchbat"
    with session_scope() as db:
        rows = []
        for n, year, writer in ((1, 2009, "Scott Snyder"), (2, 2012, "Scott Snyder"), (3, 2013, "Grant Morrison"),
                                (4, 2015, "Scott Snyder")):
            c = import_file(db, make_cbz(folder / f"Searchbat Begins {n:03d}.cbz"))
            c.series_name, c.year = "Searchbat Begins", year
            c.creators_json = json.dumps({"writer": [writer], "penciller": ["Greg Capullo"]})
            rows.append(c)
        db.flush()
        ids = [c.id for c in rows]
        assert set(comic_ids_by_person(db, "Snyder", ("writer",))) >= {ids[0], ids[1], ids[3]}
        assert ids[2] not in comic_ids_by_person(db, "Snyder", ("writer",))
        assert ids[0] in comic_ids_by_person(db, "Capullo", ("penciller",))
    client = _client(app, "searchadmin", True)
    with session_scope() as db:
        uid = db.scalar(select(User.id).where(User.username == "searchadmin"))
        db.add(ReadProgress(user_id=uid, comic_id=ids[3], page=5, completed=True))
    res = client.get("/api/comics", params={"series": "searchbat", "writer": "Snyder", "year_from": 2011,
                                            "status": "unread", "limit": 100}, headers=H)
    assert res.status_code == 200
    assert {i["id"] for i in res.json()["items"]} == {ids[1]}  # 2009 too early, Morrison, #4 read
    res = client.get("/api/comics", params={"artist": "Capullo", "year_to": 2012, "series": "Searchbat"}, headers=H)
    assert {i["id"] for i in res.json()["items"]} == {ids[0], ids[1]}
    # the endpoint answers the plain search without an AI (never an error)
    res = client.post("/api/search/ai", json={"text": "nieprzeczytane Batmany"}, headers=H)
    assert res.status_code == 200 and res.json()["filters"] is None and res.json()["notice"]
    client.__exit__(None, None, None)


def test_search_endpoint_is_plain_def():
    """The event-loop rule of 0.36: the AI search waits seconds, so it must run in the thread pool."""
    import inspect

    from app.api import library

    assert not inspect.iscoroutinefunction(library.ai_search)
    assert not inspect.iscoroutinefunction(library.merge_tags)

