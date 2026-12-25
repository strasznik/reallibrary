"""Tests for features: disk-access counter, bulk edit,
story-arc reading lists, "finish these" and "because you read" shelves, file quality,
series edit."""

import json
from pathlib import Path

from sqlalchemy import select

from app import iostats
from app.api.comics import BulkEdit, bulk_edit
from app.api.library import SeriesEdit, arc_order, because_you_read, edit_series, finish_shelf, get_arc, list_arcs
from app.db import session_scope
from app.models import Comic, Library, ReadProgress, Series, User, utcnow
from app.services.library import assign_series, get_or_create_tag, set_tags
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground


def _user(db) -> User:
    return db.scalar(select(User))


def test_iostats_counts_per_source():
    token = iostats.set_source("scan")
    try:
        iostats.record("archive_open")
        iostats.record("archive_open")
        iostats.record("quick_hash")
    finally:
        iostats.reset_source(token)
    iostats.record("extract")  # default source: web
    s = iostats.summary(24)
    rows = {r["source"]: r for r in s["rows"]}
    assert rows["scan"]["counts"]["archive_open"] >= 2 and rows["scan"]["counts"]["quick_hash"] >= 1
    assert rows["web"]["counts"]["extract"] >= 1
    assert set(s["kinds"]) == set(iostats.KINDS) and s["totals"]["archive_open"] >= 2


def test_scan_records_cover_size_and_counts_disk_access(libs):  # noqa: F811
    before = iostats.summary()["totals"]
    path = make_cbz(libs / "Comics" / "Quality" / "Quality 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        assert (comic.cover_width, comic.cover_height) == (60, 90)
    after = iostats.summary()["totals"]
    assert after["archive_open"] > before["archive_open"] and after["quick_hash"] > before["quick_hash"]
    assert after["sidecar_write"] > before["sidecar_write"]


def test_bulk_edit_locks_fields_and_edits_tags(libs):  # noqa: F811
    a = make_cbz(libs / "Comics" / "Bulk" / "Bulk 001.cbz")
    b = make_cbz(libs / "Comics" / "Bulk" / "Bulk 002.cbz")
    with session_scope() as db:
        ids = [import_file(db, a).id, import_file(db, b).id]
        db.commit()
        out = bulk_edit(BulkEdit(comic_ids=ids, publisher_name="Egmont", language="pl", add_tags=["kupione", "x"],
                                 reading_direction="rtl"), db, _user(db))
        assert out == {"updated": 2}
        for cid in ids:
            c = db.get(Comic, cid)
            assert c.publisher_name == "Egmont" and c.language == "pl" and c.reading_direction == "rtl"
            assert {"publisher_name", "language", "reading_direction"} <= set(json.loads(c.locked_fields_json))
            # 1.3: no default tag ("Bulk" names no universe)
            assert {t.name for t in c.tags if t.kind == "tag"} == {"kupione", "x"}
        bulk_edit(BulkEdit(comic_ids=ids, remove_tags=["X"]), db, _user(db))  # case-insensitive removal
        assert {t.name for t in db.get(Comic, ids[0]).tags if t.kind == "tag"} == {"kupione"}


def test_story_arc_reading_list_and_order(libs):  # noqa: F811
    paths = [
        make_cbz(libs / "Comics" / "Arc" / "Batman 497 (1993).cbz"),
        make_cbz(libs / "Comics" / "Arc" / "Detective Comics 663 (1993).cbz"),
        make_cbz(libs / "Comics" / "Arc" / "Batman 498 (1993).cbz"),
    ]
    with session_scope() as db:
        comics = [import_file(db, p) for p in paths]
        comics[0].year, comics[0].month = 1993, 7
        comics[1].year, comics[1].month = 1993, 6
        comics[2].year, comics[2].month = 1993, 8
        for c in comics:
            set_tags(db, c, {"arc": ["Knightfall"]}, ids={"arc": {"Knightfall": 55762}})
        db.flush()
        user = _user(db)
        db.add(ReadProgress(user_id=user.id, comic_id=comics[1].id, completed=True))
        db.commit()
        arcs = [a for a in list_arcs(db, user) if a["name"] == "Knightfall"]
        assert len(arcs) == 1 and arcs[0]["count"] == 3 and arcs[0]["read_count"] == 1 and arcs[0]["cv_id"] == 55762
        assert arcs[0]["series"] == ["Batman", "Detective Comics"]
        detail = get_arc(arcs[0]["id"], db, user)
        assert [c["file_name"] for c in detail["comics"]] == [paths[1].name, paths[0].name, paths[2].name]
        assert detail["next_comic_id"] == comics[0].id  # the first unread one in reading order
        assert [c.id for c in arc_order(comics)] == [comics[1].id, comics[0].id, comics[2].id]


def test_tag_keeps_comicvine_id(libs):  # noqa: F811
    with session_scope() as db:
        tag = get_or_create_tag(db, "character", "Rorschach")
        assert tag.cv_id is None
        same = get_or_create_tag(db, "character", "Rorschach", cv_id=1234)
        assert same.id == tag.id and same.cv_id == 1234
        get_or_create_tag(db, "character", "Rorschach", cv_id=999)
        assert same.cv_id == 1234  # first id wins


def test_finish_shelf_statuses(libs):  # noqa: F811
    folder = libs / "Comics" / "Finish"
    with session_scope() as db:
        user = _user(db)
        done = [import_file(db, make_cbz(folder / f"Done Run {n:03d}.cbz")) for n in (1, 2, 3)]
        gap = [import_file(db, make_cbz(folder / f"Gap Run {n:03d}.cbz")) for n in (1, 2, 4)]
        ended = [import_file(db, make_cbz(folder / f"Ended Run {n:03d}.cbz")) for n in (1, 4, 5)]
        prefix = [import_file(db, make_cbz(folder / f"Prefix Run {n:03d}.cbz")) for n in (1, 2)]
        db.flush()
        db.get(Series, done[0].series_id).cv_issue_count = 3
        db.get(Series, ended[0].series_id).cv_issue_count = 5
        db.get(Series, prefix[0].series_id).cv_issue_count = 12
        db.add(ReadProgress(user_id=user.id, comic_id=done[0].id, completed=True))
        db.commit()
        shelf = {i["name"]: i for i in finish_shelf(db, user)}
        assert shelf["Done Run"]["status"] == "complete" and shelf["Done Run"]["read_count"] == 1
        assert shelf["Gap Run"]["status"] == "one_gap" and shelf["Gap Run"]["missing"] == ["3"]
        assert shelf["Ended Run"]["status"] == "ended" and shelf["Ended Run"]["missing"] == ["2", "3"]
        assert "Prefix Run" not in shelf  # ComicVine says 12 issues, you have 2 — nothing to finish yet
        for c in done:  # a complete run that is fully read leaves the shelf
            if not db.get(ReadProgress, (user.id, c.id)):
                db.add(ReadProgress(user_id=user.id, comic_id=c.id, completed=True))
        db.commit()
        assert "Done Run" not in {i["name"] for i in finish_shelf(db, user)}


def test_because_you_read_shares_writer_or_tags(libs):  # noqa: F811
    folder = libs / "Comics" / "Because"
    with session_scope() as db:
        user = _user(db)
        seed = import_file(db, make_cbz(folder / "Seed 001.cbz"))
        same_writer = import_file(db, make_cbz(folder / "Writer Match 001.cbz"))
        same_tag = import_file(db, make_cbz(folder / "Tag Match 001.cbz"))
        unrelated = import_file(db, make_cbz(folder / "Unrelated 001.cbz"))
        seed.creators_json = json.dumps({"writer": ["Alan Moore"]})
        same_writer.creators_json = json.dumps({"writer": ["Alan Moore"], "penciller": ["X"]})
        set_tags(db, seed, {"character": ["Rorschach"]})
        set_tags(db, same_tag, {"character": ["Rorschach"]})
        db.flush()
        # completed_at as the app always sets it (save_progress, OPDS): the newest finished comic is the seed
        db.add(ReadProgress(user_id=user.id, comic_id=seed.id, completed=True, completed_at=utcnow()))
        db.commit()
        shelf = because_you_read(db, user)
        assert shelf["comic"]["id"] == seed.id
        ids = [c["id"] for c in shelf["items"]]
        assert ids[:2] == [same_writer.id, same_tag.id]  # writer match scores higher than one shared tag
        assert unrelated.id not in ids and seed.id not in ids


def test_series_edit_pins_name_and_sets_publisher(libs):  # noqa: F811
    folder = libs / "Comics" / "Pin"
    with session_scope() as db:
        user = _user(db)
        a = import_file(db, make_cbz(folder / "Pinned 001.cbz"))
        b = import_file(db, make_cbz(folder / "Pinned 002.cbz"))
        db.commit()
        out = edit_series(a.series_id, SeriesEdit(name="Pinned Series", publisher="Egmont"), db, user)
        assert out["name"] == "Pinned Series" and out["publisher"] == "Egmont"
        series = db.get(Series, a.series_id)
        assert series.name_locked
        for c in (a, b):
            db.refresh(c)
            assert c.publisher_name == "Egmont" and "publisher_name" in c.locked_fields_json
        # ComicVine (or a scan) renaming the comic's series no longer moves it out of the pinned series
        a.series_name = "Some ComicVine Name"
        assign_series(db, a, a.library)
        assert a.series_id == series.id


def test_quality_rank_prefers_resolution_then_size(libs):  # noqa: F811
    from app.api.common import quality_dict, quality_rank

    with session_scope() as db:
        small = import_file(db, make_cbz(libs / "Comics" / "Q" / "Small 001.cbz"))
        big = import_file(db, make_cbz(libs / "Comics" / "Q" / "Big 001.cbz"))
        big.cover_width, big.cover_height = 1988, 3056
        assert quality_rank(big) > quality_rank(small)
        assert quality_dict(big)["bytes_per_page"] == big.file_size // big.page_count


def test_comicvine_fields_apply_nothing(libs, monkeypatch):  # noqa: F811

    from app.api import comics as comics_api

    path = make_cbz(libs / "Comics" / "CvFields" / "CvFields 001.cbz")
    issue = {"id": 77, "name": "The Title", "issue_number": "1", "cover_date": "2001-05-01", "deck": "Short deck.",
             "description": "<p>Long description of the issue.</p>", "site_detail_url": "https://cv/77",
             "volume": {"id": 9, "name": "CV Series"}}
    volume = {"id": 9, "name": "CV Series", "publisher": {"name": "CV Pub"}, "start_year": "2001", "count_of_issues": 3}

    class FakeCv:
        def issue(self, _id): return issue
        def volume(self, _id): return volume

    monkeypatch.setattr(comics_api, "_cv", lambda db: FakeCv())
    with session_scope() as db:
        comic = import_file(db, path)
        before = (comic.series_name, comic.title, comic.summary, comic.cv_issue_id)
        out = comics_api.comicvine_fields(comic.id, issue_id=77, volume_id=None, db=db, user=None)
        assert out["summary"] == "Short deck." and "Long description" in out["description"]
        assert out["title"] == "The Title" and out["publisher_name"] == "CV Pub" and out["year"] == 2001
        assert (comic.series_name, comic.title, comic.summary, comic.cv_issue_id) == before  # nothing applied


def test_saving_a_new_comicvine_key_starts_matching(monkeypatch):
    """Only when ComicVine runs on its own: 0.46, "ComicVine first" matches new comics, "Fetch series
    descriptions from ComicVine" alone queues only the series texts."""
    from app import jobs
    from app.api import admin

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 1)
    with session_scope() as db:
        admin.put_settings({"comicvine_api_key": "zzzz1234efgh"}, db, None)  # automatic matching off: nothing
        assert queued == []
        admin.put_settings({"metadata_order": "comicvine_first"}, db, None)
        admin.put_settings({"comicvine_api_key": "abcd1234efgh"}, db, None)
        admin.put_settings({"comicvine_api_key": "abcd1234efgh"}, db, None)  # unchanged: nothing new
        admin.put_settings({"trash_retention_days": 0}, db, None)
        admin.put_settings({"comicvine_api_key": ""}, db, None)
        admin.put_settings({"metadata_order": "ai_first", "cv_series_descriptions": True}, db, None)
        admin.put_settings({"comicvine_api_key": "efgh1234abcd"}, db, None)
        admin.put_settings({"comicvine_api_key": "", "cv_series_descriptions": False}, db, None)
    assert queued == [("metadata", None), ("metadata", {"series_only": True})]


