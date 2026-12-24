"""What a user decided about a series stays (services/series_rules.py): a ComicVine match of one of its comics gives a
merged or renamed series no other start year, volume or issue count."""

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, User
from app.services import series_merge, series_rules
from app.services.comicvine import CvMetadata
from app.services.library import apply_cv, assign_series
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _series(db, name, year, numbers, *, key=None, **values):
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    s = Series(library_id=lib.id, key=key or f"{name.lower().replace(' ', '')}@{year}", name=name, year=year, **values)
    db.add(s)
    db.flush()
    comics = []
    for n in numbers:
        c = Comic(path=f"/none/{name} {year} {n}.cbz", library_id=lib.id, file_name=f"{name} {n:03d} ({year}).cbz",
                  file_ext=".cbz", file_size=1, file_mtime=1.0, quick_hash="q", series_name=name, series_id=s.id,
                  number=str(n), number_value=float(n), year=year, format="issue")
        db.add(c)
        comics.append(c)
    db.flush()
    return s, comics


def _match(db, comic, volume, start, count, text="About the volume."):
    meta = CvMetadata(cv_issue_id=volume * 10, cv_volume_id=volume, series=comic.series_name, number=comic.number,
                      year=comic.year, status="matched")
    meta.volume_start_year, meta.volume_issue_count, meta.volume_summary = start, count, text
    apply_cv(db, comic, meta, comic.library, overwrite=False)
    db.flush()


def _facts(s):
    return s.year, s.cv_volume_id, s.cv_issue_count, s.description


def test_a_match_of_a_merged_comic_changes_nothing_of_the_series(libs):  # noqa: F811
    with session_scope() as db:
        target, own = _series(db, "Example Hero", 2003, [1, 2, 3])
        source, came = _series(db, "Example Hero", 2011, [4, 5])
        series_merge.merge(db, source, target)
        assert target.name_locked_by == "merge"
        _match(db, came[0], 77, 2011, 24)
        assert _facts(target) == (2003, None, None, None) and came[0].series_id == target.id
        _match(db, own[0], 78, 2002, 12)  # its own comics neither: the merged series is of several volumes
        assert _facts(target) == (2003, None, None, None)
        assert came[0].cv_volume_id == 77  # the comic itself is matched as before


def test_a_series_pinned_before_the_merge_is_merged_all_the_same(libs):  # noqa: F811
    with session_scope() as db:
        target, _ = _series(db, "Pinned Hero", 2003, [1, 2])
        series_rules.lock_name(target, series_rules.OWNER)
        source, came = _series(db, "Pinned Hero", 2011, [4, 5])
        merged = series_merge.merge(db, source, target)
        assert target.name_locked_by == "owner" and series_rules.merged(db, target)
        _match(db, came[0], 77, 2011, 24)
        assert _facts(target) == (2003, None, None, None)
        series_merge.undo(db, merged["merge_id"])
        assert not series_rules.merged(db, target)


def test_a_merged_series_linked_to_a_volume_still_gets_that_volumes_text(libs):  # noqa: F811
    with session_scope() as db:
        target, own = _series(db, "Linked Hero", 2003, [1, 2], cv_volume_id=55)
        source, came = _series(db, "Linked Hero", 2011, [4, 5], cv_volume_id=77)
        series_merge.merge(db, source, target)
        _match(db, came[0], 77, 2011, 24, "The other volume.")
        assert _facts(target) == (2003, 55, None, None)
        _match(db, own[0], 55, 2002, 12, "Its own volume.")
        assert _facts(target) == (2003, 55, 12, "Its own volume.")


def test_a_renamed_series_gets_its_first_link_and_keeps_year_and_name(libs):  # noqa: F811
    with session_scope() as db:
        s, comics = _series(db, "My Hero", 2003, [1, 2, 3])
        series_rules.lock_name(s, series_rules.OWNER)
        _match(db, comics[1], 77, 2002, 12)
        assert _facts(s) == (2003, 77, 12, "About the volume.") and s.name == "My Hero"
        older = Comic(path="/none/My Hero 0.cbz", library_id=s.library_id, file_name="My Hero 000 (1999).cbz",
                      number="0", number_value=0.0, year=1999, format="issue", series_name="My Hero", series_id=s.id,
                      file_ext=".cbz", file_size=1, file_mtime=1.0, quick_hash="q")
        db.add(older)
        db.flush()
        assign_series(db, older, s.library, target=("series", s.id))
        assert older.series_id == s.id and s.year == 2003


def test_an_empty_year_is_still_filled_and_a_series_nobody_touched_follows_its_volume(libs):  # noqa: F811
    with session_scope() as db:
        s, comics = _series(db, "Yearless Hero", None, [1, 2])
        series_rules.lock_name(s, series_rules.OWNER)
        comics[0].year = None
        _match(db, comics[0], 77, 2002, 12)
        assert s.year == 2002
        free, comics = _series(db, "Free Hero", 2003, [1, 2])
        _match(db, comics[0], 78, 2002, 12)
        assert _facts(free) == (2002, 78, 12, "About the volume.")


def test_a_description_the_user_cleared_stays_empty(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.api.comics import _share_with_one_comic_series
    from app.api.library import SeriesEdit, edit_series
    from app.services import comicvine, isbn_lookup

    monkeypatch.setattr(comicvine, "cached_series_summary", lambda db, volume: "The volume's text.")
    with session_scope() as db:
        admin = User(username="clears", password_hash="x", is_admin=True)
        db.add(admin)
        for name, text, kept in (("Cleared Hero", "", None), ("Edited Hero", "Mine.", "Mine."),
                                 ("Untouched Hero", None, "The volume's text.")):
            s, comics = _series(db, name, 2003, [1])
            if text is not None:
                edit_series(s.id, SeriesEdit(description=text), db=db, user=admin)
            _match(db, comics[0], 90 + len(name), 2003, 12, "The volume's text.")
            assert s.cv_volume_id == 90 + len(name) and (s.description or None) == kept, name
            assign_series(db, comics[0], s.library)
            jobs._fill_series_descriptions(db, None)
            comics[0].summary = "The issue's text."
            _share_with_one_comic_series(db, comics[0])
            assert (s.description or None) == kept, name
            assert ("series_description" in isbn_lookup._wanted_magazine(comics[0], set())) is False
        db.rollback()
