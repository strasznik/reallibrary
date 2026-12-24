"""0.46: "Recalculate coverage" on the series page (job ``coverage_recalc``, services/coverage_recalc.py):
indicia OCR first, the AI (with its web search) only when OCR finds nothing, ComicVine last and only with the
automatic ComicVine switch on; owner-made lists are never touched; "redo" reads the other lists again; ranges of
another series are kept (a story arc's are dropped); the summary counts each source. No real AI or ComicVine call: the OCR, the AI and
ComicVine's httpx are mocked. Made-up names only."""

import json

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import collected, comicvine, coverage_recalc, library_disk
from app.services.collected import IssueRange
from app.services.library import lock
from tests.test_comicvine_ban import ok
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

KEY = "recalc-test-key-0001"
AI_SETTINGS = {"ai_provider": "local", "_provider_id": "p1", "_provider_label": "Test AI", "ai_send_cover": False}


class Ctx:
    def __init__(self):
        self.failed = []
        self.job_id = 0

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


@pytest.fixture
def setup(libs, monkeypatch):  # noqa: F811
    """A series with collected editions; OCR, the AI and ComicVine's httpx mocked. ``state`` decides their answers:
    ``ocr`` / ``ai`` map a file name to the answer; ``asked`` records who was asked about which file."""
    state = {"ocr": {}, "ai": {}, "asked": [], "http": [], "cv": {}, "real_ask": coverage_recalc.ask}

    def fake_find(path, names, count, langs, use_ocr, seen=None, **_names):
        state["asked"].append(("ocr", path.name))
        found = state["ocr"].get(path.name)
        return (found, "Collects ...", "ocr") if found else ([], None, None)

    def fake_ask(settings, comic, series_name):
        state["asked"].append(("ai", comic.file_name))
        return state["ai"].get(comic.file_name) or {"ranges": [], "confidence": 0.0}

    def fake_get(url, **_kw):
        state["http"].append(url)
        issue_id = int(url.rstrip("/").rsplit("-", 1)[1])
        return ok({"id": issue_id, "description": state["cv"].get(issue_id, ""), "volume": {"id": 1}})

    monkeypatch.setattr(collected, "find_in_file", fake_find)
    monkeypatch.setattr(coverage_recalc, "ask", fake_ask)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, provider, lang=None: [dict(AI_SETTINGS)])
    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine, "_seeded", True)
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    monkeypatch.setattr(comicvine.httpx, "get", fake_get)
    with session_scope() as db:
        old = {k: settings_store.get_setting(db, k) for k in ("comicvine_api_key", "comicvine_auto")}
        settings_store.set_setting(db, "comicvine_api_key", KEY)
        settings_store.set_setting(db, "comicvine_auto", False)
    yield state
    with session_scope() as db:
        for k, v in old.items():
            settings_store.set_setting(db, k, v)


def _series(libs, name: str, editions: dict[str, dict]) -> tuple[int, dict[str, int]]:  # noqa: F811
    """``editions``: file name -> column values (format tpb, status pending unless given)."""
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        s = Series(library_id=lib.id, key=name.lower(), name=name, year=2012)
        db.add(s)
        db.flush()
        ids = {}
        for k, (file, values) in enumerate(editions.items()):
            c = import_file(db, make_cbz(libs / "Comics" / name / file))
            c.series_id, c.series_name, c.number, c.number_value = s.id, name, str(k + 1), float(k + 1)
            c.format, c.collected_status, c.collected_json = "tpb", "pending", "[]"
            for key, value in values.items():
                if key == "lock":
                    lock(c, value)
                else:
                    setattr(c, key, value)
            db.flush()
            ids[file] = c.id
        return s.id, ids


def _queued_ai_step(series_id: int) -> jobs.Job | None:
    with session_scope() as db:
        for job in db.scalars(select(jobs.Job).where(jobs.Job.type == "coverage_recalc_ai",
                                                     jobs.Job.status == "queued").order_by(jobs.Job.id.desc())):
            if json.loads(job.params_json)["series_id"] == series_id:
                db.expunge(job)
                return job
    return None


