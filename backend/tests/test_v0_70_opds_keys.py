"""0.70: OPDS device keys limited to file types beyond EPUB (MOBI, AZW3), the "/odps" alias, no app HTML for
reader-protocol paths, and a short LAN-only password instead of a generated key (OPDS Basic auth and KOSync)."""

import hashlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import settings_store
from app.api.opds import hash_key
from app.db import session_scope
from app.models import ApiKey, Library
from app.services import client_ip
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

LAN = ("192.168.1.140", 50000)
WAN = ("8.8.8.8", 50000)


@pytest.fixture(autouse=True)
def _fresh_throttle():
    client_ip.throttle.clear()
    yield
    client_ip.throttle.clear()


def _books(db, libs):  # noqa: F811
    books = db.scalar(select(Library).where(Library.kind == "book"))
    if books is None:
        books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(books)
        db.flush()
    return books


def test_a_key_may_ask_for_mobi_and_azw3(libs):  # noqa: F811
    from app.main import app

    _user("v070-kindle", "v070-kindle-pass")
    with session_scope() as db:
        books = _books(db, libs)
        folder = Path(books.path) / "Kindlefmt Author"
        folder.mkdir(parents=True, exist_ok=True)
        bookfiles.make_mobi(folder / "Kindlefmt Mobi Novel.mobi", "Kindlefmt Mobi Novel", "Kindlefmt Author")
        mobi = import_file(db, folder / "Kindlefmt Mobi Novel.mobi")
        bookfiles.make_epub(folder / "Kindlefmt Epub Novel.epub", "Kindlefmt Epub Novel", ["Kindlefmt Author"])
        epub = import_file(db, folder / "Kindlefmt Epub Novel.epub")
        db.commit()
        mobi_id, epub_id = mobi.id, epub.id
    with TestClient(app) as client:
        _signed_in(client, "v070-kindle", "v070-kindle-pass")
        mobi_key = client.post("/api/keys", json={"name": "Kindle", "formats": "mobi,azw3"}, headers=H).json()
        assert mobi_key["formats"] == ".azw3,.mobi"
        epub_key = client.post("/api/keys", json={"name": "X4", "formats": "epub"}, headers=H).json()["key"]
        plain = client.post("/api/keys", json={"name": "iPad"}, headers=H).json()["key"]
        found = client.get("/opds/search?q=Kindlefmt", auth=("v070-kindle", mobi_key["key"])).text
        assert f"/comics/{mobi_id}/file" in found and f"/comics/{epub_id}/file" not in found
        assert client.get(f"/opds/comics/{mobi_id}/file", auth=("v070-kindle", mobi_key["key"])).status_code == 200
        assert client.get(f"/opds/comics/{epub_id}/file", auth=("v070-kindle", mobi_key["key"])).status_code == 404
        found = client.get("/opds/search?q=Kindlefmt", auth=("v070-kindle", epub_key)).text
        assert f"/comics/{epub_id}/file" in found and f"/comics/{mobi_id}/file" not in found
        # without file types a Books library still offers EPUB only (0.29)
        found = client.get("/opds/search?q=Kindlefmt", auth=("v070-kindle", plain)).text
        assert f"/comics/{epub_id}/file" in found and f"/comics/{mobi_id}/file" not in found
        assert client.get(f"/opds/comics/{mobi_id}/file", auth=("v070-kindle", plain)).status_code == 404


def test_odps_is_an_alias_and_protocol_paths_never_get_the_app_page(libs):  # noqa: F811
    from app.main import app

    with TestClient(app, follow_redirects=False) as client:
        for path, to in (("/odps", "/opds"), ("/odps/", "/opds/"), ("/odps/recent?page=1", "/opds/recent?page=1"),
                         ("/odps/key/abc/", "/opds/key/abc/")):
            res = client.get(path)
            assert res.status_code == 308 and res.headers["location"] == to, path
        for path in ("/opdsx", "/opds/nothing-here", "/kosync/nothing", "/kosync/api/v1/connectors",
                     "/kosync/api/v1/profile", "/kosync/api/v1/stats/sleep-image/status", "/odpsx"):
            res = client.get(path)
            assert res.status_code in (401, 404), (path, res.status_code)
            assert "text/html" not in res.headers.get("content-type", ""), path


