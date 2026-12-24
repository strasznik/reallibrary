"""0.38: a merged tag name gives the kept tag on every path that adds tags
(default tags, tag suggestions, the user's own add in the editor and in bulk, scans/ComicVine) and the UI is told;
the undo of the merge ends that. Tag cleanup asks 250 names per call by default (setting). The AI's frame proposal
can be edited before it is accepted; the edits are checked and marked as the user's. AI mocked, made-up names."""

import json
import math
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import jobs, settings_store
from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, OrganizeItem, Tag, TagSuggestion
from app.services import ai, ai_frames, autotag, tag_merge
from app.services.comicvine import CvMetadata
from app.services.library import apply_cv, apply_default_tags, set_tags
from tests.test_delete_tag import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_37_ai_frames import MOCK, _run_job, _setup, mock_ai  # noqa: F401 (fixture)

OWNER = SimpleNamespace(username="owner")


def _names(c: Comic) -> set[str]:
    return {t.name for t in c.tags}


def test_a_merged_name_gives_the_kept_tag_everywhere(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    folder = libs / "Comics" / "Zapster"
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"Zapster {n:03d}.cbz")) for n in range(6)]
        for c in comics:
            c.series_name, c.title, c.tags = "Zapster", None, []
        other = import_file(db, make_cbz(libs / "Comics" / "Glimmer" / "Glimmer meets Zapster 001.cbz"))
        other.series_name, other.title, other.tags = "Glimmer Meets Zapster", None, []
        db.flush()
        holder = db.scalar(select(Tag).where(Tag.kind == "tag", Tag.name == "zapster")) or Tag(kind="tag", name="zapster")
        comics[0].tags.append(holder)
        db.flush()
        merge = tag_merge.merge(db, "Zap Hero", ["zapster"], by="owner")
        assert merge["comics"] == 1 and _names(comics[0]) == {"Zap Hero"}
        ids = [c.id for c in comics]
        oid = other.id
    with session_scope() as db:
        # default tags from the series name
        c1 = db.get(Comic, ids[1])
        c1.tags_defaulted = False  # 1.3: as a new item (an existing one gets no default tags from a scan)
        apply_default_tags(db, c1)
        assert "Zap Hero" in _names(c1) and "zapster" not in _names(c1)
        # scans (ComicInfo.xml / sidecar) and ComicVine
        c2 = db.get(Comic, ids[2])
        c2.tags_defaulted = False  # 1.3: as a new item (its default tags come when it is filed)
        set_tags(db, c2, {"character": ["Zapster"], "tag": ["zapster"]})
        apply_cv(db, c2, CvMetadata(status="matched", tags={"character": ["Zapster"]}), c2.library, overwrite=False)
        # the merge was about tags: a character of the old name is a detail and stays as its source writes it
        assert {(t.kind, t.name) for t in c2.tags} == {("tag", "Zap Hero"), ("character", "Zapster")}
        # tag suggestions: a series named like the merged tag suggests the kept one
        autotag.suggest(db)
        sugs = db.scalars(select(TagSuggestion).where(TagSuggestion.comic_id == oid)).all()
        assert sugs and all(s.tag_name == "Zap Hero" for s in sugs if s.tag_key == "zapster")
        # an older pending suggestion of the merged name is accepted as the kept tag
        db.add(TagSuggestion(tag_name="zapster", tag_key="zapsterold", tag_kind="tag", comic_id=ids[3]))
        db.commit()
    admin = _client(app, "alias-admin", admin=True)
    try:
        res = admin.post("/api/tags/suggestions/accept", json={"key": "zapsterold"}, headers=H).json()
        assert res["accepted"] == 1 and res["tag_aliases"] == [{"from": "zapster", "to": "Zap Hero"}]
        # the user's own add in the comic editor: kept tag + a note for the UI
        res = admin.patch(f"/api/comics/{ids[4]}", json={"tags": ["Zapster", "Shiny"]}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["tag_aliases"] == [{"from": "Zapster", "to": "Zap Hero"}]
        # bulk add (series page, bulk editor)
        res = admin.post("/api/comics/bulk", json={"comic_ids": [ids[5]], "add_tags": ["zapster"]}, headers=H).json()
        assert res["tag_aliases"] == [{"from": "zapster", "to": "Zap Hero"}]
        # no merged name: no note
        res = admin.post("/api/comics/bulk", json={"comic_ids": [ids[5]], "add_tags": ["Plain"]}, headers=H).json()
        assert "tag_aliases" not in res
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        for cid in ids[3:]:
            names = _names(db.get(Comic, cid))
            assert "Zap Hero" in names and not {"zapster", "Zapster"} & names
        # the undo ends the alias: the name is its own tag again
        tag_merge.undo(db, merge["merge_id"])
        assert "zapster" not in tag_merge.aliases(db)
        c = db.get(Comic, ids[5])
        applied = []
        set_tags(db, c, {"tag": ["Zapster"]}, manual=True, applied=applied)
        assert "Zapster" in _names(c) and not applied
        db.rollback()


def test_cleanup_batch_is_250_by_default_and_a_setting(libs, monkeypatch):  # noqa: F811
    from app.api import admin

    assert tag_merge.BATCH == 250
    with session_scope() as db:
        assert tag_merge.batch_size(db) == 250
        admin.put_settings({"tag_cleanup_batch": 5}, db, None)
        assert settings_store.get_setting(db, "tag_cleanup_batch") == 50  # clamped
        admin.put_settings({"tag_cleanup_batch": 120}, db, None)
        assert tag_merge.batch_size(db) == 120
        names = [(f"Batchtag {i:04d}", 1) for i in range(300)]
        monkeypatch.setattr(tag_merge, "inventory", lambda db, kind: names if kind == "tag" else [])
        calls = []
        monkeypatch.setattr(tag_merge, "ask", lambda settings, part: calls.append(len(part)) or {"groups": []})
        settings_store.set_setting(db, "ai_providers", MOCK)
        db.commit()
        ctx = SimpleNamespace(job_id=0, update=lambda **kw: None, fail_item=lambda *a: None)
        tag_merge.run_cleanup(db, ctx, None, "en")
        assert calls == [120, 120, 60] and len(calls) == math.ceil(300 / 120)
        settings_store.set_setting(db, "ai_providers", [])
        admin.put_settings({"tag_cleanup_batch": 250}, db, None)


def test_edit_the_frame_proposal_before_accepting(libs, mock_ai):  # noqa: F811
    en, pl = _setup(libs, "Frameedit Saga")
    with session_scope() as db:
        rid = ai_frames.request(db, en, None, "en").id
    _run_job(rid)
    with session_scope() as db:
        # unusable user values are refused before anything is stored
        for bad in ({"files": {str(en[0]): {"format": "story_arc"}}}, {"files": {str(en[0]): {"year": 1700}}},
                    {"files": {str(en[0]): {"title": "x"}}}, {"files": {str(pl[0]): {"number": "9"}}},
                    {"series": 5}):
            with pytest.raises(HTTPException) as err:
                manage.frame_ai_apply(rid, manage.FrameAiApply(frame=True, item_ids=en, edits=bad), db=db, user=OWNER)
            assert err.value.status_code == 400, bad
        assert db.get(AiFrameSuggestion, rid).status == "ready"
        out = manage.frame_ai_apply(rid, manage.FrameAiApply(frame=True, item_ids=[en[0], en[1]], edits={
            "series": "Frameedit Owner Title", "publisher": "",
            "files": {str(en[0]): {"number": "10", "year": None}, str(en[1]): {"format": "omnibus"}}}),
            db=db, user=OWNER)
    assert out["applied"] and not out["errors"], out
    with session_scope() as db:
        a, b, c = (db.get(OrganizeItem, i) for i in en)
        assert a.series == b.series == c.series == "Frameedit Owner Title"  # the user's name, whole frame
        assert a.publisher == "Mock Press"  # emptied in the editor: the AI's value stays
        assert a.number == "10" and a.year is None  # typed / cleared by the user
        assert b.number == "2" and b.format == "omnibus"  # AI number, user format
        assert {"series", "number", "year"} <= set(json.loads(a.edited_json))  # the user's own edits
        assert {"series", "format"} <= set(json.loads(b.edited_json))  # its number was "2" already
        assert c.year == 2020 and c.format != "tpb"  # not ticked: the AI's year 2003 and format not taken
        for i in pl:
            assert db.get(OrganizeItem, i).series != "Frameedit Owner Title"
        decided = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_accepted"]
        assert set(decided["owner_edited"]) == {"series", f"{en[0]}.number", f"{en[0]}.year", f"{en[1]}.format"}
        assert decided["by"] == "owner"
