"""0.44: the AI for a whole Dump frame may split it into runs (``runs`` in the answer). Applied with one
click: every run becomes its own frame (series name, start year), and the accept files each run into its own
series. A run joins a library series only with evidence (the series' ComicVine start year, or a page the web
search returned); otherwise it is a series of its own, never the series that holds the single issues. The AI and
the web search are mocked."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, Library, OrganizeItem, Series
from app.services import ai, ai_frames, comicvine, organizer, web_search
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]
OWNER = SimpleNamespace(username="owner")


@pytest.fixture
def answer(monkeypatch):
    """The AI's answer: a function of the frame's files (by file name) set by each test."""
    box: dict = {}

    def send(settings, prompt, cover, system=None, schema=None):
        frame = json.loads(prompt.split("\n\n", 1)[1])
        box["frame"] = frame
        box["schema"] = schema
        ids = {f["file"]: f["id"] for f in frame["files"]}
        return box["make"](ids, frame)

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    yield box
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def _setup(db, libs, name):  # noqa: F811
    """The library run "<name> (1991)" (#1-3) and one Dump frame of three unnumbered TPBs."""
    lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
    for n in (1, 2, 3):
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} (1991).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language = 1991, None, "en"
        assign_series(db, comic, lib)
        db.flush()
    old = db.scalar(select(Series).where(Series.library_id == lib.id, Series.name == name))
    files = {}
    for title, year in (("Rope and the New Arrivals", 2011), ("Storm To Be Weathered By", 2011),
                        ("Wings and Horns", 2009)):
        comic = import_file(db, make_cbz(libs / "Dump" / f"{name} - {title} ({year}).cbz"))
        comic.series_name, comic.format, comic.year, comic.language, comic.title = name, "tpb", year, "en", title
        comic.number = comic.number_value = None
        comic.summary = f"Collects {name} #1-6."
        files[title] = comic
    items = {t: organizer.propose(db, c) for t, c in files.items()}
    db.flush()
    groups = organizer.dump_group_keys(db, [(items[t], c) for t, c in files.items()])
    assert len(set(groups.values())) == 1  # one frame today
    return lib, old, files, items


def _runs(ids, name, old_id, evidence=None):
    cable = ids[next(f for f in ids if "Rope" in f)]
    force = ids[next(f for f in ids if "Storm To" in f)]
    angels = ids[next(f for f in ids if "Wings" in f)]
    return {"series": name, "publisher": "Mock Press", "library_series_id": None, "files": [], "notes": "runs",
            "runs": [
                {"name": name, "start_year": 1991, "file_ids": [cable, force], "collects": f"{name} #1-15 (1991)",
                 "evidence_url": evidence, "same_run_as_library_series_id": old_id},
                {"name": name, "start_year": 2008, "file_ids": [angels], "collects": f"{name} (2008) #1-6",
                 "evidence_url": None, "same_run_as_library_series_id": None}]}


def _ask(item_ids) -> int:
    with session_scope() as db:
        row = ai_frames.request(db, item_ids, None, "en", by="owner")
        rid, job_id = row.id, row.job_id
    jobs._run(job_id)
    return rid


def _accept_all(item_ids):
    for item_id in item_ids:
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))


def test_a_run_without_evidence_becomes_its_own_series(libs, answer):  # noqa: F811
    with session_scope() as db:
        lib, old, files, items = _setup(db, libs, "Xaia")
        old_id, item_ids = old.id, [it.id for it in items.values()]
    answer["make"] = lambda ids, frame: _runs(ids, "Xaia", old_id)
    rid = _ask(item_ids)
    assert "runs" in answer["schema"]["properties"]
    assert any(f.get("collects") == "Xaia #1-6" for f in answer["frame"]["files"])  # the file's own "Collects"
    with session_scope() as db:
        payload = json.loads(db.get(AiFrameSuggestion, rid).payload_json)
        first, second = payload["runs"]
        assert first["join"] is None and first["refused"] == ai_frames.NO_EVIDENCE
        assert first["claimed"]["id"] == old_id and first["start_year"] == 1991
        assert second["join"] is None and second["refused"] is None
        out = manage.frame_ai_split(rid, db=db, user=OWNER)
        assert out["applied"] and not out["errors"] and out["runs"] == 2
    with session_scope() as db:
        rows = [(db.get(OrganizeItem, i), db.get(OrganizeItem, i).comic) for i in item_ids]
        groups = organizer.dump_group_keys(db, rows)
        labels = {organizer.run_label(groups[c.id]) for _, c in rows}
        # 0.66: a run of collected editions starts with its first edition (2011,
        # 2009), the AI's 1991 / 2008 stay as information on the run
        assert labels == {"o2011", "o2009"}
        assert all(it.run_year in (2011, 2009) for it, _ in rows)
        assert {json.loads(it.run_info_json)["issues_from"] for it, _ in rows} == {1991, 2008}
    _accept_all(item_ids)
    with session_scope() as db:
        assert db.scalar(select(Comic.id).where(Comic.series_id == old_id, Comic.format == "tpb")) is None
        own91 = db.scalar(select(Series).where(Series.key == "xaia@2011"))
        own08 = db.scalar(select(Series).where(Series.key == "xaia@2009"))
        assert own91 is not None and own91.year == 2011 and own91.id != old_id and own91.year_locked
        assert json.loads(own91.run_info_json)["issues_from"] == 1991
        assert own08 is not None and own08.year == 2009
        assert len(list(db.scalars(select(Comic).where(Comic.series_id == own91.id)))) == 2