def test_metadata_job_does_not_lock_the_database_when_queueing_follow_ups(libs, monkeypatch):  # noqa: F811
    """Regression: the job deleted empty series without committing, then queued follow-up
    jobs through a second connection, which waited for the lock and failed with "database is locked"."""
    import sqlite3

    from app import jobs, settings_store
    from app.config import get_config
    from app.models import Series
    from app.services import comicvine

    path = make_cbz(libs / "Comics" / "LockTest" / "LockTest 001.cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        comic = import_file(db, path)
        comic.meta_status = "pending"
        db.add(Series(name="Orphan series", key="orphan series", library_id=comic.library_id))  # cleanup deletes it
    monkeypatch.setattr(comicvine, "auto_match", lambda cv, **kw: None)

    def enqueue_checking_the_lock(job_type, params=None, **kw):
        con = sqlite3.connect(get_config().db_path, timeout=0.2)
        try:
            con.execute("BEGIN IMMEDIATE")  # raises "database is locked" if the job still holds the write lock
            con.rollback()
        finally:
            con.close()
        return 1

    monkeypatch.setattr(jobs, "enqueue", enqueue_checking_the_lock)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    try:
        out = jobs.HANDLERS["metadata"](Ctx(), {"include_errors": True})  # the "Fetch metadata" button
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert out.startswith("Matched 0 of")


def _cached_answer(vol_id: int, payload: dict) -> dict:
    """What ComicVine._get does with an answer: it is cached (own connection, as the app does), then returned."""
    import json as _json

    from app.models import CvCache
    from app.services.comicvine import volume_cache_key

    with session_scope() as own:
        row = own.get(CvCache, volume_cache_key(vol_id))
        if row is None:
            own.add(CvCache(key=volume_cache_key(vol_id), payload=_json.dumps(payload)))
        else:
            row.payload = _json.dumps(payload)
    return payload


def test_series_text_from_comicvine(libs, monkeypatch):  # noqa: F811
    """ "About the series": stored on the series at match time, read from the ComicVine cache for a Dump comic,
    and backfilled by the metadata job without asking again for volumes already cached."""
    import json as _json

    from app import jobs
    from app.api.common import comic_detail
    from app.models import CvCache, Series
    from app.services.comicvine import CvMetadata, cached_series_summary, volume_cache_key
    from app.services.library import apply_cv

    path = make_cbz(libs / "Comics" / "AboutSeries" / "AboutSeries 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        apply_cv(db, comic, CvMetadata(cv_issue_id=5, cv_volume_id=501, series="AboutSeries", number="1",
                                       volume_summary="A team of heroes."), comic.library)
        db.flush()
        assert db.get(Series, comic.series_id).description == "A team of heroes."
        assert comic_detail(comic, None, None, None)["series_description"] == "A team of heroes."

        dump_path = make_cbz(libs / "Dump" / "Cached Volume 001.cbz")
        dump_comic = import_file(db, dump_path)
        dump_comic.cv_volume_id = 777
        db.add(CvCache(key=volume_cache_key(777), payload=_json.dumps({"deck": "Cached deck.", "description": None})))
        db.add(CvCache(key=volume_cache_key(778), payload=_json.dumps({"deck": None, "description": None})))
        db.flush()
        assert comic_detail(dump_comic, None, None, None)["series_description"] == "Cached deck."
        assert cached_series_summary(db, 778) == "" and cached_series_summary(db, 999) is None

        class NoNetwork:
            """Cached volumes must not be fetched again. Volumes other tests left in the shared database (not
            cached) may be asked: answered like ComicVine._get, which caches every answer."""

            def __init__(self):
                self.asked: list[int] = []

            def volume(self, vol_id):
                assert vol_id not in (777, 778), "cached volumes must not be fetched again"
                self.asked.append(vol_id)
                return _cached_answer(vol_id, {"id": vol_id, "deck": None, "description": None})

        orphan = Series(name="Backfill", key="backfill", library_id=comic.library_id, cv_volume_id=777)
        db.add(orphan)
        db.flush()
        assert jobs._series_missing_text(db)  # cached text not copied to the series yet
        jobs._fill_series_descriptions(db, NoNetwork())
        assert orphan.description == "Cached deck."
        assert not jobs._series_missing_text(db)


