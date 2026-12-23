"""Runs a year apart are never joined for their years alone, and a creative run (one writer's run the publisher
numbered as several volumes) becomes ONE series once ComicVine, the AI or the user confirms it
(services/creative_runs.py, series_report.py, run_match.py)."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series, SeriesFix
from app.services import creative_runs, organizer, run_match, series_report
from app.services import series_match as M
from tests.test_run_match import _edition, _run
from tests.test_series_report import _book, _groups
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def test_a_run_a_year_off_is_asked_about_unless_the_file_fits_it():
    def run_view(sid, start, writer):
        members = [M.Rec(id=sid * 100 + n, name="Example Hero", fmt="issue", number=float(n), year=start,
                         writers=frozenset({M.person_key(writer)})) for n in (1, 2, 3)]
        return M.SeriesView(id=sid, name="Example Hero", members=members, run=start, exact=True)

    def book(writer):
        return M.Rec(id=1, name="Example Hero by " + writer, fmt="tpb", number=1.0, year=2016,
                     writers=frozenset({M.person_key(writer)}),
                     ranges=({"title": "Example Hero", "start": "1", "end": "5", "year": 2015},))

    known = run_view(1, 2014, "Ann Writer")
    d = M.decide(book("Bo Penn"), [known])  # the list names 2015; only the 2014 run of another writer is known
    assert d.action == "abstain" and d.reasons[-1] == M.NEAR_RUN
    assert {c[0] for c in d.candidates} == {2014, 2015}
    d = M.decide(book("Ann Writer"), [known])  # its own writer and dates: the same run under another year
    assert (d.action, d.series_id, d.strength) == ("join", 1, "medium")
    # both years known: the list's own year wins, nothing is asked
    d = M.decide(book("Bo Penn"), [known, run_view(2, 2015, "Bo Penn")])
    assert (d.action, d.series_id, d.strength) == ("join", 2, "strong")


def test_report_never_calls_a_year_off_target_certain(libs):  # noqa: F811
    with session_scope() as db:
        first = _run(db, "Cryear", 2014, numbers=range(1, 7))
        one = _book(db, "Cryear by Bo Penn", "v01", "1", 2016, head="Cryear", first=1, last=5, run_year=2015,
                    writer="Bo Penn")
        three = _book(db, "Cryear by Bo Penn", "v03", "3", 2017, head="Cryear", first=10, last=14, run_year=2017,
                      writer="Bo Penn")
        groups = _groups(db, "Cryear")
        assert not [g for g in groups if g["action"] == "creative"]  # #10-14 go on from #1-5: one volume, two years
        near = next(g for g in groups if one.id in [i["id"] for i in g["items"]])
        assert near["target"]["series_id"] == first.id and near["confidence"] == "medium"
        assert series_report.NEAR in near["notes"]
        new = next(g for g in groups if three.id in [i["id"] for i in g["items"]])
        assert new["action"] == "new" and new["target"]["year"] == 2017
        assert new["confidence"] == "medium" and series_report.LINE_SPLIT in new["notes"]  # the line splits


def _volumes(db, name: str, *, matched: bool = False) -> tuple[Series, Series]:
    """Two volumes of one writer: 2011 #1-36 and 2014 #1-6."""
    a = _run(db, name, 2011, numbers=range(1, 37))
    b = _run(db, name, 2014, numbers=range(1, 7))
    if matched:
        for n, comic in enumerate(db.scalars(select(Comic).where(Comic.series_id.in_([a.id, b.id]))), start=1):
            comic.cv_issue_id = 880000 + n
    db.flush()
    return a, b


