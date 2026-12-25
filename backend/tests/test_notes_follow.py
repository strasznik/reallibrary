"""The user's own notes and the variant covers go along with whatever moves a series or an item: a rename, a merge, another
library, another folder template, and each of them taken back. An edit that moves nothing asks a few questions for all of
them together, however many there are (services/own_files.py, services/variants.py ``follow_all``)."""
from pathlib import Path

import pytest
from sqlalchemy import delete, event, select

from app import settings_store
from app.db import get_engine, session_scope
from app.main import app
from app.models import Comic, Library, OwnPlace, Series, SeriesMerge, VariantCover
from app.services import own_files, reorganize, variants
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def shelf(libs, tmp_path):  # noqa: F811
    """Two libraries. In the first: "Goalong One" (three issues) and "Goalong Two" (one) in folders of their own,
    "Goalong Left" and "Goalong Right" (one each) in one folder. Every series but "Goalong Two" has a note and a cover (of
    its first issue), every item a note."""
    names = {"Goalong One": ("One", 3), "Goalong Two": ("Two", 1), "Goalong Left": ("Mixed", 1),
             "Goalong Right": ("Mixed", 1)}
    client = _admin_client(app)
    with session_scope() as db:
        a = Library(name="Goalong A", path=str(tmp_path / "A"), kind="comic")
        b = Library(name="Goalong B", path=str(tmp_path / "B"), kind="comic")
        db.add_all([a, b])
        (tmp_path / "B").mkdir()
        db.flush()
        for name, (folder, count) in names.items():
            for n in range(1, count + 1):
                item = import_file(db, make_cbz(tmp_path / "A" / "Pub" / folder / f"{name} {n:03}.cbz"))
                item.publisher_name = "Pub"
                assert item.series_name == name
        db.flush()
        for item in db.scalars(select(Comic).where(Comic.library_id == a.id)):
            _write(db, "comic", item, f"item {item.file_name}")
        for series in db.scalars(select(Series).where(Series.library_id == a.id, Series.name != "Goalong Two")):
            _write(db, "series", series, f"series {series.name}")
            cover = variants.variant_folder(db, series) / f"{series.name}.jpg"
            cover.parent.mkdir(exist_ok=True)
            cover.write_bytes(series.name.encode())
            first = db.scalar(select(Comic.id).where(Comic.series_id == series.id).order_by(Comic.path))
            db.add(VariantCover(series_id=series.id, comic_id=first, path=str(cover), file_name=cover.name))
        ids = a.id, b.id
    yield client, ids
    client.__exit__(None, None, None)
    with session_scope() as db:
        series = select(Series.id).where(Series.library_id.in_(ids))
        db.execute(delete(VariantCover).where(VariantCover.series_id.in_(series)))
        db.execute(delete(OwnPlace).where(OwnPlace.path.startswith(str(tmp_path))))
        db.execute(delete(SeriesMerge).where(SeriesMerge.library_id.in_(ids)))
        for model in (Comic, Series):
            db.execute(delete(model).where(model.library_id.in_(ids)))
        db.execute(delete(Library).where(Library.id.in_(ids)))


def _write(db, kind: str, obj, text: str) -> None:
    own_files.settle(db, kind, obj)
    own_files.write_note(own_files.level(db, kind, obj), text, None)


def _found(ids) -> dict[str, tuple]:
    """{note or cover: (the entity it is found at, its folder)}, all of them where they belong."""
    found = {}
    with session_scope() as db:
        roots = [Path(db.get(Library, i).path) for i in ids]
        for row in db.scalars(select(OwnPlace)):
            if not any(root in Path(row.path).parents for root in roots):
                continue
            obj = own_files.entity(db, row.kind, row.entity_id)
            assert Path(row.path) == own_files.computed_root(db, row.kind, obj) and not row.pending_json, row.path
            text = own_files.read(own_files.level(db, row.kind, obj))["text"]
            found[text] = (own_files.title_of(row.kind, obj), next(
                str(Path(row.path).relative_to(root.parent)) for root in roots if root in Path(row.path).parents))
        for cover in db.scalars(select(VariantCover)):
            path = Path(cover.path)
            if (root := next((r for r in roots if r in path.parents), None)) is not None:
                series = db.get(Series, cover.series_id)
                assert path.parent == variants.variant_folder(db, series)
                found["cover " + path.read_text()] = (series.name, str(path.parent.relative_to(root.parent)))
        assert variants.follow_all(db) == 0 and own_files.follow_all(db) == 0
    return found


