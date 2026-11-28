"""Reading order inside a series: one numbering for manga and numbered volumes, runs only for single issues."""

from types import SimpleNamespace

from app.api.common import series_order


def _c(number, fmt, kind="manga", cv=None, year=None, volume=None, name=None):
    return SimpleNamespace(
        number=str(number), number_value=float(number), format=fmt, cv_volume_id=cv, volume=volume, year=year,
        file_name=name or f"x {number}.cbz", library=SimpleNamespace(kind=kind))


def test_manga_volumes_keep_one_numbering_whatever_comicvine_says():
    # a manga series whose v09-11 matched another ComicVine volume than the rest
    vols = [_c(n, "manga", cv=900002 if n in (9, 10, 11) else 900001, year=2017 + n // 4) for n in range(1, 19)]
    chapters = [_c(n, "issue", year=2023) for n in (81, 82, 83, 84)]
    ordered = series_order(chapters + list(reversed(vols)))
    assert [c.number for c in ordered] == [str(n) for n in range(1, 19)] + ["81", "82", "83", "84"]
    assert [c.format for c in ordered][:18] == ["manga"] * 18  # volumes first, then the chapters


def test_manga_chapters_ignore_runs_too():
    chapters = [_c(n, "issue", cv=1 if n < 5 else 2, year=2024 - n) for n in (1, 2, 5, 6, 3, 4)]
    assert [c.number for c in series_order(chapters)] == ["1", "2", "3", "4", "5", "6"]


def test_comic_issues_still_follow_runs():
    old = [_c(n, "issue", kind="comic", cv=10, year=1963) for n in (1, 2)]
    new = [_c(n, "issue", kind="comic", cv=20, year=2018) for n in (1, 2)]
    ordered = series_order(new + old)
    assert [(c.cv_volume_id, c.number) for c in ordered] == [(10, "1"), (10, "2"), (20, "1"), (20, "2")]


def test_tpbs_of_one_name_are_one_numbering():
    tpbs = [_c(n, "tpb", kind="comic", cv=100 + n, year=2010 + 3 - n) for n in (3, 1, 2)]
    assert [c.number for c in series_order(tpbs)] == ["1", "2", "3"]
