"""Series cards: "read" when the user finished every comic (existing check), "NEW" when comics came after the user
had finished the whole series. Never-started and half-read series get no NEW. Per user, batched (no query per
series)."""

from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import event, select

from app.api.library import _series_payload, new_since_finished
from app.db import get_engine, session_scope
from app.models import Comic, ReadProgress, Series, User, utcnow
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground

T0 = utcnow() - timedelta(days=30)


def _c(i, days):
    return SimpleNamespace(id=i, added_at=T0 + timedelta(days=days))


def _p(days, completed=True, completed_at=True):
    t = T0 + timedelta(days=days)
    return SimpleNamespace(completed=completed, completed_at=t if completed_at else None, updated_at=t)


def test_rules():
    comics = [_c(1, 0), _c(2, 1), _c(3, 10), _c(4, 11)]
    # finished 1 and 2 on day 5; 3 and 4 came later
    assert new_since_finished(comics, {1: _p(3), 2: _p(5)}) == 2
    # an older version kept no completed_at: the progress time counts
    assert new_since_finished(comics, {1: _p(3, completed_at=False), 2: _p(5, completed_at=False)}) == 2
    # opened the new one: no longer new
    assert new_since_finished(comics, {1: _p(3), 2: _p(5), 3: _p(12, completed=False)}) == 1
    # read everything: nothing new (the read check shows)
    assert new_since_finished(comics, {1: _p(3), 2: _p(5), 3: _p(12), 4: _p(13)}) == 0
    # never started, or 1 of the 2 older ones left unread: no NEW
    assert new_since_finished(comics, {}) == 0
    assert new_since_finished(comics, {2: _p(5)}) == 0


def test_series_payload_per_user_and_batched(libs):  # noqa: F811
    with session_scope() as db:
        comics = [import_file(db, make_cbz(libs / "Comics" / "Newbadge" / f"Newbadge {n:03}.cbz")) for n in (1, 2, 3)]
        for i, c in enumerate(comics):
            c.added_at = T0 + timedelta(days=(0, 1, 10)[i])
            assign_series(db, c, c.library)
        reader = User(username="newbadge-reader", password_hash="x")
        other = User(username="newbadge-other", password_hash="x")
        db.add_all([reader, other])
        db.flush()
        for c, day in ((comics[0], 3), (comics[1], 5)):
            db.add(ReadProgress(user_id=reader.id, comic_id=c.id, page=1, completed=True,
                                completed_at=T0 + timedelta(days=day)))
        db.commit()
        series = db.get(Series, comics[0].series_id)
        assert all(c.series_id == series.id for c in comics)
        mine = _series_payload(db, reader, [series])[0]
        assert mine["new_count"] == 1 and mine["read_count"] == 2
        assert _series_payload(db, other, [series])[0]["new_count"] == 0  # per user

        reader_id = reader.id

        def queries(series_ids):
            count = [0]

            def bump(*a, **kw):
                count[0] += foreground()

            with session_scope() as fresh:
                user = fresh.get(User, reader_id)
                series_list = list(fresh.scalars(select(Series).where(Series.id.in_(series_ids))))
                event.listen(get_engine(), "before_cursor_execute", bump)
                try:
                    _series_payload(fresh, user, series_list)
                finally:
                    event.remove(get_engine(), "before_cursor_execute", bump)
            return count[0]

        for n in range(6):
            c = import_file(db, make_cbz(libs / "Comics" / f"Newbadge Extra {n}" / f"Newbadge Extra {n} 001.cbz"))
            assign_series(db, c, c.library)
        db.commit()
        many = list(db.scalars(select(Series.id)))
        one = queries([series.id])
        # comics and progress in one go: a few lazy loads (publishers, libraries), never one round per series
        assert len(many) >= 7 and one <= 6 and queries(many) < 10 + len(many) // 10
