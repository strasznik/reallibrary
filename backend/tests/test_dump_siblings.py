"""Volumes of one series waiting in Dump settle together: the user's edit of one volume carries over to the
others, a series already in a library decides for new volumes, one manga signal makes the series manga."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Library, OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _manga(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga", sort_order=1)
        db.add(lib)
        db.flush()
    return lib


def _item(db, comic) -> OrganizeItem:
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))


def test_an_edit_carries_over_to_the_other_volumes(libs):  # noqa: F811
    dump = libs / "Dump"
    paths = [make_cbz(dump / f"Dragon Ball Super v{n:02d} (2015).cbz") for n in (1, 2, 3)]
    with session_scope() as db:
        manga = _manga(db, libs)
        comics = [import_file(db, p) for p in paths]
        items = [organizer.propose(db, c) for c in comics]
        assert len({it.library_id for it in items}) == 1 and items[0].library_id != manga.id
        assert [it.number for it in items] == ["1", "2", "3"]

        organizer.update_item(db, items[0], {"library_id": manga.id})  # v01 -> Manga
        for it, c in zip(items, comics):
            assert it.library_id == manga.id and it.format == "manga" and c.reading_direction == "rtl"  # "v01": a volume
        assert [it.number for it in items] == ["1", "2", "3"]  # the volume's own
        assert "library_id" not in (it.edited_json for it in items[1:])  # followers are not "edited"

        organizer.update_item(db, items[1], {"format": "omnibus"})  # v02: its own choice
        organizer.update_item(db, items[0], {"format": "manga", "publisher": "Shueisha"})
        assert items[2].format == "manga" and items[2].publisher == "Shueisha"
        assert items[1].format == "omnibus" and items[1].publisher == "Shueisha"  # own edit kept, the rest follows

        re = organizer.propose(db, comics[2])  # re-analysis keeps what the edited volume decided
        assert re.library_id == manga.id and re.format == "manga" and re.publisher == "Shueisha"


def test_a_series_in_the_library_decides_for_new_volumes(libs):  # noqa: F811
    with session_scope() as db:
        manga = _manga(db, libs)
        first = make_cbz(Path(manga.path) / "Kingdom" / "Kingdom v01 (2013).cbz")
        in_lib = import_file(db, first)
        assert in_lib.library_id == manga.id and in_lib.series is not None
        waiting = import_file(db, make_cbz(libs / "Dump" / "Kingdom v02 (2013).cbz"))
        item = organizer.propose(db, waiting)
        assert item.library_id == manga.id and item.series == in_lib.series.name
        assert item.format == in_lib.format and waiting.reading_direction == "rtl"
        assert item.number == "2"


def test_one_manga_signal_makes_the_series_manga(libs):  # noqa: F811
    with session_scope() as db:
        manga = _manga(db, libs)
        hinted = import_file(db, make_cbz(libs / "Dump" / "Manga" / "Berserk v01 (1990).cbz"))  # Dump/Manga hint
        plain = import_file(db, make_cbz(libs / "Dump" / "Berserk v02 (1990).cbz"))
        first = organizer.propose(db, hinted)
        assert first.library_id == manga.id
        second = organizer.propose(db, plain)
        assert second.library_id == manga.id and second.format == first.format
        assert plain.reading_direction == "rtl"


def test_group_key_and_editing_alone(libs):  # noqa: F811
    dump = libs / "Dump"
    a = import_file  # noqa: F841 - fixture import kept explicit
    with session_scope() as db:
        _manga(db, libs)
        v1 = import_file(db, make_cbz(dump / "Grouped v01 (2015).cbz"))
        v2 = import_file(db, make_cbz(dump / "Grouped v02 (2016).cbz"))
        other = import_file(db, make_cbz(dump / "Grouped Special.cbz"))
        assert organizer.group_key(v1) == organizer.group_key(v2) != organizer.group_key(other)
        i1, i2 = organizer.propose(db, v1), organizer.propose(db, v2)
        organizer.update_item(db, i1, {"publisher": "Alone Press"}, propagate=False)
        assert i1.publisher == "Alone Press" and i2.publisher != "Alone Press"


def test_next_volume_joins_the_existing_series_and_its_folder(libs):  # noqa: F811
    """A library series holds v21, its v22 lands in Dump: same library, name, publisher,
    format and folder, and its ComicVine match is pinned to the series' edition."""
    from app.jobs import _accepted_volume
    from app.models import Series

    with session_scope() as db:
        manga = _manga(db, libs)
        first = make_cbz(Path(manga.path) / "Viz" / "Next Volume Saga" / "Next Volume Saga v21 (2024).cbz")
        in_lib = import_file(db, first)
        in_lib.publisher_name, in_lib.cv_volume_id, in_lib.format = "Viz", 101150, "manga"
        from app.services.library import assign_series

        assign_series(db, in_lib, manga)
        db.flush()
        series = db.get(Series, in_lib.series_id)
        assert series.cv_volume_id == 101150

        waiting = import_file(db, make_cbz(libs / "Dump" / "Next Volume Saga v22 (2025).cbz"))
        assert _accepted_volume(db, waiting) == 101150  # the ComicVine match joins the Viz edition
        item = organizer.propose(db, waiting)
        assert (item.library_id, item.series, item.publisher, item.format) == (manga.id, series.name, "Viz", "manga")
        assert item.number == "22" and waiting.reading_direction == "rtl"
        assert "/Viz/Next Volume Saga/" in item.dest_path.replace("\\", "/")
