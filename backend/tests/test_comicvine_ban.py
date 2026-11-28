"""0.45: a ComicVine ban ("API Key Blocked", HTTP 403 with a Cloudflare page) stops every
ComicVine request for a while, survives a restart, doubles when it comes back; a rejected key stops ComicVine until
it is saved again. Nothing here talks to ComicVine: httpx is faked."""

import time

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.api.admin import put_settings
from app.db import session_scope
from app.models import Comic, User
from app.services import ai_fill, comicvine
from tests.test_duplicates_bulk import _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

BAN_PAGE = (
    "<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head><body><h1>API Key Blocked</h1>"
    "<p>Your API key was blocked due to malicious use. This is either because we detected very heavy API usage or we "
    "detected multiple API keys coming from the same IP address. This ban will be lifted in 1 hour. Please only use "
    "1 API key per IP address.</p></body></html>")


class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None, text: str | None = None, ctype: str | None = None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else ("" if payload is None else "{}")
        self.headers = {"content-type": ctype or ("text/html; charset=UTF-8" if text else "application/json")}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def ban() -> FakeResponse:
    return FakeResponse(403, text=BAN_PAGE)


def ok(results=None) -> FakeResponse:
    return FakeResponse(200, {"status_code": 1, "error": "OK", "results": results if results is not None else []})


class Ctx:
    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        pass


@pytest.fixture
def http(monkeypatch):
    """The real ComicVine client over a fake httpx.get; `answer` decides every response (default: a ban page)."""
    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine, "_seeded", True)
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    sent: list[str] = []
    state = {"answer": ban}

    def fake_get(url, **_kw):
        sent.append(url)
        return state["answer"]()

    monkeypatch.setattr(comicvine.httpx, "get", fake_get)
    yield sent, state
    with session_scope() as db:
        settings_store.set_setting(db, comicvine.PAUSE_SETTING, {})
        settings_store.set_setting(db, "_cv_deferred", [])


def _ai_setup(monkeypatch, key="ban-test-key-0001"):
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", lambda s, c: {
        "title": "AI title", "year": None, "month": None, "publisher": None, "summary": "AI alone.",
        "writer": ["Guess Writer"], "artist": [], "confidence": 0.8})
    with session_scope() as db:
        put_settings({"comicvine_api_key": key, "comicvine_auto": True}, db, db.scalar(select(User)))


def _pending(libs, folder: str, *names: str) -> list[int]:  # noqa: F811
    ids = []
    with session_scope() as db:
        for name in names:
            c = import_file(db, make_cbz(libs / "Comics" / folder / name))
            c.series_name, c.format, c.meta_status, c.summary = folder, "tpb", "pending", None
            db.commit()
            ids.append(c.id)
    return ids


def test_a_ban_page_pauses_everything_and_the_next_comic_sends_no_request(libs, http, monkeypatch):  # noqa: F811
    sent, _ = http
    _ai_setup(monkeypatch)
    ids = _pending(libs, "Ban Saga", "Ban Saga Vol. 01 (2010).cbz", "Ban Saga Vol. 02 (2011).cbz",
                   "Ban Saga Vol. 03 (2012).cbz")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert len(sent) == 1, sent  # the ban page came back once; no other comic asked ComicVine again
    assert "Stopped" not in msg  # the AI went on alone
    until = comicvine.paused_until()
    assert until and abs(until - (time.time() + comicvine.BAN_PAUSE)) < 60
    assert comicvine.pause_reason() == "blocked"
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            assert c.meta_status == "ai" and c.summary == "AI alone."
        stored = settings_store.get_setting(db, comicvine.PAUSE_SETTING)
    assert stored["reason"] == "blocked" and stored["strikes"] == 1 and stored["until"] == pytest.approx(until)
    # every other path is paused too: nothing is sent, the error names the pause
    with pytest.raises(comicvine.ComicVineBlocked) as exc:
        comicvine.ComicVine("ban-test-key-0001").volume(4050)
    assert str(exc.value).startswith("ComicVine is paused until ") and "(key blocked by ComicVine for heavy use)" in str(
        exc.value)
    assert comicvine.is_limit(exc.value)  # jobs defer as for the rate limit
    assert len(sent) == 1


def test_a_ban_stops_the_metadata_job_and_it_continues_after_the_pause(libs, http, monkeypatch):  # noqa: F811
    sent, _ = http
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "ban-test-key-0002")
    ids = _pending(libs, "Ban Meta", "Ban Meta 001.cbz", "Ban Meta 002.cbz")
    try:
        msg = jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": ids})
    finally:
        with session_scope() as db:
            deferred = settings_store.get_setting(db, "_cv_deferred")
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert len(sent) == 1 and msg.startswith("Stopped: ComicVine is paused until ")
    assert "continues by itself" in msg
    assert [d["type"] for d in deferred] == ["metadata"] and deferred[0]["after"] >= comicvine.paused_until() - 1
    with session_scope() as db:
        assert {db.get(Comic, cid).meta_status for cid in ids} == {"pending"}  # not "error", not "unmatched"


