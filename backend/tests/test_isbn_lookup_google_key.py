"""Google Books with an API key (services/isbn_lookup.py, setting ``google_books_api_key``).
The key is a secret like the ComicVine key: added to Google's requests only, never sent to the browser, never in a
log line, an error text or ``isbn_meta_json``. No network: the fake internet of test_v0_56_isbn_lookup."""

import json
import logging

import httpx

from app import settings_store
from app.db import session_scope
from app.logs import redact
from app.models import Comic
from app.services import isbn_lookup
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import FOX, GOOGLE_FOX, H, _client, books, net  # noqa: F401 (fixtures)

KEY = "AIzaTestKey-0123456789abcdef"


def _set_key(value: str) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, value)


def test_keyless_request_is_unchanged(net):  # noqa: F811
    _set_key("")
    net.google = (200, GOOGLE_FOX)
    isbn_lookup._google_fetch(FOX)
    url = next(u for u in net.calls if "googleapis.com" in u)
    assert "key=" not in url and url.endswith(f"q=isbn:{FOX}&maxResults=3")


def test_key_is_added_and_never_stored_in_the_record(net):  # noqa: F811
    _set_key(KEY)
    try:
        answer = dict(GOOGLE_FOX)
        info = dict(answer["items"][0]["volumeInfo"])
        # an address that names a key (Google never sends ours back, but nothing stored may carry one)
        info["infoLink"] = f"https://books.google.com/books?id=x&key={KEY}&hl=en"
        answer["items"] = [{"volumeInfo": info}]
        net.google = (200, answer)
        rec = isbn_lookup._google_fetch(FOX)
        url = next(u for u in net.calls if "googleapis.com" in u)
        assert url.endswith(f"&key={KEY}")
        assert KEY not in json.dumps(rec) and rec["url"] == "https://books.google.com/books?id=x&hl=en"
    finally:
        _set_key("")


def test_no_key_parameter_survives_in_a_stored_address():
    assert isbn_lookup._no_key("https://x.test/a?key=SECRET") == "https://x.test/a"
    assert isbn_lookup._no_key("https://x.test/a?id=1&key=SECRET") == "https://x.test/a?id=1"
    assert isbn_lookup._no_key("https://x.test/a?key=SECRET&id=1") == "https://x.test/a?id=1"
    assert isbn_lookup._no_key("https://x.test/a?monkey=1") == "https://x.test/a?monkey=1"  # not a key param
    assert isbn_lookup._no_key(None) is None


def test_refusal_with_a_key_still_pauses_and_says_nothing_of_the_key(net, books, caplog):  # noqa: F811
    _set_key(KEY)
    try:
        net.google = (429, {"error": {"message": "quota"}})
        caplog.set_level(logging.INFO, logger="app.services.isbn_lookup")
        with session_scope() as db:
            comic = db.get(Comic, books[0])
            answer = isbn_lookup.ask(db, comic)
            isbn_lookup.apply(db, comic, answer)
            assert answer["outcomes"]["google"] == "unavailable"
            assert KEY not in (comic.isbn_meta_json or "")
        assert isbn_lookup.paused_until("google")
        assert KEY not in caplog.text
    finally:
        _set_key("")


def test_connection_error_text_never_carries_the_address(monkeypatch):
    isbn_lookup.reset_state()

    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(boom))
    try:
        isbn_lookup._request("google", f"https://www.googleapis.com/books/v1/volumes?q=isbn:{FOX}&key={KEY}")
    except isbn_lookup.Unavailable as exc:
        assert KEY not in str(exc) and exc.__cause__ is None and exc.__suppress_context__
    else:
        raise AssertionError("expected Unavailable")
    finally:
        isbn_lookup.reset_state()


def test_logs_mask_the_key_in_an_address():
    assert KEY not in redact(f"GET https://www.googleapis.com/books/v1/volumes?q=isbn:{FOX}&key={KEY}")