def test_the_same_run_joins_with_a_comicvine_start_year(libs, answer, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib, old, files, items = _setup(db, libs, "Xaib")
        old.cv_volume_id = 770001
        old_id, item_ids = old.id, [it.id for it in items.values()]
    monkeypatch.setattr(comicvine, "cached_volume_start_year", lambda db, vid: 1991 if vid == 770001 else None)
    monkeypatch.setattr(comicvine, "cached_volume_issue_count", lambda db, vid: 129 if vid == 770001 else None)
    answer["make"] = lambda ids, frame: _runs(ids, "Xaib", old_id)
    rid = _ask(item_ids)
    with session_scope() as db:
        payload = json.loads(db.get(AiFrameSuggestion, rid).payload_json)
        assert payload["runs"][0]["join"]["id"] == old_id and payload["runs"][0]["joined_by"] == "comicvine"
        manage.frame_ai_split(rid, db=db, user=OWNER)
    _accept_all(item_ids)
    with session_scope() as db:
        joined = list(db.scalars(select(Comic).where(Comic.series_id == old_id, Comic.format == "tpb")))
        assert len(joined) == 2  # the two 1991 collections joined the run that holds their issues
        assert db.scalar(select(Series).where(Series.key == "xaib@2009")) is not None  # 0.66: its first edition


def test_a_one_book_comicvine_volume_is_no_evidence(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(comicvine, "cached_volume_start_year", lambda db, vid: 1991)
    monkeypatch.setattr(comicvine, "cached_volume_issue_count", lambda db, vid: 1)
    with session_scope() as db:
        assert ai_frames.comicvine_start(db, Series(cv_volume_id=5, name="x", key="x")) is None


def test_the_same_run_joins_with_a_web_source(libs, answer, monkeypatch):  # noqa: F811
    url = "https://example.org/xaic-rope-tpb"
    with session_scope() as db:
        lib, old, files, items = _setup(db, libs, "Xaic")
        old_id, item_ids = old.id, [it.id for it in items.values()]
    answer["make"] = lambda ids, frame: _runs(ids, "Xaic", old_id)  # step 1: a claim without a source
    second: dict = {}

    def web_ask(settings, prompt, system, schema, max_calls=None):
        ids = {f["file"]: f["id"] for f in json.loads(prompt.split("\n\n", 1)[1])["files"]}
        second["called"] = True
        return _runs(ids, "Xaic", old_id, evidence=url), [{"url": url, "title": "Rope TPB"}]

    monkeypatch.setattr(web_search, "allowed", lambda settings: True)
    monkeypatch.setattr(web_search, "budget_left", lambda db=None: True)
    monkeypatch.setattr(web_search, "reserve", lambda job=None, want=3: want)  # 0.46: the step 2's own check
    monkeypatch.setattr(web_search, "ask", web_ask)
    rid = _ask(item_ids)
    assert second.get("called")
    with session_scope() as db:
        payload = json.loads(db.get(AiFrameSuggestion, rid).payload_json)
        run = payload["runs"][0]
        assert run["join"]["id"] == old_id and run["joined_by"] == "web" and run["evidence_url"] == url
        assert payload["web"]["sources"][0]["url"] == url

    # a URL the search did not return is no evidence
    with session_scope() as db:
        members = ai_frames.members_of(db, item_ids)
        cands = [{"id": old_id, "name": "Xaic", "year": 1991, "comicvine_start_year": None}]
        data = _runs({c.file_name: it.id for it, c in members}, "Xaic", old_id, evidence="https://made.up/x")
        data["_web"] = {"fields": ["runs"], "sources": [{"url": url}]}
        runs = ai_frames.clean_runs(data, members, cands, data["_web"])
        assert runs[0]["join"] is None and runs[0]["refused"] == ai_frames.NO_EVIDENCE


def test_undo_split_puts_the_frame_back(libs, answer):  # noqa: F811
    with session_scope() as db:
        lib, old, files, items = _setup(db, libs, "Xaid")
        old_id, item_ids = old.id, [it.id for it in items.values()]
        before = {it.id: (it.series, it.run_year, it.edited_json) for it in items.values()}
    answer["make"] = lambda ids, frame: _runs(ids, "Xaid", old_id)
    rid = _ask(item_ids)
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        assert [s["id"] for s in manage.frame_ai_splits(db=db, user=OWNER)][0] == rid
        out = manage.frame_ai_undo_split(rid, db=db, user=OWNER)
        assert out["applied"]
    with session_scope() as db:
        for item_id, (series, run_year, edited) in before.items():
            it = db.get(OrganizeItem, item_id)
            assert (it.series, it.run_year, it.edited_json) == (series, run_year, edited)
        assert rid not in [s["id"] for s in manage.frame_ai_splits(db=db, user=OWNER)]
