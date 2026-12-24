"""A comic's description is its own: never the series text copied to every volume (a manga series in the
Dump: many volumes, one description), and manga volumes in Dump find their ComicVine issue."""
from app.db import session_scope
from app.services import comicvine
from app.services.comicvine import auto_match, metadata_from_issue, metadata_from_volume
from app.services.library import apply_cv
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

SERIES_TEXT = "<p>The Dragon Ball Super manga picks up the story of Goku.</p>"
VIZ = {"id": 101150, "name": "Dragon Ball Super", "start_year": "2017", "publisher": {"name": "Viz"},
       "count_of_issues": 23, "deck": "", "description": SERIES_TEXT}
CARLSEN = {"id": 134772, "name": "Dragon Ball Super", "start_year": "2017", "publisher": {"name": "Carlsen Verlag"},
           "count_of_issues": 24, "deck": "", "description": "<p>German translation.</p>"}


def issue(number: str, description: str = "") -> dict:
    return {"id": 9000 + int(number), "issue_number": number, "name": f"Volume {number}", "deck": "",
            "description": description, "volume": {"id": 101150, "name": "Dragon Ball Super"}}


class FakeCv:
    def __init__(self, volumes, issues=()):
        self.volumes, self.issues, self.lookups = volumes, {i["issue_number"]: i for i in issues}, []

    def search_volumes(self, query):
        return self.volumes

    def volume(self, volume_id):
        return next(v for v in self.volumes if v["id"] == volume_id)

    def find_issue(self, volume_id, number):
        self.lookups.append((volume_id, number))
        return self.issues.get(number)

    def issue(self, issue_id):
        return next(i for i in self.issues.values() if i["id"] == issue_id)


def test_issue_without_description_does_not_take_the_series_text():
    meta = metadata_from_issue(issue("3"), VIZ)
    assert meta.summary is None
    assert meta.volume_summary and "picks up the story" in meta.volume_summary  # still goes to the series page


def test_volume_only_match_leaves_the_comic_summary_empty():
    meta = metadata_from_volume(VIZ)
    assert meta.summary is None and "picks up the story" in meta.description  # "Collects ..." parsing keeps it


def test_manga_volume_in_dump_looks_up_its_issue():
    """Before the match a "v01" in the Dump root is a "tpb" (no publisher yet): a manga publisher's series
    lists the volumes as issues, so the issue is looked up instead of stopping at the series."""
    cv = FakeCv([VIZ], [issue("1", "<p>Having defeated Buu, Goku is bored.</p>")])
    meta = auto_match(cv, series="Dragon Ball Super", number="1", year=2017, publisher=None, fmt="tpb",
                      manga_publishers=frozenset({"viz"}))
    assert meta.status == "matched" and meta.summary.startswith("Having defeated Buu")


def test_tpb_of_a_comics_series_still_stops_at_the_series():
    cv = FakeCv([dict(VIZ, publisher={"name": "Image"})], [issue("1")])
    meta = auto_match(cv, series="Dragon Ball Super", number="1", year=2017, publisher=None, fmt="tpb",
                      manga_publishers=frozenset({"viz"}))
    assert meta.status == "volume" and cv.lookups == []


def test_later_volumes_stay_with_the_run_of_the_earlier_ones():
    """A later volume went to the German edition: the year window assumed monthly issues."""
    cv = FakeCv([VIZ, CARLSEN], [issue("12")])
    meta = auto_match(cv, series="Dragon Ball Super", number="12", year=2021, publisher=None, fmt="tpb",
                      manga_publishers=frozenset({"viz"}))
    assert meta.cv_volume_id == 101150
    cv = FakeCv([CARLSEN, VIZ], [issue("12")])  # ComicVine listing the German one first
    meta = auto_match(cv, series="Dragon Ball Super", number="12", year=2021, publisher=None, fmt="tpb",
                      manga_publishers=frozenset({"viz"}), prefer_volume=101150)
    assert meta.cv_volume_id == 101150


def test_rematch_replaces_the_copied_series_text(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Dragon Ball Super v02 (2017).cbz")
    copied = comicvine.short_description(None, SERIES_TEXT)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.summary = copied
        apply_cv(db, comic, metadata_from_issue(issue("2"), VIZ), comic.library, overwrite=False)
        assert comic.summary is None
        comic.summary = copied
        apply_cv(db, comic, metadata_from_issue(issue("2", "<p>The tournament continues.</p>"), VIZ),
                 comic.library, overwrite=False)
        assert comic.summary == "The tournament continues."
        comic.summary = "My own words."
        apply_cv(db, comic, metadata_from_issue(issue("2", "<p>Other.</p>"), VIZ), comic.library, overwrite=False)
        assert comic.summary == "My own words."
        db.delete(comic)  # a later test's volumes of the same series would follow it into the manga library
    path.unlink()


def test_a_series_already_in_the_library_pins_its_edition():
    """New volumes join the edition the series' first accepted comic was matched to: no search at all."""
    cv = FakeCv([CARLSEN, VIZ], [issue("12")])
    cv.search_volumes = lambda query: (_ for _ in ()).throw(AssertionError("no search when pinned"))
    meta = auto_match(cv, series="Dragon Ball Super", number="12", year=2021, publisher=None, fmt="manga",
                      manga_publishers=frozenset({"viz"}), pin_volume=101150)
    assert meta.cv_volume_id == 101150 and cv.lookups == [(101150, "12")]


def test_a_pinned_edition_with_another_name_falls_back_to_the_search():
    other = dict(VIZ, id=555, name="Naruto")
    cv = FakeCv([VIZ, other], [issue("3")])
    meta = auto_match(cv, series="Dragon Ball Super", number="3", year=2017, publisher=None, fmt="manga",
                      manga_publishers=frozenset({"viz"}), pin_volume=555)
    assert meta.cv_volume_id == 101150


def test_accepted_volume_comes_from_the_library_series(libs):  # noqa: F811
    from sqlalchemy import select

    from app.jobs import _accepted_volume
    from app.models import Library, Series

    with session_scope() as db:
        manga = db.scalar(select(Library).where(Library.kind == "manga"))
        if manga is None:
            manga = Library(name="Manga", path=str(libs / "Manga"), kind="manga", sort_order=1)
            db.add(manga)
            db.flush()
        db.add(Series(library_id=manga.id, key="pinnedseries", name="Pinned Series", cv_volume_id=4242))
        waiting = import_file(db, make_cbz(libs / "Dump" / "Pinned Series v05 (2020).cbz"))
        assert _accepted_volume(db, waiting) == 4242
        db.add(Series(library_id=manga.id, key="pinnedseries@2026", name="Pinned Series", cv_volume_id=4343))
        db.flush()
        assert _accepted_volume(db, waiting) is None  # two runs of the name: nothing is pinned
