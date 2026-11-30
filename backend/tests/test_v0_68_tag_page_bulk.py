"""0.68: a tag's own page adds the tag to many comics or removes it from the ticked ones (the tag stays, never
ignored), and the Tags page accepts or dismisses many suggestion groups in one request, each with its own ticked
comics. Made-up names only ("Glimtusk", "Vellumoth")."""

from pathlib import Path

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, IgnoredTag, Tag, TagSuggestion
from app.services import sidecar
from app.services.library import locked_fields, save_sidecar
from tests.test_delete_tag import _client, _names, _sidecar_tags
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def _comics(libs, n: int, series: str = "Quiet Harbor") -> list[int]:  # noqa: F811
    folder = libs / "Comics" / series
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"{series} {i:03}.cbz")) for i in range(1, n + 1)]
        for c in comics:
            c.tags = []
        db.flush()
        return [c.id for c in comics]


def test_remove_from_selected_only_keeps_the_tag(libs, monkeypatch):  # noqa: F811
    from app.main import app

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(list(ids)))
    ids = _comics(libs, 3, "Quiet Harbor")
    with session_scope() as db:
        character = Tag(kind="character", name="Glimtusk")
        user_tag = Tag(kind="tag", name="glimtusk")
        other = Tag(kind="tag", name="Vellumoth")
        comics = [db.get(Comic, i) for i in ids]
        comics[0].tags += [character, other]
        comics[1].tags += [user_tag]  # the same tag on the Tags page (another kind, other case)
        comics[2].tags += [character]
        db.flush()
        for c in comics:
            save_sidecar(db, c)
    assert sidecar.sidecar_path(_path(ids[0])).exists()

    admin = _client(app, "tagpage-admin", admin=True)
    guest = _client(app, "tagpage-guest", admin=False)
    try:
        assert guest.post("/api/tags/remove-from", json={"name": "Glimtusk", "comic_ids": ids}, headers=H).status_code == 403
        res = admin.post("/api/tags/remove-from", json={"name": "GLIMTUSK", "comic_ids": ids[:2] + [999999]}, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["removed"] == 2 and out["skipped"] == 1 and "comic_ids" not in out
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    with session_scope() as db:
        c0, c1, c2 = (db.get(Comic, i) for i in ids)
        assert _names(c0) == {"Vellumoth"} and _names(c1) == set()
        assert _names(c2) == {"Glimtusk"}  # not ticked: keeps it
        assert "default_tags" in locked_fields(c0)
        # the tag itself stays, nothing ignored
        assert db.scalar(select(Tag).where(Tag.kind == "character", Tag.name == "Glimtusk")) is not None
        assert db.scalar(select(IgnoredTag).where(IgnoredTag.key == "glimtusk")) is None
        # removed by hand: not suggested again for those comics
        sugs = {s.comic_id: s.status for s in db.scalars(select(TagSuggestion).where(TagSuggestion.tag_key == "glimtusk"))}
        assert sugs == {ids[0]: "dismissed", ids[1]: "dismissed"}
    assert "Glimtusk" not in _sidecar_tags(_path(ids[0])).get("character", [])
    assert sorted(queued[-1]) == sorted(ids[:2])


def test_add_to_adds_a_tag_maps_aliases_and_accepts_suggestions(libs, monkeypatch):  # noqa: F811
    from app.main import app
    from app.services.tag_merge import ALIASES
    from app.settings_store import set_setting

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids = _comics(libs, 3, "Silent Bay")
    with session_scope() as db:
        first = db.get(Comic, ids[0])
        first.tags.append(db.scalar(select(Tag).where(Tag.kind == "character", Tag.name == "Glimtusk")))
        db.add(TagSuggestion(tag_name="Glimtusk", tag_key="glimtusk", tag_kind="character", comic_id=ids[1]))
        db.add(IgnoredTag(key="moonvex", name="Moonvex"))  # deleted earlier: adding by hand is still allowed
        set_setting(db, ALIASES, {"glimt": "Glimtusk"})
        dump = import_file(db, make_cbz(libs / "Dump" / "Glimtusk Tales 009.cbz")).id
    admin = _client(app, "tagadd-admin", admin=True)
    try:
        out = admin.post("/api/tags/add-to", json={"name": "Glimtusk", "comic_ids": [*ids, dump]}, headers=H).json()
        # 1.3: a tag (kind "tag") also next to the character of that name
        assert out["added"] == 3 and out["skipped"] == 1 and out["tag_aliases"] == []
        out = admin.post("/api/tags/add-to", json={"name": "glimt", "comic_ids": ids}, headers=H).json()
        assert out["added"] == 0 and out["tag_aliases"] == [{"from": "glimt", "to": "Glimtusk"}]
        out = admin.post("/api/tags/add-to", json={"name": "Moonvex", "comic_ids": ids[:1]}, headers=H).json()
        assert out["added"] == 1
        assert admin.post("/api/tags/add-to", json={"name": "  ", "comic_ids": ids}, headers=H).status_code == 400
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        for i in ids:
            kinds = {t.kind for t in db.get(Comic, i).tags if t.name == "Glimtusk"}
            assert kinds == ({"character", "tag"} if i == ids[0] else {"tag"})  # 1.3: tags are universes
        assert "Moonvex" in _names(db.get(Comic, ids[0]))
        assert "Glimtusk" not in _names(db.get(Comic, dump))  # the Dump is skipped
        assert db.scalar(select(TagSuggestion.status).where(TagSuggestion.comic_id == ids[1])) == "accepted"


def test_suggestion_groups_in_one_request(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids = _comics(libs, 3, "Calm Reef")
    with session_scope() as db:
        for key, name in (("glimtusk", "Glimtusk"), ("vellumoth", "Vellumoth"), ("brassfen", "Brassfen")):
            for i in ids:
                db.add(TagSuggestion(tag_name=name, tag_key=key, tag_kind="character", comic_id=i))
    admin = _client(app, "tagsug-admin", admin=True)
    try:
        res = admin.post("/api/tags/suggestions/accept-many", json={"groups": [
            {"key": "glimtusk", "comic_ids": ids[:2]},  # one comic unticked
            {"key": "vellumoth"},  # the whole group
            {"key": "gone"},
        ]}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json() == {"accepted": 5, "groups": 2, "comics": 3, "tag_aliases": []}
        res = admin.post("/api/tags/suggestions/dismiss-many", json={"groups": [{"key": "brassfen"}, {"key": "glimtusk"}]},
                         headers=H).json()
        assert res == {"dismissed": 4, "groups": 2}
        assert admin.post("/api/tags/suggestions/accept-many", json={"groups": []}, headers=H).status_code == 400
        # the single-group endpoints answer as before
        assert admin.post("/api/tags/suggestions/accept", json={"key": "none"}, headers=H).json()["accepted"] == 0
        left = {g["key"] for g in admin.get("/api/tags/suggestions").json()}
        assert not left & {"glimtusk", "vellumoth", "brassfen"}
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        assert _names(db.get(Comic, ids[0])) == {"Glimtusk", "Vellumoth"}
        assert _names(db.get(Comic, ids[2])) == {"Vellumoth"}
        status = {(s.tag_key, s.comic_id): s.status for s in db.scalars(select(TagSuggestion))}
        assert status[("glimtusk", ids[2])] == "dismissed" and status[("brassfen", ids[0])] == "dismissed"
    assert "Glimtusk" in _sidecar_tags(_path(ids[0]))["tag"]  # 1.3: an accepted suggestion is a tag


def _path(comic_id: int) -> Path:
    with session_scope() as db:
        return Path(db.get(Comic, comic_id).path)
