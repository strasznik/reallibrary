"""What the Titles view keeps of a library (services/title_groups.py): the answer after a change is the one made from
nothing, only what changed is worked out again, and the page of one series does not read the files of the others."""
import json

import pytest
from sqlalchemy import delete, event, select

from app import install_language, library_access
from app.db import get_engine, session_scope
from app.models import Comic, Library, LibraryGrant, Publisher, Series, User
from app.services import title_groups, universe_tags
from tests.test_library_operations import accounts  # noqa: F401 (fixture)


@pytest.fixture
def lib(tmp_path):
    """A comic library of eight series: two decided by their names, six by their files too."""
    with session_scope() as db:
        library = Library(name="Kept titles", path=str(tmp_path / "Kept"), kind="comic")
        db.add(library)
        db.flush()
        for n, (name, title, collected) in enumerate((
                ("Batman: Kept First", None, None), ("Superman/Batman Kept", None, None),
                ("Keptgold Wars", None, None), ("Keptgold Wars Prelude", None, None),
                ("Keptnight", "Batman and the case", None),
                ("Keptlist", None, [{"title": "Superman", "start": "1", "end": "6"}]),
                ("Keptpress: One", None, None),
                ("Keptother", None, [{"title": "Keptgold Wars", "start": "1", "end": "4"}]))):
            series = Series(library_id=library.id, name=name, key=f"kept {n}")
            db.add(series)
            db.flush()
            db.add(Comic(path=f"/none/kept {n}.cbz", library_id=library.id, series_id=series.id, file_name=f"{n}.cbz",
                         file_ext=".cbz", series_name=name, title=title, collected_json=json.dumps(collected or [])))
        lib_id = library.id
    yield lib_id
    with session_scope() as db:
        db.execute(delete(Comic).where(Comic.library_id == lib_id))
        db.execute(delete(Series).where(Series.library_id == lib_id))
        db.execute(delete(Library).where(Library.id == lib_id))
        db.execute(delete(Publisher).where(Publisher.name == "Keptpress"))
    title_groups._kept.pop(lib_id, None)


def _named(db, lib_id: int) -> dict[str, list[str]]:
    groups = title_groups.of_library(db, lib_id)
    return {s.name: [name for _, name in groups[s.id]]
            for s in db.scalars(select(Series).where(Series.library_id == lib_id))}


@pytest.fixture
def worked_out(monkeypatch):
    """[names read, series whose files were read into groups]"""
    counts = [0, 0]
    for at, function in enumerate(("_name", "_tell")):
        def counted(*args, _at=at, _real=getattr(title_groups, function)):
            counts[_at] += 1
            return _real(*args)
        monkeypatch.setattr(title_groups, function, counted)
    return counts


def test_after_every_change_the_groups_are_the_ones_made_from_nothing(lib):
    def series(db, name):
        return db.scalar(select(Series).where(Series.library_id == lib, Series.name == name))

    def item(db, name):
        return db.scalar(select(Comic).where(Comic.series_id == series(db, name).id))

    def set_to(find, of, **values):
        def change(db):
            found = find(db, of)
            for field, value in values.items():
                setattr(found, field, value)
        return change

    changes = {
        "a rename": set_to(series, "Keptnight", name="Keptgold Wars Aftermath"),
        "the parent title is gone": set_to(series, "Keptgold Wars", name="Keptsilver"),
        "the user's choice": set_to(series, "Keptother", title_group="Keptmine"),
        "the choice taken back": set_to(series, "Keptother", title_group=None),
        "a title": set_to(item, "Keptother", title="Superman and the kept"),
        "a list": set_to(item, "Keptlist", collected_json=json.dumps([{"title": "Batman", "start": "1", "end": "9"}])),
        "to the trash": set_to(item, "Keptlist", trashed=True),
        "a publisher": lambda db: db.add(Publisher(name="Keptpress")),
        "a new series": lambda db: db.add(Series(library_id=lib, name="Keptsilver Dawn", key="kept new")),
        "a series less": lambda db: db.delete(series(db, "Superman/Batman Kept")),
    }
    seen = []
    with session_scope() as db:
        seen.append(_named(db, lib))
    for what, change in changes.items():
        with session_scope() as db:
            change(db)
        with session_scope() as db:
            after = _named(db, lib)
            kept = title_groups._kept.pop(lib)
            assert _named(db, lib) == after, what
            title_groups._kept[lib] = kept
            for s in db.scalars(select(Series).where(Series.library_id == lib)):
                assert [name for _, name in title_groups.of_series(db, s)] == after[s.name], (what, s.name)
        assert after != seen[-1], what
        seen.append(after)
    first, last = seen[0], seen[-1]
    assert first["Keptgold Wars Prelude"] == ["Keptgold Wars"] and last["Keptgold Wars Prelude"] == ["Keptgold Wars Prelude"]
    assert first["Keptother"] == ["Keptother", "Keptgold Wars"] and last["Keptother"] == ["Keptother", "Superman"]
    assert first["Keptpress: One"] == ["Keptpress"] and last["Keptpress: One"] == ["Keptpress: One"]
    assert first["Keptnight"] == ["Keptnight", "Batman"] and last["Keptlist"] == ["Keptlist"]


