"""0.58: the series view filters by format ("only omnibuses", "only story arcs")."""

from sqlalchemy import select

from app.api.library import list_series
from app.db import session_scope
from app.models import ReadProgress, User
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _user(db) -> User:
    return db.scalar(select(User))


def test_series_filtered_by_format(libs):  # noqa: F811
    folder = libs / "Comics" / "FormatFilter"
    with session_scope() as db:
        made = {}
        for name, series, fmt in (("Zq Omni Fmt v01 (2020).cbz", "Zq Omni Fmt", "omnibus"),
                                  ("Zq Arc Fmt 001 (2021).cbz", "Zq Arc Fmt", "story_arc"),
                                  ("Zq Issue Fmt 001 (2022).cbz", "Zq Issue Fmt", "issue")):
            c = import_file(db, make_cbz(folder / name))
            c.series_name, c.format = series, fmt
            assign_series(db, c, c.library)
            db.flush()
            made[fmt] = c
        db.commit()
        user, lib = _user(db), made["issue"].library_id

        def names(fmt):
            rows = list_series(library_id=lib, q="Zq ", sort="name", status=None, publisher_id=None, format=fmt,
                               db=db, user=user)
            return sorted(s["name"] for s in rows if s["name"].startswith("Zq ") and s["name"].endswith(" Fmt"))

        assert names(None) == ["Zq Arc Fmt", "Zq Issue Fmt", "Zq Omni Fmt"]
        assert names("omnibus") == ["Zq Omni Fmt"]
        assert names("story_arc") == ["Zq Arc Fmt"]
        assert names("omnibus,story_arc") == ["Zq Arc Fmt", "Zq Omni Fmt"]
        made["omnibus"].trashed = True
        db.flush()
        assert names("omnibus") == []  # a trashed omnibus does not keep its series in the list
        made["omnibus"].trashed = False
        db.commit()


def test_reading_status_counts_the_chosen_format_only(libs):  # noqa: F811
    """0.60: "unread omnibuses" - the status looks at the comics of the chosen format only."""
    folder = libs / "Comics" / "FormatStatus"
    with session_scope() as db:
        made = []
        for name, fmt in (("Zq Mix Fst 001 (2020).cbz", "issue"), ("Zq Mix Fst v01 (2021).cbz", "omnibus")):
            c = import_file(db, make_cbz(folder / name))
            c.series_name, c.format = "Zq Mix Fst", fmt
            assign_series(db, c, c.library)
            db.flush()
            made.append(c)
        issue, omni = made
        assert issue.series_id == omni.series_id
        user = _user(db)
        db.add(ReadProgress(user_id=user.id, comic_id=issue.id, page=5, completed=True))
        db.commit()

        def names(fmt, status):
            rows = list_series(library_id=issue.library_id, q="Zq Mix", sort="name", status=status,
                               publisher_id=None, format=fmt, db=db, user=user)
            return [s["name"] for s in rows if s["name"] == "Zq Mix Fst"]

        assert names(None, "unread") == []  # the series as a whole has a read issue
        assert names("omnibus", "unread") == ["Zq Mix Fst"]  # but its omnibus is unread
        assert names("issue", "read") == ["Zq Mix Fst"]
        assert names("omnibus", "read") == []
        db.add(ReadProgress(user_id=user.id, comic_id=omni.id, page=3, completed=False))
        db.commit()
        assert names("omnibus", "reading") == ["Zq Mix Fst"]
        assert names("omnibus", "unread") == ["Zq Mix Fst"]  # started, none finished: still unread, as before


def test_mark_series_read_by_format(libs):  # noqa: F811
    """0.61: ticked series marked as read in one go; with the format filter on, only that format."""
    from app.api.comics import SeriesReadIn, mark_many_series

    folder = libs / "Comics" / "FormatMark"
    with session_scope() as db:
        made = []
        for name, fmt in (("Zq Mark Fmk 001 (2020).cbz", "issue"), ("Zq Mark Fmk v01 (2021).cbz", "omnibus")):
            c = import_file(db, make_cbz(folder / name))
            c.series_name, c.format = "Zq Mark Fmk", fmt
            assign_series(db, c, c.library)
            db.flush()
            made.append(c)
        issue, omni = made
        db.commit()
        user = _user(db)
        out = mark_many_series(SeriesReadIn(series_ids=[omni.series_id], completed=True, format="omnibus"), db=db,
                               user=user)
        assert out["count"] == 1

        def done(c):
            p = db.scalar(select(ReadProgress).where(ReadProgress.user_id == user.id, ReadProgress.comic_id == c.id))
            return bool(p and p.completed)

        assert done(omni) and not done(issue)
        mark_many_series(SeriesReadIn(series_ids=[omni.series_id], completed=True), db=db, user=user)
        assert done(issue)
        mark_many_series(SeriesReadIn(series_ids=[omni.series_id], completed=False, format="omnibus"), db=db,
                         user=user)
        assert not done(omni) and done(issue)