def _items(library_id: int, series: str) -> list[int]:
    with session_scope() as db:
        return list(db.scalars(select(Comic.id).join(Series, Series.id == Comic.series_id).where(
            Comic.library_id == library_id, Series.name == series).order_by(Comic.path)))


def _series(library_id: int, name: str) -> int:
    with session_scope() as db:
        return db.scalar(select(Series.id).where(Series.library_id == library_id, Series.name == name))


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _nothing_moved(client, item: int) -> None:
    """An ordinary edit of another item, which looks for what an earlier step left."""
    _ok(client.patch(f"/api/comics/{item}", json={"summary": "Goalong"}, headers=H))


def test_a_series_renamed_through_its_items_and_back(shelf):
    client, ids = shelf
    before = _found(ids)
    assert before["series Goalong Left"] == ("Goalong Left", "A/Pub/Mixed/My notes/Series - Goalong Left")
    left, right = _items(ids[0], "Goalong Left"), _items(ids[0], "Goalong Right")
    _ok(client.post("/api/comics/bulk", json={"comic_ids": left, "series_name": "Goalong Renamed"}, headers=H))
    after = _found(ids)
    assert after["series Goalong Left"] == ("Goalong Renamed", "A/Pub/Mixed/My notes/Series - Goalong Renamed")
    assert after["cover Goalong Left"] == ("Goalong Renamed", "A/Pub/Mixed/Variant covers")
    # joined to the only other series of the folder: that one is alone there now and its notes know it
    _ok(client.patch(f"/api/comics/{left[0]}", json={"series_name": "Goalong Right"}, headers=H))
    after = _found(ids)
    assert "series Goalong Left" in next(text for text in after if "series Goalong Right" in text)  # one note of both
    assert next(at for text, at in after.items() if "series Goalong Right" in text) == (
        "Goalong Right", "A/Pub/Mixed/My notes")
    _ok(client.patch(f"/api/comics/{left[0]}", json={"series_name": "Goalong Left"}, headers=H))
    after = _found(ids)
    assert next(at for text, at in after.items() if "series Goalong Right" in text) == (
        "Goalong Right", "A/Pub/Mixed/My notes/Series - Goalong Right")
    assert _items(ids[0], "Goalong Right") == right


def test_a_merge_and_its_undo(shelf):
    client, ids = shelf
    before = _found(ids)
    one, two = _series(ids[0], "Goalong One"), _series(ids[0], "Goalong Two")
    other = _items(ids[0], "Goalong Left")[0]
    merge = _ok(client.post("/api/series/merge", json={"target_id": two, "source_ids": [one]}, headers=H))
    _nothing_moved(client, other)
    after = _found(ids)
    assert after["series Goalong One"][0] == after["cover Goalong One"][0] == "Goalong Two"
    assert after["cover Goalong One"][1] == "A/Pub/One/Variant covers"
    _ok(client.post(f"/api/series-merges/{merge['merges'][0]['merge_id']}/undo", headers=H))
    _nothing_moved(client, other)
    after = _found(ids)
    assert after["cover Goalong One"] == before["cover Goalong One"]
    # (the note was moved with the merged series since: it stays there, as after every merge undone later)
    assert {text: at for text, at in after.items() if text != "series Goalong One"} == {
        text: at for text, at in before.items() if text != "series Goalong One"}


