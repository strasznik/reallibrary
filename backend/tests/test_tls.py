import pytest
from fastapi.testclient import TestClient

from app import tls
from app.api import admin


def test_self_signed_pair_is_stored_and_described():
    cert, key = tls.self_signed(["192.168.1.23", "server.example"])
    info = tls.store(cert, key)
    assert set(info["names"]) == {"192.168.1.23", "server.example"} and info["self_signed"] and info["days_left"] > 700
    assert tls.has_certificate() and (tls.key_path().stat().st_mode & 0o777) == 0o600
    assert tls.info()["subject"] == info["subject"]
    tls.remove()
    assert not tls.has_certificate()


def test_mismatched_or_garbage_pairs_are_refused():
    cert, _ = tls.self_signed(["a.local"])
    _, other_key = tls.self_signed(["b.local"])
    with pytest.raises(tls.CertificateError):
        tls.store(cert, other_key)
    with pytest.raises(tls.CertificateError):
        tls.store(b"not a cert", other_key)
    assert not tls.has_certificate()


def test_switch_needs_a_certificate_and_flags_a_restart_only_when_supervised(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    req = SimpleNamespace(url=SimpleNamespace(hostname="server.example", scheme="http"))
    with pytest.raises(HTTPException):
        admin.switch_https(admin.HttpsSwitch(enabled=True), req, None)
    tls.store(*tls.self_signed(["server.example"]))
    monkeypatch.setenv("RC_PUBLIC_HTTPS_PORT", "9443")
    monkeypatch.delenv("RC_SUPERVISED", raising=False)
    out = admin.switch_https(admin.HttpsSwitch(enabled=True), req, None)
    assert out == {"restarting": False, "url": "https://server.example:9443"} and tls.enabled()
    with pytest.raises(HTTPException):
        admin.delete_certificate(req, None)  # not while HTTPS is on
    admin.switch_https(admin.HttpsSwitch(enabled=False), req, None)
    tls.remove()


def test_redirect_server_keeps_host_and_path(monkeypatch):
    import http.server
    import threading
    import urllib.request

    from app import serve

    monkeypatch.setattr(serve, "PUBLIC_HTTPS_PORT", 9443)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), serve._Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    class NoFollow(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    try:
        urllib.request.build_opener(NoFollow).open(
            urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/comic/5?x=1", headers={"Host": "server.example:9080"}))
    except urllib.error.HTTPError as exc:
        assert exc.code == 308 and exc.headers["Location"] == "https://server.example:9443/comic/5?x=1"
    else:
        raise AssertionError("no redirect")
    finally:
        srv.shutdown()
