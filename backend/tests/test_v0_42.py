"""0.42: a collected edition matched to a one-book ComicVine series keeps its own volume number (an Epic Collection
volume must not become "#1" of its year and split the series), "Merge series", and the incremental Dump regroup."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series
from app.services.comicvine import CvMetadata, metadata_from_issue
from app.services.filename_parser import parse_filename
from app.services.library import apply_cv, assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MK05 = "Night Courier Epic Collection 05 - The Trial Of Max Corder 001 (2024) (digital) (Zqgroup-Empire).cbz"


def _one_book_issue(issue_id: int, volume_id: int, name: str, year: int, title: str) -> CvMetadata:
    """ComicVine's answer for the only issue of a one-book series (the shape of a real payload)."""
    issue = {"id": issue_id, "issue_number": "1", "name": title, "cover_date": f"{year}-03-01",
             "site_detail_url": f"https://comicvine.gamespot.com/x/4000-{issue_id}/",
             "volume": {"id": volume_id, "name": name}, "deck": f"{title}: Max Corder on trial.",
             "person_credits": [{"name": "A Writer", "role": "writer"}]}
    volume = {"id": volume_id, "name": name, "start_year": str(year), "count_of_issues": 1,
              "publisher": {"name": "Marvel"}, "deck": "A one-book series."}
    return metadata_from_issue(issue, volume)


def _tpb(db, libs, name: str) -> Comic:  # noqa: F811
    comic = import_file(db, make_cbz(libs / "Comics" / "Night Courier Epic Collection" / name))
    comic.format = "tpb"
    assign_series(db, comic, comic.library)
    db.flush()
    return comic


def test_epic_collection_file_name_says_volume_5():
    parsed = parse_filename(MK05)
    assert parsed.series == "Night Courier Epic Collection" and parsed.number == "5" and parsed.year == 2024


def test_one_book_comicvine_series_keeps_the_volume_number(libs):  # noqa: F811
    with session_scope() as db:
        v01 = _tpb(db, libs, "Night Courier Epic Collection v01 - First Shift (2014) (Digital).cbz")
        v05 = _tpb(db, libs, MK05)
        assert v05.number == "5" and v01.series_id == v05.series_id
        # the user's own pick in the match dialog applies in full (overwrite=True): still no "#1", no rename
        apply_cv(db, v01, _one_book_issue(1001, 55333, "Night Courier Epic Collection: First Shift", 2014,
                                          "First Shift"), v01.library, overwrite=True)
        apply_cv(db, v05, _one_book_issue(1050451, 500345, "Night Courier Epic Collection: The Trial of Max Corder",
                                          2024, "The Trial of Max Corder"), v05.library, overwrite=True)
        db.flush()
        assert v05.number == "5" and v05.number_value == 5
        assert v05.series_name == "Night Courier Epic Collection"
        assert v05.title == "The Trial of Max Corder" and v05.year == 2024 and v05.month == 3
        assert json.loads(v05.creators_json)["writer"] == ["A Writer"]
        assert v05.cv_issue_id == 1050451 and v05.cv_volume_id == 500345  # the book's own ComicVine link
        assert v05.volume is None  # never the year
        assert v01.number == "1"
        series = db.get(Series, v05.series_id)
        assert v01.series_id == v05.series_id  # one series, no "@2014" run
        assert series.key == "nightcourierepiccollection"
        # the series is not linked to a one-book ComicVine series (its start year / count are the book's)
        assert series.cv_volume_id is None and series.cv_issue_count is None and series.year == 2014
        # a third volume joins the same series
        v04 = _tpb(db, libs, "Night Courier Epic Collection v04 - Last Shift (2022) (Digital).cbz")
        assert v04.series_id == series.id


def test_rematch_brings_the_own_number_back(libs):  # noqa: F811
    """An older version stored ComicVine's "1": the next match puts the file name's 5 back (not when locked)."""
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Rematch Epic Collection" /
                                         "Rematch Epic Collection 05 - Trial 001 (2024) (digital).cbz"))
        comic.format, comic.number, comic.number_value = "tpb", "1", 1.0
        meta = _one_book_issue(2001, 2002, "Rematch Epic Collection: Trial", 2024, "Trial")
        apply_cv(db, comic, meta, comic.library, overwrite=False)
        assert comic.number == "5"
        comic.number, comic.number_value, comic.locked_fields_json = "1", 1.0, json.dumps(["number"])
        apply_cv(db, comic, meta, comic.library, overwrite=True)
        assert comic.number == "1"  # the user typed it: kept


