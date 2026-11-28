"""0.74, security hardening: X-Forwarded-* is believed only from a trusted proxy.

uvicorn must not replace the client with the left-most X-Forwarded-For of any peer before the app sees it
(``--proxy-headers --forwarded-allow-ips "*"``), so these tests run the app wrapped exactly the way
``serve._uvicorn_cmd`` configures uvicorn (``_served()``)."""

import hashlib

import pytest
from fastapi.testclient import TestClient

from app import settings_store
from app.db import session_scope
from app.services import client_ip
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

PROXY = "192.168.1.31"
PUBLIC = ("203.0.113.50", 40000)


def _served():
    """The ASGI app as uvicorn serves it with the options serve.py passes (proxy-headers handling included)."""
    import uvicorn

    from app.main import app
    from app.serve import _uvicorn_cmd

    cmd = _uvicorn_cmd(False)
    options = {"proxy_headers": "--no-proxy-headers" not in cmd, "log_config": None}
    if "--forwarded-allow-ips" in cmd:
        options["forwarded_allow_ips"] = cmd[cmd.index("--forwarded-allow-ips") + 1]
    config = uvicorn.Config(app, **options)
    config.load()
    return config.loaded_app


def _set_proxies(value: list[str]) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "trusted_proxies", value)
    client_ip.forget_proxies()


@pytest.fixture(autouse=True)
def _clean():
    client_ip.throttle.clear()
    _set_proxies([])
    yield
    _set_proxies([])
    client_ip.throttle.clear()


@pytest.fixture()
def lan_password(libs):  # noqa: F811
    """User sec1-lan with the LAN-only device password 4711 (made from a LAN address)."""
    from app.main import app

    _user("sec1-lan", "sec1-lan-pass-1")
    with TestClient(app, client=("192.168.1.140", 1)) as client:
        _signed_in(client, "sec1-lan", "sec1-lan-pass-1")
        res = client.post("/api/keys", json={"name": "SEC1 X4", "lan_only": True, "password": "4711"}, headers=H)
        assert res.status_code in (200, 409)
    return "sec1-lan", "4711"


def test_uvicorn_no_longer_trusts_forwarding_headers_from_everyone():
    from app.serve import _uvicorn_cmd

    for https in (False, True):
        cmd = _uvicorn_cmd(https)
        assert "--no-proxy-headers" in cmd and "--forwarded-allow-ips" not in cmd and "*" not in cmd


def test_a_new_forwarded_for_per_request_does_not_dodge_the_throttle(libs):  # noqa: F811
    with TestClient(_served(), client=PUBLIC) as client:
        codes = [client.get("/opds/", auth=("nobody", "wrong"), headers={"X-Forwarded-For": f"198.51.100.{i}"}
                            ).status_code for i in range(client_ip.Throttle.LIMIT + 2)]
        assert codes[:client_ip.Throttle.LIMIT] == [401] * client_ip.Throttle.LIMIT and codes[-1] == 429
    client_ip.throttle.clear()
    with TestClient(_served(), client=PUBLIC) as client:
        codes = [client.get("/kosync/users/auth", headers={"x-auth-user": "nobody", "x-auth-key": "0" * 32,
                                                           "X-Forwarded-For": f"198.51.100.{i}"}).status_code
                 for i in range(client_ip.Throttle.LIMIT + 2)]
        assert codes[-1] == 429


def test_a_public_peer_cannot_pose_as_the_trusted_proxy(lan_password):
    _set_proxies([PROXY])
    user, password = lan_password
    md5 = hashlib.md5(password.encode()).hexdigest()
    spoof = {"X-Forwarded-For": f"{PROXY}, 10.0.0.5"}
    with TestClient(_served(), client=PUBLIC) as client:
        assert client.get("/opds/", auth=(user, password), headers=spoof).status_code == 401
        assert client.get("/kosync/users/auth", headers={**spoof, "x-auth-user": user, "x-auth-key": md5}
                          ).status_code == 401


