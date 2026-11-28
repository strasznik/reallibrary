"""A series the user pinned (renamed) keeps its comics against automatic paths, but the user's own edit of a
comic's series name (single or bulk) moves the comic out of it. Made-up names: "Raven Modern Saga" TPBs, where
v04 sits alone in a pinned series that was renamed to the main series' name but kept its own key."""

from sqlalchemy import select

from app.api.comics import BulkEdit, ComicEdit, bulk_edit, edit_comic
from app.api.library import SeriesEdit, edit_series
from app.db import session_scope
from app.models import Comic, Series, User
from app.services.filename_parser import series_key
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _setup(db, libs, folder: str, pin_name: str | None = None):  # noqa: F811
    """Main series with v01 and v02 (TPBs), and v04 in its own series "<MAIN>: Agent Raven", pinned by the user
    under `pin_name` (default: MAIN). Each test has its own folder and names (one shared library).
    Returns (main series, pinned series, v04)."""
    pin_name = pin_name or main_name(folder)
    MAIN = main_name(folder)
    base = libs / "Comics" / folder
    main = []
    for n, year in (("1", 2024), ("2", 2025)):
        c = import_file(db, make_cbz(base / f"{MAIN} v0{n} ({year}).cbz"))
        c.series_name, c.number, c.number_value, c.year, c.format = MAIN, n, float(n), year, "tpb"
        main.append(c)
    agent = import_file(db, make_cbz(base / f"{MAIN} - Agent Raven v04 (2023).cbz"))
    agent.series_name, agent.number, agent.number_value, agent.year, agent.format = (
        f"{MAIN}: Agent Raven", "4", 4.0, 2023, "tpb")
    db.flush()
    for c in (*main, agent):
        assign_series(db, c, c.library)
    db.commit()
    main_series = db.get(Series, main[0].series_id)
    assert main[1].series_id == main_series.id and agent.series_id != main_series.id
    edit_series(agent.series_id, SeriesEdit(name=pin_name), db, db.scalar(select(User)))
    pinned = db.get(Series, agent.series_id)
    assert pinned.name_locked and pinned.name == pin_name and pinned.key == series_key(f"{MAIN}: Agent Raven")
    return main_series, pinned, agent


def main_name(folder: str) -> str:
    return f"Raven {folder} Modern Saga"


def test_single_edit_moves_out_of_pinned_series_and_removes_it(libs):  # noqa: F811
    with session_scope() as db:
        main, pinned, agent = _setup(db, libs, "PinSingle")
        pinned_id = pinned.id
        # same display name as the pinned series, but the key of the main series: the user means the main one
        edit_comic(agent.id, ComicEdit(series_name=main_name("PinSingle")), db, db.scalar(select(User)))
        db.refresh(agent)
        assert agent.series_id == main.id
        assert db.get(Series, pinned_id) is None  # empty now, removed as after any edit


def test_bulk_edit_moves_out_of_pinned_series(libs):  # noqa: F811
    with session_scope() as db:
        main, pinned, agent = _setup(db, libs, "PinBulk")
        pinned_id = pinned.id
        out = bulk_edit(BulkEdit(comic_ids=[agent.id], series_name=main_name("PinBulk")), db, db.scalar(select(User)))
        assert out == {"updated": 1}
        db.refresh(agent)
        assert agent.series_id == main.id and db.get(Series, pinned_id) is None


def test_automatic_assignment_keeps_the_pin(libs):  # noqa: F811
    with session_scope() as db:
        _main, pinned, agent = _setup(db, libs, "PinAuto")
        agent.series_name = main_name("PinAuto")  # what ComicVine, a rescan or the AI could set
        assign_series(db, agent, agent.library)
        assert agent.series_id == pinned.id


def test_editing_to_the_pinned_series_name_is_a_no_op(libs):  # noqa: F811
    with session_scope() as db:
        _main, pinned, agent = _setup(db, libs, "PinSame", pin_name="Agent Raven Special Same")
        user = db.scalar(select(User))
        # the pinned series' own display name (its key differs: it was renamed)
        edit_comic(agent.id, ComicEdit(series_name="Agent Raven Special Same"), db, user)
        db.refresh(agent)
        assert agent.series_id == pinned.id and db.get(Series, pinned.id).name == "Agent Raven Special Same"
        # the name its key came from
        edit_comic(agent.id, ComicEdit(series_name=f"{main_name('PinSame')}: Agent Raven"), db, user)
        db.refresh(agent)
        assert agent.series_id == pinned.id


def test_edit_to_a_new_name_starts_a_new_series(libs):  # noqa: F811
    with session_scope() as db:
        main, pinned, agent = _setup(db, libs, "PinNew", pin_name="Agent Raven Special New")
        pinned_key = pinned.key
        edit_comic(agent.id, ComicEdit(series_name="Raven Brand New Line"), db, db.scalar(select(User)))
        db.refresh(agent)
        new = db.get(Series, agent.series_id)
        assert new.id != main.id and new.name == "Raven Brand New Line" and new.key == "ravenbrandnewline"
        # the pinned series is gone (SQLite may hand its id to the new series, so look it up by key)
        assert db.scalar(select(Series).where(Series.key == pinned_key)) is None


def test_edit_to_a_renamed_series_display_name_lands_in_it(libs):  # noqa: F811
    """A comic outside any pinned series, edited to the shown name of a renamed series (its key differs)."""
    with session_scope() as db:
        _main, pinned, _agent = _setup(db, libs, "PinTarget", pin_name="Agent Raven Special Target")
        other = import_file(db, make_cbz(libs / "Comics" / "PinTarget" / "Loose Raven 001.cbz"))
        db.commit()
        assert other.series_id != pinned.id
        edit_comic(other.id, ComicEdit(series_name="Agent Raven Special Target"), db, db.scalar(select(User)))
        db.refresh(other)
        assert other.series_id == pinned.id
        assert db.scalar(select(Comic.id).where(Comic.series_id == pinned.id, Comic.id != other.id)) is not None