def test_series_of_many_books_still_gives_its_number_and_link(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Longline" / "Longline v05 (2016) (Digital).cbz"))
        comic.format = "tpb"
        issue = {"id": 3005, "issue_number": "5", "name": "Five", "cover_date": "2016-01-01",
                 "volume": {"id": 3000, "name": "Longline"}}
        meta = metadata_from_issue(issue, {"id": 3000, "name": "Longline", "start_year": "2012",
                                           "count_of_issues": 9})
        apply_cv(db, comic, meta, comic.library, overwrite=True)
        db.flush()
        series = db.get(Series, comic.series_id)
        assert comic.number == "5" and series.cv_volume_id == 3000 and series.year == 2012
        # a TPB "Vol. 3" matched to "#1" of a multi-book series: the file name's 3 stays, no series link
        other = import_file(db, make_cbz(libs / "Comics" / "Shortline" / "Shortline v03 (2016) (Digital).cbz"))
        other.format = "tpb"
        meta = metadata_from_issue({"id": 4001, "issue_number": "1", "volume": {"id": 4000, "name": "Shortline"}},
                                   {"id": 4000, "name": "Shortline", "start_year": "2016", "count_of_issues": 4})
        apply_cv(db, other, meta, other.library, overwrite=True)
        db.flush()
        assert other.number == "3" and db.get(Series, other.series_id).cv_volume_id is None


def test_single_issue_of_a_one_issue_series_is_unchanged(libs):  # noqa: F811
    """Not a collected edition: ComicVine's number and series link are used as before (and it becomes a one-shot)."""
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Oneshotty" / "Oneshotty 001 (2019).cbz"))
        assert comic.format == "issue"
        meta = metadata_from_issue({"id": 5001, "issue_number": "1", "volume": {"id": 5000, "name": "Oneshotty"}},
                                   {"id": 5000, "name": "Oneshotty", "start_year": "2019", "count_of_issues": 1})
        apply_cv(db, comic, meta, comic.library, overwrite=True)
        db.flush()
        assert comic.number == "1" and comic.format == "one_shot"
        assert db.get(Series, comic.series_id).cv_volume_id == 5000


def test_pin_to_a_one_book_series_is_not_used_for_another_volume():
    from app.services import comicvine

    one_book = {"id": 500345, "name": "Night Courier Epic Collection", "start_year": "2024", "count_of_issues": 1}

    class FakeCv:
        searched = False

        def volume(self, vol_id):
            return one_book

        def search_volumes(self, series):
            FakeCv.searched = True
            return []

        def find_issue(self, vol_id, number):
            raise AssertionError("the one-book series must not be asked for issue #9")

    meta = comicvine.auto_match(FakeCv(), series="Night Courier Epic Collection", number="9", year=2027,
                                publisher="Marvel", fmt="tpb", pin_volume=500345)
    assert meta is None and FakeCv.searched
    assert comicvine._one_book_of_other_number(one_book, fmt="tpb", number="1") is False
    assert comicvine._one_book_of_other_number(one_book, fmt="issue", number="9") is False


# --- Fix 2: "Merge series" ------------------------------------------------------------------------------------

def _split_lunar(db, libs):  # noqa: F811
    """A series split in two by a wrong match, as a wrong match leaves it: "X" (2024, a one-book ComicVine series) and
    "X@2014" (v01-v03). Made-up name."""
    from app.models import Library, ReadProgress, User, VariantCover

    comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
    plain = Series(library_id=comics_lib.id, key="lunarknightepiccollection", name="Lunar Knight Epic Collection",
                   year=2024, cv_volume_id=9500345)
    old = Series(library_id=comics_lib.id, key="lunarknightepiccollection@2014", name="Lunar Knight Epic Collection",
                 year=2014, cv_volume_id=955333, cv_issue_count=1)
    db.add_all([plain, old])
    db.flush()
    folder = libs / "Comics" / "Lunar Knight Epic Collection"
    made = {}
    for n, year, series in ((1, 2014, old), (2, 2015, old), (3, 2018, old), (5, 2024, plain), (6, 2025, plain)):
        c = import_file(db, make_cbz(folder / f"Lunar Knight Epic Collection v{n:02d} ({year}) (Digital).cbz"))
        c.format, c.series_id = "tpb", series.id
        made[n] = c
    special = import_file(db, make_cbz(folder / "Lunar Knight Epic Collection Annual (2016).cbz"))
    special.special, special.series_id = True, old.id
    made["special"] = special
    made[3].trashed = made[3].missing = True  # in the trash: still moves (a restore brings it back here)
    db.add(VariantCover(series_id=old.id, path=str(folder / "Variant covers" / "lunar-variant.jpg"), file_name="lunar-variant.jpg"))
    user = db.scalar(select(User))
    db.add(ReadProgress(user_id=user.id, comic_id=made[1].id, page=2, completed=True))
    db.flush()
    return plain, old, made


def test_merge_series_moves_everything_and_undo_brings_it_back(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app
    from app.models import ReadProgress, SeriesMerge, VariantCover
    from app.services import home_cache, sidecar
    from tests.test_delete_tag import H, _client

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(sorted(ids)))
    with session_scope() as db:
        plain, old, made = _split_lunar(db, libs)
        plain_id, old_id = plain.id, old.id
        moved_ids = sorted(c.id for c in made.values() if c.series_id == old.id)
        paths = {k: c.path for k, c in made.items()}
    admin = _client(app, "series-merge-admin", admin=True)
    guest = _client(app, "series-merge-guest", admin=False)
    try:
        assert guest.post(f"/api/series/{old_id}/merge", json={"target_id": plain_id}, headers=H).status_code == 403
        targets = admin.get(f"/api/series/{old_id}/merge-targets", headers=H).json()
        assert targets[0]["id"] == plain_id and targets[0]["same_name"]  # the other run of the name first
        found = admin.get(f"/api/series/{old_id}/merge-targets?q=Lunar", headers=H).json()
        assert found[0]["id"] == plain_id and all("Lunar" in t["name"] for t in found)
        version = home_cache.version()
        res = admin.post(f"/api/series/{old_id}/merge", json={"target_id": plain_id}, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["moved"] == len(moved_ids) == 4 and out["target_id"] == plain_id
        assert home_cache.version() > version  # the Home page is built again
        assert queued[-1] == moved_ids
        with session_scope() as db:
            assert db.get(Series, old_id) is None  # the empty source is gone
            target = db.get(Series, plain_id)
            assert target.name == "Lunar Knight Epic Collection" and target.cv_volume_id == 9500345
            assert target.name_locked and target.year == 2024  # linked: ComicVine's year stays
            members = set(db.scalars(select(Comic.id).where(Comic.series_id == plain_id)))
            assert set(moved_ids) <= members and len(members) == 6
            assert db.get(Comic, made_id := moved_ids[0]).series_name == "Lunar Knight Epic Collection"
            assert db.scalar(select(ReadProgress).where(ReadProgress.comic_id == made_id)).completed
            assert db.scalar(select(VariantCover.series_id).where(VariantCover.file_name == "lunar-variant.jpg")) == plain_id
            merge_id = out["merge_id"]
            assert db.get(SeriesMerge, merge_id).comics == 4
        assert json.loads(sidecar.sidecar_path(paths[1]).read_text())["series"] == "Lunar Knight Epic Collection"

        # undo: the source comes back under its old id and key, with its comics and variant cover
        res = admin.post(f"/api/series-merges/{merge_id}/undo", headers=H)
        assert res.status_code == 200, res.text
        with session_scope() as db:
            back = db.get(Series, old_id)
            assert back is not None and back.key == "lunarknightepiccollection@2014" and back.cv_volume_id == 955333
            assert set(db.scalars(select(Comic.id).where(Comic.series_id == old_id))) == set(moved_ids)
            assert not db.get(Series, plain_id).name_locked  # it was not pinned before the merge
            assert db.scalar(select(VariantCover.series_id).where(VariantCover.file_name == "lunar-variant.jpg")) == old_id
        assert admin.post(f"/api/series-merges/{merge_id}/undo", headers=H).status_code == 400
        assert admin.post("/api/series-merges/999999/undo", headers=H).status_code == 404
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)


def test_merge_series_refusals(libs):  # noqa: F811
    from app.main import app
    from app.models import Library
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        comics = db.scalar(select(Library).where(Library.name == "Comics"))
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        a = Series(library_id=comics.id, key="refusalone", name="Refusal One")
        b = Series(library_id=dump.id, key="refusalone", name="Refusal One")
        db.add_all([a, b])
        db.flush()
        a_id, b_id = a.id, b.id
    admin = _client(app, "series-merge-admin", admin=True)
    try:
        assert admin.post(f"/api/series/{a_id}/merge", json={"target_id": a_id}, headers=H).status_code == 400
        res = admin.post(f"/api/series/{a_id}/merge", json={"target_id": b_id}, headers=H)
        assert res.status_code == 400 and "different libraries" in res.json()["detail"]
        assert admin.post(f"/api/series/{a_id}/merge", json={"target_id": 999999}, headers=H).status_code == 404
        assert admin.post(f"/api/series/999999/merge", json={"target_id": a_id}, headers=H).status_code == 404
        assert admin.get("/api/series/999999/merge-targets", headers=H).status_code == 404
    finally:
        admin.__exit__(None, None, None)


def test_merged_series_keeps_new_volumes_and_its_own_link(libs):  # noqa: F811
    """Merged INTO the "@2014" run (the plain key is gone): a later accept of v09 and a rescan join it; a target
    without a ComicVine link does not take the source's; the run split never moves the comics out again."""
    from app import jobs
    from app.services import organizer, series_merge

    with session_scope() as db:
        from app.models import Library

        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        a = Series(library_id=comics_lib.id, key="solarknightepiccollection", name="Solar Knight Epic Collection",
                   year=2024, cv_volume_id=8500345)
        b = Series(library_id=comics_lib.id, key="solarknightepiccollection@2014",
                   name="Solar Knight Epic Collection", year=2014)
        db.add_all([a, b])
        db.flush()
        folder = libs / "Comics" / "Solar Knight Epic Collection"
        for n, year, s in ((1, 2014, b), (5, 2024, a)):
            c = import_file(db, make_cbz(folder / f"Solar Knight Epic Collection v{n:02d} ({year}) (Digital).cbz"))
            c.format, c.series_id, c.cv_volume_id = "tpb", s.id, (8500345 if s is a else None)
        db.flush()
        series_merge.merge(db, a, b, by="test")
        db.commit()
        b_id = b.id
        assert db.get(Series, b_id).cv_volume_id is None  # not inherited from the merged one-book series
        assert db.scalar(select(Series.id).where(Series.key == "solarknightepiccollection")) is None

        dump_file = make_cbz(libs / "Dump" / "Solar Knight Epic Collection v09 (2027) (Digital).cbz")
        new = import_file(db, dump_file)
        item = organizer.propose(db, new)
        organizer.update_item(db, item, {"series": "Solar Knight Epic Collection", "library_id": comics_lib.id,
                                         "format": "tpb", "number": "9"})
        db.commit()
        organizer.apply_item(db, item)
        db.commit()
        assert db.get(Comic, new.id).series_id == b_id  # joins the merged series, no new run
        assert not hasattr(jobs, "_split_runs")  # 0.46: no automatic run split after a scan at all
        assert {c.series_id for c in db.scalars(select(Comic).where(
            Comic.series_name == "Solar Knight Epic Collection"))} == {b_id}


# --- Fix 3: the incremental Dump regroup -----------------------------------------------------------------------

def _random_dump(db, rnd, tag: str) -> dict:
    """Library runs and Dump files of a few made-up series: several languages, runs (single issues of several
    years, a "@year" run in the library), collected editions, files without a proposal."""
    from app.models import Library, OrganizeItem

    comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
    dump_lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
    names = [f"{tag} Saga {n}" for n in range(5)]
    for i, name in enumerate(names[:3]):
        from app.services.filename_parser import series_key

        runs = [None, 2015] if i == 0 else [None]
        for r in runs:
            s = Series(library_id=comics_lib.id, key=series_key(name) + (f"@{r}" if r else ""), name=name,
                       year=r or 2001)
            db.add(s)
            db.flush()
            for v in (1, 2):
                db.add(Comic(path=f"{comics_lib.path}/{tag}/{s.key}/{v}.cbz", library_id=comics_lib.id,
                             series_id=s.id, file_name=f"{name} {v:03d}.cbz", file_ext=".cbz", series_name=name,
                             number=str(v), number_value=float(v), year=s.year, format="issue", language="en"))
    made = []
    for n in range(30):
        made.append(_dump_file(db, rnd, dump_lib, comics_lib, names, tag, n, proposal=rnd.random() > 0.15))
    db.flush()
    return {"names": names, "dump": dump_lib.id, "comics": comics_lib.id, "ids": made, "n": [30]}


def _dump_file(db, rnd, dump_lib, comics_lib, names, tag, n, proposal=True) -> int:
    from datetime import timedelta

    from app.models import OrganizeItem, utcnow

    name = rnd.choice(names)
    number = rnd.randint(1, 6)
    year = rnd.choice([2001, 2002, 2015, 2016, 2024])
    fmt = rnd.choice(["issue", "issue", "tpb"])
    c = Comic(path=f"{dump_lib.path}/{tag}/{n}.cbz", library_id=dump_lib.id, file_name=f"{name} {number:03d} ({year}) [{n}].cbz",
              file_ext=".cbz", series_name=name, number=str(number), number_value=float(number), year=year,
              format=fmt, language=rnd.choice(["en", "en", "pl", None]),
              added_at=utcnow() - timedelta(seconds=rnd.choice([n, n, 5])))  # some share a second
    db.add(c)
    db.flush()
    if proposal:
        db.add(OrganizeItem(comic_id=c.id, library_id=comics_lib.id, series=name, number=str(number), year=year,
                            format=fmt))
    return c.id


def _user_op(rnd, ctx, tag):
    """One random user action in a session of its own (what the Dump page, an accept job or a scan writes)."""
    from sqlalchemy import update

    from app import jobs
    from app.models import DumpAction, Library, OrganizeItem
    from app.services import dump_actions, organizer
    from app.services.library import cleanup_empty_series

    kind = rnd.choice(["series", "language", "year", "format", "accept", "release", "trash", "restore", "new",
                       "missing", "run", "library_comic", "applied", "delete_item", "empty_series", "number",
                       "bulk"])
    with session_scope() as db:
        cid = rnd.choice(ctx["ids"])
        comic = db.get(Comic, cid)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        if kind == "series" and item is not None and item.status == "proposed":
            organizer.update_item(db, item, {"series": rnd.choice(ctx["names"] + [f"{tag} Brandnew"])},
                                  propagate=rnd.random() < 0.5)
        elif kind == "language":
            comic.language = rnd.choice(["en", "pl", "de", None])
        elif kind == "year" and item is not None and item.status == "proposed":
            organizer.update_item(db, item, {"year": rnd.choice([2001, 2015, 2016, 2030])}, propagate=False)
        elif kind == "number" and item is not None and item.status == "proposed":
            organizer.update_item(db, item, {"number": str(rnd.randint(1, 8))}, propagate=False)
        elif kind == "format" and item is not None and item.status == "proposed":
            organizer.update_item(db, item, {"format": rnd.choice(["issue", "tpb"])}, propagate=False)
        elif kind == "accept" and item is not None:
            jobs._mark_queued(db, [item.id])
        elif kind == "release" and item is not None and item.status == "queued":
            item.status = "proposed"
        elif kind == "trash" and item is not None:
            dump_actions.record(db, dump_actions.TRASH, cid, item.id)
        elif kind == "restore":
            waiting = list(db.scalars(select(DumpAction).where(DumpAction.comic_id.in_(ctx["ids"]))))
            for action in waiting[:1]:
                db.delete(action)
        elif kind == "new":
            dump_lib, comics_lib = db.get(Library, ctx["dump"]), db.get(Library, ctx["comics"])
            ctx["n"][0] += 1
            ctx["ids"].append(_dump_file(db, rnd, dump_lib, comics_lib, ctx["names"], tag, ctx["n"][0],
                                         proposal=rnd.random() > 0.3))
        elif kind == "missing":
            comic.missing = not comic.missing
        elif kind == "run":
            from app.services.filename_parser import series_key

            name = rnd.choice(ctx["names"])
            key = f"{series_key(name)}@{rnd.choice([2016, 2024, 2030])}"
            if db.scalar(select(Series.id).where(Series.key == key)) is None:
                s = Series(library_id=ctx["comics"], key=key, name=name, year=int(key[-4:]))
                db.add(s)
                db.flush()
                db.add(Comic(path=f"/lib/{tag}/{key}.cbz", library_id=ctx["comics"], series_id=s.id,
                             file_name=f"{name} 001.cbz", file_ext=".cbz", series_name=name, number="1",
                             number_value=1.0, year=s.year, format="issue", language="en"))
        elif kind == "library_comic":
            libc = db.scalar(select(Comic).where(Comic.library_id == ctx["comics"], Comic.path.like(f"%/{tag}/%"))
                             .order_by(Comic.id).offset(rnd.randint(0, 3)).limit(1))
            others = list(db.scalars(select(Series).where(Series.library_id == ctx["comics"],
                                                          Series.name.like(f"{tag} %"))))
            if libc is not None and others:
                libc.series_id = rnd.choice(others).id
                libc.number = str(rnd.randint(1, 6))
                libc.number_value = float(libc.number)
        elif kind == "applied" and item is not None and item.status != "applied" and not comic.missing:
            from app.services.library import assign_series

            comic.library_id = ctx["comics"]
            comic.series_name = item.series
            comic.path = comic.path.replace(f"/{tag}/", f"/{tag}-moved/")
            item.status = "applied"
            assign_series(db, comic, db.get(Library, ctx["comics"]))
        elif kind == "delete_item" and item is not None:
            db.delete(item)
        elif kind == "empty_series":
            db.add(Series(library_id=ctx["comics"], key=f"{tag.lower()}empty{rnd.randint(0, 999)}", name="x"))
            db.flush()
            cleanup_empty_series(db)
        elif kind == "bulk":  # a statement the journal cannot describe: the next list groups everything
            db.execute(update(Comic).where(Comic.id == cid).values(language=rnd.choice(["en", "pl"])))
    return kind


def test_patched_snapshot_equals_a_full_pass(libs):  # noqa: F811
    """After every user action the cached grouping (patched when the journal says what changed) equals a full
    pass: list order, groups, files without a proposal, keys. 3 random Dumps x 30 actions."""
    import random

    from app.services import dump_cache
    from tests.test_v0_34_dump_cache import _fresh, _same

    kinds = {}
    for seed in range(3):
        rnd = random.Random(seed)
        tag = f"Patch{seed}"
        with session_scope() as db:
            ctx = _random_dump(db, rnd, tag)
        dump_cache.invalidate("test")
        with session_scope() as db:
            dump_cache.snapshot(db)  # the full pass every patch starts from
        for step in range(30):
            patches, fallbacks = dump_cache.stats["patches"], dump_cache.stats["patch_fallbacks"]
            kind = _user_op(rnd, ctx, tag)
            with session_scope() as db:
                cached = dump_cache.snapshot(db)
            fresh = _fresh()
            assert _same(cached, fresh), (seed, step, kind)
            assert cached.keys == fresh.keys and cached.order == fresh.order, (seed, step, kind)
            outcome = ("patch" if dump_cache.stats["patches"] > patches
                       else "full" if dump_cache.stats["patch_fallbacks"] > fallbacks else "other")
            kinds.setdefault(kind, set()).add(outcome)
    assert kinds["bulk"] == {"full"}  # an undescribed statement: never a patch
    for kind in ("series", "accept", "trash", "restore", "new", "applied", "language"):
        assert "patch" in kinds.get(kind, set()), (kind, kinds.get(kind))


def test_fallbacks_group_everything(libs, monkeypatch):  # noqa: F811
    """A library change, ``invalidate`` (a restored backup), too many keys: the next request makes a full pass."""
    import random

    from app.models import Library
    from app.services import dump_cache
    from tests.test_v0_34_dump_cache import _fresh, _same

    rnd = random.Random(7)
    with session_scope() as db:
        ctx = _random_dump(db, rnd, "Fallback")
    dump_cache.invalidate("test")

    def next_list():
        misses, patches = dump_cache.stats["misses"], dump_cache.stats["patches"]
        with session_scope() as db:
            snap = dump_cache.snapshot(db)
        assert _same(snap, _fresh())
        return ("full" if dump_cache.stats["misses"] > misses else
                "patch" if dump_cache.stats["patches"] > patches else "hit")

    assert next_list() == "full"
    assert next_list() == "hit"
    with session_scope() as db:
        db.get(Comic, ctx["ids"][0]).language = "de"
    assert next_list() == "patch"
    with session_scope() as db:
        db.get(Library, ctx["comics"]).sort_order = 5  # a library row: anything may group differently
    assert next_list() == "full"
    dump_cache.invalidate("backup restored")
    assert next_list() == "full"
    monkeypatch.setattr(dump_cache, "MAX_KEYS", 1)
    with session_scope() as db:
        for cid in ctx["ids"][:6]:
            db.get(Comic, cid).language = "it"
    assert next_list() == "full"


def test_accept_and_edit_through_the_api_patch_the_grouping(libs, monkeypatch):  # noqa: F811
    """What the Dump page does: an accept (``/dump/apply``) and an edit (``PATCH /dump/items``, which reads the
    groups for its answer) make no full pass; the list right after shows them."""
    import random

    from app import jobs
    from app.api import manage
    from app.models import OrganizeItem
    from app.services import dump_cache, organizer

    rnd = random.Random(11)
    with session_scope() as db:
        ctx = _random_dump(db, rnd, "Apiflow")
        for cid in ctx["ids"]:  # every file proposed, as after the analysis
            item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
            if item is None:
                organizer.propose(db, db.get(Comic, cid))
            else:
                organizer.refresh_destination(db, item)
    monkeypatch.setattr(jobs, "_lane_queue", lambda job_type: type("Q", (), {"put": staticmethod(lambda _id: None)})())
    dump_cache.invalidate("test")
    admin = type("U", (), {"is_admin": True, "username": "owner"})()
    with session_scope() as db:
        manage.get_dump(page=1, frames=20, db=db, user=admin)
    misses = dump_cache.stats["misses"]
    with session_scope() as db:
        items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ctx["ids"]))
                                .order_by(OrganizeItem.id)))
        accept, edit = [i.id for i in items[:2]], items[5]
        edit_id, accepted_comics = edit.id, [i.comic_id for i in items[:2]]
    with session_scope() as db:
        job_id = manage.apply_items(manage.ApplyIn(item_ids=accept), db=db, user=admin)["job_id"]
    with session_scope() as db:
        listed = manage.get_dump(db=db, user=admin)
    assert not {i["comic"]["id"] for i in listed["items"]} & set(accepted_comics)
    with session_scope() as db:
        out = manage.edit_item(edit_id, manage.ItemEdit(series=f"Apiflow Saga 4"), db=db, user=admin)
    assert out["series"] == "Apiflow Saga 4"
    assert dump_cache.stats["misses"] == misses  # patched every time, no full pass
    from tests.test_v0_34_dump_cache import _fresh, _same

    with session_scope() as db:
        assert _same(dump_cache.snapshot(db), _fresh())
        from app.models import Job

        db.get(Job, job_id).status = "done"  # never run by another test's worker


