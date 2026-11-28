"""Alternate covers ("Covers") and extras ("Attachments") of a comic or manga series folder in the
Dump (services/dump_extras.py): covers become the series' variant covers on accept (linked to their volume by the
file name), an attachment is proposed into the folder's series as a special, outside the numbering.
Series names start with "Z": their default tags sort after the names test_v0_37_tag_merge batches by position."""

import io
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, VariantCover
from app.services import dump_extras, organizer, run_check, variants
from tests.test_fast_accept import _clean_queues, _Ctx  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _manga(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga", sort_order=1)
        db.add(lib)
        db.flush()
    return lib


def _image(path: Path, fmt: str = "JPEG", color=(10, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (40, 64), color).save(buf, fmt, **({"comment": str(path).encode()} if fmt == "JPEG" else {}))
    path.write_bytes(buf.getvalue())
    return path


def _item(db, comic_id: int) -> OrganizeItem:
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic_id))


def _accept(*item_ids: int) -> _Ctx:
    ctx = _Ctx()
    with session_scope() as db:
        jobs._mark_queued(db, list(item_ids))  # what enqueue does: the handler moves accepted ("queued") items only
    jobs.HANDLERS["dump_apply"](ctx, {"item_ids": list(item_ids)})
    return ctx


@pytest.mark.parametrize("name, expected", [
    ("37v0.jpg", (0, None)),
    ("37v12.jpg", (12, None)),
    ("37v46dvd.png", (46, "dvd")),
    ("Zfanseries v07 cover.jpg", (7, "cover")),
    ("Vol. 3 - variant.webp", (3, "variant")),
    ("#5.jpg", (5, None)),
    ("012.jpg", (12, None)),
    ("cover.jpg", (None, None)),
    ("poster art.png", (None, None)),
])
def test_a_cover_name_says_its_volume(name, expected):
    assert dump_extras.cover_number(name) == expected


def _series_folder(libs: Path, name: str, *, vol_pages: int = 3, fan_pages: int = 3, first: str | None = None):
    """A manga series folder in the Dump: two volumes, Covers/ (4 images + a text file) and Attachments/ (a fanbook).
    ``first``: "fan" scans the fanbook first (as a real scan finds it: lower id)."""
    folder = libs / "Dump" / "Manga" / name
    v1 = make_cbz(folder / f"{name}, v01 [2004] [Viz].cbz", pages=vol_pages)
    v2 = make_cbz(folder / f"{name}, v02 [2005] [Viz].cbz", pages=vol_pages)
    fan = make_cbz(folder / "Attachments" / f"{name}, Zzyx Fanbook Ending [2019] [ZZGR].cbz", pages=fan_pages)
    covers = folder / "Covers"
    _image(covers / "37v0.jpg", color=(1, 2, 3))
    _image(covers / "37v1.jpg", color=(4, 5, 6))
    _image(covers / "37v2.jpg", color=(7, 8, 9))
    _image(covers / "37v2dvd.png", "PNG")
    (covers / "notes.txt").write_text("not a cover")
    order = (("fan", fan), ("v1", v1), ("v2", v2)) if first == "fan" else (("v1", v1), ("v2", v2), ("fan", fan))
    ids = {}
    with session_scope() as db:
        _manga(db, libs)
        for key, path in order:
            comic = import_file(db, path)
            organizer.ensure_full_hash(comic)
            ids[key] = comic.id
        db.flush()
        for cid in ids.values():
            organizer.propose(db, db.get(Comic, cid))
        db.flush()
        ids.update({f"item_{k}": _item(db, cid).id for k, cid in list(ids.items())})
    return folder, ids


@pytest.fixture
def fanseries(libs):  # noqa: F811
    return _series_folder(libs, "Zfanseries")