def test_client_address_trusts_only_configured_proxies():
    class Req:
        def __init__(self, peer, headers=None):
            self.client = type("C", (), {"host": peer})()
            self.headers = headers or {}

    settings = {"trusted_proxies": []}
    real_read = settings_store.read
    settings_store.read = lambda key: settings.get(key) if key in settings else real_read(key)
    client_ip.forget_proxies()
    try:
        assert client_ip.is_lan(Req("192.168.1.140"))
        assert client_ip.is_lan(Req("127.0.0.1")) and client_ip.is_lan(Req("fd00::5"))
        assert not client_ip.is_lan(Req("203.0.113.9"))
        # a forwarding header from a host nobody trusts: never believed, never LAN
        assert not client_ip.is_lan(Req("192.168.1.23", {"x-forwarded-for": "192.168.1.36"}))
        settings["trusted_proxies"] = ["192.168.1.23"]
        client_ip.forget_proxies()
        assert client_ip.is_lan(Req("192.168.1.23", {"x-forwarded-for": "192.168.1.36"}))
        assert not client_ip.is_lan(Req("192.168.1.23", {"x-forwarded-for": "198.51.100.7"}))
        # a spoofed left-most address does not help: the right-most untrusted hop decides
        assert not client_ip.is_lan(Req("192.168.1.23", {"x-forwarded-for": "192.168.1.2, 198.51.100.7"}))
        assert not client_ip.is_lan(Req("192.168.1.23"))  # the proxy did not say for whom: fail closed
    finally:
        settings_store.read = real_read
        client_ip.forget_proxies()


def test_a_lan_password_works_only_at_home(libs):  # noqa: F811
    from app.main import app

    _user("v070-lan", "lan-pass-123")
    _user("v070-other", "other-pass-123")
    with TestClient(app, client=LAN) as client:
        _signed_in(client, "v070-lan", "lan-pass-123")
        assert client.post("/api/keys", json={"name": "X4", "lan_only": True, "password": "123"},
                           headers=H).status_code == 400
        made = client.post("/api/keys", json={"name": "V070 LAN X4", "lan_only": True, "password": "4711",
                                              "formats": "epub"}, headers=H)
        assert made.status_code == 200 and made.json()["lan_only"] and "key" not in made.json()
        assert client.post("/api/keys", json={"name": "again", "lan_only": True, "password": "4711"},
                           headers=H).status_code == 409
    with TestClient(app, client=LAN) as client:
        _signed_in(client, "v070-other", "other-pass-123")  # another user may pick the same password
        assert client.post("/api/keys", json={"name": "Kobo", "lan_only": True, "password": "4711"},
                           headers=H).status_code == 200
    md5 = hashlib.md5(b"4711").hexdigest()
    with TestClient(app, client=LAN) as lan:
        assert lan.get("/opds/", auth=("v070-lan", "4711")).status_code == 200
        assert lan.get("/opds/", auth=("v070-lan", "4712")).status_code == 401
        assert lan.get("/opds/", auth=("", "4711")).status_code == 401  # never without the user name
        assert lan.get("/opds/key/4711/").status_code == 401  # nor in the address
        assert lan.get("/kosync/users/auth", headers={"x-auth-user": "v070-lan", "x-auth-key": md5}).status_code == 200
        assert lan.get("/kosync/users/auth", headers={"x-auth-user": "v070-other", "x-auth-key": md5}).status_code == 200
    with TestClient(app, client=WAN) as wan:
        assert wan.get("/opds/", auth=("v070-lan", "4711")).status_code == 401
        res = wan.get("/kosync/users/auth", headers={"x-auth-user": "v070-lan", "x-auth-key": md5})
        assert res.status_code == 401 and res.json() == {"code": 2001, "message": "Unauthorized"}
    with session_scope() as db:
        row = db.scalar(select(ApiKey).where(ApiKey.name == "V070 LAN X4"))
        assert row.lan_only and row.key_hash != hashlib.sha256(b"4711").hexdigest()