def test_the_ban_pause_survives_a_restart(http):
    sent, _ = http
    client = comicvine.ComicVine("ban-test-key-0003")
    with pytest.raises(comicvine.ComicVineBlocked):
        client.search_volumes("Restart Saga")
    until = comicvine.paused_until()
    # a restart: the module forgets everything, the stored setting is read again
    comicvine._paused_until, comicvine._pause_reason, comicvine._strikes, comicvine._pause_loaded = 0.0, "", 0, False
    assert comicvine.paused_until() == pytest.approx(until)
    assert comicvine.pause_reason() == "blocked" and comicvine._strikes == 1
    with pytest.raises(comicvine.ComicVineBlocked):
        client.volume(1234)
    assert len(sent) == 1


def test_the_manual_match_dialog_answers_the_pause_message(libs, http):  # noqa: F811
    sent, _ = http
    from app.main import app

    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "ban-test-key-0004")
    try:
        admin = _client(app, "ban-admin", admin=True)
        first = admin.get("/api/comicvine/search", params={"q": "Manual Saga"})
        second = admin.get("/api/comicvine/volumes/4050/issues")
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    hhmm = time.strftime("%H:%M", time.localtime(comicvine.paused_until()))
    for resp in (first, second):
        assert resp.status_code == 400
        assert resp.json()["detail"] == f"ComicVine is paused until {hhmm} (key blocked by ComicVine for heavy use)."
    assert len(sent) == 1  # the dialog's second request was never sent


def test_an_invalid_key_stops_after_the_first_comic(libs, http, monkeypatch):  # noqa: F811
    sent, state = http
    state["answer"] = lambda: FakeResponse(401, {"status_code": 100, "error": "Invalid API Key", "results": []})
    _ai_setup(monkeypatch, key="bad-test-key-0005")
    ids = _pending(libs, "Bad Key Saga", "Bad Key Saga Vol. 01 (2010).cbz", "Bad Key Saga Vol. 02 (2011).cbz")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert len(sent) == 1  # one 401, then nothing more with that key
    assert comicvine.key_rejected("bad-test-key-0005") and not comicvine.paused_until()  # not a ban
    with session_scope() as db:
        assert {db.get(Comic, cid).meta_status for cid in ids} == {"ai"}
    with pytest.raises(comicvine.ComicVineKeyRejected) as exc:
        comicvine.ComicVine("bad-test-key-0005").issue(1)
    assert "check the API key" in str(exc.value) and not comicvine.is_limit(exc.value)
    assert len(sent) == 1
    # another key may be tried; saving the key again (fixed on the ComicVine side) clears the rejection
    assert not comicvine.key_rejected("another-key-0006")
    state["answer"] = lambda: ok()
    with session_scope() as db:
        put_settings({"comicvine_api_key": "bad-test-key-0005"}, db, db.scalar(select(User)))
    assert not comicvine.key_rejected("bad-test-key-0005")
    comicvine.ComicVine("bad-test-key-0005").search_volumes("Bad Key Saga")
    assert len(sent) == 2


def test_a_json_invalid_key_answer_is_no_ban(http):
    sent, state = http
    state["answer"] = lambda: FakeResponse(200, {"status_code": 100, "error": "Invalid API Key", "results": []})
    with pytest.raises(comicvine.ComicVineKeyRejected):
        comicvine.ComicVine("bad-test-key-0007").search_volumes("x")
    assert not comicvine.paused_until() and comicvine._strikes == 0
    # a result whose text says "blocked due to" is an answer, not a ban
    state["answer"] = lambda: ok([{"id": 1, "name": "Blocked", "deck": "The road was blocked due to snow."}])
    assert comicvine.ComicVine("good-test-key-0008").search_volumes("Blocked")[0]["id"] == 1
    assert not comicvine.paused_until()


def test_the_ban_pause_doubles_up_to_twelve_hours(http):
    sent, state = http
    client = comicvine.ComicVine("ban-test-key-0009")
    pauses = []
    for _ in range(5):
        comicvine._paused_until = 0.0  # the pause is over: the next request is a single probe
        with pytest.raises(comicvine.ComicVineBlocked):
            client.search_volumes(f"Probe {len(sent)}")
        pauses.append(round((comicvine.paused_until() - time.time()) / 3600))
        with pytest.raises(comicvine.ComicVineBlocked):  # the probe's ban holds the next request back
            client.search_volumes("Right after the probe")
    assert pauses == [2, 4, 8, 12, 12] and len(sent) == 5
    # the first answer that is no ban starts the count again
    comicvine._paused_until = 0.0
    state["answer"] = lambda: ok()
    client.search_volumes("Answered")
    assert comicvine._strikes == 0
    with session_scope() as db:
        assert settings_store.get_setting(db, comicvine.PAUSE_SETTING)["strikes"] == 0


def test_a_rate_limit_block_is_no_ban(http):
    sent, state = http
    state["answer"] = lambda: FakeResponse(420, {"status_code": 107, "error": "Rate limit", "results": []})
    with pytest.raises(comicvine.ComicVineLimit) as exc:
        comicvine.ComicVine("limit-test-key-0010").search_volumes("x")
    assert not comicvine.is_blocked(exc.value) and comicvine.pause_reason() == "limit"
    assert str(exc.value) == comicvine.LIMIT_MESSAGE
