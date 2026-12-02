"""Articles (saved web pages), phase 1: the optional library kind. The setup wizard asks about it with a question of
its own (yes: the library, its inbox and the fetch switch; no: nothing), an Articles library is always managed and
there is one per install, and it is never a Dump target or a folder of comic files."""

import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import KIND_ARTICLE, LIBRARY_KINDS, NO_COMICVINE_KINDS, Library
from app.services import articles, organizer, scanner
from app.services import setup as svc
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_setup_wizard import FINISH, run_fresh
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _leave_no_trace():
    yield
    from app.config import get_config

    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.kind == KIND_ARTICLE)):
            db.delete(lib)
    shutil.rmtree(get_config().library_dir / "Articles setup", ignore_errors=True)


def _admin():
    from app.main import app

    return _client(app, "article-setup-admin", admin=True)


def test_the_kind_is_known_and_not_a_comic_library():
    assert KIND_ARTICLE in LIBRARY_KINDS and KIND_ARTICLE in NO_COMICVINE_KINDS
    lib = Library(name="A", path="/nowhere/Articles", kind=KIND_ARTICLE)
    assert scanner.library_exts(lib) == set()  # rows of their own: the comic scan never reads a file there
    assert articles.inbox_name("en") == "Inbox" and articles.inbox_name("pl") == "Do zapisania"


def test_inbox_of_finds_either_name(tmp_path):
    root = tmp_path / "Articles"
    root.mkdir()
    assert articles.inbox_of(root, "pl") == root / "Do zapisania"  # none yet: the language's name
    (root / "INBOX").mkdir()
    assert articles.inbox_of(root, "pl") == root / "INBOX"  # an existing one under either name, any case


def test_admin_adds_one_managed_articles_library_with_its_inbox(libs):  # noqa: F811
    admin = _admin()
    root = libs / "Articles setup"
    r = admin.post("/api/admin/libraries", json={"name": "Articles", "path": str(root), "kind": "article",
                                                 "mode": "in_place"}, headers=H)
    assert r.status_code == 400 and "always managed" in r.json()["detail"]
    r = admin.post("/api/admin/libraries", json={"name": "Articles", "path": str(root), "kind": "article"}, headers=H)
    assert r.status_code == 200, r.text
    lib_id = r.json()["id"]
    assert (root / "Inbox").is_dir()  # the shared test database is an English install
    r = admin.post("/api/admin/libraries", json={"name": "More", "path": str(root) + " 2", "kind": "article"},
                   headers=H)
    assert r.status_code == 400 and "already" in r.json()["detail"]
    assert not Path(str(root) + " 2").exists()
    r = admin.patch(f"/api/admin/libraries/{lib_id}", json={"mode": "in_place"}, headers=H)
    assert r.status_code == 400  # never switched to in place
    with session_scope() as db:
        assert articles.article_library(db).id == lib_id
        assert lib_id not in {lib.id for lib in organizer.regular_libraries(db)}  # never a Dump target
    admin.delete(f"/api/admin/libraries/{lib_id}", headers=H)


def test_plan_libraries_keeps_articles_managed_and_needs_no_dump_for_it(tmp_path):
    entry = {"kind": "article", "name": "Articles", "path": str(tmp_path / "Articles"), "mode": "in_place",
             "language": "pl"}
    with pytest.raises(svc.SetupError):  # a deleted article goes to the trash: the trash question is asked
        svc.plan_libraries([entry], "", "", [], "in_place")
    plan = svc.plan_libraries([entry], "", str(tmp_path / "_Trash"), [], "in_place")
    (lib,) = plan["libraries"]
    assert lib["mode"] == "managed" and lib["language"] == "pl"
    assert plan["dump"] is None  # the Dump never files into it
    with pytest.raises(svc.SetupError):
        svc.plan_libraries([entry, dict(entry, path=str(tmp_path / "B"))], "", "", [], "managed")


WIZARD = FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["prefill"] = client.get("/api/setup/status").json()["prefills"]["articles_path"]
'''


def test_wizard_yes_makes_the_library_its_inbox_and_the_fetch_switch(tmp_path):
    out = run_fresh(tmp_path, WIZARD + r'''
r = client.post("/api/setup/finish", json=finish_body(articles={"enabled": "yes"}), headers=H)
result["bad"] = r.status_code
r = client.post("/api/setup/finish", json=finish_body(articles={"enabled": True, "fetch": False}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
result["libraries"] = libraries()
with session_scope() as db:
    result["modes"] = {l.kind: l.mode for l in db.query(Library).all()}
    result["fetch"] = settings_store.get_setting(db, "article_fetch")
    result["stored"] = settings_store.is_stored(db, "article_fetch")
result["articles"] = sorted(p.name for p in (LIB / "Articles").iterdir())
''')
    lib = str(tmp_path / "library")
    assert out["prefill"] == lib + "/Articles"
    assert out["bad"] == 400
    assert out["finish"][0] == 200, out["finish"]
    assert ["Articles", lib + "/Articles", "article", False] in out["libraries"]
    assert out["modes"]["article"] == "managed"
    assert out["articles"] == ["Do zapisania"]  # the inbox, named in the install language (Polish here)
    assert out["fetch"] is False and out["stored"] is True


def test_wizard_no_makes_nothing(tmp_path):
    out = run_fresh(tmp_path, WIZARD + r'''
# an article entry smuggled into the list of kinds is ignored: only the question makes the library
libs_in = finish_body()["libraries"] + [{"kind": "article", "name": "Articles", "path": lib + "/Articles",
                                         "enabled": True}]
r = client.post("/api/setup/finish", json=finish_body(libraries=libs_in, articles={"enabled": False}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir())
with session_scope() as db:
    result["stored"] = settings_store.is_stored(db, "article_fetch")
    result["fetch"] = settings_store.get_setting(db, "article_fetch")
''')
    assert out["finish"][0] == 200, out["finish"]
    assert not [row for row in out["libraries"] if row[2] == "article"]
    assert "Articles" not in out["folders"]
    assert out["stored"] is False and out["fetch"] is True  # the default stays (an Admin -> Libraries add uses it)