def test_an_attachment_joins_the_folder_series_as_a_special(fanseries):
    folder, ids = fanseries
    from app.api.manage import _item_dict

    with session_scope() as db:
        fan, v1 = db.get(Comic, ids["fan"]), db.get(Comic, ids["v1"])
        fan_item, v1_item = _item(db, fan.id), _item(db, v1.id)
        assert fan.special and dump_extras.is_attachment(fan) and not v1.special
        assert fan_item.series == v1_item.series == "Zfanseries"
        assert fan_item.title == "Zfanseries, Zzyx Fanbook Ending"
        assert fan_item.number is None and fan_item.format == fan.format  # its own format, not a volume's
        assert fan_item.library_id == v1_item.library_id
        assert Path(fan_item.dest_path).parent == Path(v1_item.dest_path).parent  # the series folder
        members = [(fan_item, fan), (v1_item, v1), (_item(db, ids["v2"]), db.get(Comic, ids["v2"]))]
        groups = organizer.dump_group_keys(db, members)
        assert len(set(groups.values())) == 1  # one frame
        kinds = {lib.id: lib.kind for lib in db.scalars(select(Library))}
        assert run_check.frame_info(members, kinds)["reasons"] == []  # no "unnumbered" / "titles" from the extra
        assert _item_dict(fan_item, fan, db)["attachment"] is True
        assert _item_dict(v1_item, v1, db)["attachment"] is False
        # every file of the folder knows the 4 images waiting in Covers (the text file is no cover)
        assert v1_item.covers == 4 and fan_item.covers == 4
        assert _item_dict(v1_item, v1, db)["covers"] == 4


def test_accept_moves_the_covers_and_links_them_to_their_volumes(fanseries):
    folder, ids = fanseries
    ctx = _accept(ids["item_v1"])
    assert ctx.failed == []
    assert not (folder / "Covers" / "37v1.jpg").exists()
    assert (folder / "Covers" / "notes.txt").exists()  # not an image: stays in the Dump
    with session_scope() as db:
        v1 = db.get(Comic, ids["v1"])
        assert not v1.library.is_dump
        rows = {v.file_name: v for v in db.scalars(select(VariantCover).where(VariantCover.series_id == v1.series_id))}
        assert set(rows) == {"37v0.jpg", "37v1.jpg", "37v2.jpg", "37v2dvd.png"}
        assert rows["37v1.jpg"].comic_id == v1.id
        assert rows["37v0.jpg"].comic_id is None  # no volume 0: a cover of the whole series
        assert rows["37v2.jpg"].comic_id is None and rows["37v2dvd.png"].comic_id is None  # v02 still in the Dump
        assert rows["37v2dvd.png"].label == "dvd" and rows["37v1.jpg"].label is None
        series = v1.series
        target = variants.variant_folder(db, series)
        assert target.parent == Path(v1.path).parent
        for v in rows.values():
            assert Path(v.path).parent == target and Path(v.path).is_file()
            assert v.width == 40 and v.height == 64
            assert variants.thumb_path(v).exists()

    ctx = _accept(ids["item_v2"], ids["item_fan"])
    assert ctx.failed == []
    with session_scope() as db:
        v2, fan = db.get(Comic, ids["v2"]), db.get(Comic, ids["fan"])
        rows = {v.file_name: v for v in db.scalars(select(VariantCover).where(VariantCover.series_id == v2.series_id))}
        assert rows["37v2.jpg"].comic_id == v2.id and rows["37v2dvd.png"].comic_id == v2.id  # linked on its accept
        assert len(rows) == 4  # nothing imported twice
        # the extra: in the same series and folder, a special without a number (no gap, no volume)
        assert fan.special and fan.series_id == v2.series_id and fan.number is None
        assert Path(fan.path).parent == Path(v2.path).parent
        assert not fan.library.is_dump
        series_id = v2.series_id
    # the series page: two volumes, the extra among the specials, no gap, the four covers
    from app.main import app
    from tests.test_duplicates_bulk import _client

    view = _client(app, "extras-dump-admin", admin=True).get(f"/api/series/{series_id}").json()
    assert sorted(c["number"] for c in view["comics"]) == ["1", "2"]
    assert [c["id"] for c in view["specials"]] == [ids["fan"]]
    assert view["missing"] == []
    assert len(view["variants"]) == 4
    assert not (folder / "Attachments").exists()  # emptied and removed
    assert folder.exists()  # notes.txt keeps the Covers folder (and so the series folder) in the Dump