# --- Fix 4: "Trash all" of a Dump frame ------------------------------------------------------------------------

def _trash_frame(libs, name: str, n: int = 3):  # noqa: F811
    """``n`` Dump files of one made-up series, proposed for Comics: one frame. Returns (comic ids, frame key)."""
    from app.services import dump_cache, organizer

    ids = []
    with session_scope() as db:
        for v in range(1, n + 1):
            comic = import_file(db, make_cbz(libs / "Dump" / name / f"{name} {v:03d} (2020).cbz"))
            organizer.propose(db, comic)
            ids.append(comic.id)
    with session_scope() as db:
        groups = dump_cache.snapshot(db).groups
    assert len({groups[c] for c in ids}) == 1
    return ids, groups[ids[0]]


def test_trash_a_whole_frame_and_restore_it(libs):  # noqa: F811
    from app.main import app
    from app.models import TrashItem
    from app.services import dump_cache, trash
    from tests.test_delete_tag import H, _client

    ids, frame = _trash_frame(libs, "Trashframe")
    paths = {}
    with session_scope() as db:
        paths = {c: db.get(Comic, c).path for c in ids}
    admin = _client(app, "trash-frame-admin", admin=True)
    guest = _client(app, "trash-frame-guest", admin=False)
    try:
        assert guest.post("/api/dump/trash", json={"comic_ids": ids, "frame": frame}, headers=H).status_code == 403
        res = admin.post("/api/dump/trash", json={"comic_ids": ids, "frame": frame}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json() == {"trashed": 3, "queued": False, "skipped": [], "errors": []}
        with session_scope() as db:
            assert not set(ids) & set(dump_cache.snapshot(db).ids)
            rows = list(db.scalars(select(TrashItem).where(TrashItem.comic_id.in_(ids))))
            assert len(rows) == 3 and {r.reason for r in rows} == {"dump"}
            for row in rows:
                trash.restore_item(db, row, commit=True)
        from pathlib import Path

        assert all(Path(p).is_file() for p in paths.values())  # back in the Dump, where they were
        with session_scope() as db:
            assert set(ids) <= set(dump_cache.snapshot(db).ids)
        # a second request for the same files after they are gone again: skipped with the reason, nothing breaks
        admin.post("/api/dump/trash", json={"comic_ids": ids[:1]}, headers=H)
        res = admin.post("/api/dump/trash", json={"comic_ids": ids[:1]}, headers=H)
        assert res.json()["trashed"] == 0 and res.json()["skipped"][0]["reason"] == "File not found in Dump"
        assert admin.post("/api/dump/trash", json={"comic_ids": []}, headers=H).status_code == 400
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)


