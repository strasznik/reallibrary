""""What's new" after an update (services/whats_new.py, /api/auth/whats-new): versions ordered by HISTORY.md (labels,
never numbers), the Polish twin file HISTORY.pl.md (same versions, same bullets), fresh installs and new accounts get
no dialog, the migration lets the accounts of an updated install see the running version once."""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import User
from app.services import history, whats_new
from tests.test_setup_wizard import run_fresh

H = {"X-Requested-With": "RealLibrary"}
ROOT = history.history_file().parent


# --- the Polish twin file -----------------------------------------------------------------------------------------

def _both(keep_empty=True):
    en = history.parse_history((ROOT / "HISTORY.md").read_text(encoding="utf-8"), keep_empty)
    pl = history.parse_history((ROOT / "HISTORY.pl.md").read_text(encoding="utf-8"), keep_empty)
    return en, pl


def _translated(en: list[dict]) -> list[dict]:
    """Unreleased and every version down to 1.0 (by position in the file, not by number): these need a Polish twin."""
    labels = [v["version"] for v in en]
    return en[: labels.index("1.0") + 1]


def test_the_polish_history_has_every_version_and_every_line_of_the_english_one():
    """Every HISTORY.md line from 1.0 on gets its Polish twin in HISTORY.pl.md in the same change: the same versions
    (same order, same dates), the same number of bullets per section and of points per bullet."""
    en, pl = _both()
    assert [v["version"] for v in pl] == [v["version"] for v in en][: len(pl)], "versions out of step"
    twins = {v["version"]: v for v in pl}
    for v in _translated(en):
        twin = twins.get(v["version"])
        assert twin is not None, f"HISTORY.pl.md has no section {v['version']}"
        assert twin["date"] == v["date"], v["version"]
        for section in ("features", "fixes"):
            a, b = v[section], twin[section]
            assert len(a) == len(b), (f"{v['version']} {section}: {len(a)} English lines, {len(b)} Polish "
                                      f"(add the Polish twin of every new HISTORY.md line)")
            for i, (x, y) in enumerate(zip(a, b, strict=True)):
                assert len(x["points"]) == len(y["points"]), (v["version"], section, i)


def test_the_polish_lines_keep_the_code_spans_and_numbers():
    """A cheap check that a twin is the same line: its `code` spans and its numbers are those of the English line."""
    en, pl = _both()
    twins = {v["version"]: v for v in pl}
    code = re.compile(r"`[^`]+`")
    digits = re.compile(r"\d+")
    for v in _translated(en):
        for section in ("features", "fixes"):
            for i, (x, y) in enumerate(zip(v[section], twins[v["version"]][section], strict=True)):
                where = (f"HISTORY.pl.md {v['version']} {section} line {i + 1} ({y['text'][:50]}...) is not the "
                         f"twin of HISTORY.md's ({x['text'][:50]}...): keep the lines in the same order and keep each "
                         f"line's `code` spans and numbers")
                assert sorted(code.findall(x["text"])) == sorted(code.findall(y["text"])), where
                assert sorted(digits.findall(x["text"])) == sorted(digits.findall(y["text"])), where


def test_the_image_ships_the_polish_history():
    assert "COPY HISTORY.pl.md ./HISTORY.pl.md" in (ROOT / "Dockerfile").read_text()
    assert "!HISTORY.pl.md" in (ROOT / ".dockerignore").read_text()
    assert history.history_file("HISTORY.pl.md") == ROOT / "HISTORY.pl.md"


# --- pairing the two files ---------------------------------------------------------------------------------------

EN = [
    {"version": "1.2", "date": "2026-01-02", "features": [{"text": "Shelves.", "points": []},
                                                          {"text": "Badges.", "points": ["One.", "Two."]}],
     "fixes": [{"text": "A crash.", "points": []}]},
    {"version": "1.1", "date": "2026-01-01", "features": [{"text": "Lists.", "points": []}], "fixes": []},
]