def test_a_comic_frame_keeps_the_extra_in_its_run(libs):  # noqa: F811
    folder = libs / "Dump" / "Comics" / "Zruntest"
    paths = [make_cbz(folder / "Zruntest 001 (2012).cbz"), make_cbz(folder / "Zruntest 002 (2012).cbz"),
             make_cbz(folder / "attachments" / "Zruntest Sketchbook (2016).cbz")]
    with session_scope() as db:
        comics = [import_file(db, p) for p in paths]
        db.flush()
        items = [organizer.propose(db, c) for c in comics]
        db.flush()
        assert comics[2].special and items[2].series == items[0].series
        groups = organizer.dump_group_keys(db, list(zip(items, comics)))
        assert groups[comics[2].id] == groups[comics[0].id] == groups[comics[1].id]
        assert items[0].covers is None  # no Covers folder


def test_books_and_the_dump_root_are_left_alone(libs):  # noqa: F811
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
    root = Path(dump.path)
    assert dump_extras.attachment_series_folder(dump, root / "Books" / "Author" / "Attachments" / "maps.pdf") is None
    assert dump_extras.attachment_series_folder(dump, root / "Manga" / "Attachments" / "x.cbz") is None  # no series
    assert dump_extras.attachment_series_folder(dump, root / "Attachments" / "x.cbz") is None
    assert dump_extras.attachment_series_folder(dump, root / "Manga" / "S" / "ATTACHMENTS" / "x.cbz") == root / "Manga" / "S"
    assert dump_extras.series_folder(dump, root / "Manga" / "x.cbz") is None


def test_startup_re_proposes_unmarked_attachments(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Manga" / "Zoldtest" / "Attachments" / "Zoldtest Databook.cbz")
    with session_scope() as db:
        _manga(db, libs)
        comic = import_file(db, path)
        comic.special = False  # as an older version left it
        db.flush()
        cid = comic.id
    with session_scope() as db:
        assert cid in dump_extras.unmarked_attachments(db)
    asked = []
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: asked.append(ids))
    from app import main

    main._dump_attachments()
    assert asked and cid in asked[0]
    with session_scope() as db:
        organizer.propose(db, db.get(Comic, cid))
    with session_scope() as db:
        assert db.get(Comic, cid).special and cid not in dump_extras.unmarked_attachments(db)


def test_the_extra_accepted_first_or_alone_still_joins_its_volumes(libs):  # noqa: F811
    """The fanbook (a one-shot, scanned first) started the series alone and the volumes
    then made "name@x" (a series of specials only counted as "single issues only"). Accepted alone and first it
    takes the covers; the volumes accepted later join it and get their covers linked."""
    folder, ids = _series_folder(libs, "Zfirsttest", vol_pages=20, fan_pages=12, first="fan")
    with session_scope() as db:
        assert db.get(Comic, ids["fan"]).format not in ("manga", "tpb")  # not a volume
        assert db.get(Comic, ids["fan"]).publisher_name in (None, "")  # never the series folder's name
    assert _accept(ids["item_fan"]).failed == []
    with session_scope() as db:
        fan = db.get(Comic, ids["fan"])
        assert fan.special and len(variants.of_series(db, fan.series_id)) == 4
    assert _accept(ids["item_v1"], ids["item_v2"]).failed == []
    with session_scope() as db:
        fan, v1, v2 = (db.get(Comic, ids[k]) for k in ("fan", "v1", "v2"))
        assert v1.series_id == v2.series_id == fan.series_id
        linked = {v.file_name: v.comic_id for v in variants.of_series(db, fan.series_id)}
        assert linked == {"37v0.jpg": None, "37v1.jpg": v1.id, "37v2.jpg": v2.id, "37v2dvd.png": v2.id}


def test_a_frame_accept_files_the_extra_last_and_takes_the_folder_publisher(libs):  # noqa: F811
    folder, ids = _series_folder(libs, "Zpubtest", vol_pages=20, fan_pages=12, first="fan")
    with session_scope() as db:
        organizer.update_item(db, _item(db, ids["v1"]), {"publisher": "Viz Media"})  # the frame's publisher
        organizer.propose(db, db.get(Comic, ids["fan"]))
        assert _item(db, ids["fan"]).publisher == "Viz Media"
    seen = []
    real = organizer.apply_item
    monkey = pytest.MonkeyPatch()
    monkey.setattr(organizer, "apply_item", lambda db, item, **kw: (seen.append(item.comic_id), real(db, item, **kw)))
    try:
        assert _accept(ids["item_fan"], ids["item_v1"], ids["item_v2"]).failed == []
    finally:
        monkey.undo()
    assert seen[-1] == ids["fan"]  # the extra after the volumes
    with session_scope() as db:
        fan, v1 = db.get(Comic, ids["fan"]), db.get(Comic, ids["v1"])
        assert fan.series_id == v1.series_id and Path(fan.path).parent == Path(v1.path).parent
        assert "Viz Media" in fan.path


