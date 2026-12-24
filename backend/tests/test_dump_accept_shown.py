"""An accept files what the card showed: a proposal a background job changed after the page read the list waits for the
user's look, the other files of the same accept go."""

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.main import app
from app.models import Comic, Job, OrganizeItem
from app.services import dump_actions, organizer
from tests.test_fast_accept import H, _clean_queues, _drain  # noqa: F401 (fixture)
from tests.test_run_match import _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def client():
    return _admin_client(app)


def _waiting(libs, *names: str) -> dict[str, tuple[int, int]]:  # noqa: F811
    """{file name without its type: (proposal id, comic id)}"""
    with session_scope() as db:
        out = {}
        for name in names:
            comic = import_file(db, make_cbz(libs / "Dump" / f"{name}.cbz"))
            out[name] = organizer.propose(db, comic).id, comic.id
            db.flush()
            out[name] = db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == comic.id)), comic.id
        return out


def _shown(client) -> dict[int, dict]:
    """The cards of the page, by proposal id."""
    return {i["id"]: i for i in client.get("/api/dump", headers=H).json()["items"]}


def _accept(client, ids, cards) -> dict:
    body = {"item_ids": ids, "unchecked_ok": True, "shown": {str(i): cards[i]["shown"] for i in ids if cards[i]["shown"]}}
    res = client.post("/api/dump/apply", json=body, headers=H)
    assert res.status_code == 200, res.text
    return res.json()


def _move(job_id: int) -> None:
    _drain()
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).status == "done"


def _library_run(client, libs, name: str, publisher: str) -> None:  # noqa: F811
    """An accept of another file starts the series in the library, and the job it queues asks the waiting files again."""
    waiting = _waiting(libs, f"{name} 001 (2016)")
    item_id, comic_id = waiting[f"{name} 001 (2016)"]
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, item_id), {"publisher": publisher}, propagate=False)
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
        ids = organizer.reproposal_ids(db, [comic_id])
    job_id = jobs.enqueue("dump_analyze", {"comic_ids": ids})
    _move(job_id)


def test_a_card_a_job_changed_since_waits_for_another_look(client, libs):  # noqa: F811
    waiting = _waiting(libs, "Zz Shown Hero 003 (2016)", "Zz Shown Other 001 (2016)")
    (changed, _), (same, same_comic) = waiting.values()
    cards = _shown(client)
    before = cards[changed]
    _library_run(client, libs, "Zz Shown Hero", "Zz Shown House")

    answer = _accept(client, [changed, same], cards)
    assert answer["changed"] == [changed] and answer["queued"] == 1
    _move(answer["job_id"])
    now = _shown(client)
    assert same not in now and now[changed]["status"] == "proposed"
    assert now[changed]["dest_path"] != before["dest_path"] and "/Zz Shown House/" in now[changed]["dest_path"]
    with session_scope() as db:
        assert not db.get(Comic, same_comic).library.is_dump

    # the second look: what the card says now is accepted
    answer = _accept(client, [changed], now)
    assert answer["queued"] == 1 and "changed" not in answer
    _move(answer["job_id"])
    with session_scope() as db:
        assert db.get(OrganizeItem, changed).status == "applied"
        assert db.get(Comic, waiting["Zz Shown Hero 003 (2016)"][1]).path == now[changed]["dest_path"]


def test_a_new_look_that_says_the_same_is_no_change(client, libs):  # noqa: F811
    names = [f"Zz Same Hero {n:03} (2016)" for n in (1, 2, 3)]
    ids = [i for i, _ in _waiting(libs, *names).values()]
    cards = _shown(client)
    first = _accept(client, ids[:1], cards)
    _move(first["job_id"])
    with session_scope() as db:  # the first file started the series: the others now join it, into the same folder
        for i in ids[1:]:
            organizer.propose(db, db.get(OrganizeItem, i).comic)
    answer = _accept(client, ids[1:], cards)
    assert answer["queued"] == 2 and "changed" not in answer
    _move(answer["job_id"])


def test_an_accept_that_says_nothing_about_the_cards_is_not_compared(client, libs):  # noqa: F811
    ((item_id, comic_id),) = _waiting(libs, "Zz Silent Hero 003 (2016)").values()
    before = _shown(client)[item_id]
    _library_run(client, libs, "Zz Silent Hero", "Zz Silent House")
    res = client.post("/api/dump/apply", json={"item_ids": [item_id], "unchecked_ok": True}, headers=H).json()
    assert res["queued"] == 1 and "changed" not in res
    _move(res["job_id"])
    with session_scope() as db:
        assert db.get(Comic, comic_id).path != before["dest_path"]


def test_the_users_own_edit_gives_the_card_a_new_look(client, libs):  # noqa: F811
    ((item_id, _),) = _waiting(libs, "Zz Edited Hero 003 (2016)").values()
    old = _shown(client)[item_id]
    card = client.patch(f"/api/dump/items/{item_id}", json={"title": "Night"}, headers=H).json()
    assert card["shown"] and card["shown"] != old["shown"]
    assert _shown(client)[item_id]["shown"] == card["shown"]
    answer = _accept(client, [item_id], {item_id: card})
    assert answer["queued"] == 1 and "changed" not in answer
    _move(answer["job_id"])


def test_a_card_with_an_edit_still_waiting_is_not_compared(client, libs):  # noqa: F811
    ((item_id, comic_id),) = _waiting(libs, "Zz Pending Hero 003 (2016)").values()
    with session_scope() as db:
        dump_actions.record(db, dump_actions.EDIT, comic_id, item_id, {"changes": {"title": "Night"}, "alone": True})
        db.commit()
    card = _shown(client)[item_id]
    assert card["pending"] and card["title"] == "Night" and card["shown"] is None
    with session_scope() as db:
        dump_actions.apply_pending(db)
    card = _shown(client)[item_id]
    assert not card["pending"] and card["title"] == "Night" and card["shown"]


def test_every_value_the_accept_files_counts():
    item = OrganizeItem(library_id=1, series="Zz Hero", number="1", format="issue", dest_path="/x/1.cbz")
    seen = {organizer.shown_stamp(item)}
    for field, value in (("library_id", 2), ("series", "Zz Team"), ("number", "2"), ("format", "tpb"), ("year", 2016),
                         ("title", "Night"), ("publisher", "Zz House"), ("author", "Ann Writer"), ("run_year", 2015),
                         ("book_type", "Zz Type"), ("universe", "Zz World"), ("dest_path", "/y/1.cbz")):
        setattr(item, field, value)
        seen.add(organizer.shown_stamp(item))
    assert len(seen) == 13
    item.message, item.status, item.match_json = "Broken file", "error", "{}"  # notes and the way it was found out
    assert organizer.shown_stamp(item) in seen
