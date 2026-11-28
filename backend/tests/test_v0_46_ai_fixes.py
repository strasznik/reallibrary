"""0.46 (the AI fixes from the 0.45). No AI provider and no ComicVine is called: the Anthropic SDK client,
the Responses call and ComicVine are faked. Made-up names only.

1. Anthropic's web step: no ``output_config`` with the web search tool (structured outputs and citations give a 400);
   the schema goes into the system text and the JSON is read from the text; ``pause_turn`` is continued.
2. The web-search budget is reserved atomically before a call and released after it; the calls are capped at what was
   reserved (Responses ``max_tool_calls``, Anthropic ``max_uses``).
3. ``canonical()`` leaves a publisher the owner locked alone after an AI fill.
4. A book's other formats get only the fields they have empty.
5. ``ai_comicvine.match`` checks that the comic is still where it was before ComicVine's facts are committed."""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import AiUsage, Comic
from app.services import ai, ai_comicvine, ai_fill, ai_usage, web_search
from app.services.ai import _parse_json
from tests.test_ai_comicvine import Ctx, FakeCv, _comic, _setup
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

SCHEMA = {"type": "object", "properties": {"publisher": {"type": ["string", "null"]}}}
CLAUDE = {"ai_provider": "anthropic", "ai_model": "claude-x", "ai_api_key": "sk-ant-test-0001", "_web_search": True,
          "_provider_id": "claude046"}
AZURE = {"ai_provider": "openai", "ai_model": "m-web", "ai_api_key": "k-azure-0461",
         "ai_base_url": "https://example-resource.openai.azure.com/openai/v1", "_web_search": True,
         "_provider_id": "azure046"}


@pytest.fixture
def budget():
    """Today's web searches start at zero; the daily budget is set by the test; no reservation is left over."""
    def clean():
        with session_scope() as db:
            db.execute(delete(AiUsage))
        web_search._reserved.update(day=None, total=0, jobs={})

    clean()
    yield
    clean()
    with session_scope() as db:
        settings_store.set_setting(db, "web_search_daily", 1000)


def _daily(n: int) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "web_search_daily", n)


def _searches_today(job: str | None = None) -> int:
    with session_scope() as db:
        return ai_usage.web_searches_since(db, ai_usage.today_start(), job=job)


# --- 1. Anthropic's web step ----------------------------------------------------------------------------------------

class _Usage:
    def __init__(self, searches: int):
        self.raw = {"input_tokens": 1000, "output_tokens": 50, "server_tool_use": {"web_search_requests": searches}}

    def model_dump(self):
        return dict(self.raw)


def _text(text: str, *cited: str):
    return SimpleNamespace(type="text", text=text, citations=[
        SimpleNamespace(type="web_search_result_location", url=u, title=f"Page {u[-1]}", cited_text="x")
        for u in cited])


def _search_blocks(*urls: str):
    return [SimpleNamespace(type="server_tool_use", id="srvtoolu_1", name="web_search", input={"query": "q"}),
            SimpleNamespace(type="web_search_tool_result", tool_use_id="srvtoolu_1", content=[
                SimpleNamespace(type="web_search_result", url=u, title=f"Result {u[-1]}") for u in urls])]


@pytest.fixture
def claude(monkeypatch):
    """A fake ``anthropic.Anthropic``: answers from ``state["responses"]`` in turn, keeps every request."""
    import anthropic

    state: dict = {"responses": [], "requests": []}

    class Messages:
        def create(self, **request):
            state["requests"].append(json.loads(json.dumps(request, default=lambda o: o.__dict__)))
            return state["responses"].pop(0)

    class Client:
        def __init__(self, **kw):
            self.messages = Messages()

    monkeypatch.setattr(anthropic, "Anthropic", Client)
    return state