def test_creative_run_unconfirmed_is_a_check_first_and_comicvine_confirms(libs):  # noqa: F811
    with session_scope() as db:
        a, b = _volumes(db, "Crpair")
        group = next(g for g in _groups(db, "Crpair") if g["action"] == "creative")
        assert group["confidence"] == "medium" and series_report.UNCONFIRMED in group["notes"]
        assert group["target"]["name"] == "Crpair by Ann Writer" and group["target"]["volumes"] == [2011, 2014]
        assert [s["series_id"] for s in group["sources"]] == [b.id] and group["count"] == 6
        data = series_report.load()
        assert [(p["first"]["year"], p["second"]["year"], p["writer"]) for p in data["creative_pairs"]
                if p["title"] == "Crpair"] == [(2011, 2014, "Ann Writer")]
        assert series_report.view(db)["ai_pairs"] >= 1
        for comic in db.scalars(select(Comic).where(Comic.series_id.in_([a.id, b.id]))):
            comic.cv_issue_id = 770000 + comic.id  # matched to ComicVine: its credits say the same writer
        db.flush()
        group = next(g for g in _groups(db, "Crpair") if g["action"] == "creative")
        assert group["confidence"] == "high" and group["creative"]["source"] == "comicvine"
        assert group["evidence"][0][0] == "ComicVine: Ann Writer writes the matched issues of both volumes"
        assert not [p for p in series_report.load()["creative_pairs"] if p["title"] == "Crpair"]


def test_the_ai_confirms_only_with_a_sure_yes_and_is_asked_once(libs, monkeypatch):  # noqa: F811
    from app.services import ai_fill

    asked = []
    answers = {"Craiyes": {"same_run": True, "confidence": "high", "notes": "one run"},
               "Craimaybe": {"same_run": True, "confidence": "medium", "notes": "probably"},
               "Craino": {"same_run": False, "confidence": "high", "notes": "another team"}}
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"ai_provider": "test"}])
    monkeypatch.setattr(creative_runs, "ask", lambda settings, pair: asked.append(pair["title"]) or answers[pair["title"]])
    with session_scope() as db:
        for name in answers:
            _volumes(db, name)
        series_report.build(db)
        pairs = [p for p in series_report.load()["creative_pairs"] if p["title"] in answers]
        assert len(pairs) == 3 and "#1-36" in creative_runs.question(pairs[0]) and "Ann Writer" in creative_runs.question(pairs[0])
        out = creative_runs.ask_pairs(db, pairs)
        assert (out["asked"], out["confirmed"], out["left"]) == (3, 1, 0)
        assert creative_runs.ask_pairs(db, pairs)["asked"] == 0 and len(asked) == 3  # remembered: not asked again
        series_report.build(db)
        groups = {g["target"]["name"]: g for g in series_report.load()["groups"] if g["action"] == "creative"}
        yes = groups["Craiyes by Ann Writer"]
        assert yes["confidence"] == "high" and yes["creative"]["source"] == "ai"
        assert yes["evidence"][0][0] == "AI: one creative run, high confidence"
        maybe = groups["Craimaybe by Ann Writer"]
        assert maybe["confidence"] == "medium" and maybe["evidence"][0][0] == "AI: not sure"
        assert "Craino by Ann Writer" not in groups  # the AI says another run: not proposed
        assert not [p for p in series_report.load()["creative_pairs"] if p["title"] in answers]


