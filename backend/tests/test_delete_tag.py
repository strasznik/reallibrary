"""Deleting a tag on the Tags page: gone from every comic and from the tags table, sidecars rewritten, and it does
not come back from ComicInfo.xml / sidecars on a rescan, ComicVine, default tags, tag suggestions or the AI's
proposal. Made-up names ("Zorblax"), and public universes of the shared tag list ("Usagi Yojimbo")."""

import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import jobs
from app.db import session_scope
from app.models import Comic, IgnoredTag, Library, Tag, TagSuggestion, User, comic_tags
from app.services import autotag, sidecar
from app.services.comicvine import CvMetadata
from app.services.library import apply_cv, apply_default_tags, set_tags
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}

COMICINFO = """<?xml version="1.0"?>
<ComicInfo><Series>{series}</Series><Number>{number}</Number>
<Characters>Zorblax, Captain Plinth</Characters><Tags>Usagi Yojimbo</Tags></ComicInfo>"""


def _comic_with_info(folder: Path, series: str, number: str) -> Path:
    path = make_cbz(folder / f"{series} {number:0>3}.cbz")
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("ComicInfo.xml", COMICINFO.format(series=series, number=number))
    return path


def _client(app, username: str, admin: bool) -> TestClient:
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is None:
            db.add(User(username=username, password_hash=hash_password(f"{username}-pass-1"), is_admin=admin))
    client = TestClient(app)
    client.__enter__()
    res = client.post("/api/auth/login", json={"username": username, "password": f"{username}-pass-1"}, headers=H)
    assert res.status_code == 200
    return client


def _names(comic: Comic) -> set[str]:
    return {t.name for t in comic.tags}


def _sidecar_tags(path: Path) -> dict:
    return json.loads(sidecar.sidecar_path(path).read_text())["tags"]


def test_delete_tag_everywhere_and_it_stays_deleted(libs, monkeypatch):  # noqa: F811
    from app.main import app

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(list(ids)))
    folder = libs / "Comics" / "Zorblax Tales"
    paths = [_comic_with_info(folder, "Zorblax Tales", n) for n in ("1", "2")]
    dump_path = _comic_with_info(libs / "Dump", "Zorblax Tales", "3")
    with session_scope() as db:
        comics = [import_file(db, p) for p in (*paths, dump_path)]
        for c in comics:
            c.tags.append(db.scalar(select(Tag).where(Tag.kind == "character", Tag.name == "Zorblax")))
            # "zorblax" the user tag (another kind, same name) is the same tag on the Tags page
        comics[0].tags.append(Tag(kind="tag", name="zorblax"))
        db.flush()
        from app.services.library import save_sidecar

        for c in comics:
            save_sidecar(db, c)
        ids = [c.id for c in comics]
        assert all({"Zorblax", "Usagi Yojimbo"} <= _names(c) for c in comics)
    assert "Zorblax" in _sidecar_tags(paths[0])["character"]

    admin = _client(app, "tagdel-admin", admin=True)
    guest = _client(app, "tagdel-guest", admin=False)
    try:
        # non-admins can neither count nor delete
        assert guest.get("/api/tags/usage?name=Zorblax").status_code == 403
        assert guest.delete("/api/tags?name=Zorblax", headers=H).status_code == 403
        # unknown tag
        assert admin.get("/api/tags/usage?name=No%20Such%20Tag").status_code == 404
        assert admin.delete("/api/tags?name=No%20Such%20Tag", headers=H).status_code == 404

        # 1.3: the Tags page counts and deletes the tag (kind "tag") only; the character of the name is a detail
        usage = admin.get("/api/tags/usage?name=ZORBLAX").json()
        assert usage["comics"] == 1 and usage["series"] == 1 and usage["hidden"] == 0
        assert usage["kinds"] == ["tag"]

        res = admin.delete("/api/tags?name=Zorblax", headers=H)
        assert res.status_code == 200, res.text
        assert res.json() == {"name": "zorblax", "tags": 1, "comics": 1}
        assert queued[-1] == [ids[0]]  # same follow-up as an edit (ComicInfo.xml only when enabled)
        assert [i["name"] for i in admin.get("/api/tags/ignored").json()] == ["zorblax"]
        assert all(t["name"].lower() != "zorblax" for t in admin.get("/api/tags?kind=tag").json())
        listed = {t["name"]: t for t in admin.get("/api/tags").json()}
        assert listed["Zorblax"]["kinds"] == ["character"]  # the details list still has the character
        assert admin.delete("/api/tags?name=Zorblax", headers=H).status_code == 404  # no tag of the name left
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)

    with session_scope() as db:
        assert not db.scalars(select(Tag).where(Tag.kind == "tag", Tag.name.in_(["Zorblax", "zorblax"]))).all()
        for cid in ids:
            c = db.get(Comic, cid)
            assert {"Zorblax", "Usagi Yojimbo"} <= _names(c)  # the character and the other tags stay
            assert "zorblax" not in _names(c)
    for p in (*paths, dump_path):
        tags = _sidecar_tags(p)
        assert "zorblax" not in tags.get("tag", []) and "Usagi Yojimbo" in tags["tag"]
        assert {"Zorblax", "Captain Plinth"} <= set(tags["character"])

    # a rescan after a database loss reads ComicInfo.xml and the sidecar: the character comes back as a detail,
    # the deleted tag does not
    with session_scope() as db:
        db.execute(delete(comic_tags).where(comic_tags.c.comic_id == ids[0]))
        db.execute(delete(Comic).where(Comic.id == ids[0]))
    with session_scope() as db:
        again = import_file(db, paths[0])
        assert "zorblax" not in _names(again) and {"Zorblax", "Usagi Yojimbo", "Captain Plinth"} <= _names(again)
        # ComicVine refresh: the ignored list is about tags, never the ComicVine character of the name
        again.tags = [t for t in again.tags if t.name != "Zorblax"]
        apply_cv(db, again, CvMetadata(status="matched", tags={"character": ["Zorblax"], "team": ["Plinth Corps"]}),
                 again.library, overwrite=False)
        assert {"Zorblax", "Plinth Corps"} <= _names(again)
        # an automatic tag of the name is not added back
        set_tags(db, again, {"tag": ["zorblax"]})
        assert not any(t.kind == "tag" and t.name.lower() == "zorblax" for t in again.tags)
        # the user's own edit may still add it
        set_tags(db, again, {"tag": ["zorblax"]}, manual=True)
        assert any(t.kind == "tag" and t.name == "zorblax" for t in again.tags)
        db.rollback()