def test_settings_api_never_sends_the_key_and_a_new_key_asks_again(net, books):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        for cid in books:  # the last lookup missed only Google's answer
            c = db.get(Comic, cid)
            c.isbn_lookup = "found"
            c.isbn_meta_json = json.dumps({"isbn": c.isbn, "sources": {"openlibrary": "found", "google": "unavailable"}})
    isbn_lookup.pause("google", 3600, "test")
    client = _client(app)
    try:
        res = client.put("/api/admin/settings", json={"google_books_api_key": f"  {KEY} "}, headers=H)
        assert res.status_code == 200
        with session_scope() as db:
            assert settings_store.get_setting(db, "google_books_api_key") == KEY  # trimmed
            assert {db.get(Comic, cid).isbn_lookup for cid in books} == {None}  # asked again by the next run
        assert not isbn_lookup.paused_until("google")
        got = client.get("/api/admin/settings", headers=H).json()
        assert "google_books_api_key" not in got and KEY not in json.dumps(got)
        assert got["google_books_api_key_set"] is True and got["google_books_api_key_hint"] == f"…{KEY[-4:]}"
        assert "google_books_api_key" not in got["defaults"]
        assert client.put("/api/admin/settings", json={"google_books_api_key": 5}, headers=H).status_code == 400
        # removing it: keyless again, nothing asked again
        assert client.put("/api/admin/settings", json={"google_books_api_key": ""}, headers=H).status_code == 200
        got = client.get("/api/admin/settings", headers=H).json()
        assert got["google_books_api_key_set"] is False and got["google_books_api_key_hint"] == ""
    finally:
        _set_key("")
        client.__exit__(None, None, None)


def test_the_key_is_a_secret_default():
    assert "google_books_api_key" in settings_store.SECRET_DEFAULTS
    assert "google_books_api_key" not in settings_store.public_defaults()


def test_keyless_google_is_skipped_and_the_book_settles(net, books):  # noqa: F811
    """0.90: keyless Google answered 429 every time, so every item stayed ``isbn_lookup`` NULL and
    was asked of Open Library / the National Library again every run. Without a key Google is not asked at all."""
    _set_key("")
    net.google = (200, GOOGLE_FOX)  # would answer: it must not be asked
    with session_scope() as db:
        comic = db.get(Comic, books[0])
        answer = isbn_lookup.ask(db, comic)
        assert answer["outcomes"]["google"] == "skipped"
        assert not [u for u in net.calls if "googleapis.com" in u]
        isbn_lookup.apply(db, comic, answer)
        assert comic.isbn_lookup in ("found", "none")  # settled, not waiting forever
        assert json.loads(comic.isbn_meta_json)["sources"]["google"] == "skipped"
        assert not isbn_lookup.all_unavailable({"outcomes": {"google": "skipped"}})
        assert isbn_lookup.all_unavailable({"outcomes": {"openlibrary": "unavailable", "google": "skipped"}})
    assert isbn_lookup.asked_sources() == ("openlibrary", "bn")
    isbn_lookup.pause("openlibrary", 3600, "test")
    isbn_lookup.pause("bn", 3600, "test")
    assert isbn_lookup.all_paused()  # keyless Google never keeps a run going
    _set_key(KEY)
    try:
        assert not isbn_lookup.all_paused()
    finally:
        _set_key("")


def test_a_cached_google_answer_still_counts_without_a_key(net, books):  # noqa: F811
    _set_key(KEY)
    net.google = (200, GOOGLE_FOX)
    with session_scope() as db:
        comic = db.get(Comic, books[0])
        isbn_lookup.record(db, "google", comic.isbn)  # cached while a key was set
    _set_key("")
    net.calls.clear()
    with session_scope() as db:
        answer = isbn_lookup.ask(db, db.get(Comic, books[0]))
        assert answer["outcomes"]["google"] == "found" and "google" in answer["records"]
    assert not [u for u in net.calls if "googleapis.com" in u]