def test_volume_cache_key_is_the_key_comicvine_writes(libs, monkeypatch):  # noqa: F811
    """The exact key (indexed lookup) matches the row `ComicVine._get` writes for `volume()`."""
    from app.models import CvCache
    from app.services import comicvine

    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"status_code": 1, "results": {"id": 4242, "deck": "Exact key.", "start_year": "1999"}}

    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine.httpx, "get", lambda *a, **kw: Resp())
    comicvine.ComicVine("test-key").volume(4242)
    with session_scope() as db:
        assert db.get(CvCache, comicvine.volume_cache_key(4242)) is not None
        assert comicvine.cached_series_summary(db, 4242) == "Exact key."
        assert comicvine.cached_volume_start_year(db, 4242) == 1999


def test_series_missing_text_uses_exact_cache_keys(libs):  # noqa: F811
    from sqlalchemy import event

    from app import jobs
    from app.db import get_engine
    from app.services.comicvine import volume_cache_key

    path = make_cbz(libs / "Comics" / "ExactKeys" / "ExactKeys 001.cbz")
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_a):
        if foreground():
            statements.append(statement)

    with session_scope() as db:
        comic = import_file(db, path)
        for vol in (881, 882, 883):
            db.add(Series(name=f"Exact {vol}", key=f"exact {vol}", library_id=comic.library_id, cv_volume_id=vol))
        db.flush()
        event.listen(get_engine(), "before_cursor_execute", record)
        try:
            assert jobs._series_missing_text(db)
        finally:
            event.remove(get_engine(), "before_cursor_execute", record)
    cache_queries = [q for q in statements if "cv_cache" in q]
    assert cache_queries and not any(" LIKE " in q.upper() for q in cache_queries)
    assert volume_cache_key(881).startswith("volume/4050-881?field_list=")


def test_series_text_skips_a_volume_comicvine_cannot_find(libs):  # noqa: F811
    """A volume answering an error ("Object Not Found") does not block the others and is not asked again;
    a rate limit still stops the pass."""
    from app import jobs
    from app.services.comicvine import ComicVineError, cached_series_summary

    path = make_cbz(libs / "Comics" / "Missing" / "Missing 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        for vol in (901, 902, 903):
            db.add(Series(name=f"Vol {vol}", key=f"vol {vol}", library_id=comic.library_id, cv_volume_id=vol))
        db.flush()

        class Limited:
            asked: list[int] = []

            def volume(self, vol_id):
                self.asked.append(vol_id)
                from app.services.comicvine import ComicVineLimit
                raise ComicVineLimit()

        limited = Limited()
        assert jobs._fill_series_descriptions(db, limited) == 0
        assert len(limited.asked) == 1  # a limit stops the pass, nothing is remembered
        assert cached_series_summary(db, 901) is None

        class Cv:
            def __init__(self):
                self.asked: list[int] = []

            def volume(self, vol_id):
                self.asked.append(vol_id)
                if vol_id == 901:
                    raise ComicVineError("ComicVine: Object Not Found")
                return _cached_answer(vol_id, {"id": vol_id, "deck": f"Text of {vol_id}."})  # like ComicVine._get

        cv = Cv()
        jobs._fill_series_descriptions(db, cv)  # (other tests' volumes may come first: one shared database)
        assert [v for v in cv.asked if v in (901, 902, 903)] == [901, 902, 903]
        assert db.scalar(select(Series).where(Series.cv_volume_id == 903)).description == "Text of 903."
        assert cached_series_summary(db, 901) == ""  # remembered as "no text"
        assert not jobs._series_missing_text(db)  # no metadata follow-up after every scan

        again = Cv()
        jobs._fill_series_descriptions(db, again)
        assert not set(again.asked) & {901, 902, 903}


def test_single_comic_rematch_does_not_fill_series_texts(libs, monkeypatch):  # noqa: F811
    from app import jobs, settings_store
    from app.services import comicvine

    path = make_cbz(libs / "Comics" / "Rematch" / "Rematch 001.cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        comic = import_file(db, path)
        comic_id = comic.id
    monkeypatch.setattr(comicvine, "auto_match", lambda cv, **kw: None)
    filled: list[bool] = []
    monkeypatch.setattr(jobs, "_fill_series_descriptions", lambda db, cv: filled.append(True))
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None, raising=False)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [comic_id]})
        assert filled == []
        jobs.HANDLERS["metadata"](Ctx(), {})  # 0.46: "Fetch series descriptions from ComicVine" is off
        assert filled == []
        with session_scope() as db:
            settings_store.set_setting(db, "cv_series_descriptions", True)
        jobs.HANDLERS["metadata"](Ctx(), {})
        assert filled == [True]
        jobs.HANDLERS["metadata"](Ctx(), {"series_only": True})
        assert filled == [True, True]
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            settings_store.set_setting(db, "cv_series_descriptions", False)


def test_series_lists_tags_and_creators_of_its_comics(libs):  # noqa: F811
    from app.api.library import get_series

    a = make_cbz(libs / "Comics" / "TagSeries" / "TagSeries 001.cbz")
    b = make_cbz(libs / "Comics" / "TagSeries" / "TagSeries 002.cbz")
    with session_scope() as db:
        ca, cb = import_file(db, a), import_file(db, b)
        set_tags(db, ca, {"character": ["Red Ranger", "Zordon"]})
        set_tags(db, cb, {"character": ["Red Ranger"], "team": ["Power Rangers"]})
        ca.creators_json = json.dumps({"writer": ["Melissa Flores"]})
        cb.creators_json = json.dumps({"writer": ["Melissa Flores", "Guest"]})
        db.flush()
        out = get_series(ca.series_id, db, _user(db))
        assert out["tags"]["character"][0] == "Red Ranger" and set(out["tags"]["character"]) == {"Red Ranger", "Zordon"}
        assert out["tags"]["team"] == ["Power Rangers"]
        assert out["creators"]["writer"][0] == "Melissa Flores" and "Guest" in out["creators"]["writer"]


def test_series_summary_prefers_text_over_a_label():
    from app.services.comicvine import series_summary

    assert series_summary({"deck": "Volume 11.", "description": "<p>Steve Rogers wakes up in a new century.</p>"}) \
        == "Steve Rogers wakes up in a new century."
    assert series_summary({"deck": "A long-running team book about mutants fighting for a world that fears them.",
                           "description": "<p>Other text.</p>"}).startswith("A long-running")
    assert not series_summary({"deck": " ", "description": ""})