def test_suggestions_skip_a_deleted_tag(libs):  # noqa: F811
    folder = libs / "Comics" / "Usagi Yojimbo"
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        solo = import_file(db, make_cbz(folder / "Usagi Yojimbo 001.cbz"))
        team = import_file(db, make_cbz(libs / "Comics" / "Usagi Yojimbo & Plinth" / "Usagi Yojimbo & Plinth 001.cbz"))
        assert solo.library_id == lib.id and team.series_name == "Usagi Yojimbo & Plinth"
        team.tags = [t for t in team.tags if t.name != "Usagi Yojimbo"]
        db.flush()
        assert "usagiyojimbo" in autotag.vocabulary(db)
        autotag.suggest(db)
        assert db.scalar(select(TagSuggestion).where(TagSuggestion.tag_key == "usagiyojimbo",
                                                     TagSuggestion.comic_id == team.id,
                                                     TagSuggestion.status == "pending")) is not None
        from app.services.tags import allow_again, delete_tag

        assert delete_tag(db, "Usagi Yojimbo") is not None
        db.commit()
        # the pending suggestion is dismissed and the name is not proposed again (series named after it or not)
        assert db.scalar(select(TagSuggestion).where(TagSuggestion.tag_key == "usagiyojimbo",
                                                     TagSuggestion.status == "pending")) is None
        assert "usagiyojimbo" not in autotag.vocabulary(db)
        # "allow again" lifts it
        assert allow_again(db, "Usagi Yojimbo") and not allow_again(db, "usagi yojimbo")
        db.commit()
        assert db.scalar(select(IgnoredTag).where(IgnoredTag.key == "usagi yojimbo")) is None
        assert "usagiyojimbo" in autotag.vocabulary(db)


def test_ai_proposal_leaves_out_a_deleted_tag(libs, monkeypatch):  # noqa: F811

    from app.api import comics as comics_api
    from app.services import ai

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Plinthkin" / "Plinthkin 001.cbz"))
        db.add(IgnoredTag(key="moonhowl", name="Moonhowl"))
        db.commit()
        from app import settings_store

        monkeypatch.setattr(settings_store, "provider_chain", lambda *a, **kw: [])
        monkeypatch.setattr(ai, "with_fallback", lambda chain, fn, **kw: (
            {"tags": ["Moonhowl", "Starling", 3]}, {"ai_provider": "local", "_provider_label": "x"}))
        out = comics_api.ai_suggest(comic.id, "en", db, db.scalar(select(User)), None)
        assert out["suggestion"]["tags"] == ["Starling", 3]
        db.execute(delete(IgnoredTag).where(IgnoredTag.key == "moonhowl"))
        db.commit()