def test_the_trusted_proxy_forwards_a_lan_client_and_nobody_else(lan_password):
    _set_proxies([PROXY])
    user, password = lan_password
    with TestClient(_served(), client=(PROXY, 5555)) as client:
        assert client.get("/opds/", auth=(user, password), headers={"X-Forwarded-For": "192.168.1.88"}
                          ).status_code == 200
        # an internet client behind the proxy, also with a spoofed left-most address: the right-most hop decides
        assert client.get("/opds/", auth=(user, password), headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 401
        assert client.get("/opds/", auth=(user, password), headers={"X-Forwarded-For": "192.168.1.2, 8.8.8.8"}
                          ).status_code == 401
    # a direct LAN request is unaffected by the setting
    with TestClient(_served(), client=("192.168.1.140", 1)) as client:
        assert client.get("/opds/", auth=(user, password)).status_code == 200


def test_throttle_through_the_trusted_proxy_counts_each_real_client(libs):  # noqa: F811
    _set_proxies([PROXY])
    with TestClient(_served(), client=(PROXY, 5555)) as client:
        for _ in range(client_ip.Throttle.LIMIT):
            client.get("/opds/", auth=("nobody", "wrong"), headers={"X-Forwarded-For": "8.8.4.4"})
        assert client.get("/opds/", auth=("nobody", "wrong"), headers={"X-Forwarded-For": "8.8.4.4"}).status_code == 429
        # another visitor of the same proxy is not locked out by that one
        assert client.get("/opds/", auth=("nobody", "wrong"), headers={"X-Forwarded-For": "9.9.9.9"}).status_code == 401


def test_https_behind_the_trusted_proxy_and_plain_http_direct(libs):  # noqa: F811
    from tests.test_audiobooks import _library_book

    aid = _library_book(libs, "Zsec1 Book")
    _user("sec1-https", "sec1-https-pass-1")
    creds = {"username": "sec1-https", "password": "sec1-https-pass-1"}
    behind = {"X-Forwarded-For": "192.168.1.88", "X-Forwarded-Proto": "https",
              "X-Forwarded-Host": "library.example.org"}
    _set_proxies([PROXY])
    with TestClient(_served(), client=(PROXY, 5555)) as client:
        res = client.post("/api/auth/login", json=creds, headers={**H, **behind})
        assert res.status_code == 200 and "secure" in res.headers["set-cookie"].lower()
        from app.security import COOKIE_NAME

        client.cookies.set(COOKIE_NAME, res.cookies[COOKIE_NAME])  # httpx keeps a Secure cookie for https only
        m3u = client.get(f"/api/audiobooks/{aid}/playlist.m3u", headers=behind).text.splitlines()
        assert m3u[3].startswith("https://library.example.org/api/listen/")
        opds = client.get("/opds/", auth=("sec1-https", "sec1-https-pass-1"), headers=behind)
        assert opds.status_code in (200, 401)
    # the same headers from a peer that is not a trusted proxy change nothing
    with TestClient(_served(), client=("192.168.1.140", 1)) as client:
        res = client.post("/api/auth/login", json=creds, headers={**H, **behind})
        assert res.status_code == 200 and "secure" not in res.headers["set-cookie"].lower()
        m3u = client.get(f"/api/audiobooks/{aid}/playlist.m3u", headers=behind).text.splitlines()
        assert m3u[3].startswith("http://testserver/api/listen/")


def test_a_saved_proxy_list_counts_without_a_restart(lan_password):
    from app.main import app
    from tests.test_regressions_0_04 import _user as make_user

    make_user("sec1-admin", "sec1-admin-pass-1", admin=True)
    user, password = lan_password
    with TestClient(_served(), client=(PROXY, 5555)) as client:
        assert client.get("/opds/", auth=(user, password), headers={"X-Forwarded-For": "192.168.1.88"}
                          ).status_code == 401
    with TestClient(app, client=("192.168.1.140", 1)) as admin:
        _signed_in(admin, "sec1-admin", "sec1-admin-pass-1")
        assert admin.put("/api/admin/settings", json={"trusted_proxies": PROXY}, headers=H).status_code == 200
    with TestClient(_served(), client=(PROXY, 5555)) as client:
        assert client.get("/opds/", auth=(user, password), headers={"X-Forwarded-For": "192.168.1.88"}
                          ).status_code == 200
