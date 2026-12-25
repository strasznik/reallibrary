"""0.64: library series of single issues that hold several runs (typical shapes: #2 of 1991
and #2 of 2019 in one series, v3 001 + v4 001, issues of 1963-67 + 1987-88 with the start year 2025, two minis of
one name), found deterministically (``mixed_runs.evidence``), listed in Admin -> Libraries
("Series with mixed runs"), fixed by the owner's AI click (one row or all of them, each applied with its own Undo).
An AI "one run" against strong evidence is shown and never applied. annuals over decades and a same-issue
duplicate (#1 twice) are not mixed runs. The AI is the fake of ``test_v0_50_run_check``. Made-up files of
real-looking shapes; nothing is read from a real library."""

import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, RunCheck, Series
from app.services import mixed_runs, run_check
from app.services.library import assign_series
from tests.test_ai_comicvine import Ctx
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib
from tests.test_v0_50_run_check import ai  # noqa: F401 (fixture)


def _c(file_name, number, year=None, *, volume=None, ai_year=False, fmt="issue", lang="en", cid=None):
    return SimpleNamespace(id=cid or hash(file_name) % 10**8, file_name=file_name, number_value=float(number),
                           number_last=None, year=year, volume=volume, language=lang, format=fmt, special=False, book_id=None,
                           missing=False, trashed=False, meta_source="ai:x" if ai_year else "filename")


def _s(name, year, **kw):
    return SimpleNamespace(name=name, year=year, year_locked=kw.get("year_locked", False),
                           year_locked_by=kw.get("year_locked_by"), name_locked=False, name_locked_by=None)