def test_wrong_passwords_are_slowed_down(libs):  # noqa: F811
    from app.main import app

    with TestClient(app, client=("192.168.1.88", 1)) as client:
        for _ in range(client_ip.Throttle.LIMIT):
            assert client.get("/kosync/users/auth", headers={"x-auth-user": "nobody", "x-auth-key": "0" * 32}
                              ).status_code == 401
        res = client.get("/kosync/users/auth", headers={"x-auth-user": "nobody", "x-auth-key": "0" * 32})
        assert res.status_code == 429 and res.json()["code"] == 2001
        assert client.get("/opds/", auth=("nobody", "x")).status_code == 429


def test_the_row_of_a_home_network_password_is_never_found_as_a_key(libs):  # noqa: F811
    """It counts with the user's name and at home only (``lan_key_user``), whatever text would lead to it."""
    from app.main import app

    uid = _user("v070-row", "row-pass-123")
    with session_scope() as db:
        db.add(ApiKey(user_id=uid, name="V070 row", key_hash=hash_key("row-of-a-password"), prefix="LAN", lan_only=True))
    for address in (LAN, WAN):
        with TestClient(app, client=address) as client:
            assert client.get("/opds/key/row-of-a-password/").status_code == 401
            assert client.get("/opds/", auth=("v070-row", "row-of-a-password")).status_code == 401
            assert client.get("/api/now-reading?key=row-of-a-password").status_code == 401
            assert client.get("/api/now-reading", headers={"X-Api-Key": "row-of-a-password"}).status_code == 401
            assert client.get("/api/now-reading", headers={"Authorization": "Bearer row-of-a-password"}
                              ).status_code == 401


@pytest.mark.parametrize("ask", [
    lambda c, key: c.get(f"/opds/key/{key}/"),
    lambda c, key: c.get(f"/api/now-reading?key={key}"),
    lambda c, key: c.get("/api/now-reading", headers={"X-Api-Key": key}),
])
def test_wrong_keys_in_the_address_count_like_wrong_passwords(libs, ask):  # noqa: F811
    from app.main import app

    _user("v070-slow", "slow-pass-123")
    with TestClient(app, client=LAN) as client:
        _signed_in(client, "v070-slow", "slow-pass-123")
        key = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()["key"]
        client.post("/api/keys", json={"name": "reader", "lan_only": True, "password": "4711"}, headers=H)
        for _ in range(client_ip.Throttle.LIMIT + 1):  # a page opened in the signed-in browser is no guess
            assert ask(client, "wrong").status_code == 200
    md5 = hashlib.md5(key.encode()).hexdigest()
    with TestClient(app, client=LAN) as client:
        for _ in range(client_ip.Throttle.LIMIT):
            assert ask(client, "wrong").status_code == 401
        assert ask(client, "wrong").status_code == 429
        assert client.get("/opds/", auth=("v070-slow", "4711")).status_code == 429
        assert client.get("/kosync/users/auth", headers={
            "x-auth-user": "v070-slow", "x-auth-key": hashlib.md5(b"4711").hexdigest()}).status_code == 429
        # a device with its generated key goes on: nobody guesses one
        assert ask(client, key).status_code == 200
        assert client.get("/opds/", auth=("v070-slow", key)).status_code == 200
        assert client.get("/kosync/users/auth", headers={"x-auth-user": "v070-slow", "x-auth-key": md5}
                          ).status_code == 200
    with TestClient(app, client=("192.168.1.141", 1)) as other:  # another address is not concerned
        assert other.get("/opds/", auth=("v070-slow", "4711")).status_code == 200
