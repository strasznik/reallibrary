"""0.45: the Dump list's inline proposals and the dump_analyze job may propose the
same file at the same moment; the loser's UNIQUE organize_items.comic_id error means "proposed", never a 500 for
GET /api/dump and never a failed item. Made-up names only."""

from sqlalchemy import delete, select

from app import jobs
from app.api import manage
from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _unproposed(libs, name: str) -> int:  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Dump" / "Race Propose" / f"{name}.cbz"))
        db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id == c.id))
        return c.id


def _racing(real):
    """propose() that loses the race: the other side commits its proposal before this one's commit."""
    def propose(db, comic):
        out = real(db, comic)
        with session_scope() as other:
            if other.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == comic.id)) is None:
                real(other, other.get(Comic, comic.id))
        return out
    return propose


def test_the_dump_list_treats_a_racing_proposal_as_proposed(libs, monkeypatch):  # noqa: F811
    cid = _unproposed(libs, "Race Propose List 001")
    monkeypatch.setattr(manage, "propose", _racing(organizer.propose))
    with session_scope() as db:
        comic = db.get(Comic, cid)
        items: dict = {}
        manage._propose_some(db, [comic], items)  # raised IntegrityError (GET /api/dump answered 500)
        assert cid in items and items[cid].comic_id == cid
        assert len(db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == cid)).all()) == 1


def test_the_analysis_job_treats_a_racing_proposal_as_proposed(libs, monkeypatch):  # noqa: F811
    cid = _unproposed(libs, "Race Propose Job 001")
    monkeypatch.setattr(organizer, "propose", _racing(organizer.propose))
    failed = []

    class Ctx:
        job_id = 0

        def update(self, **kw):
            pass

        def fail_item(self, item_id, error):
            failed.append((item_id, error))

        def yield_point(self, *a, **kw):
            pass

    monkeypatch.setattr(jobs, "yield_point", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "queue_dump_publishers", lambda db: None)
    jobs.HANDLERS["dump_analyze"](Ctx(), {"comic_ids": [cid]})
    assert failed == []
    with session_scope() as db:
        assert len(db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == cid)).all()) == 1