def test_description_proposals_save_nothing(libs, monkeypatch):  # noqa: F811

    from app.api import comics as comics_api
    from app import settings_store
    from app.api import library as library_api
    from app.services import ai, comicvine

    path = make_cbz(libs / "Comics" / "Describe" / "Describe 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cv_volume_id = 4242
        db.flush()
        sid, cid, before = comic.series_id, comic.id, comic.summary

        class FakeCv:
            def __init__(self, *_a, **_kw): ...
            def volume(self, _id): return {"deck": "Volume 3.", "description": "<p>Rangers defend the Earth.</p>"}
            def issue(self, _id): return {}

        monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
        monkeypatch.setattr(comics_api, "_cv", lambda db: FakeCv())
        out = library_api.describe_series(sid, "comicvine", "en", db, _user(db))
        assert out == {"text": "Rangers defend the Earth.", "source": "comicvine"}
        out = comics_api.describe_comic(cid, "comicvine", "en", db, _user(db))
        assert out["source"] == "comicvine-series" and out["text"] == "Rangers defend the Earth."

        seen = {}
        monkeypatch.setattr(ai, "describe", lambda settings, context, what, cover=None: seen.update(context) or "AI text.")
        settings_store.set_setting(db, "ai_providers", [{"id": "local", "kind": "local", "label": "Local model"}])
        out = library_api.describe_series(sid, "ai", "pl", db, _user(db))
        settings_store.set_setting(db, "ai_providers", [])
        assert out == {"text": "AI text.", "source": "ai"} and seen["series"] == "Describe"
        assert db.get(Series, sid).description is None and db.get(Comic, cid).summary == before  # nothing saved

        library_api.edit_series(sid, library_api.SeriesEdit(description="  My own text.  "), db, _user(db))
        assert db.get(Series, sid).description == "My own text."
        assert library_api.get_series(sid, db, _user(db))["description_from_comic"] is False


def test_issue_descriptions_proposed_when_the_series_has_no_text(libs, monkeypatch):  # noqa: F811
    """A series without a ComicVine text: proposals from its single issues; TPBs, described comics, hand-written
    (locked) summaries and unmatched issues are skipped, and nothing is saved."""

    from app.api import library as library_api
    from app.services import comicvine
    from app.services.library import lock

    folder = libs / "Comics" / "Prime Rangers"
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"Prime Rangers {n:03d}.cbz")) for n in range(1, 6)]
        for i, c in enumerate(comics):
            c.series_id, c.cv_issue_id, c.format, c.summary = comics[0].series_id, 900 + i, "issue", None
        comics[1].format = "tpb"
        comics[2].summary = "Already described."
        lock(comics[3], "summary")  # the user cleared it on purpose
        comics[4].cv_issue_id = None
        extra = import_file(db, make_cbz(folder / "Prime Rangers 006.cbz"))
        extra.series_id, extra.cv_issue_id, extra.format, extra.summary = comics[0].series_id, 906, "issue", None
        db.flush()
        asked = []

        class FakeCv:
            def __init__(self, *_a, **_kw): ...
            def volume(self, _id): return {"deck": None, "description": None}
            def issue(self, issue_id):
                asked.append(issue_id)
                return {"description": "<p>Issue text.</p>"} if issue_id == 900 else {}

        monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
        sid = comics[0].series_id
        out = library_api.describe_series_issues(sid, db, _user(db))
        assert asked == [900, 906]
        assert out["proposals"] == [{"comic_id": comics[0].id, "number": comics[0].number, "title": comics[0].title,
                                     "text": "Issue text."}]
        assert out["skipped"] == {"collected": 1, "has_description": 2, "unmatched": 1} and out["remaining"] == 0
        assert db.get(Comic, comics[0].id).summary is None  # nothing saved

        monkeypatch.setattr(library_api, "ISSUE_TEXT_FETCH_LIMIT", 1)
        asked.clear()
        assert library_api.describe_series_issues(sid, db, _user(db))["remaining"] == 1
        assert asked == [900]