def test_anthropic_web_step_reads_the_json_from_the_text_with_citations(budget, claude):
    _daily(50)
    claude["responses"] = [SimpleNamespace(stop_reason="end_turn", usage=_Usage(1), content=[
        _text("I'll search for this series."), *_search_blocks("https://example.org/r1", "https://example.org/r2"),
        _text('{"publisher": "Web '), _text('Press"}', "https://example.org/c1")])]
    out = web_search.second_step(CLAUDE, "Who publishes Pubweb?", "You know comics.", SCHEMA, {"publisher": None},
                                 web_search.WebPlan(("publisher",)))
    assert out["publisher"] == "Web Press"  # the cited text is part of the answer; the preamble is not
    assert out["_web"]["fields"] == ["publisher"]
    assert [s["url"] for s in out["_web"]["sources"]] == [  # cited pages first, then the consulted ones
        "https://example.org/c1", "https://example.org/r1", "https://example.org/r2"]
    [request] = claude["requests"]
    assert "output_config" not in request  # structured outputs + citations = HTTP 400
    assert request["system"].startswith(ai.CONTEXT + "\nYou know comics.") and json.dumps(SCHEMA) in request["system"]
    assert request["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]
    assert _searches_today() == 1


def test_anthropic_pause_turn_is_continued(budget, claude):
    _daily(50)
    first = SimpleNamespace(stop_reason="pause_turn", usage=_Usage(1), content=[
        _text("Searching."), *_search_blocks("https://example.org/r1")])
    claude["responses"] = [first, SimpleNamespace(stop_reason="end_turn", usage=_Usage(1), content=[
        *_search_blocks("https://example.org/r2"), _text('{"publisher": "Paused Press"}')])]
    text, sources, searches = web_search.call(CLAUDE, "Who publishes Pubweb?", None, SCHEMA, parse=_parse_json)
    assert text == {"publisher": "Paused Press"} and searches == 2
    assert [s["url"] for s in sources] == ["https://example.org/r1", "https://example.org/r2"]
    second = claude["requests"][1]
    assert [m["role"] for m in second["messages"]] == ["user", "assistant"]  # the paused turn sent back, nothing added
    assert second["messages"][0]["content"] == "Who publishes Pubweb?"
    assert [b["type"] for b in second["messages"][1]["content"]] == ["text", "server_tool_use", "web_search_tool_result"]
    with session_scope() as db:  # one usage row with both turns summed
        [row] = db.scalars(select(AiUsage)).all()
        assert (row.web_searches, row.input_tokens, row.ok) == (2, 2000, True)


def test_anthropic_pause_turn_is_continued_only_a_few_times(budget, claude):
    paused = [SimpleNamespace(stop_reason="pause_turn", usage=_Usage(1), content=[*_search_blocks(
        f"https://example.org/p{i}")]) for i in range(web_search.ANTHROPIC_CONTINUE + 3)]
    claude["responses"] = list(paused)
    with pytest.raises(ai.AIError):  # no answer after the last continuation: a failed call, counted
        web_search.call(CLAUDE, "q", None, SCHEMA, parse=_parse_json, max_calls=9)
    assert len(claude["requests"]) == web_search.ANTHROPIC_CONTINUE + 1


def test_anthropic_continuations_stay_inside_the_reservation(budget, claude):
    """0.46: ``max_uses`` counts per request; the continuations get only what is left of the
    question's reservation, and none is sent once it is used (before: up to 4 x 3 searches)."""
    paused = [SimpleNamespace(stop_reason="pause_turn", usage=_Usage(1), content=[*_search_blocks(
        f"https://example.org/p{i}")]) for i in range(web_search.ANTHROPIC_CONTINUE + 3)]
    claude["responses"] = list(paused)
    with pytest.raises(ai.AIError):
        web_search.call(CLAUDE, "q", None, SCHEMA, parse=_parse_json)  # PER_CALL = 3 reserved
    assert [r["tools"][0]["max_uses"] for r in claude["requests"]] == [3, 2, 1]
    claude["requests"].clear()
    claude["responses"] = [SimpleNamespace(stop_reason="pause_turn", usage=_Usage(2), content=[
        _text("Searching."), *_search_blocks("https://example.org/r1")]), *paused]
    with pytest.raises(ai.AIError):
        web_search.call(CLAUDE, "q", None, SCHEMA, parse=_parse_json, max_calls=2)
    assert len(claude["requests"]) == 1  # both searches used in the first turn: no continuation


# --- 2. the budget: reserved before the call ------------------------------------------------------------------------

def test_reservations_never_give_out_more_than_the_budget(budget):
    _daily(5)
    start = threading.Barrier(10)
    got: list[int] = []

    def take():
        start.wait()
        got.append(web_search.reserve(None))

    threads = [threading.Thread(target=take) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(got) == 5 and max(got) <= web_search.PER_CALL
    assert not web_search.budget_left()  # reserved counts as used
    for n in got:
        web_search.release(None, n)
    assert web_search.reserve(None) == web_search.PER_CALL


def test_concurrent_steps_stay_inside_the_budget_and_the_jobs_share(budget, monkeypatch):
    """The request threads (no job) and the AI lane (``ai_fill``, share 0.7) ask at once; a fake provider takes a
    while and runs as many searches as it was allowed. Today's searches never pass the budget or the share."""
    _daily(10)
    caps: list[int] = []

    def slow(settings, prompt, system, schema, max_calls):
        caps.append(max_calls)
        time.sleep(0.05)
        return json.dumps({"publisher": "P"}), [], max_calls, {}  # every search it was allowed

    monkeypatch.setitem(web_search.CALLS, "openai", slow)
    start = threading.Barrier(12)
    plan = web_search.WebPlan(("publisher",))

    def step(job):
        start.wait()
        if job:
            with ai_usage.context(job=job):
                web_search.second_step(AZURE, "q", None, SCHEMA, {"publisher": None}, plan)
        else:
            web_search.second_step(AZURE, "q", None, SCHEMA, {"publisher": None}, plan)

    threads = [threading.Thread(target=step, args=("ai_fill" if i % 2 else None,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert _searches_today() == 10  # all of it used, not one more
    assert _searches_today("ai_fill") <= 7  # 10 x 0.7
    assert all(1 <= c <= web_search.PER_CALL for c in caps)
    assert web_search._reserved["total"] == 0 and not any(web_search._reserved["jobs"].values())  # all released


def test_a_failed_call_gives_its_reservation_back(budget, monkeypatch):
    _daily(3)

    def fail(*a, **kw):
        raise ai.AIError("boom")

    monkeypatch.setitem(web_search.CALLS, "openai", fail)
    plan = web_search.WebPlan(("publisher",))
    assert web_search.second_step(AZURE, "q", None, SCHEMA, {"publisher": None}, plan) == {"publisher": None}
    assert web_search.reserve(None) == 3


def test_the_responses_call_is_capped_and_asked_again_without_an_unknown_cap(budget, monkeypatch):
    _daily(2)
    bodies: list[dict] = []

    def post(url, json=None, headers=None, timeout=None):
        bodies.append(dict(json))
        if "max_tool_calls" in json:
            return httpx.Response(400, text='{"error": {"message": "Unknown parameter: max_tool_calls"}}',
                                  request=httpx.Request("POST", url))
        return httpx.Response(200, json={"output": [{"type": "web_search_call", "action": {"sources": []}}, {
            "type": "message", "content": [{"type": "output_text", "text": '{"publisher": "Capped"}',
                                            "annotations": []}]}], "usage": {}}, request=httpx.Request("POST", url))

    monkeypatch.setattr(web_search.httpx, "post", post)
    out = web_search.second_step(AZURE, "q", None, SCHEMA, {"publisher": None}, web_search.WebPlan(("publisher",)))
    assert out["publisher"] == "Capped"
    assert bodies[0]["max_tool_calls"] == 2  # what was left of the budget
    assert "max_tool_calls" not in bodies[1]


def test_the_anthropic_cap_is_what_was_reserved(budget, claude):
    _daily(1)
    claude["responses"] = [SimpleNamespace(stop_reason="end_turn", usage=_Usage(1), content=[
        _text('{"publisher": "One"}')])]
    web_search.second_step(CLAUDE, "q", None, SCHEMA, {"publisher": None}, web_search.WebPlan(("publisher",)))
    assert claude["requests"][0]["tools"][0]["max_uses"] == 1


# --- 3. canonical() and a locked publisher --------------------------------------------------------------------------

def test_a_locked_publisher_is_not_canonicalised_after_the_ai_fill(libs, monkeypatch):  # noqa: F811
    from app.services.filename_parser import series_key
    from app.services.publishers import ALIASES

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", lambda s, c, plan=None: {
        "title": None, "year": 2003, "publisher": "Aliasco Comics", "summary": "AI text.", "writer": ["W"],
        "artist": [], "confidence": 0.9})
    ids = []
    with session_scope() as db:
        settings_store.set_setting(db, ALIASES, {series_key("Aliasco Comics"): "Aliasco"})
        settings_store.set_setting(db, "comicvine_auto", False)
        for name, locked in (("Canon Saga 001 (2003) locked.cbz", True), ("Canon Saga 002 (2003) free.cbz", False)):
            c = import_file(db, make_cbz(libs / "Comics" / "Canon Saga" / name))
            c.series_name, c.format, c.meta_status, c.summary = "Canon Saga", "issue", "pending", None
            c.publisher_name = "Aliasco Comics" if locked else None
            c.locked_fields_json = json.dumps(["publisher_name"] if locked else [])
            db.commit()
            ids.append(c.id)
    try:
        jobs.HANDLERS["ai_fill"](Ctx(), {})
        with session_scope() as db:
            assert db.get(Comic, ids[0]).publisher_name == "Aliasco Comics"  # the owner's spelling stays
            assert db.get(Comic, ids[1]).publisher_name == "Aliasco"  # an AI value still follows the merge
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, ALIASES, {})
            settings_store.set_setting(db, "comicvine_auto", True)


# --- 4. a book's other formats: only empty fields -------------------------------------------------------------------

def test_book_formats_get_only_their_empty_fields(libs):  # noqa: F811
    from tests.test_file_safety_0_26 import _books_lib
    from tests.test_v0_29 import _pdf, _plain_epub

    folder = libs / "Books" / "Ztest Formats046"
    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _plain_epub(folder / "Ztest Formats046.epub"))
        pdf = import_file(db, _pdf(folder / "Ztest Formats046.pdf"))
        db.commit()
        assert pdf.book_id == book.id
        book.year, book.publisher_name, book.summary, book.language = 2019, "Book Press", "Book text.", "pl"
        book.creators_json = json.dumps({"author": ["Ann Author"]})
        book.meta_status, book.meta_source = "ai", "ai:local"
        pdf.year, pdf.publisher_name, pdf.summary, pdf.language = 2001, "Own Press", None, None
        pdf.creators_json = json.dumps({"author": ["Own Author"]})
        pdf.locked_fields_json = json.dumps(["language"])
        db.commit()
        [other] = ai_fill.share_with_formats(db, book)
        assert (other.year, other.publisher_name) == (2001, "Own Press")  # its own values stay
        assert json.loads(other.creators_json) == {"author": ["Own Author"]}
        assert other.summary == "Book text."  # it had none
        assert other.language is None  # locked by the owner, though empty
        assert other.meta_status == "ai"
        db.rollback()


# --- 5. ai_comicvine.match: still there before the commit ------------------------------------------------------------

def test_match_writes_nothing_for_a_comic_that_moved_meanwhile(libs, monkeypatch):  # noqa: F811
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": "trade"})
    cid = _comic(libs, "Spirit Rider Vol. 02 (2007) moved046.cbz", 2007)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        asked = []
        assert ai_comicvine.match(db, FakeCv(), {"_provider_id": "local"}, comic,
                                  still=lambda: asked.append(1) or False) is False
        assert asked == [1]
        db.rollback()
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id is None and c.meta_source != "comicvine+ai:local"
        assert c.summary is None


def test_the_ai_fill_passes_the_still_there_check_to_the_match(libs, monkeypatch):  # noqa: F811
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": "trade"})
    with session_scope() as db:
        settings_store.set_setting(db, "metadata_order", "comicvine_first")
    cid = _comic(libs, "Spirit Rider Vol. 02 (2007) gone046.cbz", 2007)
    monkeypatch.setattr(jobs, "_still_at", lambda comic_id, path: comic_id != cid)  # moved after the AI was asked
    try:
        jobs.HANDLERS["ai_fill"](Ctx(), {})
        with session_scope() as db:
            c = db.get(Comic, cid)
            assert c.cv_volume_id is None and c.meta_status == "pending"  # nothing of ComicVine's committed
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "ai_first")
            settings_store.set_setting(db, "comicvine_api_key", "")