def test_another_library_and_back(shelf):
    client, ids = shelf
    before = _found(ids)
    items = _items(ids[0], "Goalong One")
    for item in items:
        _ok(client.patch(f"/api/comics/{item}", json={"library_id": ids[1]}, headers=H))
        _found(ids)
    after = _found(ids)
    for text in ("series Goalong One", "cover Goalong One", "item Goalong One 002.cbz"):
        assert before[text][1].startswith("A/Pub/One/") and after[text] == (before[text][0], "B" + before[text][1][1:])
    with session_scope() as db:
        assert all(db.get(Comic, i).library_id == ids[1] for i in items)
        assert not list((Path(db.get(Library, ids[0]).path) / "Pub" / "One").rglob("*.*"))
    for item in items:
        _ok(client.patch(f"/api/comics/{item}", json={"library_id": ids[0]}, headers=H))
    assert _found(ids) == before


def test_another_folder_template_and_back(shelf):
    _client, ids = shelf
    before = _found(ids)
    with session_scope() as db:
        kept = settings_store.get_setting(db, "folder_template")
    folders = {}
    try:
        for template in ("{publisher}/{series}", "{series}/{publisher}", "{publisher}/{series}"):
            with session_scope() as db:
                settings_store.set_setting(db, "folder_template", template)
                db.commit()
                assert reorganize.apply(db, ids[0])["failed"] == 0
            after = _found(ids)
            assert {text: at[0] for text, at in after.items()} == {text: at[0] for text, at in before.items()}
            folders.setdefault(template, []).append(after)
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "folder_template", kept)
    first, again = folders["{publisher}/{series}"]
    assert first == again and first["series Goalong Left"][1] == "A/Pub/Goalong Left/My notes"
    assert folders["{series}/{publisher}"][0]["cover Goalong Right"][1] == "A/Goalong Right/Pub/Variant covers"


def test_what_waits_goes_with_the_next_edit_and_one_series_name_too(shelf):
    """Written by something that did not take the notes along (a scan, a merge): any edit does."""
    client, ids = shelf
    other = _items(ids[0], "Goalong Two")[0]
    with session_scope() as db:
        db.scalar(select(Series).where(Series.library_id == ids[0], Series.name == "Goalong Left")).name = "Goalong Said"
        item = db.get(Comic, _items(ids[0], "Goalong One")[0])
        path = Path(item.path)
        path.rename(path.with_name("Goalong One 001 again.cbz"))
        item.path, item.file_name = str(path.with_name("Goalong One 001 again.cbz")), "Goalong One 001 again.cbz"
    _nothing_moved(client, other)
    after = _found(ids)
    assert after["series Goalong Left"] == ("Goalong Said", "A/Pub/Mixed/My notes/Series - Goalong Said")
    assert after["item Goalong One 001.cbz"][1] == "A/Pub/One/My notes/Goalong One 001 again"


def test_an_edit_that_moves_nothing_asks_the_same_whatever_the_number_of_notes(shelf, tmp_path):
    client, ids = shelf
    item = _items(ids[0], "Goalong One")[0]

    def asked() -> int:
        sent = []
        event.listen(get_engine(), "before_cursor_execute", heard := lambda _c, _cur, sql, *_a: sent.append(sql))
        try:
            _ok(client.patch(f"/api/comics/{item}", json={"summary": f"Goalong {len(sent)}"}, headers=H))
        finally:
            event.remove(get_engine(), "before_cursor_execute", heard)
        return len(sent)

    asked()
    few = asked()
    with session_scope() as db:
        for n in range(30):
            folder = tmp_path / "A" / "Pub" / f"More {n}"
            series = Series(library_id=ids[0], name=f"Goalong More {n}", key=f"goalong more {n}")
            db.add(series)
            db.flush()
            comic = Comic(library_id=ids[0], series_id=series.id, path=str(folder / "x.cbz"), file_name="x.cbz",
                          file_ext=".cbz", series_name=series.name)
            db.add(comic)
            db.flush()
            db.add_all([OwnPlace(kind="series", entity_id=series.id, path=str(folder / "My notes")),
                        OwnPlace(kind="comic", entity_id=comic.id, path=str(folder / "My notes" / "x")),
                        VariantCover(series_id=series.id, path=str(folder / "Variant covers" / "x.jpg"), file_name="x.jpg")])
    assert asked() == few