def test_the_scan_never_reads_attachments_as_a_series_folder(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Manga" / "Zhinttest" / "Attachments" / "Zhinttest Databook.cbz")
    with session_scope() as db:
        _manga(db, libs)
        comic = import_file(db, path)
        assert comic.publisher_name in (None, "") and comic.series_name != "Attachments"


# --- cover file names that say a volume -------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    ("20th Century Boys 05.jpg", (None, None)),
    ("20th Anniversary poster.jpg", (None, None)),
    ("100 Bullets cover.jpg", (None, None)),
    ("7 Seeds 03.jpg", (None, None)),
    ("2004.jpg", (None, None)),  # a year, not a volume
    ("12 dvd.jpg", (12, "dvd")),  # a number and a short label
    ("37v63.jpg", (63, None)),
    ("37v46dvd.png", (46, "dvd")),
])
def test_cover_names_starting_with_digits_are_not_volume_numbers(name, expected):
    assert dump_extras.cover_number(name) == expected


def _series_with(db, libs: Path, name: str, comics: list[tuple[str, float, str]]):
    """A manga series with comics (file name, number, format), imported from real files."""
    from app.models import Series

    lib = _manga(db, libs)
    series = Series(library_id=lib.id, key=name.lower(), name=name)
    db.add(series)
    db.flush()
    out = []
    for file_name, number, fmt in comics:
        comic = import_file(db, make_cbz(libs / "Manga" / name / file_name))
        comic.series_id, comic.number_value, comic.number, comic.format = series.id, number, str(int(number)), fmt
        comic.special = False
        out.append(comic)
    db.flush()
    return series, out


def test_only_covers_from_a_dump_covers_folder_are_linked_and_volume_names_prefer_volumes(libs):  # noqa: F811
    with session_scope() as db:
        series, (issue, tpb) = _series_with(db, libs, "Zcoverlink", [("Zcoverlink 020.cbz", 20, "issue"),
                                                                    ("Zcoverlink v20.cbz", 20, "tpb")])
        assert dump_extras._comic_of_number(db, series.id, 20, volume=True).id == tpb.id
        assert dump_extras._comic_of_number(db, series.id, 20, volume=False).id == issue.id
        folder = libs / "Manga" / "Zcoverlink" / "Variant covers"
        hand = VariantCover(series_id=series.id, path=str(_image(folder / "Zcoverlink v20.jpg")),
                            file_name="Zcoverlink v20.jpg", label=None)
        dumped = VariantCover(series_id=series.id, path=str(_image(folder / "37v20.jpg")), file_name="37v20.jpg",
                              origin="dump")
        db.add_all([hand, dumped])
        db.flush()
        tpb.number_value = 20.0
        dump_extras.link_covers(db, tpb)
        assert hand.comic_id is None  # added by hand before: stays a cover of the series
        assert dumped.comic_id == tpb.id
        db.rollback()


def test_covers_imported_by_0_72_are_marked_once_and_older_hand_added_ones_are_not(libs):  # noqa: F811
    from datetime import datetime

    with session_scope() as db:
        old = VariantCover(series_id=999001, path=str(libs / "Zmark" / "old.jpg"), file_name="old.jpg",
                           added_at=datetime(2026, 11, 1))
        new = VariantCover(series_id=999001, path=str(libs / "Zmark" / "37v3.jpg"), file_name="37v3.jpg",
                           added_at=datetime(2026, 11, 16, 12))
        db.add_all([old, new])
        db.commit()
        dump_extras.mark_dump_covers(db)
        db.refresh(old)
        db.refresh(new)
        assert (old.origin, new.origin) == (None, "dump")
        db.delete(old)
        db.delete(new)
        db.commit()