def test_concurrent_reservations_respect_a_share_set_by_the_owner(budget):
    """0.46: the shares are a setting (web_search_job_shares); reserve reads it under its lock, so threads
    of one job never get more than its share, and the rest of the budget stays for the others."""
    _daily(40)
    with session_scope() as db:
        settings_store.set_setting(db, "web_search_job_shares", {"ai_fill": 25, "fill_after_ban": 10})
    try:
        start = threading.Barrier(16)
        got: dict[str, list[int]] = {"ai_fill": [], "fill_after_ban": [], "": []}

        def take(job):
            start.wait()
            for _ in range(6):
                got[job].append(web_search.reserve(job or None, want=1))

        threads = [threading.Thread(target=take, args=(job,)) for job in ["ai_fill"] * 8 + ["fill_after_ban"] * 4
                   + [""] * 4]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sum(got["ai_fill"]) == 10  # 40 x 25%
        assert sum(got["fill_after_ban"]) == 4  # 40 x 10%
        assert sum(got[""]) == 24  # the owner's requests: 4 threads x 6, all room left
        assert web_search._reserved["total"] == 38 <= 40
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "web_search_job_shares", web_search.default_share_percents())


def test_every_automatic_searching_job_has_a_share_so_the_owner_keeps_ten_percent(budget):
    """0.46: the Dump publishers and the coverage AI step had no share and could take the whole
    budget; now every automatic job is capped and together they take at most 90%."""
    _daily(100)
    with session_scope() as db:
        settings_store.set_setting(db, "web_search_job_shares", None)
    got = {job: sum(web_search.reserve(job, want=1) for _ in range(120)) for job in web_search.JOB_SHARES}
    # 0.50: the two AI run checks took 5% each from ai_fill; 0.53: the series descriptions 5% too
    assert got == {"ai_fill": 55, "fill_after_ban": 10, "dump_publishers": 5, "coverage_recalc_ai": 5,
                   "dump_run_check": 5, "series_run_check": 5, "series_describe": 5}
    assert sum(web_search.reserve(None, want=1) for _ in range(20)) == 10  # the owner's own requests
    assert sum(web_search.JOB_SHARES.values()) <= 0.9 + 1e-9