REPEATS = ([_c(f"Q-Squad {n:03d} (1991) (c2c).cbz", n, 1991 + n // 12) for n in range(1, 13)]
          + [_c(f"Q-Squad, 2019-11-{n:02d} ({n:02d}) (digital) (Zqgroup-HD).cbz", n, 2019) for n in range(1, 6)])
LATE_START = ([_c(f"Odd Stories {n} ({1963 + (n - 101) // 12}).cbz", n, 1963 + (n - 101) // 12)
            for n in range(101, 141)] + [_c(f"Odd Stories v2 {n:02d} (1987).cbz", n, 1987) for n in range(1, 6)])
MINIS = ([_c(f"Hare Ronin - Lone Fox and Cub {n:03d}.cbz", n) for n in range(1, 7)]
         + [_c(f"Hare Ronin - The Lantern Smoke Conspiracy {n:03d}.cbz", n) for n in range(1, 7)])
ANNUALS = [_c(f"Hammer Annual {n:02d} ({1966 + 2 * n}).cbz", n, 1966 + 2 * n) for n in range(1, 18)]
TWICE = [_c(f"Bounty - Debt and Dues {n:02d} (1996){tag}.cbz", n, 1996) for n in range(1, 5) for tag in ("", " (c2c)")]


def test_the_mixed_shapes_are_found_and_the_normal_ones_are_not():
    xf = mixed_runs.evidence(_s("Q-Squad", 1991), REPEATS)
    assert "repeats" in xf["reasons"] and xf["strong"] and "minis" not in xf["reasons"]
    assert any("2019" in p[1] for p in xf["pairs"])
    mk = mixed_runs.evidence(_s("Night Courier", 1998), [_c("Night Courier v3 001 (1998).cbz", 1, 1998, volume=3),
                                                       _c("Night Courier v4 001 (1999).cbz", 1, 1999, volume=4)])
    assert mk["reasons"] == ["repeats"] and mk["strong"]  # one year apart, but v3 vs v4
    st = mixed_runs.evidence(_s("Odd Stories", 2025), LATE_START)
    assert {"issue_order", "start_late"} <= set(st["reasons"])
    assert mixed_runs.evidence(_s("Odd Stories", 2025, year_locked=True, year_locked_by="owner"),
                               LATE_START)["reasons"].count("start_late") == 0  # the owner's start year stands
    us = mixed_runs.evidence(_s("Hare Ronin", 1987), MINIS)
    assert us["reasons"] == ["minis"] and not us["strong"]
    assert mixed_runs.evidence(_s("Hammer Annual", 1968), ANNUALS)["reasons"] == []  # decades of annuals: normal
    assert mixed_runs.evidence(_s("Bounty: Debt and Dues", 1996), TWICE)["reasons"] == []  # Duplicates' job
    iim = [_c("The Brave Tin Rider 96.cbz", 96, 1977, ai_year=True)] + \
        [_c(f"Brave Tin Rider {n:03d} (2015).cbz", n, 2015) for n in range(1, 6)]
    found = mixed_runs.evidence(_s("Brave Tin Rider", 2015), iim)
    assert "ai_years_far" in found["reasons"] and "issue_order" in found["reasons"]
    # the same number in another language is another book
    pl = [_c("X 001 (2001).cbz", 1, 2001), _c("X 001 (2019) (PL).cbz", 1, 2019, lang="pl")]
    assert mixed_runs.evidence(_s("X", 2001), pl)["reasons"] == []
    # a far spread for the numbers: 14 issues over 28 years
    cap = [_c(f"Major Liberty {n:03d} ({1994 + 2 * n}).cbz", n, 1994 + 2 * n) for n in range(1, 15)]
    assert "issue_spread" in mixed_runs.evidence(_s("Major Liberty", 1996), cap)["reasons"]


def _series(db, name, specs):
    """One library series of single issues (as accepts before 0.64 could leave it): specs = (file, number, year)."""
    lib = _comics_lib(db)
    sid = None
    for file_name, number, year in specs:
        comic = import_file(db, make_cbz(Path(lib.path) / name / file_name))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(number), float(number)
        comic.year, comic.language, comic.volume = year, "en", None
        if sid is None:
            assign_series(db, comic, lib)
            sid = comic.series_id
        else:
            comic.series_id = sid
        db.flush()
    return db.get(Series, sid)


XF_SPECS = [(f"Qsquadx {n:03d} (1991).cbz", n, 1991) for n in (1, 2, 3)] + \
    [(f"Qsquadx, 2019-11-27 ({n:02d}) (digital).cbz", n, 2019) for n in (1, 2, 3)]
ST_SPECS = [(f"Oddstx {n} (1963).cbz", n, 1963) for n in (101, 102, 103)] + \
    [(f"Oddstx v2 {n:02d} (1987).cbz", n, 1987) for n in (1, 2)]


def test_admin_list_fix_one_against_evidence_and_fix_all(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        xf = _series(db, "Qsquadx", XF_SPECS)
        st = _series(db, "Oddstx", ST_SPECS)
        st.year = 2025  # a start year set long ago
        annual = _series(db, "Hammrx Annual", [(f"Hammrx Annual {n:02d} ({1966 + 3 * n}).cbz", n, 1966 + 3 * n)
                                             for n in range(1, 8)])
        xf_id, st_id, annual_id = xf.id, st.id, annual.id
    client = _admin_client(app)
    page = client.get("/api/admin/mixed-runs", headers=H).json()
    rows = {r["id"]: r for r in page["series"]}
    assert xf_id in rows and st_id in rows and annual_id not in rows
    assert rows[xf_id]["strong"] and "repeats" in rows[xf_id]["reasons"] and rows[xf_id]["examples"]["repeats"]
    assert {"issue_order", "start_late"} <= set(rows[st_id]["reasons"]) and rows[st_id]["check"] is None
    # one row: the AI says one run against strong evidence: shown, nothing applied
    res = client.post(f"/api/series/{xf_id}/run-check", headers=H)
    assert res.status_code == 200
    job = _last_owner_job()
    jobs.HANDLERS[run_check.JOB_OWNER](Ctx(), json.loads(job.params_json))
    with session_scope() as db:
        row = db.scalar(select(RunCheck).where(RunCheck.series_id == xf_id).order_by(RunCheck.id.desc()))
        assert row.verdict == "one" and json.loads(row.payload_json)["against_evidence"] is True
        assert row.decided is None and len(run_check.series_comics(db, db.get(Series, xf_id))) == 6
        context = ai["contexts"][-1]
        assert context["evidence"]["strong"] and context["evidence"]["same_number_twice"]
        assert {f["number"] for f in context["files"]} == {"1", "2", "3"} and len(context["files"]) == 6
    page = client.get("/api/admin/mixed-runs", headers=H).json()
    xrow = next(r for r in page["series"] if r["id"] == xf_id)
    assert xrow["against_evidence"] and xrow["check"]["verdict"] == "one"
    # "Fix all": queues the owner's check of the rest (not the one answered for its comics as they are)
    ai["split_by"]["Oddstx"] = 1970
    res = client.post("/api/admin/mixed-runs/fix-all", headers=H).json()
    assert res["queued"] == 1 and res["skipped"] >= 1
    job = _last_owner_job()
    params = json.loads(job.params_json)
    assert params["series_id"] == st_id and params["auto_apply"] and params["batch"]
    assert jobs.tier_for(job.type, True) == jobs.TIER_OWNER
    jobs.HANDLERS[run_check.JOB_OWNER](Ctx(), params)
    with session_scope() as db:
        left = run_check.series_comics(db, db.get(Series, st_id))
        assert sorted(c.year for c in left) == [1963, 1963, 1963]  # the 1987 run has its own series now
        assert db.get(Series, st_id).year == 2025  # never re-dated by itself
    page = client.get("/api/admin/mixed-runs", headers=H).json()
    srow = next((r for r in page["series"] if r["id"] == st_id), None)
    detail = client.get(f"/api/series/{st_id}", headers=H).json()
    hint = detail.get("year_hint") or (srow or {}).get("year_hint")
    assert hint and hint["year"] == 1963  # the owner's "Set start year to 1963" click fixes it
    check_id = detail["run_check"]["applied"] and detail["run_check"]["id"]
    assert check_id
    assert client.post(f"/api/series/{st_id}/run-check/{check_id}/undo", headers=H).status_code == 200
    with session_scope() as db:
        assert len(run_check.series_comics(db, db.get(Series, st_id))) == 5


def test_the_background_check_takes_issue_series_with_mixed_runs(libs, ai):  # noqa: F811
    with session_scope() as db:
        mk = _series(db, "Nightx", [("Nightx v3 001 (1998).cbz", 1, 1998), ("Nightx v4 001 (1999).cbz", 1, 1999)])
        for c in run_check.series_comics(db, mk):
            c.volume = 3 if "v3" in c.file_name else 4
        mk_id = mk.id
        db.flush()
        todo = {s.id: reason for s, _, _, reason in run_check.series_to_check(db)}
        assert todo.get(mk_id) == "repeats"


def _last_owner_job() -> Job:
    with session_scope() as db:
        job = db.scalar(select(Job).where(Job.type == run_check.JOB_OWNER).order_by(Job.id.desc()).limit(1))
        db.expunge(job)
        return job


def test_comic_rows_untouched_by_listing(libs):  # noqa: F811
    with session_scope() as db:
        before = db.scalar(select(Comic.id).order_by(Comic.id.desc()).limit(1))
        mixed_runs.listing(db)
        assert db.scalar(select(Comic.id).order_by(Comic.id.desc()).limit(1)) == before and not db.dirty


def test_a_page_that_follows_the_checks_asks_for_their_state_and_the_answered_rows_only(libs):  # noqa: F811
    """"Fix all with AI" can take hours: the page asks which series still wait, and for the rows of the answered ones."""
    from app.main import app

    def specs(name):
        return [(f"{name} v{v} 001 ({y}).cbz", 1, y) for v, y in ((1, 1991), (2, 2019))]

    def ids(url):
        return [r["id"] for r in client.get(url, headers=H).json()["series"]]

    with session_scope() as db:
        first, second = _series(db, "Waitx One", specs("Waitx One")), _series(db, "Waitx Two", specs("Waitx Two"))
        first, second = first.id, second.id
        old = RunCheck(kind="series", series_id=first, fingerprint="old", status="pending")
        db.add(old)
        db.flush()
        db.add_all([RunCheck(kind="series", series_id=sid, fingerprint="new", status=status)
                    for sid, status in ((first, "failed"), (second, "pending"))])
        db.add(RunCheck(kind="frame", frame_key="waitx", fingerprint="new", status="pending"))
    client = _admin_client(app)
    waiting = client.get("/api/admin/mixed-runs/waiting", headers=H).json()
    assert second in waiting and first not in waiting  # the newest check counts, as in the list
    assert {first, second} <= set(ids("/api/admin/mixed-runs"))
    assert ids(f"/api/admin/mixed-runs?series={first}") == [first]
    assert ids(f"/api/admin/mixed-runs?series={first}&series={second}") == [first, second]
    with session_scope() as db:
        for row in db.scalars(select(RunCheck).where(RunCheck.fingerprint.in_(("old", "new")))):
            db.delete(row)
