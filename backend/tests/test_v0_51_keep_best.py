"""0.51: "Keep the best, trash the rest" on the Duplicates page, over every shown group. The copy that stays is
the best version by the 0.43/0.45 ranking (the same order as the page's "Best quality" mark), a full tie keeps a
library copy before a Dump copy, then the oldest; the single group's protections hold (another format of a book, an
attachment, another or an unverified language, a same-content group ignoring the recorded language); the owner's
yes is checked against the plan as it is now; the files go to the app's trash through ONE trash_duplicates job
(restorable), never deleted. Made-up names only."""

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import FMT_ATTACHMENT, Comic, DuplicateGroup, DuplicateMember, Job, TrashItem
from app.services import duplicates, trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


@pytest.fixture(autouse=True)
def _own_groups():
    """The groups a test makes are closed at its end: other tests read every pending group of the shared database
    (test_v0_34_duplicates expects copies alike but for their size, largest first)."""
    from sqlalchemy import func, update

    with session_scope() as db:
        before = db.scalar(select(func.max(DuplicateGroup.id))) or 0
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.id > before, DuplicateGroup.status == "pending")
                   .values(status="resolved"))


def _copies(db, libs, name: str, specs: list[dict], reason: str = "same_issue") -> tuple[int, list[int]]:  # noqa: F811
    """A pending group of one copy per spec ({pages, size, lang, dump, width}); returns (group id, comic ids)."""
    ids = []
    for i, spec in enumerate(specs):
        folder = libs / ("Dump" if spec.get("dump") else "Comics") / name
        comic = import_file(db, make_cbz(folder / f"{name} 001 ({i}).cbz"))
        comic.page_count = spec.get("pages", 20)
        comic.file_size = spec.get("size", 1000)
        comic.language = spec.get("lang")
        if spec.get("width"):
            comic.page_width, comic.page_height = spec["width"], int(spec["width"] * 1.5)
        ids.append(comic.id)
    g = DuplicateGroup(reason=reason, signature=f"{reason}:{name}")
    g.members = [DuplicateMember(comic_id=i) for i in ids]
    db.add(g)
    db.commit()
    return g.id, ids


def _plan(db, group_id: int) -> dict:
    return duplicates.keep_best_plans(db, [group_id])[0]


def _going(plan: dict) -> list[int]:
    return [x["comic_id"] for x in plan["trash"]]


def test_the_best_stays_and_the_rest_goes(libs):  # noqa: F811
    with session_scope() as db:
        gid, (few, most, mid) = _copies(db, libs, "Keepfrog", [{"pages": 18}, {"pages": 24}, {"pages": 22}])
        plan = _plan(db, gid)
        assert plan["best_id"] == most and not plan["tie"]
        assert [x["comic_id"] for x in plan["keep"]] == [most]
        assert sorted(_going(plan)) == sorted([few, mid]) and plan["size"] == 2000
        # the page's "Best quality" mark is the same copy (one order for both)
        assert duplicates.ranked_members(db.get(DuplicateGroup, gid))[0].id == most


def test_ranking_is_transitive_and_ignores_the_input_order(libs):  # noqa: F811
    # 100 ~ 102 ~ 104 pairwise within 3 %, but 100 is not within 3 % of 104: it is a layer below, whatever its size
    specs = [{"pages": 100, "size": 9000}, {"pages": 102, "size": 2000}, {"pages": 104, "size": 1000}]
    with session_scope() as db:
        g1, (small1, mid1, big1) = _copies(db, libs, "Keeptoad", specs)
        g2, (big2, mid2, small2) = _copies(db, libs, "Keepnewt", list(reversed(specs)))
        p1, p2 = _plan(db, g1), _plan(db, g2)
    # 102 and 104 share the top layer, where the exact count comes before the size; 100 pages never stays, despite
    # 9000 bytes
    assert p1["best_id"] == big1 and sorted(_going(p1)) == sorted([small1, mid1])
    assert p2["best_id"] == big2 and sorted(_going(p2)) == sorted([small2, mid2])


def test_a_full_tie_keeps_the_library_copy_then_the_oldest(libs):  # noqa: F811
    with session_scope() as db:
        gid, (dump_copy, lib_copy) = _copies(db, libs, "Keeptie", [{"dump": True}, {}], reason="identical")
        plan = _plan(db, gid)
        assert plan["tie"] and plan["best_id"] == lib_copy and _going(plan) == [dump_copy]
        gid2, (old, new) = _copies(db, libs, "Keeptwo", [{}, {}], reason="identical")
        plan2 = _plan(db, gid2)
        assert plan2["tie"] and plan2["best_id"] == old and _going(plan2) == [new]
        # the list shows the same copy as best
        assert duplicates.ranked_members(db.get(DuplicateGroup, gid))[0].id == lib_copy


