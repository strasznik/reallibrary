"""New volumes of manga series: the ComicVine issue list of a series' volume compared with the volumes the
user has. The weekly ``check_new_volumes`` job (setting ``track_new_volumes``) stores the result on the series
(``Series.releases_json``), so the Home shelf and the series page read only the database."""

import json
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import COLLECTED_FORMATS, FMT_MANGA, KIND_MANGA, Comic, Library, Series, utcnow
from .filename_parser import normalize_number, number_value
from .number_range import values

CHECK_EVERY = timedelta(days=7)
OUTAGE_AGAIN = timedelta(hours=20)  # ComicVine could not be reached: the next daily run asks again
MAX_PER_RUN = 100  # ComicVine allows ~200 requests per resource per hour; the rest waits for the next run


def owned_numbers(comics: list[Comic], *, manga: bool) -> set[float]:
    """Numbers the user has. A manga volume (tankobon) is ComicVine's "issue", so it counts even though its
    format is collected; for comics only single issues compare with the issue list. A manga with numbered volumes
    compares only them: its chapters (and the omnibuses) have a numbering of their own, and chapter 224 hid every new
    volume after 21. 1.7: an annual has a numbering of its own (an Annual #2 owns no issue #2) and counts only in a
    series of nothing but annuals."""
    if manga and any(c.format == FMT_MANGA and c.number_value is not None for c in comics):
        comics = [c for c in comics if c.format == FMT_MANGA]
    annuals_only = all(c.format == "annual" for c in comics)
    return {n for c in comics if (manga or c.format not in COLLECTED_FORMATS)
            and (c.format != "annual" or annuals_only) for n in values(c)}


def compare(issues: list[dict], owned: set[float], today: str) -> tuple[list[dict], list[dict]]:
    """(newer than the highest owned number, missing below it), each sorted by number."""
    top = max(owned) if owned else None
    newer, missing = [], []
    for issue in issues:
        n = number_value(normalize_number(str(issue.get("issue_number") or "")))
        if n is None or n in owned:
            continue
        release = issue.get("store_date") or issue.get("cover_date")
        item = {
            "id": issue.get("id"), "number": issue.get("issue_number"), "n": n, "name": issue.get("name"),
            "date": release, "upcoming": bool(release and release > today), "url": issue.get("site_detail_url"),
        }
        (newer if top is None or n > top else missing).append(item)
    return sorted(newer, key=lambda i: i["n"]), sorted(missing, key=lambda i: i["n"])


def _volume_id(series: Series, comics: list[Comic]) -> int | None:
    if series.cv_volume_id:
        return series.cv_volume_id
    counts = Counter(c.cv_volume_id for c in comics if c.cv_volume_id)
    return counts.most_common(1)[0][0] if counts else None


def _comics(db: Session, series: Series) -> list[Comic]:
    return list(db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.missing.is_(False))))


def stored(series: Series) -> dict:
    try:
        data = json.loads(series.releases_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def remember(series: Series, volume_id: int, newer: list[dict]) -> None:
    series.releases_json = json.dumps({"checked": utcnow().isoformat(), "volume_id": volume_id, "newer": newer},
                                      ensure_ascii=False)


def due_series(db: Session, *, force: bool = False) -> list[Series]:
    """Manga series linked to ComicVine, not checked for a week (or never), oldest check first."""
    manga = select(Library.id).where(Library.kind == KIND_MANGA, Library.is_dump.is_(False))
    linked = select(Comic.series_id).where(Comic.cv_volume_id.is_not(None))  # a series without ComicVine has nothing to ask
    cutoff = (utcnow() - CHECK_EVERY).isoformat()
    out = []
    for s in db.scalars(select(Series).where(Series.library_id.in_(manga),
                                             or_(Series.cv_volume_id.is_not(None), Series.id.in_(linked)))):
        checked = stored(s).get("checked") or ""
        if force or checked < cutoff:
            out.append((checked, s))
    out.sort(key=lambda t: t[0])
    return [s for _, s in out[:MAX_PER_RUN]]


def check_series(db: Session, cv, series: Series) -> bool | None:
    """Asks ComicVine (one cached issue-list call) and stores the newer volumes. True when there are new
    released ones, None when the series is not linked to ComicVine."""
    comics = _comics(db, series)
    volume_id = _volume_id(series, comics)
    if not volume_id:
        return None
    owned = owned_numbers(comics, manga=True)
    if not owned:  # no volume numbers to compare with: every volume would look "new"
        remember(series, volume_id, [])
        return False
    issues = cv.volume_issues(volume_id)
    newer, _missing = compare(issues, owned, date.today().isoformat())
    remember(series, volume_id, newer)
    return any(not i["upcoming"] for i in newer)


def remember_failure(series: Series, message: str, *, again: timedelta = CHECK_EVERY) -> None:
    """A failed check waits for the next week too (keeps what was found before), or for ``again``."""
    data = stored(series) | {"checked": (utcnow() - CHECK_EVERY + again).isoformat(), "error": message}
    series.releases_json = json.dumps(data, ensure_ascii=False)


def new_volumes(series: Series, comics: list[Comic], *, upcoming: bool = False) -> list[dict]:
    """The stored newer volumes the user still does not have (a volume added since the check drops out)."""
    owned = owned_numbers(comics, manga=True)
    today = date.today().isoformat()
    out = []
    for item in stored(series).get("newer") or []:
        if item.get("n") in owned:
            continue
        item = item | {"upcoming": bool(item.get("date") and item["date"] > today)}
        if upcoming or not item["upcoming"]:
            out.append(item)
    return out