def _done(job_id: int) -> None:
    with session_scope() as db:
        db.get(jobs.Job, job_id).status = "done"  # never run by a worker in tests


def _run_phase(job_type: str, ctx: Ctx, params: dict) -> str:
    return jobs.HANDLERS[job_type](ctx, params)


def _run(series_id: int, **params) -> tuple[str, Ctx]:
    """Both phases, like the lanes run them: phase 1, then the AI step it queued (if any). The text: the summary the
    series page shows (both phases), then each job's own result."""
    ctx = Ctx()
    texts = [_run_phase("coverage_recalc", ctx, {"series_id": series_id} | params)]
    step = _queued_ai_step(series_id)
    if step is not None:
        _done(step.id)
        texts.append(_run_phase("coverage_recalc_ai", ctx, json.loads(step.params_json)))
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, series_id))
    head = coverage_recalc.summary(coverage_recalc.Counter(last)) if last else ""
    return " || ".join([head, *texts]), ctx


def _comic(cid: int) -> Comic:
    with session_scope() as db:
        c = db.get(Comic, cid)
        db.expunge(c)
        return c


def _labels(cid: int) -> list[str]:
    return [r["label"] for r in json.loads(_comic(cid).collected_json or "[]")]


def _set_switch(on: bool) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_auto", on)


