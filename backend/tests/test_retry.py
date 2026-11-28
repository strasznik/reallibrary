import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Job, Library, OrganizeItem
from app.services.retry import preflight
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_retry_skips_items_that_changed(libs):  # noqa: F811
    from app.services.organizer import propose

    keep = make_cbz(libs / "Dump" / "Retry Keep 001.cbz")
    gone = make_cbz(libs / "Dump" / "Retry Gone 001.cbz")
    with session_scope() as db:
        assert db.scalar(select(Library).where(Library.is_dump.is_(True))) is not None
        item_keep = propose(db, import_file(db, keep))
        item_gone = propose(db, import_file(db, gone))
        db.flush()
        job = Job(type="dump_apply", status="done",
                  params_json=json.dumps({"item_ids": [item_keep.id, item_gone.id], "write_comicinfo_items": []}),
                  result_json=json.dumps({"failed": [{"id": item_keep.id, "error": "disk full"},
                                                     {"id": item_gone.id, "error": "disk full"}]}))
        db.add(job)
        db.flush()
        gone.unlink()  # the file disappeared after the failure
        check = preflight(db, job, only_failed=True)
        assert check["retryable"] and check["params"]["item_ids"] == [item_keep.id]
        assert [s["id"] for s in check["skipped"]] == [item_gone.id]
        item_keep.status = "applied"  # applied meanwhile -> nothing left
        assert preflight(db, job, only_failed=True)["retryable"] is False
        db.rollback()
