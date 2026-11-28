"""uvicorn's errors never reached data/logs/reallibrary.log (its "uvicorn" logger does not
propagate to root, and only the in-memory buffer was attached to it): a failed request's traceback and the request
line of a 5xx / 4xx answer (not 401/404) go to the file now, with keys redacted and no query string."""

import logging
import uuid
from logging.config import dictConfig

from uvicorn.config import LOGGING_CONFIG


def test_uvicorn_errors_and_failed_requests_reach_the_log_file(monkeypatch):
    from app import logs

    root = logging.getLogger()
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (list(logging.getLogger(n).handlers), list(logging.getLogger(n).filters),
                 logging.getLogger(n).propagate, logging.getLogger(n).level) for n in names}
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(logs, "_installed", False)  # install once more in this test (it runs once per process)
    dictConfig(LOGGING_CONFIG)  # what `python -m uvicorn` sets up before the app's lifespan installs ours
    try:
        logs.install("info")
        boom = f"boom in a request {uuid.uuid4().hex}"
        try:
            raise RuntimeError(boom)
        except RuntimeError:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
        access = logging.getLogger("uvicorn.access")
        fmt = '%s - "%s %s HTTP/%s" %d'
        access.info(fmt, "10.0.0.5:1234", "GET", "/api/comics/5?key=SECRETKEY123", "1.1", 500)
        access.info(fmt, "10.0.0.5:1234", "POST", "/api/admin/settings", "1.1", 422)
        access.info(fmt, "10.0.0.5:1234", "GET", "/opds/key/rc_SECRETOPDS/catalog", "1.1", 503)
        access.info(fmt, "10.0.0.5:1234", "GET", "/api/auth/status", "1.1", 401)
        access.info(fmt, "10.0.0.5:1234", "GET", "/api/missing", "1.1", 404)
        access.info(fmt, "10.0.0.5:1234", "GET", "/api/series", "1.1", 200)
        for h in root.handlers:
            h.flush()
        # the file is shared with the other tests of the run: only what this test wrote counts
        text = logs.log_file().read_text(encoding="utf-8")
        assert text.count(f"RuntimeError: {boom}") == 1  # no second copy through root
        text = text[text.find(f"RuntimeError: {boom}"):]
        assert "WARNING app.http: GET /api/comics/5 answered 500" in text
        assert "INFO app.http: POST /api/admin/settings answered 422" in text
        assert "GET /opds/key/***/catalog answered 503" in text
        assert "SECRETKEY123" not in text and "rc_SECRETOPDS" not in text and "10.0.0.5" not in text
        assert "/api/auth/status" not in text and "/api/missing" not in text and "/api/series answered" not in text
    finally:
        for n, (hs, fs, prop, lvl) in saved.items():
            lg = logging.getLogger(n)
            for h in lg.handlers[:]:
                if h not in hs:
                    lg.removeHandler(h)
            lg.filters[:] = fs
            lg.propagate, lg.level = prop, lvl
            for h in hs:
                if h not in lg.handlers:
                    lg.addHandler(h)
        for h in root.handlers[:]:
            if h not in handlers:
                root.removeHandler(h)
                h.close()
        root.setLevel(level)