def test_ocr_first_and_the_ai_only_when_ocr_finds_nothing(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Ocr", {"Recalc Ocr v01.cbz": {}, "Recalc Ocr v02.cbz": {}})
    setup["ocr"]["Recalc Ocr v01.cbz"] = [IssueRange("Recalc Ocr", "1", "6")]
    setup["ai"]["Recalc Ocr v02.cbz"] = {"ranges": [{"title": "Recalc Ocr", "start": "7", "end": "12", "year": 2012}],
                                         "confidence": 0.9}
    msg, ctx = _run(sid)
    assert setup["asked"] == [("ocr", "Recalc Ocr v01.cbz"), ("ocr", "Recalc Ocr v02.cbz"),
                              ("ai", "Recalc Ocr v02.cbz")]
    one, two = _comic(ids["Recalc Ocr v01.cbz"]), _comic(ids["Recalc Ocr v02.cbz"])
    assert (one.collected_status, one.collected_source) == ("found", "ocr")
    assert (two.collected_status, two.collected_source) == ("found", "ai")
    assert _labels(two.id) == ["Recalc Ocr (2012) #7–12"]
    assert msg.startswith("2 editions got a list: OCR 1, AI 1, ComicVine 0; still unknown 0")
    assert setup["http"] == [] and ctx.failed == []


def test_comicvine_last_and_only_with_the_switch_on(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Cv", {"Recalc Cv v01.cbz": {"cv_issue_id": 940001}})
    setup["cv"][940001] = "<p>Collects Recalc Cv #1-5.</p>"
    # switch off: the AI was not sure, and ComicVine is never asked (no httpx request at all)
    msg, _ = _run(sid)
    assert setup["http"] == []
    assert [who for who, _ in setup["asked"]] == ["ocr", "ai"]
    assert _comic(ids["Recalc Cv v01.cbz"]).collected_status == "failed"
    assert msg.startswith("0 editions got a list: OCR 0, AI 0, ComicVine 0; still unknown 1")
    # switch on: OCR, then the AI, then ComicVine (the coverage editor's path: the linked issue's text)
    _set_switch(True)
    setup["asked"].clear()
    msg, _ = _run(sid)
    assert [who for who, _ in setup["asked"]] == ["ocr", "ai"] and len(setup["http"]) == 1
    assert "issue/4000-940001" in setup["http"][0]
    c = _comic(ids["Recalc Cv v01.cbz"])
    assert (c.collected_status, c.collected_source) == ("found", "comicvine")
    assert msg.startswith("1 editions got a list: OCR 0, AI 0, ComicVine 1; still unknown 0")


def test_no_comicvine_during_a_ban(setup, libs):  # noqa: F811
    sid, _ = _series(libs, "Recalc Ban", {"Recalc Ban v01.cbz": {"cv_issue_id": 940002},
                                          "Recalc Ban v02.cbz": {"cv_issue_id": 940003}})
    _set_switch(True)
    comicvine._paused_until, comicvine._pause_reason = 4102444800.0, "blocked"
    msg, _ = _run(sid)
    assert setup["http"] == [] and "ComicVine is paused" in msg


def test_owner_made_lists_are_never_touched(setup, libs):  # noqa: F811
    manual = [{"title": "Recalc Own", "start": "1", "end": "3", "label": "Recalc Own #1-3"}]
    sid, ids = _series(libs, "Recalc Own", {
        "Recalc Own v01.cbz": {"collected_status": "manual", "collected_source": "manual",
                               "collected_json": json.dumps(manual)},
        "Recalc Own v02.cbz": {"lock": "collected"},  # locked while still empty: the owner's too
        "Recalc Own Story Arc.cbz": {"format": "story_arc", "collected_status": "found", "collected_source": "txt",
                                     "collected_json": json.dumps(manual)},
    })
    _set_switch(True)
    with session_scope() as db:
        plan = coverage_recalc.plan(db, db.get(Series, sid))
    assert plan | {"last": None} == {"editions": 3, "without": 0, "with": 0, "owner": 3, "last": None}
    for redo in (False, True):
        _run(sid, redo=redo)
    assert setup["asked"] == [] and setup["http"] == []
    assert _labels(ids["Recalc Own v01.cbz"]) == ["Recalc Own #1-3"]
    assert _comic(ids["Recalc Own v02.cbz"]).collected_status == "pending"
    assert _comic(ids["Recalc Own Story Arc.cbz"]).collected_source == "txt"


def test_redo_reads_the_other_lists_again(setup, libs):  # noqa: F811
    old = [{"title": "Recalc Redo", "start": "1", "end": "2", "label": "Recalc Redo #1-2"}]
    sid, ids = _series(libs, "Recalc Redo", {
        "Recalc Redo v01.cbz": {"collected_status": "found", "collected_source": "ocr", "collected_json": json.dumps(old)},
        "Recalc Redo v02.cbz": {"collected_status": "found", "collected_source": "comicvine",
                                "collected_json": json.dumps(old)},
        "Recalc Redo v03.cbz": {"collected_status": "manual", "collected_source": "manual",
                                "collected_json": json.dumps(old)},
    })
    _run(sid)  # default: only editions without a list - none here
    assert setup["asked"] == []
    setup["ocr"]["Recalc Redo v01.cbz"] = [IssueRange("Recalc Redo", "1", "6")]
    msg, _ = _run(sid, redo=True)
    assert sorted(f for _, f in setup["asked"]) == ["Recalc Redo v01.cbz", "Recalc Redo v02.cbz",
                                                    "Recalc Redo v02.cbz"]  # OCR both, the AI for v02; not v03
    assert _labels(ids["Recalc Redo v01.cbz"]) == ["Recalc Redo #1–6"]
    assert _labels(ids["Recalc Redo v02.cbz"]) == ["Recalc Redo #1-2"]  # nothing found: its old list stays
    assert _comic(ids["Recalc Redo v02.cbz"]).collected_status == "found"
    assert _labels(ids["Recalc Redo v03.cbz"]) == ["Recalc Redo #1-2"]
    assert msg.startswith("1 editions got a list: OCR 1, AI 0, ComicVine 0; still unknown 0; 1 kept their list")


def test_ai_ranges_of_another_series_are_kept_but_not_for_a_story_arc(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Mix", {"Recalc Mix v01.cbz": {},
                                            "Recalc Mix - The Long Story Arc.cbz": {"format": "story_arc"}})
    answer = {"ranges": [{"title": "Recalc Mix", "start": "1", "end": "6", "year": None},
                         {"title": "Totally Other Hero", "start": "1", "end": "3", "year": None},
                         {"title": "Recalc Mix", "start": "#7", "end": None, "year": None}],
              "confidence": 0.8}
    setup["ai"]["Recalc Mix v01.cbz"] = answer
    setup["ai"]["Recalc Mix - The Long Story Arc.cbz"] = answer
    with session_scope() as db:  # the story arc is a series of its own name: its exact rule drops "Recalc Mix"
        arc = db.get(Comic, ids["Recalc Mix - The Long Story Arc.cbz"])
        s = Series(library_id=arc.library_id, key="recalc mix arc", name="Recalc Mix - The Long Story Arc")
        db.add(s)
        db.flush()
        arc.series_id, arc_series = s.id, s.id
    msg, _ = _run(sid)
    assert _labels(ids["Recalc Mix v01.cbz"]) == ["Recalc Mix #1–6", "Totally Other Hero #1–3", "Recalc Mix #7"]
    assert msg.endswith("; 1 AI ranges of other series") and "dropped" not in msg
    msg, _ = _run(arc_series)
    assert _comic(ids["Recalc Mix - The Long Story Arc.cbz"]).collected_status == "failed"
    assert "3 AI ranges dropped" in msg
    # an unsure answer gives no list at all
    assert coverage_recalc.clean(answer | {"confidence": 0.3}, "Recalc Mix", False)[0] == []


def test_the_web_search_step_and_its_sources(setup, libs, monkeypatch):  # noqa: F811
    """The real two-step ``_ask_web``: the model alone does not know, its web search does; the pages are kept."""
    from app.services import ai, web_search

    monkeypatch.setattr(coverage_recalc, "ask", setup["real_ask"])
    settings = dict(AI_SETTINGS, ai_provider="openai", _web_search=True)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, provider, lang=None: [settings])
    prompts = []
    monkeypatch.setattr(ai, "_ask", lambda s, prompt, cover, system=None, schema=None:
                        prompts.append(prompt) or {"ranges": [], "confidence": 0.2})
    monkeypatch.setattr(web_search, "budget_left", lambda db=None, job=None: True)
    monkeypatch.setattr(web_search, "reserve", lambda job=None, want=web_search.PER_CALL: want)  # 0.46
    monkeypatch.setattr(web_search, "release", lambda job, count: None)
    pages = [{"url": "https://example.org/recalc-web-v1", "title": "Recalc Web Vol. 1"}]
    monkeypatch.setattr(web_search, "ask", lambda s, prompt, system, schema, max_calls=3: (
        {"ranges": [{"title": "Recalc Web", "start": "1", "end": "5", "year": 2015}], "confidence": 0.85}, pages))
    old = [{"title": "Recalc Web", "start": "1", "end": "2", "label": "OLD LIST #1-2"}]
    sid, ids = _series(libs, "Recalc Web", {"Recalc Web v01.cbz": {"collected_status": "failed",
                                                                   "collected_json": json.dumps(old)}})
    msg, _ = _run(sid)
    c = _comic(ids["Recalc Web v01.cbz"])
    assert (c.collected_source, json.loads(c.collected_sources_json)) == ("ai_web", pages)
    assert "OLD LIST" not in prompts[0] and '"series": "Recalc Web"' in prompts[0]
    from app.services.sidecar import sidecar_path

    side = json.loads(sidecar_path(c.path).read_text())["collected"]  # kept with the file, read back on a rescan
    assert side["source"] == "ai_web" and side["sources"] == pages
    assert msg.startswith("1 editions got a list: OCR 0, AI 1")
    # the series page shows where the list came from, with the pages
    from app.main import app
    from tests.test_delete_tag import H, _client

    admin = _client(app, "recalc-admin", admin=True)
    try:
        detail = admin.get(f"/api/series/{sid}", headers=H).json()
        edition = detail["coverage"]["editions"][0]
        assert edition["source"] == "ai_web" and edition["sources"] == pages
        assert detail["coverage_recalc"]["ai"] == 1 and detail["coverage_recalc"]["editions"] == 1
    finally:
        admin.__exit__(None, None, None)