def test_a_saved_key_asks_again_the_items_settled_while_google_was_skipped(net, books):  # noqa: F811
    with session_scope() as db:
        a, b = (db.get(Comic, cid) for cid in books)
        a.isbn_lookup = "none"
        a.isbn_meta_json = json.dumps({"isbn": a.isbn, "sources": {"openlibrary": "none", "google": "skipped"}})
        b.isbn_lookup = "found"
        b.isbn_meta_json = json.dumps({"isbn": b.isbn, "sources": {"openlibrary": "found", "google": "found"}})
        assert isbn_lookup.key_saved(db) == 1
        assert (a.isbn_lookup, b.isbn_lookup) == (None, "found")


# --- 0.90: "Test key" and the catalogues' state ------------------------------------------------------------

INVALID = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                     "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]}}


def test_the_key_test_asks_once_and_says_what_went_wrong(net, monkeypatch):  # noqa: F811
    from app.services import service_alerts as sa

    sa.reset()
    for status, body, kind, words in ((200, GOOGLE_FOX, "ok", "works"), (400, INVALID, "auth", "API_KEY_INVALID"),
                                      (403, {"error": {"message": "accessNotConfigured"}}, "auth", "Books API"),
                                      (429, {"error": {"message": "quota"}}, "rate_limit", "quota"),
                                      (503, {}, "server", "HTTP 503")):
        net.google = (status, body)
        net.calls.clear()
        ok, got, message = isbn_lookup.test_google_key(KEY)
        assert (ok, got) == (status == 200, kind) and words in message and KEY not in message
        assert len([u for u in net.calls if "googleapis.com" in u]) == 1
        assert not isbn_lookup.paused_until("google")  # a test never pauses the source
    assert isbn_lookup.test_google_key("")[1] == "auth" and sa.active() == []


def test_a_rejected_key_in_a_lookup_is_an_auth_alert_and_pauses_google(net, books):  # noqa: F811
    from app.services import service_alerts as sa

    sa.reset()
    _set_key(KEY)
    try:
        net.google = (400, INVALID)
        with session_scope() as db:
            answer = isbn_lookup.ask(db, db.get(Comic, books[0]))
        assert answer["outcomes"]["google"] == "unavailable" and isbn_lookup.paused_until("google")
        [alert] = sa.active()
        assert alert["id"] == "isbn:google" and alert["kind"] == "auth"
    finally:
        _set_key("")
        sa.reset()


def test_the_api_tests_the_key_and_lists_the_catalogues(net, books):  # noqa: F811
    from app.main import app

    client = _client(app)
    try:
        net.google = (400, INVALID)
        res = client.post("/api/admin/google-books/test", json={"api_key": KEY}, headers=H)
        assert res.status_code == 400 and "API_KEY_INVALID" in res.json()["detail"] and KEY not in res.text
        net.google = (200, GOOGLE_FOX)
        assert client.post("/api/admin/google-books/test", json={"api_key": KEY}, headers=H).json()["ok"] is True
        with session_scope() as db:
            c = db.get(Comic, books[0])
            c.isbn_lookup = None
            c.isbn_meta_json = json.dumps({"isbn": c.isbn, "sources": {"openlibrary": "unavailable", "google": "skipped"}})
        isbn_lookup.pause("openlibrary", 3600, "test")
        _set_key("")  # keyless: Google is not asked
        got = {s["source"]: s for s in client.get("/api/admin/isbn-sources", headers=H).json()["sources"]}
        assert got["openlibrary"]["state"] == "paused" and got["openlibrary"]["waiting"] >= 1
        assert got["openlibrary"]["paused_until"] > 0
        assert got["google"]["state"] == "skipped" and got["bn"]["state"] == "ok"
        from app.services.health import run_checks

        with session_scope() as db:
            rows = {c["key"]: c for c in run_checks(db)}
        assert rows["isbn_source:openlibrary"]["waiting"] >= 1 and "isbn_source:bn" not in rows
    finally:
        client.__exit__(None, None, None)
