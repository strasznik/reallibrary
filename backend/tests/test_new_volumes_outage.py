"""ComicVine out of reach for a moment is no check: the series are asked again by the next daily run, not in a week."""

from datetime import timedelta

import httpx
import pytest

from app import jobs
from app.db import session_scope
from app.models import Series
from app.services import comicvine, releases
from tests.test_comicvine_ban import Ctx, FakeResponse
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_46_cv_switch import cv  # noqa: F401 (fixture)


@pytest.fixture
def shelf(cv, libs, monkeypatch):  # noqa: F811
    """Three manga series due for a check; ``answers`` says what ComicVine does for each series' volume."""
    ids, answers = [], {}
    with session_scope() as db:
        for n in range(3):
            name = f"Outage Moon {n}"
            comic = import_file(db, make_cbz(libs / "Comics" / name / f"{name} v01.cbz"))
            comic.series_name, comic.number, comic.number_value, comic.format = name, "1", 1, "manga"
            db.flush()
            series = db.get(Series, comic.series_id)
            series.cv_volume_id, series.releases_json = 7100 + n, None
            ids.append(series.id)
            answers[7100 + n] = "ok"
    # the shared database holds other tests' series
    monkeypatch.setattr(releases, "due_series", lambda db, force=False: [db.get(Series, i) for i in ids])

    def get(url, params=None, **_kw):
        answer = next(a for volume, a in answers.items() if str(volume) in str(params))
        if answer == "down":
            raise httpx.ConnectError("no route to host")
        if answer == "error":
            return FakeResponse(503)
        issues = [{"id": 1, "issue_number": "1"}, {"id": 2, "issue_number": "2", "cover_date": "2001-05-01"}]
        return FakeResponse(200, {"status_code": 1, "error": "OK", "results": issues})

    monkeypatch.setattr(comicvine.httpx, "get", get)
    return ids, answers


def _due_after(ids: list[int], wait: timedelta) -> list[bool]:
    cutoff = (releases.utcnow() + wait - releases.CHECK_EVERY).isoformat()
    with session_scope() as db:
        return [(releases.stored(db.get(Series, i)).get("checked") or "") < cutoff for i in ids]


def test_an_outage_leaves_the_series_for_the_next_day(shelf):
    ids, answers = shelf
    answers.update(dict.fromkeys(answers, "down"))
    text = jobs.HANDLERS["check_new_volumes"](Ctx(), {})
    assert text.startswith("Stopped: Cannot connect to ComicVine") and text.endswith("(checked 0 series)")
    assert _due_after(ids, timedelta(days=1)) == [True, True, True]
    assert _due_after(ids, timedelta(0)) == [False, False, True]  # nobody asked about the third one


def test_one_series_without_an_answer_does_not_hold_the_others(shelf):
    ids, answers = shelf
    answers[7101] = "error"
    assert jobs.HANDLERS["check_new_volumes"](Ctx(), {}) == "Checked 3 manga series, 2 with new volumes"
    assert _due_after(ids, timedelta(days=1)) == [False, True, False]
    assert _due_after(ids, timedelta(hours=1)) == [False, False, False]