def test_summary_counts_every_source(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Sum", {
        "Recalc Sum v01.cbz": {}, "Recalc Sum v02.cbz": {}, "Recalc Sum v03.cbz": {"cv_issue_id": 940004},
        "Recalc Sum v04.cbz": {}, "Recalc Sum v05.cbz": {"collected_status": "manual", "collected_source": "manual"},
    })
    setup["ocr"]["Recalc Sum v01.cbz"] = [IssueRange("Recalc Sum", "1", "6")]
    setup["ai"]["Recalc Sum v02.cbz"] = {"ranges": [{"title": "Recalc Sum", "start": "7", "end": "12", "year": None}],
                                         "confidence": 0.7}
    setup["cv"][940004] = "Collects Recalc Sum #13-18"
    _set_switch(True)
    msg, _ = _run(sid)
    assert msg.startswith("3 editions got a list: OCR 1, AI 1, ComicVine 1; still unknown 1 ||")
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, sid))
    assert {k: last[k] for k in ("editions", "ocr", "ai", "comicvine", "unknown", "kept")} == {
        "editions": 4, "ocr": 1, "ai": 1, "comicvine": 1, "unknown": 1, "kept": 0}
    assert last["comicvine_on"] is True


def test_admin_only_and_the_queued_job(setup, libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    sid, _ = _series(libs, "Recalc Api", {"Recalc Api v01.cbz": {},
                                          "Recalc Api v02.cbz": {"collected_status": "found", "collected_json": json.dumps(
                                              [{"title": "Recalc Api", "start": "1", "label": "Recalc Api #1"}])}})
    user = _client(app, "recalc-user", admin=False)
    admin = _client(app, "recalc-admin2", admin=True)
    try:
        assert user.get(f"/api/series/{sid}/coverage/recalculate", headers=H).status_code == 403
        assert user.post(f"/api/series/{sid}/coverage/recalculate", json={}, headers=H).status_code == 403
        assert user.get(f"/api/series/{sid}", headers=H).json()["coverage_recalc"] is None
        plan = admin.get(f"/api/series/{sid}/coverage/recalculate", headers=H).json()
        assert {k: plan[k] for k in ("editions", "without", "with", "owner")} == {
            "editions": 2, "without": 1, "with": 1, "owner": 0}
        res = admin.post(f"/api/series/{sid}/coverage/recalculate", json={"redo": True, "lang": "pl"}, headers=H)
        assert res.status_code == 200 and res.json()["editions"] == 2
        with session_scope() as db:
            job = db.get(jobs.Job, res.json()["job_id"])
            assert job.type == "coverage_recalc" and job.priority == jobs.TIER_OWNER
            assert json.loads(job.params_json) == {"series_id": sid, "redo": True, "lang": "pl"}
            job.status = "done"  # never run by a worker in tests
        assert admin.post("/api/series/999999/coverage/recalculate", json={}, headers=H).status_code == 404
    finally:
        user.__exit__(None, None, None)
        admin.__exit__(None, None, None)


def test_job_registration():
    assert jobs.lane_of("coverage_recalc") == "main" and jobs.lane_of("coverage_recalc_ai") == "ai"
    assert "coverage_recalc_ai" not in jobs.AUTO_RESUME and "coverage_recalc_ai" in jobs.JOB_LABELS
    assert jobs.tier_for("coverage_recalc", by_owner=True) == jobs.TIER_OWNER
    assert "coverage_recalc" not in jobs.AUTO_RESUME  # a restart would ask the AI (and its web search) again
    assert "coverage_recalc" not in jobs.FILE_CHANGING and "coverage_recalc" in jobs.JOB_LABELS


# --- 0.46 follow-up: two phases, the global ComicVine switch ------------------------------------

def test_phase_one_reads_only_the_indicia_and_queues_the_ai_step(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Two", {"Recalc Two v01.cbz": {}, "Recalc Two v02.cbz": {"cv_issue_id": 940010},
                                            "Recalc Two v03.cbz": {}})
    setup["ocr"]["Recalc Two v01.cbz"] = [IssueRange("Recalc Two", "1", "6")]
    setup["ai"]["Recalc Two v03.cbz"] = {"ranges": [{"title": "Recalc Two", "start": "13", "end": "18", "year": None}],
                                         "confidence": 0.9}
    setup["cv"][940010] = "Collects Recalc Two #7-12"
    _set_switch(True)
    ctx = Ctx()
    msg = _run_phase("coverage_recalc", ctx, {"series_id": sid})
    # phase 1: OCR of all three, no AI and no ComicVine (ComicVine stays after the AI, in phase 2)
    assert [who for who, _ in setup["asked"]] == ["ocr", "ocr", "ocr"] and setup["http"] == []
    assert _comic(ids["Recalc Two v02.cbz"]).collected_status == "pending"  # untouched until the AI step
    step = _queued_ai_step(sid)
    assert step is not None and json.loads(step.params_json)["comic_ids"] == [ids["Recalc Two v02.cbz"],
                                                                              ids["Recalc Two v03.cbz"]]
    assert "the AI step for 2 editions follows" in msg
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, sid), db)
    assert (last["ocr"], last["ai_pending"], last["ai_job_id"], last["ai_running"]) == (1, 2, step.id, True)
    # phase 2: the AI, then ComicVine for what the AI left empty; one summary for both
    _done(step.id)
    _run_phase("coverage_recalc_ai", ctx, json.loads(step.params_json))
    assert [who for who, _ in setup["asked"][3:]] == ["ai", "ai"] and len(setup["http"]) == 1
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, sid), db)
    assert {k: last[k] for k in ("ocr", "ai", "comicvine", "unknown")} == {"ocr": 1, "ai": 1, "comicvine": 1,
                                                                            "unknown": 0}
    assert last["ai_done"] is True and last["ai_pending"] == 0 and "ai_running" not in last