def test_localized_pairs_by_version_section_and_position():
    pl = [{"version": "1.2", "date": "2026-01-02",
           "features": [{"text": "Półki.", "points": []}, {"text": "Odznaki.", "points": ["Jeden.", "Dwa."]}],
           "fixes": []}]
    out = {v["version"]: v for v in history.localized(EN, "pl", pl)}
    assert [e["text"] for e in out["1.2"]["features"]] == ["Półki.", "Odznaki."]
    assert out["1.2"]["features"][1]["points"] == ["Jeden.", "Dwa."]
    assert out["1.2"]["features_in_english"] is False
    # a section with another number of lines cannot be paired: it stays English and says so
    assert out["1.2"]["fixes"] == EN[0]["fixes"] and out["1.2"]["fixes_in_english"] is True
    assert out["1.2"]["in_english"] is True
    # a version without its Polish twin: English
    assert out["1.1"]["features"] == EN[1]["features"] and out["1.1"]["features_in_english"] is True
    # an empty English section is not "in English"
    assert out["1.1"]["fixes"] == [] and out["1.1"]["fixes_in_english"] is False
    # English asked: as it is
    assert [v["features"] for v in history.localized(EN, "en", pl)] == [EN[0]["features"], EN[1]["features"]]


# --- which versions are new -------------------------------------------------------------------------------------

@pytest.fixture
def order(monkeypatch):
    labels = ["1.10", "1.9", "1.2", "1.1", "1.0"]
    monkeypatch.setattr(history, "release_order", lambda: labels)
    return labels


def test_versions_are_ordered_by_the_file_never_as_numbers(order):
    assert whats_new.versions_since("1.9", "1.10") == ["1.10"]  # 1.10 is newer than 1.9, not older
    assert whats_new.versions_since("1.1", "1.10") == ["1.10", "1.9", "1.2"]  # several skipped: newest first
    assert whats_new.versions_since("1.10", "1.10") == []
    assert whats_new.versions_since("1.10", "1.9") == []  # a downgrade shows nothing
    assert whats_new.versions_since(None, "1.10") == []  # unknown: stamped silently instead
    assert whats_new.versions_since("0.55", "1.10") == ["1.10"]  # a label the file does not have: the running one
    assert whats_new.versions_since("1.2", "1.11") == []  # the running label is not in the file
    assert whats_new.previous_release("1.10") == "1.9" and whats_new.previous_release("1.0") is None
    assert whats_new.previous_release("2.0") is None


def test_the_real_file_order_never_lists_unreleased():
    order = history.release_order()
    assert "Unreleased" not in order and "1.0" in order
    assert order.index("1.3") < order.index("1.2") < order.index("1.0")


def test_a_downgrade_keeps_the_newer_seen_version(order, monkeypatch):
    monkeypatch.setattr(whats_new, "APP_VERSION", "1.9")
    with session_scope() as db:
        user = _user(db, "whatsnew-downgrade", False)
        user.last_seen_version = "1.10"
        whats_new.mark_seen(db, user)
        assert user.last_seen_version == "1.10"
        user.last_seen_version = "1.2"
        whats_new.mark_seen(db, user)
        assert user.last_seen_version == "1.9"


# --- the endpoints ------------------------------------------------------------------------------------------------

def _user(db, name: str, admin: bool) -> User:
    from app.security import hash_password

    user = db.scalar(select(User).where(User.username == name))
    if user is None:
        user = User(username=name, password_hash=hash_password(f"{name}-pass-1"), is_admin=admin)
        db.add(user)
        db.flush()
    return user


def _client(name: str, admin: bool) -> TestClient:
    from app.main import app

    with session_scope() as db:
        _user(db, name, admin).last_seen_version = None  # an account made before "What's new" existed
    client = TestClient(app)
    client.__enter__()
    assert client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass-1"},
                       headers=H).status_code == 200
    return client


def _seen(name: str) -> str | None:
    with session_scope() as db:
        return db.scalar(select(User.last_seen_version).where(User.username == name))


def _set_seen(name: str, version: str | None) -> None:
    with session_scope() as db:
        db.scalar(select(User).where(User.username == name)).last_seen_version = version