def test_default_tags_are_added_once_and_a_removal_sticks(libs):  # noqa: F811
    from app.api.comics import ComicEdit, edit_comic
    from app.services.library import apply_default_tags

    path = make_cbz(libs / "Comics" / "Deadpool & Cable" / "Deadpool & Cable 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        assert {"Deadpool", "Cable"} <= {t.name for t in comic.tags if t.kind == "tag"}  # 1.3: universe tags
        edit_comic(comic.id, ComicEdit(tags=["Deadpool", "favourite"]), db, _user(db))  # the user drops "Cable"
        assert not apply_default_tags(db, comic)
        assert {t.name for t in comic.tags if t.kind == "tag"} == {"Deadpool", "favourite"}



def test_same_name_different_runs_are_different_series(libs):  # noqa: F811
    from app.models import Series

    old1 = make_cbz(libs / "Comics" / "Runs" / "Runner 001 (1997).cbz")
    old5 = make_cbz(libs / "Comics" / "Runs" / "Runner 005 (1998).cbz")
    new1 = make_cbz(libs / "Comics" / "Runs" / "Runner v2026 001 (2026).cbz")
    with session_scope() as db:
        a, b = import_file(db, old1), import_file(db, old5)
        c = import_file(db, new1)
        c.volume = 2026  # "Series volume" = the run's start year
        assign_series(db, c, c.library)
        db.flush()
        assert a.series_id == b.series_id != c.series_id
        assert db.get(Series, a.series_id).year == 1997 and db.get(Series, c.series_id).year == 2026
        later = import_file(db, make_cbz(libs / "Comics" / "Runs" / "Runner 007 (2027).cbz"))
        assert later.series_id == c.series_id  # the latest run that had begun by 2027

        # ComicVine volumes decide when known
        a.cv_volume_id, c.cv_volume_id = 111, 222
        db.get(Series, a.series_id).cv_volume_id = 111
        db.get(Series, c.series_id).cv_volume_id = 222
        b.cv_volume_id = 222
        assign_series(db, b, b.library)
        assert b.series_id == c.series_id



def test_tags_with_comicvine_ids_in_brackets_merge(libs):  # noqa: F811
    from app.models import Tag
    from app.services.library import merge_tags_with_cv_ids

    a = make_cbz(libs / "Comics" / "Brackets" / "Brackets 001.cbz")
    b = make_cbz(libs / "Comics" / "Brackets" / "Brackets 002.cbz")
    with session_scope() as db:
        ca, cb = import_file(db, a), import_file(db, b)
        set_tags(db, ca, {"character": ["Wolverine [1440]"]})
        assert {t.name for t in ca.tags if t.kind == "character"} == {"Wolverine"}  # new imports: clean name
        legacy = Tag(kind="character", name="Wolverine [1440]")  # as stored before the fix
        db.add(legacy)
        db.flush()
        cb.tags.append(legacy)
        db.flush()
        assert merge_tags_with_cv_ids(db) == 1
        clean = db.scalar(select(Tag).where(Tag.kind == "character", Tag.name == "Wolverine"))
        assert clean.cv_id == 1440 and clean in cb.tags and legacy not in cb.tags
        assert db.scalar(select(Tag).where(Tag.name == "Wolverine [1440]")) is None


def test_the_comicvine_id_at_the_end_of_a_tag_name():
    import time

    from app.services.library import split_cv_id

    assert split_cv_id(" Wolverine  [1440] ") == split_cv_id("Wolverine[1440]") == ("Wolverine", 1440)
    assert split_cv_id("Team [2] [1440]") == ("Team [2]", 1440)
    for name in ("[1440]", "Wolverine [X-23]", "Wolverine [1440] Again", "Wolverine", ""):
        assert split_cv_id(name) == (name, None)
    began = time.process_time()
    for end in ("!", "]", "[1440]"):
        assert split_cv_id("Zz" + "\u00a0 " * 30_000 + end)[1] == (1440 if end == "[1440]" else None)
    assert time.process_time() - began < 5  # a blank run read again from each of its blanks took minutes

def test_offline_manifest_points_at_each_page(libs):  # noqa: F811
    import time as _time
    import zipfile as _zip

    from app.services import offline

    path = make_cbz(libs / "Comics" / "Offline" / "Offline 001.cbz", pages=3)
    with session_scope() as db:
        comic = import_file(db, path)
        out = offline.info(comic)
        assert out["state"] == "ready" and out["source"] == "original" and len(out["pages"]) == 3
        raw = path.read_bytes()
        with _zip.ZipFile(path) as zf:
            first = zf.read(zf.namelist()[0])
        p0 = out["pages"][0]
        name_len = int.from_bytes(raw[p0["offset"] + 26:p0["offset"] + 28], "little")
        extra_len = int.from_bytes(raw[p0["offset"] + 28:p0["offset"] + 30], "little")
        start = p0["offset"] + 30 + name_len + extra_len
        assert p0["method"] == 0 or len(raw[start:start + p0["size"]]) == p0["size"]
        if p0["method"] == 0:
            assert raw[start:start + p0["size"]] == first  # the browser slices exactly the page

        # a non-ZIP comic gets a page bundle built in the background
        comic.file_ext = ".cbr"
        status = offline.info(comic)
        for _ in range(100):
            if status["state"] != "preparing":
                break
            _time.sleep(0.05)
            status = offline.info(comic)
        assert status["state"] == "ready" and status["source"] == "bundle" and len(status["pages"]) == 3
        comic.file_ext = ".cbz"


def test_offline_progress_does_not_overwrite_newer_reading(libs):  # noqa: F811
    from datetime import timedelta

    from app.models import utcnow

    from app.api.comics import ProgressIn, save_progress

    path = make_cbz(libs / "Comics" / "Offline" / "Offline 002.cbz", pages=10)
    with session_scope() as db:
        comic = import_file(db, path)
        user = _user(db)
        save_progress(comic.id, ProgressIn(page=7), db, user)  # read on another device just now
        stale = save_progress(comic.id, ProgressIn(page=3, at=utcnow() - timedelta(hours=1)), db, user)
        assert stale["page"] == 7
        fresh = save_progress(comic.id, ProgressIn(page=8, at=utcnow() + timedelta(seconds=5)), db, user)
        assert fresh["page"] == 8



def test_collected_editions_of_one_name_stay_one_series(libs):  # noqa: F811
    v1 = make_cbz(libs / "Comics" / "Classic" / "Agent Classic v01 (2012).cbz")
    v2 = make_cbz(libs / "Comics" / "Classic" / "Agent Classic v02 (2015).cbz")
    with session_scope() as db:
        a, b = import_file(db, v1), import_file(db, v2)
        for comic, start in ((a, 2012), (b, 2015)):
            comic.format, comic.volume = "tpb", start  # ComicInfo <Volume> = the start year of each TPB volume
            assign_series(db, comic, comic.library)
        db.flush()
        assert a.series_id == b.series_id



def test_a_volume_number_already_in_the_series_starts_a_new_one(libs):  # noqa: F811
    paths = {
        "v1": "Agent Saga v01 (2012).cbz", "v2": "Agent Saga v02 (2015).cbz",
        "again": "Agent Saga v01 (2020).cbz", "copy": "Agent Saga v01 (2012) (scan).cbz",
    }
    with session_scope() as db:
        made = {}
        for key, name in paths.items():
            comic = import_file(db, make_cbz(libs / "Comics" / "AgentSaga" / name))
            comic.format = "tpb"
            assign_series(db, comic, comic.library)
            db.flush()
            made[key] = comic
        assert made["v1"].series_id == made["v2"].series_id  # v01 + v02: one series
        assert made["again"].series_id != made["v1"].series_id  # another v01 from 2020: its own series
        assert made["copy"].series_id == made["v1"].series_id  # the same v01 again: stays, a duplicate to review



def test_the_writer_picks_between_runs_but_never_splits_alone(libs):  # noqa: F811
    def tpb(name, number, writer, year):
        comic = import_file(db, make_cbz(libs / "Comics" / "Strange" / name))
        comic.format, comic.number, comic.number_value, comic.year = "tpb", str(number), float(number), year
        comic.creators_json = json.dumps({"writer": [writer]} if writer else {})
        assign_series(db, comic, comic.library)
        db.flush()
        return comic

    with session_scope() as db:
        waid1 = tpb("Strange Doctor Vol. 1 (2015).cbz", 1, "Mark Waid", 2015)
        cates1 = tpb("Strange Doctor Vol. 1 (2018).cbz", 1, "Donny Cates", 2018)  # Vol. 1 again, another year
        assert cates1.series_id != waid1.series_id
        cates2 = tpb("Strange Doctor Vol. 2 (2019).cbz", 2, "Donny Cates", 2019)  # joins the run of its writer
        assert cates2.series_id == cates1.series_id
        waid2 = tpb("Strange Doctor Vol. 2 (2016).cbz", 2, "Chip Zdarsky", 2016)  # rotating writer: no split
        assert waid2.series_id == waid1.series_id



def test_update_task_fills_only_the_creators(libs, monkeypatch):  # noqa: F811
    from app import jobs, settings_store
    from app.services import comicvine, proposals, upgrades

    path = make_cbz(libs / "Comics" / "Gaps" / "Gaps Classic v01 (2012).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cv_volume_id, comic.meta_status, comic.number, comic.title = 9001, "volume", "1", "Kept title"
        comic.creators_json = "{}"
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        db.flush()
        assert comic.id in upgrades.creators_missing(db)
        assert any(t["key"] == "creators" and t["count"] >= 1 for t in upgrades.report(db))
        cid = comic.id

    class FakeCv:
        def __init__(self, *_a): ...
        def find_issue(self, volume_id, number): return {"id": 77} if (volume_id, number) == (9001, "1") else None
        def issue(self, _id): return {"id": 77, "name": "Other title", "issue_number": "1", "volume": {"id": 9001},
                                      "person_credits": [{"name": "Jim Steranko", "role": "writer, penciler"}]}

    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    try:
        out = jobs.HANDLERS["fill_creators"](Ctx(), {})
        assert out.startswith("Found writers for")
        with session_scope() as db:
            comic = db.get(Comic, cid)
            assert comic.creators_json == "{}"  # proposed only: nothing changes before the review
            assert cid not in upgrades.creators_missing(db)  # tried once: not counted again
            assert next(t for t in upgrades.report(db) if t["key"] == "creators")["proposals"] >= 1
            mine = [p for p in proposals.listing(db, "creators") if p["comic_id"] == cid]
            assert len(mine) == 1 and mine[0]["payload"]["writer"] == ["Jim Steranko"]
            assert proposals.apply(db, [mine[0]["id"]]) == {"applied": 1, "skipped": 0}
            comic = db.get(Comic, cid)
            creators = json.loads(comic.creators_json)
            assert creators["writer"] == ["Jim Steranko"] and comic.title == "Kept title"  # only creators changed
            assert "Jim Steranko" in Path(comic.path + ".comicvine.json").read_text()  # the sidecar too
            assert cid not in proposals.pending_comic_ids(db, "creators")
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            proposals.reject(db, [p["id"] for p in proposals.listing(db, "creators")])  # other tests' comics


def test_update_task_pending_counts_only_comics_without_a_writer(libs):  # noqa: F811
    from app import settings_store
    from app.services import upgrades

    with session_scope() as db:
        made = {}
        for name, creators in [("empty", "{}"), ("blank", '{"writer": []}'),
                               ("artist", '{"penciler": ["A"]}'), ("writer", '{"writer": ["W"]}'),
                               ("checked", "{}")]:
            comic = import_file(db, make_cbz(libs / "Comics" / "Pending" / f"Pending {name} 001.cbz"))
            comic.cv_volume_id, comic.creators_json = 9200, creators
            made[name] = comic.id
        db.flush()
        upgrades.mark_checked(db, "creators", [made["checked"]])
        missing = set(upgrades.creators_missing(db))
        assert {made[k] for k in ("empty", "blank", "artist")} <= missing
        assert made["writer"] not in missing and made["checked"] not in missing  # has a writer / tried once
        settings_store.set_setting(db, upgrades.DISMISSED, [])
        # counts={}: proposals other tests left waiting in the shared database count on their own; this test is
        # about the task, so it compares with itself instead of a global total
        row = next(t for t in upgrades.report(db, {}) if t["key"] == "creators")
        assert row["count"] >= 3 and not row["dismissed"]
        before = upgrades.pending(db, {})
        upgrades.dismiss(db, "creators")
        assert upgrades.pending(db, {}) == before - 1
        settings_store.set_setting(db, upgrades.DISMISSED, [])
        upgrades.mark_checked(db, "creators", list(made.values()))  # leave nothing behind for other tests


def test_update_task_marks_every_tried_comic_even_when_stopped(libs, monkeypatch):  # noqa: F811
    from app import jobs, settings_store
    from app.services import comicvine, proposals, upgrades

    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = {}
        for n in range(1, 31):
            comic = import_file(db, make_cbz(libs / "Comics" / "Batch" / f"Batch {n:03d}.cbz"))
            comic.cv_volume_id, comic.number, comic.creators_json = 9300, str(n), "{}"
            ids[str(n)] = comic.id
    asked: list[str] = []
    stopped: list[bool] = []

    class FakeCv:
        def __init__(self, *_a): ...
        def find_issue(self, volume_id, number):
            if volume_id != 9300:
                return None
            if len(asked) == 25 and not stopped:
                stopped.append(True)
                raise comicvine.ComicVineLimit()
            asked.append(number)
            return {"id": 1000 + int(number)} if int(number) % 2 else None  # odd numbers have an issue
        def issue(self, _id): return {"id": _id, "issue_number": "1", "volume": {"id": 9300},
                                      "person_credits": [{"name": "Some Writer", "role": "writer"}]}

    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    try:
        assert jobs.HANDLERS["fill_creators"](Ctx(), {}).startswith("Stopped:")
        with session_scope() as db:
            checked = set(settings_store.get_setting(db, "_upgrade_checked_creators"))
            assert len(asked) == 25 and {ids[n] for n in asked} <= checked  # past the batch of 20, too
            assert not {ids[n] for n in ids if n not in asked} & checked  # not tried: still pending
        assert jobs.HANDLERS["fill_creators"](Ctx(), {}).startswith("Found writers for")  # the rest
        with session_scope() as db:
            assert set(ids.values()) <= set(settings_store.get_setting(db, "_upgrade_checked_creators"))
            assert not set(ids.values()) & set(upgrades.creators_missing(db))
            assert db.get(Comic, ids["1"]).creators_json == "{}"  # proposed only: waits for review
            assert ids["1"] in proposals.pending_comic_ids(db, "creators")
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            proposals.reject(db, [p["id"] for p in proposals.listing(db, "creators")])


def test_auth_status_counts_proposals_once_with_the_same_numbers(libs, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from app import settings_store
    from app.api.auth import auth_status
    from app.services import proposals, upgrades

    waiting = {"creators": 2, "descriptions": 3}
    calls: list[int] = []

    def counts(_db):
        calls.append(1)
        return dict(waiting)

    monkeypatch.setattr(proposals, "counts", counts)
    # only proposals count here: files earlier tests left (books, collected editions) must not add a task
    monkeypatch.setattr(upgrades, "TASKS", [dict(t, count=lambda _db: []) for t in upgrades.TASKS])
    admin = SimpleNamespace(id=1, username="admin", is_admin=True)
    with session_scope() as db:
        settings_store.set_setting(db, upgrades.DISMISSED, [])
        expected_upgrades = upgrades.pending(db)  # the standalone answer (counts proposals itself)
        calls.clear()
        status = auth_status(db, admin)
        assert calls == [1]  # one proposals count per /auth/status
        assert status["upgrades_pending"] == expected_upgrades
        assert status["proposals_pending"] == 5
        # "creators" has proposals (counted as its task), "descriptions" is a kind of its own
        assert expected_upgrades == 2
        assert auth_status(db, None)["upgrades_pending"] == 0 and auth_status(db, None)["proposals_pending"] == 0


def _manga_library(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga")
        db.add(lib)
        db.flush()
    return lib


def test_manga_reads_right_to_left_despite_an_old_sidecar(libs):  # noqa: F811
    from app.services import sidecar

    with session_scope() as db:
        _manga_library(db, libs)
    plain = make_cbz(libs / "Manga" / "Berserk" / "Berserk v01.cbz")
    chosen = make_cbz(libs / "Manga" / "Berserk" / "Berserk v02.cbz")
    # sidecars written while the files sat in Dump (left to right); only the second direction was chosen by hand
    for path, locked in ((plain, []), (chosen, ["reading_direction"])):
        sidecar.sidecar_path(path).write_text(json.dumps(
            {"schema": sidecar.SCHEMA, "kind": "comic", "reading_direction": "ltr", "locked_fields": locked}))
    with session_scope() as db:
        assert import_file(db, plain).reading_direction == "rtl"
        assert import_file(db, chosen).reading_direction == "ltr"


def test_migration_turns_unlocked_manga_right_to_left(libs):  # noqa: F811
    from app import migrations
    from app.db import get_engine

    with session_scope() as db:
        _manga_library(db, libs)
        a = import_file(db, make_cbz(libs / "Manga" / "Akira" / "Akira v01.cbz"))
        b = import_file(db, make_cbz(libs / "Manga" / "Akira" / "Akira v02.cbz"))
        comic = import_file(db, make_cbz(libs / "Comics" / "Mig" / "Mig 001.cbz"))
        a.reading_direction = "ltr"
        b.reading_direction, b.locked_fields_json = "ltr", json.dumps(["reading_direction"])
        ids = a.id, b.id, comic.id
    migrations.run(get_engine())
    with session_scope() as db:
        assert [db.get(Comic, i).reading_direction for i in ids] == ["rtl", "ltr", "ltr"]


def test_manga_in_dump_reads_right_to_left(libs):  # noqa: F811
    from app.api.comics import ComicEdit, edit_comic

    with session_scope() as db:
        hinted = import_file(db, make_cbz(libs / "Dump" / "Manga" / "Dandadan v01.cbz"))
        plain = import_file(db, make_cbz(libs / "Dump" / "Sakamoto Days v01 (2022) (Digital).cbz"))
        assert hinted.reading_direction == "rtl" and plain.reading_direction == "ltr"
        db.commit()
        from types import SimpleNamespace

        admin = SimpleNamespace(id=_user(db).id, username="admin", is_admin=True)  # 0.46: the Dump is the admin's
        edit_comic(plain.id, ComicEdit(publisher_name="Shueisha"), db, admin)  # a manga publisher
        assert db.get(Comic, plain.id).reading_direction == "rtl"
        chosen = import_file(db, make_cbz(libs / "Dump" / "Sakamoto Days v02 (2022) (Digital).cbz"))
        db.commit()
        edit_comic(chosen.id, ComicEdit(publisher_name="Viz Media", reading_direction="ltr"), db, admin)
        assert db.get(Comic, chosen.id).reading_direction == "ltr"  # the user's choice stays


def test_startup_turns_known_manga_in_dump_right_to_left(libs):  # noqa: F811
    from app.services.library import fix_dump_manga_direction

    with session_scope() as db:
        old = import_file(db, make_cbz(libs / "Dump" / "Old Manga v01.cbz"))
        comic = import_file(db, make_cbz(libs / "Dump" / "Old Comic 001.cbz"))
        old.publisher_name, comic.publisher_name = "Kodansha", "Marvel"
        db.flush()
        assert fix_dump_manga_direction(db) >= 1
        assert (old.reading_direction, comic.reading_direction) == ("rtl", "ltr")


def test_volume_people_become_the_series_authors(libs):  # noqa: F811
    from app.models import CvCache
    from app.services.comicvine import metadata_from_volume, volume_authors, volume_cache_key
    from app.models import utcnow
    from app.services.library import fill_authors_from_cached_volumes

    volume = {"id": 135095, "name": "Sakamoto Days", "people": [
        {"name": "Yuto Suzuki", "count": 28}, {"name": "Translator", "count": 3}]}
    from app.services.comicvine import CvMetadata
    from app.services.library import apply_cv, drop_volume_authors_outside_manga

    assert volume_authors(volume) == ["Yuto Suzuki"]
    meta = metadata_from_volume(volume)
    assert meta.volume_authors == ["Yuto Suzuki"] and meta.creators == {}
    with session_scope() as db:
        _manga_library(db, libs)
        old = import_file(db, make_cbz(libs / "Manga" / "Sakamoto" / "Sakamoto Days v01.cbz"))
        western = import_file(db, make_cbz(libs / "Comics" / "Longrun" / "Longrun 001.cbz"))
        old.cv_volume_id = western.cv_volume_id = 135095  # matched before the app read the volume's people
        db.add(CvCache(key=volume_cache_key(135095), payload=json.dumps(volume), fetched_at=utcnow()))
        db.flush()
        assert fill_authors_from_cached_volumes(db) == 1  # the manga only
        assert json.loads(old.creators_json) == {"author": ["Yuto Suzuki"]}
        assert json.loads(western.creators_json or "{}") == {}
        # a Western run's busiest "people" are often letterers: a match never makes them the author
        apply_cv(db, western, CvMetadata(cv_volume_id=135095, volume_authors=["A Letterer"], status="volume"),
                 western.library, overwrite=False)
        assert "author" not in json.loads(western.creators_json or "{}")
        # ... and what an earlier build stored that way is dropped once (hand-typed names stay)
        western.creators_json = json.dumps({"author": ["A Letterer"], "writer": ["W"]})
        typed = import_file(db, make_cbz(libs / "Comics" / "Longrun" / "Longrun 002.cbz"))
        typed.creators_json, typed.locked_fields_json = json.dumps({"author": ["Me"]}), json.dumps(["creators"])
        db.flush()
        assert drop_volume_authors_outside_manga(db) == 1
        assert json.loads(western.creators_json) == {"writer": ["W"]}
        assert json.loads(typed.creators_json) == {"author": ["Me"]}


def test_new_manga_volumes_are_tracked(libs):  # noqa: F811
    from app import settings_store
    from app.api.library import get_series, new_volumes_shelf
    from app.services import releases

    class FakeCv:
        calls = 0

        def volume_issues(self, volume_id):
            FakeCv.calls += 1
            return [{"id": i, "issue_number": str(i), "store_date": d, "site_detail_url": f"cv/{i}"}
                    for i, d in ((1, "2020-01-01"), (2, "2020-06-01"), (3, "2021-01-01"), (4, "2099-01-01"))]

    with session_scope() as db:
        _manga_library(db, libs)
        comics = [import_file(db, make_cbz(libs / "Manga" / "Tracked" / f"Tracked v0{n}.cbz")) for n in (1, 2)]
        for c in comics:
            c.cv_volume_id = 777
        db.flush()
        series = db.get(Series, comics[0].series_id)
        assert comics[0].format == "manga" and series in releases.due_series(db)  # a tankobon volume
        assert releases.check_series(db, FakeCv(), series) is True
        assert series not in releases.due_series(db)  # checked: waits a week
        # v03 is out, v04 is announced
        assert [v["number"] for v in releases.new_volumes(series, comics, upcoming=True)] == ["3", "4"]
        user = _user(db)
        shelf = new_volumes_shelf(db, user)
        assert [s["id"] for s in shelf] == [series.id] and [v["number"] for v in shelf[0]["new_volumes"]] == ["3"]
        assert [v["number"] for v in get_series(series.id, db, user)["new_volumes"]] == ["3", "4"]
        db.commit()
        # the user gets v03: it drops out without a new ComicVine call
        import_file(db, make_cbz(libs / "Manga" / "Tracked" / "Tracked v03.cbz"))
        db.flush()
        assert new_volumes_shelf(db, user) == [] and FakeCv.calls == 1
        settings_store.set_setting(db, "track_new_volumes", False)
        assert get_series(series.id, db, user)["new_volumes"] == []
        settings_store.set_setting(db, "track_new_volumes", True)
        db.commit()


def test_startup_clears_placeholder_numbers(libs):  # noqa: F811
    from app.services.library import clear_placeholder_numbers

    with session_scope() as db:
        plain = import_file(db, make_cbz(libs / "Comics" / "Holder" / "Holder (2010).cbz"))
        kept = import_file(db, make_cbz(libs / "Comics" / "Holder" / "Holder Two (2010).cbz"))
        plain.number, plain.volume = "[nn]", 76454
        kept.number, kept.locked_fields_json = "[nn]", json.dumps(["number"])  # typed by hand: stays
        db.flush()
        assert clear_placeholder_numbers(db) >= 1
        assert (plain.number, plain.volume, plain.number_kind) == (None, None, "none")
        assert kept.number == "[nn]"


def test_creators_edited_by_hand_stay(libs):  # noqa: F811
    from app.api.comics import ComicEdit, edit_comic
    from app.services.comicvine import CvMetadata
    from app.services.library import apply_cv
    from app.services.upgrades import creators_missing

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Hand" / "Hand 001.cbz"))
        comic.cv_volume_id = 4242
        db.commit()
        edit_comic(comic.id, ComicEdit(creators={"writer": [" Ann ", "Ann", ""], "artist": ["Bo"], "inker": []}),
                   db, _user(db))
        assert json.loads(comic.creators_json) == {"writer": ["Ann"], "artist": ["Bo"]}
        apply_cv(db, comic, CvMetadata(cv_volume_id=4242, creators={"writer": ["Someone Else"]}, status="volume"),
                 comic.library, overwrite=False)
        assert json.loads(comic.creators_json)["writer"] == ["Ann"]
        edit_comic(comic.id, ComicEdit(creators={}), db, _user(db))  # all removed by hand: no writer proposal
        assert comic.id not in creators_missing(db)


def test_one_comic_series_shares_its_description(libs):  # noqa: F811
    from app.api.comics import ComicEdit, edit_comic

    with session_scope() as db:
        solo = import_file(db, make_cbz(libs / "Comics" / "Solo" / "Solo Story (2020).cbz"))
        db.commit()
        series = db.get(Series, solo.series_id)
        edit_series(series.id, SeriesEdit(description="A series text."), db, _user(db))
        assert solo.summary == "A series text." and "summary" in json.loads(solo.locked_fields_json)
        other = import_file(db, make_cbz(libs / "Comics" / "Duo" / "Duo Story (2021).cbz"))
        db.commit()
        edit_comic(other.id, ComicEdit(summary="The comic's own text."), db, _user(db))
        assert db.get(Series, other.series_id).description == "The comic's own text."


def test_front_line_shows_universe_heroes_and_writer(libs):  # noqa: F811
    from app.api.comics import get_comic
    from app.api.library import get_series
    from app.services.library import default_universe, main_characters

    assert default_universe("Batman", "DC Comics", "comic") == "DC Universe"
    assert default_universe("Sakamoto Days", "Shueisha", "manga") == "Sakamoto Days"
    assert default_universe("Saga", "Image", "comic") is None
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Front" / "Batman - Gargoyle (2024).cbz"))
        comic.publisher_name = "DC Comics"
        comic.creators_json = json.dumps({"writer": ["Rafael Grampá"], "artist": ["Rafael Grampá"]})
        set_tags(db, comic, {"character": ["Alfred", "Batman", "Robin", "Gordon", "Penguin"]})
        db.commit()
        assert main_characters(db, "Batman - Gargoyle", {"Alfred": 1, "Batman": 1, "Robin": 1, "Gordon": 1})[0] == "Batman"
        front = get_comic(comic.id, db, _user(db))["front_line"]
        assert front["universe"] == "DC Universe" and front["heroes"][0] == "Batman" and len(front["heroes"]) == 3
        assert front["creators"] == ["Rafael Grampá"]
        series = db.get(Series, comic.series_id)
        edit_series(series.id, SeriesEdit(universe="Absolute Universe"), db, _user(db))
        front = get_series(series.id, db, _user(db))["front_line"]
        assert front["universe"] == "Absolute Universe" and front["universe_custom"]


def test_collected_issues_suggested_from_comicvine(libs, monkeypatch):  # noqa: F811

    from app.api import comics as comics_api

    class FakeCv:
        def issue(self, issue_id):
            return {"id": issue_id, "issue_number": "1", "volume": {"id": 1},
                    "description": "<p>Collects Saga #1-6.</p>"}

    monkeypatch.setattr(comics_api, "_cv", lambda db: FakeCv())
    with session_scope() as db:
        tpb = import_file(db, make_cbz(libs / "Comics" / "Saga" / "Saga v01 (2012) (TPB).cbz"))
        tpb.format, tpb.cv_issue_id = "tpb", 777
        db.commit()
        out = comics_api.suggest_collected(tpb.id, "comicvine", "en", None, db, _user(db))
        assert out["labels"] == ["Saga #1–6"]
        assert tpb.collected_json in (None, "[]") or "Saga" not in tpb.collected_json  # nothing saved


def test_edited_proposals_apply_as_hand_edits(libs, monkeypatch):  # noqa: F811

    from app.api import admin as admin_api
    from app.models import Proposal
    from app.services import proposals

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Owls" / "Owls Compendium (2026).cbz"))
        comic.creators_json = json.dumps({"artist": ["Old Name"]})
        proposals.add(db, "creators", comic.id, {"artist": ["A", "B", "C", "D", "E"], "writer": ["W"]}, "comicvine")
        db.commit()
        pid = db.scalar(select(Proposal.id).where(Proposal.comic_id == comic.id))
        monkeypatch.setattr("app.services.ai.refine_proposal",
                            lambda settings, c, kind, draft, instruction: {"artist": ["A"], "writer": draft["writer"]})
        monkeypatch.setattr(admin_api.settings_store, "provider_chain", lambda db, provider, lang=None: [{}])
        out = admin_api.ai_proposal(pid, admin_api.ProposalAi(instruction="main artist only"), db, _user(db))
        assert out["payload"] == {"artist": ["A"], "writer": ["W"]}  # only a suggestion: nothing stored yet
        assert proposals.listing(db, "creators")[-1]["edited"] is False
        admin_api.edit_proposal(pid, admin_api.ProposalEdit(payload={"artist": [" A ", ""], "writer": ["W"], "bogus": ["x"]}),
                                db, _user(db))
        assert proposals.apply(db, [pid]) == {"applied": 1, "skipped": 0}
        db.refresh(comic)
        assert json.loads(comic.creators_json) == {"artist": ["A"], "writer": ["W"]}  # the edit replaces "Old Name"
        assert "creators" in json.loads(comic.locked_fields_json)


def test_ai_fills_missing_writers_as_proposals(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import proposals, upgrades

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Nobody" / "Nobody Knows 001.cbz"))
        db.commit()
        cid = comic.id
        assert cid in upgrades.creators_missing_for_ai(db)  # no ComicVine link needed
    monkeypatch.setattr(jobs.settings_store, "provider_settings", lambda db, provider: {"_provider_id": "p1"})
    monkeypatch.setattr("app.services.ai.refine_proposal",
                        lambda settings, c, kind, draft, instruction: {"writer": ["Ann"]} if c.id == cid else {})

    class Ctx:
        job_id = 1

        def update(self, **kw):
            pass

        def fail_item(self, *a):
            pass

    jobs.HANDLERS["fill_creators"](Ctx(), {"source": "ai", "provider": "p1"})
    with session_scope() as db:
        row = [r for r in proposals.listing(db, "creators") if r["comic_id"] == cid][0]
        assert row["payload"] == {"writer": ["Ann"]} and row["source"] == "ai:p1"
        assert json.loads(db.get(Comic, cid).creators_json or "{}") == {}  # nothing applied before review



def test_new_volume_check_skips_unlinked_and_numberless_series(libs):  # noqa: F811
    from app.services import releases

    class FakeCv:
        calls = 0

        def volume_issues(self, volume_id):
            FakeCv.calls += 1
            return [{"id": 1, "issue_number": "1", "store_date": "2020-01-01"}, {"id": 2, "issue_number": "2", "store_date": "2021-01-01"}]

    with session_scope() as db:
        _manga_library(db, libs)
        unlinked = import_file(db, make_cbz(libs / "Manga" / "Nolink" / "Nolink v01.cbz"))
        numberless = import_file(db, make_cbz(libs / "Manga" / "Oneshot" / "Oneshot Story.cbz"))
        numberless.cv_volume_id = 4242
        db.flush()
        due = {s.id for s in releases.due_series(db)}
        assert unlinked.series_id not in due  # nothing to ask ComicVine about
        assert numberless.series_id in due
        series = db.get(Series, numberless.series_id)
        assert releases.check_series(db, FakeCv(), series) is False and FakeCv.calls == 0
        assert releases.new_volumes(series, [numberless], upcoming=True) == []  # not "2 new volumes"
        assert series.id not in {s.id for s in releases.due_series(db)}  # counted as checked


def test_edited_description_proposal_wins_over_a_locked_summary(libs):  # noqa: F811
    from app.models import Proposal
    from app.services import proposals

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Locked" / "Locked Summary 001.cbz"))
        comic.summary, comic.locked_fields_json = "Typed by hand.", json.dumps(["summary"])
        proposals.add(db, "description", comic.id, {"text": "From the AI."}, "ai:p1")
        proposals.add(db, "description", comic.id, {"text": "From ComicVine."}, "comicvine")
        db.commit()
        ai_row, cv_row = db.scalars(select(Proposal).where(Proposal.comic_id == comic.id).order_by(Proposal.id)).all()
        proposals.edit(db, ai_row, {"text": "My final text."})
        assert proposals.apply(db, [cv_row.id]) == {"applied": 0, "skipped": 1}  # a found text never replaces a hand edit
        assert proposals.apply(db, [ai_row.id]) == {"applied": 1, "skipped": 0}  # the admin's own version does
        assert comic.summary == "My final text."


def test_ai_writer_fill_asks_each_comic_once(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import proposals, upgrades

    with session_scope() as db:
        _manga_library(db, libs)
        unknown = import_file(db, make_cbz(libs / "Comics" / "Unknown" / "Unknown 001.cbz"))
        manga = import_file(db, make_cbz(libs / "Manga" / "Authored" / "Authored v01.cbz"))
        manga.creators_json = json.dumps({"author": ["Mangaka"]})
        db.commit()
        uid = unknown.id
        assert manga.id not in upgrades.creators_missing_for_ai(db)  # an author is the writer
        assert manga.id not in upgrades.creators_missing(db)
    monkeypatch.setattr(jobs.settings_store, "provider_settings", lambda db, provider: {"_provider_id": "p1"})
    asked = []
    monkeypatch.setattr("app.services.ai.refine_proposal",
                        lambda settings, c, kind, draft, instruction: asked.append(c.id) or {"writer": [" Ann ", "Ann"]} if c.id != uid else asked.append(c.id) or {})

    class Ctx:
        job_id = 2

        def update(self, **kw):
            pass

        def fail_item(self, *a):
            pass

    jobs.HANDLERS["fill_creators"](Ctx(), {"source": "ai", "provider": "p1"})
    first = asked.count(uid)
    assert first == 1
    jobs.HANDLERS["fill_creators"](Ctx(), {"source": "ai", "provider": "p1"})
    assert asked.count(uid) == 1  # "unknown" is not asked (and paid) again
    with session_scope() as db:
        for row in proposals.listing(db, "creators"):
            assert row["payload"].get("writer", []) != [" Ann ", "Ann"]  # cleaned: trimmed and deduplicated
