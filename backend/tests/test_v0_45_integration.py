"""0.45 integration: the ComicVine ban handling and the AI fill's stop-at-once on an unreachable last provider do
not fight. A ComicVine ban is no AI provider failure (no back-off, no stop). (0.46: the ComicVine pass of
the marked comics and its tests are gone; fill_after_ban replaced it.)"""

from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic
from app.services import ai_fill, comicvine
from tests.test_comicvine_ban import _ai_setup, _pending, http  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.query_threads import foreground


class FailCtx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append(item_id)


def _clear_pending():
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.cv_pending.is_(True))):
            c.cv_pending = False
        settings_store.set_setting(db, "comicvine_api_key", "")


def test_a_comicvine_ban_is_no_ai_failure(libs, http, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    _ai_setup(monkeypatch, key="integration-key-0001")
    ids = _pending(libs, "Integration Saga", "Integration Saga Vol. 01 (2010).cbz",
                   "Integration Saga Vol. 02 (2011).cbz")
    ctx = FailCtx()
    try:
        msg = jobs.HANDLERS["ai_fill"](ctx, {})
        assert comicvine.pause_reason() == "blocked"  # the ban paused ComicVine
        assert "Stopped" not in msg and ctx.failed == []  # the AI went on alone, nothing failed
        assert not ai_fill.backing_off()  # and the automatic fill does not back off: the AI answered
        with session_scope() as db:
            assert all(db.get(Comic, cid).meta_status == "ai" for cid in ids)
            assert all(db.get(Comic, cid).cv_pending for cid in ids)
    finally:
        _clear_pending()


# --- follow-up (a): library._pick_run answers from a grouping pass ---------------------------------------------

def test_pick_run_reads_no_series_inside_a_grouping_pass(libs, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from sqlalchemy import event

    from app.models import Library, Series
    from app.services import organizer
    from app.services.library import _pick_run

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        db.add_all([Series(library_id=lib.id, key="pickpass@2001", name="Pick Pass", year=2001),
                    Series(library_id=lib.id, key="pickpass", name="Pick Pass", year=1990)])
        db.commit()
    stand_in = SimpleNamespace(id=-1, format="issue", number_value=3.0, cv_volume_id=None, language="en",
                               title=None, year=2002, volume=None, creators_json=None)

    def series_queries(db, fn):
        seen = []

        def note(conn, cur, st, *a):
            if foreground() and "FROM series" in st and "series.key" in st.replace('"', ""):
                seen.append(st)
        event.listen(db.get_bind(), "before_cursor_execute", note)
        try:
            return fn(), seen
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", note)

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        outside, seen_outside = series_queries(db, lambda: _pick_run(db, stand_in, lib, "pickpass"))
        with organizer.grouping_pass(db):
            inside, seen_inside = series_queries(db, lambda: _pick_run(db, stand_in, lib, "pickpass"))
        assert seen_outside and not seen_inside  # one query outside, none inside the pass
        assert outside is not None and inside is not None and inside.id == outside.id
        # both paths list the runs in id order, so ties break the same way in the Dump list and on accept
        plain = organizer._library_runs(db, lib.id, "pickpass")
        with organizer.grouping_pass(db):
            cached = organizer._library_runs(db, lib.id, "pickpass")
        assert [s.id for s in plain] == [s.id for s in cached] == sorted(s.id for s in plain)