def test_no_ai_step_when_the_indicia_found_everything(setup, libs):  # noqa: F811
    sid, _ = _series(libs, "Recalc Full", {"Recalc Full v01.cbz": {}})
    setup["ocr"]["Recalc Full v01.cbz"] = [IssueRange("Recalc Full", "1", "6")]
    _run_phase("coverage_recalc", Ctx(), {"series_id": sid})
    assert _queued_ai_step(sid) is None
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, sid), db)
    assert last["ai_pending"] == 0 and "ai_running" not in last


def test_without_an_ai_provider_phase_one_asks_comicvine_itself(setup, libs, monkeypatch):  # noqa: F811
    from app.services.ai import AIError

    def none(db, provider, lang=None):
        raise AIError("No AI provider")

    monkeypatch.setattr(settings_store, "provider_chain", none)
    sid, ids = _series(libs, "Recalc NoAi", {"Recalc NoAi v01.cbz": {"cv_issue_id": 940011},
                                             "Recalc NoAi v02.cbz": {}})
    setup["cv"][940011] = "Collects Recalc NoAi #1-4"
    _set_switch(True)
    msg = _run_phase("coverage_recalc", Ctx(), {"series_id": sid})
    assert _queued_ai_step(sid) is None and len(setup["http"]) == 1
    assert _comic(ids["Recalc NoAi v01.cbz"]).collected_source == "comicvine"
    assert _comic(ids["Recalc NoAi v02.cbz"]).collected_status == "failed"
    assert msg.startswith("1 editions got a list: OCR 0, AI 0, ComicVine 1; still unknown 1")