@pytest.mark.parametrize("admin", [True, False])
def test_the_dialog_shows_once_after_an_update_in_the_users_language(admin, monkeypatch):
    monkeypatch.setattr(whats_new, "APP_VERSION", "1.2")  # released versions: their text no longer changes
    name = f"whatsnew-{'admin' if admin else 'reader'}"
    client = _client(name, admin)
    try:
        # an account without a seen version: stamped silently on its first page, no dialog
        assert client.get("/api/auth/status").json()["whats_new"] is False
        assert _seen(name) == "1.2"
        # the app was updated from 1.0 to 1.2 since this user's last visit
        _set_seen(name, "1.0")
        assert client.get("/api/auth/status").json()["whats_new"] is True
        en = client.get("/api/auth/whats-new").json()
        assert en["pending"] is True and en["current"] == "1.2" and en["last_seen"] == "1.0"
        assert [v["version"] for v in en["versions"]] == ["1.2", "1.1"]  # newest first, 1.0 already seen
        english = {v["version"]: v for v in history.version_history()}
        assert en["versions"][0]["features"] == english["1.2"]["features"]
        assert en["versions"][0]["in_english"] is False
        pl = client.get("/api/auth/whats-new", params={"lang": "pl"}).json()
        polish = {v["version"]: v for v in history.polish_history()}
        assert pl["versions"][0]["features"] == polish["1.2"]["features"]
        assert pl["versions"][0]["features"] != english["1.2"]["features"]
        assert pl["versions"][0]["in_english"] is False
        # OK: seen; the status says nothing more, the text stays available (the footer opens it again)
        res = client.post("/api/auth/whats-new/seen", headers=H)
        assert res.status_code == 200 and res.json() == {"whats_new": False, "last_seen": "1.2"}
        assert _seen(name) == "1.2"
        assert client.get("/api/auth/status").json()["whats_new"] is False
        again = client.get("/api/auth/whats-new", params={"lang": "pl"}).json()
        assert again["pending"] is False and [v["version"] for v in again["versions"]] == ["1.2"]
        # without the custom header (another site) the POST is refused
        assert client.post("/api/auth/whats-new/seen").status_code == 403
    finally:
        client.__exit__(None, None, None)


def test_signed_out_gets_nothing():
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/api/auth/status").json()["whats_new"] is False
        assert client.get("/api/auth/whats-new").status_code == 401
        assert client.post("/api/auth/whats-new/seen", headers=H).status_code == 401


def test_a_new_account_starts_at_the_running_version(monkeypatch):
    from app import settings_store
    from app.config import APP_VERSION
    from app.main import app

    with session_scope() as db:
        before = settings_store.get_setting(db, "allow_registration")
        settings_store.set_setting(db, "allow_registration", True)
    try:
        with TestClient(app) as client:
            res = client.post("/api/auth/register", json={"username": "whatsnew-newcomer", "password": "password123"},
                              headers=H)
            assert res.status_code == 200, res.text
            assert _seen("whatsnew-newcomer") == APP_VERSION
            assert client.get("/api/auth/status").json()["whats_new"] is False
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "allow_registration", before)


def test_admin_version_history_in_polish():
    client = _client("whatsnew-history-admin", True)
    try:
        en = client.get("/api/admin/history").json()["versions"]
        pl = {v["version"]: v for v in client.get("/api/admin/history", params={"lang": "pl"}).json()["versions"]}
        assert len(pl) == len(en)
        assert pl["1.0"]["in_english"] is False and pl["1.0"]["features"] == {
            v["version"]: v for v in history.polish_history()}["1.0"]["features"]
        old = next(v for v in en if v["version"] == "0.105")  # before 1.0: English only
        assert pl["0.105"]["features"] == old["features"] and pl["0.105"]["in_english"] is True
    finally:
        client.__exit__(None, None, None)


# --- fresh install and the migration -----------------------------------------------------------------------------

def test_fresh_install_admin_gets_no_dialog(tmp_path):
    out = run_fresh(tmp_path, r'''
from app.config import APP_VERSION
res = client.post("/api/setup/account", json={"username": "first", "password": "password123"}, headers=H)
result["account"] = res.status_code
result["whats_new"] = client.get("/api/auth/status").json()["whats_new"]
with session_scope() as db:
    result["seen"] = db.query(User).one().last_seen_version
result["version"] = APP_VERSION
''')
    assert out["account"] == 200
    assert out["whats_new"] is False and out["seen"] == out["version"]


def test_an_updated_install_shows_the_running_version_once(tmp_path):
    """The accounts of a database from before the column: the migration gives them the release before the running
    one, so the running version's notes show once."""
    seed = r'''
from sqlalchemy import text
from app.db import init_engine, create_schema, get_engine
init_engine(); create_schema()
from app.security import hash_password
with session_scope() as db:
    db.add(User(username="old", password_hash=hash_password("password123"), is_admin=True))
with get_engine().begin() as conn:
    conn.execute(text("ALTER TABLE users DROP COLUMN last_seen_version"))
'''
    out = run_fresh(tmp_path, r'''
from app.services import whats_new
with session_scope() as db:
    result["seen"] = db.query(User).one().last_seen_version
result["before"] = whats_new.previous_release()
client.post("/api/auth/login", json={"username": "old", "password": "password123"}, headers=H)
result["whats_new"] = client.get("/api/auth/status").json()["whats_new"]
''', seed)
    assert out["before"] and out["seen"] == out["before"]
    assert out["whats_new"] is True