def test_only_what_changed_is_worked_out_again(lib, worked_out):
    with session_scope() as db:
        _named(db, lib)
        assert worked_out == [8, 6]
        _named(db, lib)
        assert worked_out == [8, 6]
        db.scalar(select(Comic).where(Comic.library_id == lib, Comic.series_name == "Keptnight")).title = "Superman"
        db.commit()
        assert _named(db, lib)["Keptnight"] == ["Keptnight", "Superman"]
        assert worked_out == [8, 7]
        db.scalar(select(Series).where(Series.library_id == lib, Series.name == "Keptother")).name = "Keptelse"
        db.commit()
        assert _named(db, lib)["Keptelse"] == ["Keptelse", "Keptgold Wars"]
        assert worked_out == [9, 7]


def test_the_page_of_a_series_reads_its_own_files_only(lib, worked_out):
    with session_scope() as db:
        night = db.scalar(select(Series).where(Series.library_id == lib, Series.name == "Keptnight"))
        by_name = db.scalar(select(Series).where(Series.library_id == lib, Series.name == "Batman: Kept First"))
        read = []
        event.listen(get_engine(), "before_cursor_execute",
                     heard := lambda _c, _cur, sql, values, *_a: read.append(values) if "FROM comics" in sql else None)
        try:
            assert [name for _, name in title_groups.of_series(db, night)] == ["Keptnight", "Batman"]
            assert [name for _, name in title_groups.of_series(db, by_name)] == ["Batman"]
        finally:
            event.remove(get_engine(), "before_cursor_execute", heard)
        assert read == [(night.id,)] and worked_out[1] == 1


def test_another_list_of_universes_or_another_language_ends_what_is_kept(lib, monkeypatch):
    with session_scope() as db:
        assert _named(db, lib)["Keptnight"] == ["Keptnight", "Batman"]
        monkeypatch.setattr(universe_tags, "entries", lambda: (universe_tags.Universe("Keptnight", "Keptnoc", (), ()),))
        universe_tags.invalidate()
        try:
            assert _named(db, lib)["Keptnight"] == ["Keptnight"]
            assert _named(db, lib)["Batman: Kept First"] == ["Batman"]  # a title now, no universe
            language = install_language.current()
            install_language.set_current("pl")
            try:
                assert _named(db, lib)["Keptnight"] == ["Keptnoc"]
            finally:
                install_language.set_current(language)
        finally:
            monkeypatch.undo()
            universe_tags.invalidate()
        assert _named(db, lib)["Keptnight"] == ["Keptnight", "Batman"]


def test_what_is_kept_is_not_for_a_user_without_the_library(lib, accounts):  # noqa: F811
    _admin, uid, *_rest = accounts
    with session_scope() as db:
        db.add(Publisher(name="Keptpress"))
        db.flush()
        everything = _named(db, lib)
        series = db.scalar(select(Series).where(Series.library_id == lib))
        db.commit()
        db.expunge(series)
        db.get(User, uid).limited_libraries = True
        db.commit()
        library_access.bind_user(db, db.get(User, uid))
        assert title_groups.of_library(db, lib) == {} and title_groups.of_series(db, series) == []
        db.add(LibraryGrant(user_id=uid, library_id=lib))
        db.commit()
        library_access.bind_user(db, db.get(User, uid))
        assert db.scalar(select(Publisher).where(Publisher.name == "Keptpress")) is None
        assert _named(db, lib) == everything  # the same groups for everybody, a publisher they see nothing of included