def test_the_single_group_protections_hold(libs):  # noqa: F811
    with session_scope() as db:
        # another language next to the best one: another book (the owner's one-file-one-language rule)
        gl, (en, pl, en2) = _copies(db, libs, "Keeplang", [{"pages": 30, "lang": "en"}, {"pages": 20, "lang": "pl"},
                                                           {"pages": 20, "lang": "en"}], reason="similar_cover")
        plan = _plan(db, gl)
        assert plan["best_id"] == en and _going(plan) == [en2]
        assert {x["comic_id"]: x["reason"] for x in plan["keep"]} == {en: None, pl: "Another language"}
        # an unknown language next to a known one: not trashed in bulk
        gu, (known, unknown) = _copies(db, libs, "Keepunk", [{"pages": 30, "lang": "en"}, {"pages": 20}])
        plan = _plan(db, gu)
        assert _going(plan) == [] and plan["keep"][1] == {"comic_id": unknown, "file_size": 1000,
                                                          "reason": "Language not verified"}
        # the same pages: the recorded language is a wrong label, it never protects (0.41)
        gs, (ja, en3) = _copies(db, libs, "Keepsame", [{"pages": 30, "lang": "ja"}, {"pages": 20, "lang": "en"}],
                                reason="same_pages")
        assert _going(_plan(db, gs)) == [en3]
        # another format of a book and an attachment stay
        gb, (book, fmt, att) = _copies(db, libs, "Keepbook", [{"pages": 30}, {"pages": 20}, {"pages": 10}])
        db.get(Comic, fmt).book_id = book
        db.get(Comic, att).format = FMT_ATTACHMENT
        db.commit()
        plan = _plan(db, gb)
        assert _going(plan) == []
        assert {x["comic_id"]: x["reason"] for x in plan["keep"][1:]} == {fmt: "Another format of a book",
                                                                           att: "An attachment of a book"}


def test_the_yes_is_checked_against_the_plan_as_it_is_now(libs):  # noqa: F811
    with session_scope() as db:
        gid, (a, b, c) = _copies(db, libs, "Keepnow", [{"pages": 30}, {"pages": 20}, {"pages": 20}])
        gone, (d, e) = _copies(db, libs, "Keepgone", [{"pages": 30}, {"pages": 20}])
        db.get(DuplicateGroup, gone).status = "ignored"  # the owner said "not duplicates" meanwhile
        db.get(Comic, c).page_count = 40  # a better copy turned up (a page count read again)
        db.commit()
        picks, dropped = duplicates.keep_best_picks(db, [{"group_id": gid, "comic_ids": [b, c, 999999]},
                                                         {"group_id": gone, "comic_ids": [e]}])
    assert picks == [{"group_id": gid, "comic_ids": [b]}]  # c is the best now; 999999 was never in the group
    assert {(x["comic_id"], x["reason"]) for x in dropped} == {
        (c, "Changed since the preview: it stays"), (999999, "Changed since the preview: it stays"),
        (e, "The group is no longer waiting for a decision")}
    assert all("allow_remove_all" not in p for p in picks)


def test_keep_best_api_runs_one_trash_job_into_the_trash(libs):  # noqa: F811
    from tests.test_duplicates_bulk import _client

    from app.main import app

    with session_scope() as db:
        g1, (a1, b1) = _copies(db, libs, "Keepapi", [{"pages": 30}, {"pages": 20}])
        g2, (a2, b2, c2) = _copies(db, libs, "Keepapo", [{"pages": 30, "lang": "en"}, {"pages": 20, "lang": "en"},
                                                         {"pages": 20, "lang": "de"}], reason="similar_cover")
    admin = _client(app, "keepbest-admin", admin=True)
    guest = _client(app, "keepbest-guest", admin=False)
    try:
        body = {"group_ids": [g1, g2]}
        assert guest.post("/api/duplicates/keep-best/preview", json=body, headers=H).status_code == 403
        res = admin.post("/api/duplicates/keep-best/preview", json=body, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["files"] == 2 and out["with_work"] == 2 and out["size"] == 2000
        assert [p["group_id"] for p in out["groups"]] == [g1, g2]
        groups = [{"group_id": p["group_id"], "comic_ids": [x["comic_id"] for x in p["trash"]]} for p in out["groups"]]
        assert admin.post("/api/duplicates/keep-best", json={"groups": []}, headers=H).status_code == 400
        assert guest.post("/api/duplicates/keep-best", json={"groups": groups}, headers=H).status_code == 403
        res = admin.post("/api/duplicates/keep-best", json={"groups": groups}, headers=H)
        assert res.status_code == 200, res.text
        job_id = res.json()["job_id"]
        assert res.json()["queued"] == 2 and res.json()["dropped"] == []
        with session_scope() as db:
            job = db.get(Job, job_id)
            assert job.type == "trash_duplicates" and job.status == "queued"
            assert jobs.lane_of(job.type) == "fast"
        jobs._run(job_id, fast=True)
        # done: a second yes finds nothing left to move
        assert admin.post("/api/duplicates/keep-best", json={"groups": groups}, headers=H).status_code == 409
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    with session_scope() as db:
        assert db.get(Job, job_id).status == "done", db.get(Job, job_id).message
        assert not db.get(Comic, a1).trashed and not db.get(Comic, a2).trashed and not db.get(Comic, c2).trashed
        assert db.get(Comic, b1).trashed and db.get(Comic, b2).trashed
        assert db.get(DuplicateGroup, g1).status == "resolved" and db.get(DuplicateGroup, g2).status == "resolved"
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == b1))
        assert item.reason == "duplicate"  # in the app's trash, restorable
        restored = trash.restore_item(db, item)
        assert not restored.trashed


@pytest.mark.parametrize("status", ["resolved", "ignored"])
def test_only_pending_groups_get_a_plan(libs, status):  # noqa: F811
    with session_scope() as db:
        gid, _ = _copies(db, libs, f"Keepstat{status}", [{"pages": 30}, {"pages": 20}])
        db.get(DuplicateGroup, gid).status = status
        db.commit()
        assert duplicates.keep_best_plans(db, [gid]) == []