def test_the_report_job_asks_only_when_told_to(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from tests.test_ai_comicvine import Ctx

    calls = []
    monkeypatch.setattr(creative_runs, "ask_pairs", lambda db, pairs, ctx=None: calls.append(len(pairs)) or
                        {"asked": len(pairs), "confirmed": 0, "left": 0, "stopped": None})
    with session_scope() as db:
        _volumes(db, "Crjob")
    assert "creative runs asked" not in jobs.HANDLERS["series_report"](Ctx(), {})
    assert not calls
    assert "creative runs asked: " in jobs.HANDLERS["series_report"](Ctx(), {"ask_ai": True})
    assert len(calls) == 1 and calls[0] >= 1


def test_accepting_a_creative_run_makes_one_series_with_volume_years_and_undo(libs):  # noqa: F811
    from app.api.common import comic_summary, series_order
    from app.services.coverage import creative_coverage
    from app.services.library import assign_series
    from app.services import quality

    with session_scope() as db:
        a, b = _volumes(db, "Crone", matched=True)
        a_id, b_id = a.id, b.id
        book = _book(db, "Crone", "v01", "1", 2015, head="Crone", first=1, last=6, run_year=2014, into=b)
        group = next(g for g in _groups(db, "Crone") if g["action"] == "creative")
        out = series_report.apply(db, group["id"], by="tester")
        assert out["moved"] == 36 + 6 + 1
        series = db.get(Series, a_id)
        assert db.get(Series, b_id) is None and series.name == "Crone by Ann Writer" and series.name_locked
        assert creative_runs.volumes_of(series) == [2011, 2014] and creative_runs.creative(series)["source"] == "comicvine"
        comics = list(db.scalars(select(Comic).where(Comic.series_id == a_id)))
        issues = [c for c in comics if c.format == "issue"]
        assert len(comics) == 43 and {c.volume for c in issues} == {2011, 2014}
        assert all('"volume"' in c.locked_fields_json for c in issues)
        # "2011 #1" ... "2011 #36", then "2014 #1" ...: two numberings in one series
        order = [(c.volume, c.number_value) for c in series_order(issues)]
        assert order[:2] == [(2011, 1.0), (2011, 2.0)] and order[36:38] == [(2014, 1.0), (2014, 2.0)]
        first_2014 = next(c for c in issues if c.volume == 2014 and c.number_value == 1)
        first_2011 = next(c for c in issues if c.volume == 2011 and c.number_value == 1)
        assert comic_summary(first_2014)["run_volume"] == 2014 and comic_summary(book)["run_volume"] is None
        # the same number of two volumes is two issues: never versions of one, never one covered twice
        assert quality.version_key(first_2014) != quality.version_key(first_2011)
        coverage = creative_coverage(series.name, comics, [2011, 2014])
        labels = [n["n"] for n in coverage["numbers"]]
        assert labels[0] == "2011 #1" and "2014 #6" in labels and "2014 #7" not in labels
        assert coverage["stats"]["missing"] == 0
        assert next(n for n in coverage["numbers"] if n["n"] == "2014 #1")["status"] == "both"  # the 2014 TPB
        assert next(n for n in coverage["numbers"] if n["n"] == "2011 #1")["status"] == "issue"
        # a rescan keeps every volume in the series
        assign_series(db, first_2014, _comics_lib(db))
        assert first_2014.series_id == a_id and first_2014.volume == 2014
        fix = db.scalar(select(SeriesFix).order_by(SeriesFix.id.desc()))
        assert fix.action == "creative"
        # it is the user's series now: a new report leaves it alone
        assert not [g for g in _groups(db, "Crone") if g["action"] == "creative"]
        series_report.undo(db, fix.id, by="tester")
        back = db.scalar(select(Series).where(Series.key.like("crone%"), Series.id != a_id))
        assert back is not None and db.get(Series, a_id).name == "Crone" and not db.get(Series, a_id).creative_json
        assert {c.series_id for c in issues if c.year >= 2014 and c.number_value <= 6 and c.volume != 2011} <= {back.id, a_id}
        assert first_2014.series_id == back.id and '"volume"' not in (first_2014.locked_fields_json or "")


def test_the_dump_files_an_issue_into_its_volume_of_a_creative_run(libs):  # noqa: F811
    with session_scope() as db:
        a, _b = _volumes(db, "Crdump", matched=True)
        group = next(g for g in _groups(db, "Crdump") if g["action"] == "creative")
        series_report.apply(db, group["id"], by="tester")
        comic = import_file(db, make_cbz(libs / "Dump" / "Crdump 007 (2014).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = "Crdump", "issue", "7", 7.0
        comic.year, comic.language = 2014, "en"
        comic.creators_json = json.dumps({"writer": ["Ann Writer"]})
        organizer.propose(db, comic)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        card = run_match.card(db, item)
        assert card["target"]["series_id"] == a.id and not card["uncertain"]
        organizer.apply_item(db, item, allow_duplicate=True)
        assert comic.series_id == a.id and comic.volume == 2014 and '"volume"' in comic.locked_fields_json


def test_a_creator_line_that_collects_two_volumes_is_a_candidate_with_a_new_series(libs):  # noqa: F811
    """No single issues at all: the editions' lists name two volumes with restarting numbers."""
    with session_scope() as db:
        books = [_book(db, "Crline by Ann Writer", f"v0{n}", str(n), year, head="Crline", first=first, last=last,
                       run_year=run_year)
                 for n, year, first, last, run_year in ((1, 2012, 1, 6, 2011), (2, 2013, 7, 12, 2011),
                                                        (3, 2015, 1, 6, 2014))]
        group = next(g for g in _groups(db, "Crline") if g["action"] == "creative")
        assert group["confidence"] == "medium" and group["target"]["new"] and group["target"]["volumes"] == [2011, 2014]
        assert group["target"]["name"] == "Crline by Ann Writer" and group["count"] == 3
        assert "the edition line Crline by Ann Writer collects both volumes" in [e[0] for e in group["evidence"]]
        assert [p["writer"] for p in series_report.load()["creative_pairs"] if p["title"] == "Crline"] == ["Ann Writer"]
        series_report.apply(db, group["id"], by="tester")  # the user knows it is one run
        homes = {b.series_id for b in books}
        series = db.get(Series, homes.pop())
        assert not homes and series.name == "Crline by Ann Writer" and series.key.startswith("crline@2011")
        assert creative_runs.creative(series)["source"] == "owner" and series.year == 2011
        assert {b.series_name for b in books} == {"Crline"} and {b.edition_line for b in books} == {"Crline by Ann Writer"}


def test_the_report_api_asks_the_ai_only_on_request(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app
    from tests.test_fast_accept import H, _admin_client

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 1)
    with session_scope() as db:
        _volumes(db, "Crapi")
        series_report.build(db)
    client = _admin_client(app)
    page = client.get("/api/admin/series-report", headers=H).json()
    assert page["ai_pairs"] >= 1 and page["ai_on"] in (True, False)
    group = next(g for g in page["groups"] if g["action"] == "creative" and g["target"]["name"] == "Crapi by Ann Writer")
    assert group["confidence"] == "medium" and group["items"][0]["volume"] == 2014
    assert client.post("/api/admin/series-report/run", headers=H).status_code == 202
    assert client.post("/api/admin/series-report/run", json={"ask_ai": True}, headers=H).status_code == 202
    assert [p["ask_ai"] for job, p in queued if job == "series_report"] == [False, True]
    res = client.post("/api/admin/series-report/apply", json={"ids": [group["id"]]}, headers=H).json()
    assert len(res["applied"]) == 1 and not res["failed"]
    with session_scope() as db:
        series = db.scalar(select(Series).where(Series.name == "Crapi by Ann Writer"))
        assert creative_runs.creative(series)["source"] == "owner"  # accepted by the user, not confirmed by a source
        # the series cards and the Home shelves read a creative series like any other (a locked volume year is in
        # the columns they load)
        cards = client.get(f"/api/series?library_id={series.library_id}", headers=H)
        assert cards.status_code == 200 and any(c["id"] == series.id for c in cards.json())
        assert client.get("/api/home", headers=H).status_code == 200
        detail = client.get(f"/api/series/{series.id}", headers=H).json()
        assert detail["coverage"]["numbers"][0]["n"] == "2011 #1"
        numbers = [(c.get("run_volume"), c["number"]) for c in detail["comics"]]
        assert numbers[0][0] == 2011 and (2014, "1") in numbers


def test_a_creative_group_takes_the_users_series_only_by_hand_and_undo_gives_it_back(libs):  # noqa: F811
    from app.main import app
    from tests.test_fast_accept import H, _admin_client

    with session_scope() as db:
        a, b = _volumes(db, "Crown", matched=True)
        b.year_locked, b.year_locked_by = True, "owner"  # the user set this volume's start year
        db.flush()
        b_id, b_key = b.id, b.key
        group = next(g for g in _groups(db, "Crown") if g["action"] == "creative")
        assert group["by_hand"] and group["confidence"] == "high"  # confirmed, and still never accepted in bulk
        assert group["notes"][0] == "includes your series Crown (2014): accepting this group is your new decision for it"
        assert b_id in [s["series_id"] for s in group["sources"]] and group["count"] == 6
        other = _run(db, "Crother", 2011, numbers=range(1, 4))
        book = _book(db, "Crother by Ann Writer", "v01", "1", 2012, head="Crother", first=1, last=3, run_year=2011)
        plain = next(g for g in _groups(db, "Crother") if g["action"] == "merge")
        gid = next(g for g in series_report.load()["groups"] if g["action"] == "creative"
                   and g["target"]["name"] == "Crown by Ann Writer")["id"]
        assert other.id and book.id
        plain_id = plain["id"]
    client = _admin_client(app)
    res = client.post("/api/admin/series-report/apply", json={"ids": [gid, plain_id]}, headers=H).json()
    assert [f["reason"] for f in res["failed"] if f["id"] == gid] == [series_report.BY_HAND]
    assert [a_["id"] for a_ in res["applied"]] == [plain_id]  # the others go on
    res = client.post("/api/admin/series-report/apply", json={"ids": [gid]}, headers=H).json()
    assert len(res["applied"]) == 1 and not res["failed"]
    with session_scope() as db:
        assert db.get(Series, b_id) is None
        series = db.scalar(select(Series).where(Series.name == "Crown by Ann Writer"))
        assert creative_runs.volumes_of(series) == [2011, 2014]
        fix = db.scalar(select(SeriesFix).where(SeriesFix.action == "creative").order_by(SeriesFix.id.desc()))
        series_report.undo(db, fix.id, by="tester")
        back = db.scalar(select(Series).where(Series.key == b_key))
        assert back is not None and back.year_locked and back.year_locked_by == "owner" and back.year == 2014
        assert db.scalar(select(Series).where(Series.name == "Crown by Ann Writer")) is None


def test_plain_groups_hide_the_files_of_a_pending_creative_group(libs):  # noqa: F811
    with session_scope() as db:
        books = [_book(db, "Crhide by Ann Writer", f"v0{n}", str(n), year, head="Crhide", first=1, last=6,
                       run_year=run_year)
                 for n, year, run_year in ((1, 2012, 2011), (2, 2015, 2014))]
        ids = {b.id for b in books}
        series_report.build(db)

        def offered() -> dict:
            return {g["action"]: g for g in series_report.view(db)["groups"]
                    if ids & {i["id"] for i in g["items"]}}

        assert set(offered()) == {"creative"}  # no second proposal for the same files
        stored = [g for g in series_report.load()["groups"] if ids & {i["id"] for i in g["items"]}]
        assert len(stored) > 1
        creative = offered()["creative"]["id"]
        series_report.skip(creative)  # skipped: the plain groups are offered again
        assert {"new"} <= set(offered()) and offered()["creative"]["skipped"]
        series_report.skip(creative, False)
        plain = next(g for g in stored if g["action"] == "new")
        try:
            series_report.group(plain["id"])
            raise AssertionError("a hidden group cannot be accepted")
        except LookupError:
            pass


def test_a_line_whose_volumes_go_to_different_runs_is_a_check_first(libs):  # noqa: F811
    with session_scope() as db:
        first = _run(db, "Crsplit", 2014, numbers=range(1, 7))
        one = _book(db, "Crsplit by Bo Penn", "v01", "1", 2016, head="Crsplit", first=1, last=5, run_year=2015,
                    writer="Bo Penn")
        three = _book(db, "Crsplit by Bo Penn", "v03", "3", 2018, head="Crsplit", first=10, last=14, run_year=2017,
                      writer="Bo Penn")
        groups = _groups(db, "Crsplit")
        for book in (one, three):
            g = next(g for g in groups if book.id in [i["id"] for i in g["items"]])
            assert series_report.LINE_SPLIT in g["notes"] and g["confidence"] == "medium"
        assert first.id


def test_issue_volumes_more_than_six_years_apart_are_no_candidate(libs):  # noqa: F811
    with session_scope() as db:
        _run(db, "Crfar", 1988, numbers=range(1, 200))  # held up to the year of the relaunch
        _run(db, "Crfar", 2004, numbers=range(1, 7))
        assert not [g for g in _groups(db, "Crfar") if g["action"] == "creative"]


def test_a_creative_run_leaves_the_files_of_another_run_and_takes_its_whole_line(libs):  # noqa: F811
    """A series that mixes two writers' volumes: a book whose own list names a later run stays out of the group;
    a volume of the writer's line that has no collected list goes along."""
    with session_scope() as db:
        a, b = _volumes(db, "Crmixed", matched=True)
        own = _book(db, "Crmixed", "v01", "1", 2015, head="Crmixed", first=1, last=6, run_year=2014, into=b)
        other = _book(db, "Crmixed", "v04", "4", 2022, head="Crmixed", first=19, last=24, run_year=2020,
                      writer="Bo Penn", into=b)
        unread = _book(db, "Crmixed by Ann Writer", "Omnibus v01", "1", 2024, head="Crmixed", first=1, last=2,
                       run_year=None, fmt="omnibus")
        unread.collected_json, unread.creators_json = "[]", "{}"
        db.flush()
        groups = _groups(db, "Crmixed")
        group = next(g for g in groups if g["action"] == "creative")
        ids = [i["id"] for i in group["items"]]
        assert group["confidence"] == "high" and own.id in ids and unread.id in ids and other.id not in ids
        away = next(g for g in groups if other.id in [i["id"] for i in g["items"]])
        assert away["action"] == "new" and away["target"]["run"] == 2020
        series_report.apply(db, group["id"], by="tester")
        assert own.series_id == unread.series_id == a.id and other.series_id == b.id


def test_a_creative_run_whose_first_series_holds_another_run_is_a_check_first(libs):  # noqa: F811
    with session_scope() as db:
        a, _b = _volumes(db, "Crstray", matched=True)
        other = _book(db, "Crstray", "v04", "4", 2022, head="Crstray", first=19, last=24, run_year=2020,
                      writer="Bo Penn", into=a)
        group = next(g for g in _groups(db, "Crstray") if g["action"] == "creative")
        assert group["confidence"] == "medium" and series_report.STRAYS in group["notes"]
        away = next(g for g in series_report.load()["groups"] if other.id in [i["id"] for i in g["items"]])
        series_report.apply(db, away["id"], by="tester")  # moved first: the run is certain again
        group = next(g for g in _groups(db, "Crstray") if g["action"] == "creative")
        assert group["confidence"] == "high" and series_report.STRAYS not in group["notes"]


def test_an_edition_of_two_volumes_is_never_certain(libs):  # noqa: F811
    with session_scope() as db:
        for n, (first, last) in enumerate(((1, 5), (6, 12)), start=1):
            _book(db, "Crtwice", f"v0{n}", str(n), 2017, head="Crtwice", first=first, last=last, run_year=2016)
        both = _book(db, "Crtwice", "Omnibus", "1", 2024, head="Crtwice", first=1, last=5, run_year=2012, fmt="omnibus")
        both.collected_json = json.dumps([{"title": "Crtwice", "start": "1", "end": "5", "year": 2012},
                                          {"title": "Crtwice", "start": "1", "end": "23", "year": 2012}])
        db.flush()
        group = next(g for g in _groups(db, "Crtwice") if both.id in [i["id"] for i in g["items"]])
        assert group["confidence"] == "medium" and series_report.TWO_VOLUMES in [e[0] for e in group["evidence"]]
