"""0.74, security hardening: the signed audiobook stream addresses (/api/listen/<token>/...) are redacted in the
log, and a non-ASCII token is refused instead of making hmac.compare_digest raise TypeError (500)."""

import logging

from fastapi.testclient import TestClient

from app.db import session_scope
from app.logs import RedactFilter, redact
from app.services import audiobooks
from tests.test_audiobooks import _app, _library_book
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def test_listen_tokens_are_masked_in_the_log():
    line = 'GET /api/listen/12.34.1790000000.0123456789abcdef0123456789abcdef/34/0/01%20Track.mp3 HTTP/1.1" 206'
    out = redact(line)
    assert "0123456789abcdef" not in out and "/api/listen/***/34/0/01%20Track.mp3" in out
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", line.split()[1], "1.1", 206), None)
    RedactFilter().filter(record)
    assert "0123456789abcdef" not in record.getMessage()


def test_a_malformed_or_non_ascii_token_is_403_not_500(libs):  # noqa: F811
    aid = _library_book(libs, "Zsec6 Book")
    with session_scope() as db:
        good = audiobooks.sign(db, 1, aid)
    payload, mac = good.rsplit(".", 1)
    client = TestClient(_app(), raise_server_exceptions=False)
    for token in (f"{payload}.{'ż' * 32}", f"{payload}.{mac[:-1]}é", "١.٢.٣." + mac, f"{payload}.{mac.upper()}",
                  f"{payload}.{mac}.x", "x", f"-1.{aid}.9999999999.{mac}"):
        res = client.get(f"/api/listen/{token}/{aid}/0/a.mp3")
        assert res.status_code == 403, (token, res.status_code)
    with session_scope() as db:
        assert audiobooks.verify(db, f"{payload}.{'ż' * 32}", aid) is None
        assert audiobooks.verify(db, good, aid) is not None
