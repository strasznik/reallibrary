"""0.36 (A3): the sidebar polls one endpoint of SQL counts, and no GET reads a file or writes for cover sizes any
more: the duplicates page and the Dump's "replace" ask the ``cover_sizes`` job, which reads each cover once (an
unreadable one is remembered, not read again on every poll). Made-up names only."""

from contextlib import contextmanager

from sqlalchemy import event, select

from app import jobs
from app.api import admin, library, manage
from app.api.common import quality_dict
from app.db import get_engine, session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, TagSuggestion, User
from app.services import pages
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground


@contextmanager
def statements():
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_a):
        if foreground():
            seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _admin(db) -> User:
    user = db.scalar(select(User).where(User.username == "polling-admin"))
    if user is None:
        user = User(username="polling-admin", password_hash="x", is_admin=True)
        db.add(user)
        db.flush()
    return user


def _group(db, libs, name: str) -> tuple[int, list[int]]:  # noqa: F811
    comics = [import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001 ({i}).cbz")) for i in range(2)]
    for c in comics:
        c.cover_width = c.cover_height = None  # scanned by a version that kept no sizes
    g = DuplicateGroup(reason="same_issue", signature=f"same_issue:{name}")
    g.members = [DuplicateMember(comic_id=c.id) for c in comics]
    db.add(g)
    db.commit()
    return g.id, [c.id for c in comics]


def test_duplicates_get_reads_no_file_and_writes_nothing(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _gid, ids = _group(db, libs, "Pollsize")
        user = _admin(db)
    pages.take_wanted_cover_sizes()
    reads = []
    monkeypatch.setattr(pages, "read_page_direct", lambda *a, **kw: reads.append(a) or (b"", ".jpg"))
    with session_scope() as db:
        user = db.get(User, user.id)
        with statements() as seen:
            groups = manage.list_duplicates(status="pending", db=db, user=user)
        db.rollback()
    assert any(g["members"][0]["id"] in ids for g in groups)
    assert reads == []
    assert not [s for s in seen if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    with session_scope() as db:
        assert all(db.get(Comic, i).cover_width is None for i in ids)
    assert set(ids) <= set(pages.take_wanted_cover_sizes())  # handed to the job instead


def test_cover_sizes_job_reads_once_and_remembers_a_broken_cover(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _gid, (good, broken) = _group(db, libs, "Sizejob")
    real = pages.read_page_direct
    reads: list[int] = []

    def read(comic, index, pdf_width=1800):
        reads.append(comic.id)
        if comic.id == broken:
            raise OSError("unreadable")
        return real(comic, index, pdf_width)

    monkeypatch.setattr(pages, "read_page_direct", read)
    jobs.HANDLERS["cover_sizes"](jobs.JobContext(0), {"comic_ids": [good, broken]})
    with session_scope() as db:
        g, b = db.get(Comic, good), db.get(Comic, broken)
        assert (g.cover_width, g.cover_height) == (60, 90)
        assert (b.cover_width, b.cover_height) == (0, 0)
        assert quality_dict(b)["width"] is None  # shown as unknown, as before
        assert not pages.needs_cover_dimensions(b)
    jobs.HANDLERS["cover_sizes"](jobs.JobContext(0), {"comic_ids": [good, broken]})
    assert sorted(reads) == sorted([good, broken])  # the second run read nothing


def test_scheduler_hands_wanted_sizes_to_one_job(libs, monkeypatch):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p)) or 1)
    pages.take_wanted_cover_sizes()
    assert jobs.queue_cover_sizes() is None and queued == []  # nothing asked: no job
    with session_scope() as db:
        _gid, ids = _group(db, libs, "Sizequeue")
        pages.want_cover_sizes([db.get(Comic, i) for i in ids])
    jobs.queue_cover_sizes()
    assert queued == [("cover_sizes", {"comic_ids": sorted(ids)})]
    assert "cover_sizes" in jobs.MERGE_LISTS and "cover_sizes" in jobs.AUTO_RESUME
    assert "cover_sizes" not in jobs.FILE_CHANGING


def test_duplicates_job_queues_sizes_of_pending_groups(libs, monkeypatch):  # noqa: F811
    queued = []
    with session_scope() as db:
        _gid, ids = _group(db, libs, "Sizedetect")
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p)) or 1)
    jobs.HANDLERS["duplicates"](jobs.JobContext(0), {})
    sized = [p["comic_ids"] for t, p in queued if t == "cover_sizes"]
    assert sized and set(ids) <= set(sized[0])


def test_badges_match_the_lists(libs):  # noqa: F811
    with session_scope() as db:
        _group(db, libs, "Badgecount")
        user = _admin(db)
        c = db.scalar(select(Comic).where(Comic.missing.is_(False)).limit(1))
        for key in ("badgehero", "badgevillain"):
            if db.scalar(select(TagSuggestion).where(TagSuggestion.tag_key == key)) is None:
                db.add(TagSuggestion(tag_name=key.title(), tag_key=key, comic_id=c.id))
        db.commit()
        out = admin.badges(db=db, user=user)
        assert out["duplicates"] == len(manage.list_duplicates(status="pending", db=db, user=user))
        assert out["tag_suggestions"] == len(library.tag_suggestions(db=db, user=user))
        assert out["trash"] == manage.trash_summary(db=db, user=user)["count"]
        assert out["duplicates"] >= 1 and out["tag_suggestions"] >= 2
        db.rollback()


def test_tag_suggestions_no_query_per_suggestion(libs):  # noqa: F811
    with session_scope() as db:
        user = _admin(db)
        # with a series each: the one query for all of their series is among the few too
        comics = list(db.scalars(select(Comic).where(Comic.missing.is_(False), Comic.series_id.is_not(None)).limit(6)))
        assert len(comics) >= 4

        def count() -> int:
            with statements() as seen:
                library.tag_suggestions(db=db, user=user)
            return len(seen)

        db.add(TagSuggestion(tag_name="Fewsug", tag_key="fewsug", comic_id=comics[0].id))
        db.commit()
        db.expire_all()
        few = count()
        for c in comics[1:]:
            db.add(TagSuggestion(tag_name="Fewsug", tag_key="fewsug", comic_id=c.id))
        db.commit()
        db.expire_all()
        assert count() == few