def test_trash_frame_refuses_a_changed_frame_and_skips_accepted_files(libs, monkeypatch):  # noqa: F811
    from app import jobs, locks
    from app.main import app
    from app.models import OrganizeItem
    from app.services import dump_actions, dump_cache, organizer
    from tests.test_delete_tag import H, _client

    ids, frame = _trash_frame(libs, "Changedframe")
    admin = _client(app, "trash-frame-admin", admin=True)
    try:
        # a file joined the frame since the page showed it: the user did not see it, nothing is trashed
        with session_scope() as db:
            extra = import_file(db, make_cbz(libs / "Dump" / "Changedframe" / "Changedframe 004 (2020).cbz"))
            organizer.propose(db, extra)
        res = admin.post("/api/dump/trash", json={"comic_ids": ids, "frame": frame}, headers=H)
        assert res.status_code == 409 and "frame changed" in res.json()["detail"]
        with session_scope() as db:
            assert set(ids) <= set(dump_cache.snapshot(db).ids)
        ids.append(extra.id)
        # one file accepted meanwhile: skipped with the reason; the others go (a job holds the Dump: 202, stored)
        with session_scope() as db:
            jobs._mark_queued(db, [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == ids[0]))])
        monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.05)
        monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 0)
        assert locks.DUMP_LOCK.acquire(timeout=5)
        try:
            res = admin.post("/api/dump/trash", json={"comic_ids": ids, "frame": frame}, headers=H)
        finally:
            locks.DUMP_LOCK.release()
        assert res.status_code == 202, res.text
        out = res.json()
        assert out["queued"] and out["trashed"] == 3
        assert out["skipped"] == [{"comic_id": ids[0], "reason": "This file is being moved to the library."}]
        with session_scope() as db:
            assert not set(ids[1:]) & set(dump_cache.snapshot(db).ids)  # left the list at once
            assert dump_actions.pending_trash(db) >= set(ids[1:])
            dump_actions.apply_pending(db)  # what the dump_actions job does once the Dump is free
            assert all(db.get(Comic, c).trashed for c in ids[1:]) and not db.get(Comic, ids[0]).trashed
            item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == ids[0]))
            item.status = "proposed"  # never run by another test's worker
    finally:
        admin.__exit__(None, None, None)