def test_switch_off_sends_no_request_although_the_owner_clicked(setup, libs):  # noqa: F811
    """Through the button (the API) and both phases: with "Use ComicVine automatically" off ComicVine gets nothing."""
    from app.main import app
    from tests.test_delete_tag import H, _client

    sid, ids = _series(libs, "Recalc Off", {"Recalc Off v01.cbz": {"cv_issue_id": 940012}})
    setup["cv"][940012] = "Collects Recalc Off #1-4"
    admin = _client(app, "recalc-admin-off", admin=True)
    try:
        res = admin.post(f"/api/series/{sid}/coverage/recalculate", json={}, headers=H).json()
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        job = db.get(jobs.Job, res["job_id"])
        job.status = "done"
        params = json.loads(job.params_json)
    ctx = Ctx()
    _run_phase("coverage_recalc", ctx, params)
    step = _queued_ai_step(sid)
    _done(step.id)
    _run_phase("coverage_recalc_ai", ctx, json.loads(step.params_json))
    assert setup["http"] == []
    assert _comic(ids["Recalc Off v01.cbz"]).collected_status == "failed"
    with session_scope() as db:
        assert coverage_recalc.last_run(db.get(Series, sid))["comicvine_on"] is False


def test_the_client_is_automatic_so_its_guard_stops_a_switch_turned_off_mid_run(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Mid", {"Recalc Mid v01.cbz": {"cv_issue_id": 940013}})
    setup["cv"][940013] = "Collects Recalc Mid #1-4"
    _set_switch(True)
    with session_scope() as db:
        cv = coverage_recalc._Cv(settings_store.all_settings(db))
        assert cv.client is not None and cv.client.manual is False
        _set_switch(False)  # the owner switches it off while the job runs
        assert cv.ask(db.get(Comic, ids["Recalc Mid v01.cbz"]), Ctx()) is None
    assert setup["http"] == [] and cv.client is None and cv.note == comicvine.AUTO_OFF_MESSAGE


def test_the_ai_step_steps_aside_for_the_owners_ai_requests_not_for_ai_fill(setup, libs):  # noqa: F811
    sid, ids = _series(libs, "Recalc Yield", {"Recalc Yield v01.cbz": {}, "Recalc Yield v02.cbz": {}})
    setup["ai"]["Recalc Yield v01.cbz"] = {"ranges": [{"title": "Recalc Yield", "start": "1", "end": "6",
                                                       "year": None}], "confidence": 0.9}
    _run_phase("coverage_recalc", Ctx(), {"series_id": sid})
    step = _queued_ai_step(sid)
    _done(step.id)
    with session_scope() as db:
        fill = jobs.Job(type="ai_fill", params_json="{}", status="queued")
        owner = jobs.Job(type="dump_frame_ai", params_json='{"x": 1}', status="queued")
        db.add_all([fill, owner])
        db.flush()
        fill_id, owner_id = fill.id, owner.id
    try:
        msg = _run_phase("coverage_recalc_ai", Ctx(), json.loads(step.params_json))
        assert msg.startswith(coverage_recalc.YIELDED) and setup["asked"][2:] == []
        again = _queued_ai_step(sid)
        assert again.id != step.id and json.loads(again.params_json)["comic_ids"] == [ids["Recalc Yield v01.cbz"],
                                                                                      ids["Recalc Yield v02.cbz"]]
        with session_scope() as db:
            last = coverage_recalc.last_run(db.get(Series, sid), db)
        assert last["ai_job_id"] == again.id and last["ai_running"] is True
        _done(owner_id)  # the owner's request ran; ai_fill still waits and is not waited for
        _done(again.id)
        _run_phase("coverage_recalc_ai", Ctx(), json.loads(again.params_json))
        assert [who for who, _ in setup["asked"][2:]] == ["ai", "ai"]
        with session_scope() as db:
            last = coverage_recalc.last_run(db.get(Series, sid), db)
        assert (last["ai"], last["unknown"], last["ai_done"]) == (1, 1, True)
    finally:
        _done(fill_id)
        _done(owner_id)


def test_the_page_says_when_the_ai_step_stopped_and_the_button_waits_for_a_running_one(setup, libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    sid, _ = _series(libs, "Recalc Stop", {"Recalc Stop v01.cbz": {}})
    _run_phase("coverage_recalc", Ctx(), {"series_id": sid})
    step = _queued_ai_step(sid)
    admin = _client(app, "recalc-admin-stop", admin=True)
    try:
        res = admin.post(f"/api/series/{sid}/coverage/recalculate", json={}, headers=H).json()
        assert res == {"job_id": step.id, "editions": 1, "running": True}  # nothing new queued beside it
        with session_scope() as db:
            db.get(jobs.Job, step.id).status = "cancelled"
        last = admin.get(f"/api/series/{sid}", headers=H).json()["coverage_recalc"]
        assert last["ai_stopped"] is True and last["ai_running"] is False
    finally:
        admin.__exit__(None, None, None)


def test_background_ai_jobs_step_aside_for_the_ai_step():
    from app.services import dump_publishers, fill_after_ban

    assert "coverage_recalc_ai" in fill_after_ban.YIELD_TO and "coverage_recalc_ai" in dump_publishers.AI_STEP_JOBS
    assert "ai_fill" not in dump_publishers.OWNER_AI_JOBS  # the AI step does not wait for the automatic fill


def _run_job(params: dict) -> jobs.Job:
    job_id = jobs.enqueue("coverage_recalc", params, dedupe=False, by_owner=True)
    jobs._run(job_id)
    return _row(job_id)


def _row(job_id: int) -> jobs.Job:
    with session_scope() as db:
        job = db.get(jobs.Job, job_id)
        db.expunge(job)
        return job


def test_a_stop_in_the_middle_loses_no_edition(setup, libs, monkeypatch):  # noqa: F811
    """The editions the indicia left without a list before the stop were never handed to the AI, and the result counted
    only those after it."""
    series_id, ids = _series(libs, "Quasar Halt", {f"Quasar Halt v0{n}.cbz": {} for n in (1, 2, 3)})
    setup["ocr"] = {f"Quasar Halt v0{n}.cbz": [IssueRange(None, n, n)] for n in (2, 3)}
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda _ctx: len(setup["asked"]) == 2)
    job = _run_job({"series_id": series_id})
    assert job.status == "queued" and len(setup["asked"]) == 2
    setup["asked"].append("started again")
    jobs._run(job.id)
    message = _row(job.id).message
    assert message.startswith("2 editions got a list: OCR 2,") and "the AI step for 1 editions follows" in message
    ai_job = _queued_ai_step(series_id)
    assert json.loads(ai_job.params_json)["comic_ids"] == [ids["Quasar Halt v01.cbz"]]
    with session_scope() as db:
        last = coverage_recalc.last_run(db.get(Series, series_id))
        assert (last["editions"], last["ocr"], last["ai_pending"]) == (3, 2, 1)
    _done(ai_job.id)


def test_a_disk_that_is_away_is_not_paid_for(setup, libs, monkeypatch):  # noqa: F811
    """With the library's disk away every edition went to the AI, as if its indicia had told nothing."""
    series_id, ids = _series(libs, "Quasar Away", {"Quasar Away v01.cbz": {}, "Quasar Away v02.cbz": {}})
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids.values()))):
            comic.path = comic.path.replace("Quasar Away v0", "Quasar Gone v0")
    monkeypatch.setattr(library_disk, "away", lambda *_a: True)
    message = _run_job({"series_id": series_id}).message
    assert setup["asked"] == [] and _queued_ai_step(series_id) is None
    assert "Comics" in message and message.startswith("0 editions got a list")
    with session_scope() as db:
        assert {db.get(Comic, i).collected_status for i in ids.values()} == {"pending"}
