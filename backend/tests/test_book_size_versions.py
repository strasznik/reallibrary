"""Several size options for the same format of a book (High / medium / low): a library EPUB and another EPUB of the
same book in the Dump, one ``book_isbn`` group, where "Keep as quality versions" used to say "accept it first".

* Duplicates' "Keep as quality versions" also takes a copy that is still in the Dump: it is accepted into the library
  as another version of the book through the Dump's own accept (``dump_apply`` with ``as_versions``);
* versions of one format are labelled by their size relative to each other (high / medium / low), never stored;
* a group marked "Not duplicates" can be offered again.
Made-up names only."""

import json
import random
import sys
from pathlib import Path

import pytest
from app import jobs
from app.api.comics import _book_files
from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Job
from app.services import book_files, book_versions, duplicates, organizer, scanner
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from tests.test_regressions_0_04 import H, Ctx, _signed_in, _user
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

AUTHOR = "Zzsize Cook"
ISBN = "9780000000019"


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        db.execute(delete(Job).where(Job.type.in_(("book_quality", "dump_apply")), Job.status == "queued"))
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zzsize%"))):
            c.missing = True


def _epub(path: Path, title: str, weight: int = 1, **kw) -> Path:
    """``weight``: how much text (the file's size): the same book in another size."""
    rnd = random.Random(f"{title}{weight}")  # text that does not compress away: the weight is the file's size
    words = lambda n: " ".join(f"{rnd.getrandbits(40):x}" for _ in range(n))  # noqa: E731
    return bookfiles.make_epub(path, title, [AUTHOR], texts=[words(400 * weight) for _ in range(3)], **kw)


def _row(i: int, size: int, ext: str = ".epub") -> Comic:
    return Comic(id=i, file_ext=ext, file_size=size, file_name=f"Zzsize {i}{ext}", format="book")


def _pair_in_dump(db, libs, name: str):  # noqa: F811
    """A library EPUB and a larger EPUB of the same ISBN waiting in the Dump, in one pending ``book_isbn`` group."""
    lib = _books_lib(db, libs)
    book = scanner.process_file(db, lib, p := _epub(libs / "Books" / AUTHOR / name / f"{name}.epub", name, isbn=ISBN),
                                p.stat())
    dumped = import_file(db, _epub(libs / "Dump" / "Books" / f"{name} (large).epub", name, weight=6, isbn=ISBN))
    item = organizer.propose(db, dumped)
    organizer.update_item(db, item, {"format": "book", "series": name, "library_id": lib.id})
    db.commit()
    assert dumped.file_size > 2 * book.file_size and dumped.library.is_dump
    group = DuplicateGroup(reason="book_isbn", signature=duplicates._signature("book_isbn", [book.id, dumped.id]))
    group.members = [DuplicateMember(comic_id=book.id), DuplicateMember(comic_id=dumped.id)]
    db.add(group)
    db.commit()
    return lib, book, dumped, item, group


# --- size labels --------------------------------------------------------------------------------------------------------

def test_size_labels_are_relative():
    labels = book_versions.size_labels
    assert labels([_row(1, 100)]) == {}  # one file: no size options
    assert labels([_row(1, 100), _row(2, 100)]) == {}  # equal sizes: none
    assert labels([_row(1, 73), _row(2, 335)]) == {1: "low", 2: "high"}  # two versions: High and Low
    assert labels([_row(1, 73), _row(2, 335), _row(3, 150)]) == {1: "low", 2: "high", 3: "medium"}
    assert labels([_row(1, 73), _row(2, 335), _row(3, 335)]) == {1: "low", 2: "high", 3: "high"}
    # a few bytes apart (other metadata, a re-zip) is the same size: no High and Low between such files
    assert labels([_row(1, 100_000), _row(2, 100_900)]) == {}
    assert labels([_row(1, 100_000), _row(2, 100_900), _row(3, 30_000)]) == {1: "high", 2: "high", 3: "low"}
    assert labels([_row(1, 100), _row(2, 97), _row(3, 50), _row(4, 49), _row(5, 10)]) == \
        {1: "high", 2: "medium", 3: "medium", 4: "medium", 5: "low"}
    # per format family: an EPUB is never ranked against a PDF
    mixed = [_row(1, 10), _row(2, 30), _row(3, 500, ".pdf")]
    assert book_versions.size_labels_of(mixed) == {1: "low", 2: "high"}


def test_manual_and_automatic_labels_win_over_the_size():
    c = _row(1, 100)
    assert book_versions.quality_dict(c, "high") | {"basis": None} == {
        "label": "high", "auto": None, "owner": None, "size": "high", "source": "size", "basis": None,
        "measured": False}
    c.quality_label = "retail"  # a real automatic label is the file's label; the size label rides along
    q = book_versions.quality_dict(c, "low")
    assert (q["label"], q["size"], q["source"]) == ("retail", "low", "auto")
    c.quality_owner = "medium"  # the user's own word
    q = book_versions.quality_dict(c, "low")
    assert (q["label"], q["size"], q["source"]) == ("medium", "low", "owner")
    assert book_versions.quality_dict(_row(2, 5))["source"] is None
    # the size label never moves the default: the score knows the stored labels only
    assert book_versions.score(_row(3, 999)) == book_versions.UNKNOWN_SCORE


# --- Duplicates: a copy in the Dump kept as a quality version -------------------------------------------------------------

def test_keep_as_versions_takes_the_copy_from_the_dump(libs):  # noqa: F811
    from app.main import app

    _user("zzsize-admin", "admin-pass-size1", admin=True)
    with session_scope() as db:
        lib, book, dumped, item, group = _pair_in_dump(db, libs, "Zzsize Japan")
        plan = book_versions.versions_plan(db, group)
        assert plan == {"ok": True, "reason": None, "book_id": book.id, "join": [],
                        "accept": [{"comic_id": dumped.id, "item_id": item.id}]}
        # the automatic link of the duplicate detection still never takes a file out of the Dump
        assert book_versions.plan_members(db, [book, dumped])["reason"] == book_versions.IN_DUMP
        group_id, book_id, dumped_id, item_id, lib_id = group.id, book.id, dumped.id, item.id, lib.id
        source = Path(dumped.path)
    with TestClient(app) as client:
        _signed_in(client, "zzsize-admin", "admin-pass-size1")
        listed = next(g for g in client.get("/api/duplicates").json() if g["id"] == group_id)
        assert listed["versions"]["ok"] is True and listed["versions"]["accept"][0]["comic_id"] == dumped_id
        sizes = {m["id"]: m["size_label"] for m in listed["members"]}
        assert sizes == {book_id: "low", dumped_id: "high"}  # the chips on the card
        r = client.post(f"/api/duplicates/{group_id}/versions", headers=H)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["book_id"] == book_id and out["accepting"] == [dumped_id] and out["accept_job_id"]
        # while the accept waits: the group is still there, the button says why it is not pressed twice
        listed = next(g for g in client.get("/api/duplicates").json() if g["id"] == group_id)
        assert listed["versions"] == {"ok": False, "reason": book_versions.DUMP_BEING_ACCEPTED, "book_id": None,
                                      "join": [], "accept": []}
        assert client.post(f"/api/duplicates/{group_id}/versions", headers=H).status_code == 400
    with session_scope() as db:
        job = db.get(Job, out["accept_job_id"])
        params = json.loads(job.params_json)
        assert job.type == "dump_apply" and params["item_ids"] == [item_id]
        assert params["as_versions"] == [f"{item_id}:{book_id}"] and params["by"] == "zzsize-admin"
        job.status = "done"  # run here, not by the fast lane
    ctx = Ctx()
    assert jobs.HANDLERS["dump_apply"](ctx, params) == "Moved 1" and not ctx.failed
    with session_scope() as db:
        comic, book = db.get(Comic, dumped_id), db.get(Comic, book_id)
        assert not source.exists() and Path(comic.path).exists()  # moved into the library, nothing trashed
        assert comic.library_id == lib_id and (comic.book_id, comic.file_role) == (book_id, "format")
        assert db.get(DuplicateGroup, group_id).status == "resolved"  # the accept closed the group
        assert duplicates.protected_reason(comic, [book]) == book_versions.VERSION_OF_BOOK  # never trashed as a copy
        # the book page: both sizes as options, High and Low; the default stays the book's own file
        info = _book_files(db, book)
        quality = {f["id"]: f["quality"] for f in info["files"]}
        assert (quality[dumped_id]["label"], quality[dumped_id]["source"]) == ("high", "size")
        assert (quality[book_id]["label"], quality[book_id]["source"]) == ("low", "size")
        assert info["versions"]["epub"]["default_id"] == book_id and info["read_id"] == book_id
        # the user can still pick the large one as the default
        book_versions.set_default(db, comic)
        assert book_versions.default_of(book_versions.versions_of(db, book), book_id).id == dumped_id
        # a manual label wins over the size; the other file keeps its size label
        book_versions.set_quality(db, comic, "medium")
        quality = {f["id"]: f["quality"] for f in _book_files(db, book)["files"]}
        assert (quality[dumped_id]["label"], quality[dumped_id]["source"], quality[dumped_id]["size"]) == \
            ("medium", "owner", "high")
        assert quality[book_id]["label"] == "low"
        # a version taken away: one file is left, so no size option is left either (nothing stored went stale)
        book_files.unlink(db, comic)
        db.flush()
        quality = {f["id"]: f["quality"] for f in _book_files(db, book)["files"]}
        assert list(quality) == [book_id] and quality[book_id]["label"] is None and quality[book_id]["size"] is None


def test_a_third_size_makes_a_medium(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = libs / "Books" / AUTHOR / "Zzsize Three"
        main = scanner.process_file(db, lib, p := _epub(root / "Zzsize Three.epub", "Zzsize Three", 2), p.stat())
        small = scanner.process_file(db, lib, p := _epub(root / "Zzsize Three (s).epub", "Zzsize Three", 1), p.stat())
        book_versions.add_version(db, small, main)
        labels = {f["id"]: f["quality"]["label"] for f in _book_files(db, main)["files"]}
        assert labels == {main.id: "high", small.id: "low"}
        large = scanner.process_file(db, lib, p := _epub(root / "Zzsize Three (l).epub", "Zzsize Three", 5), p.stat())
        book_versions.add_version(db, large, main)  # a version added: the labels follow at once
        labels = {f["id"]: f["quality"]["label"] for f in _book_files(db, main)["files"]}
        assert labels == {main.id: "medium", small.id: "low", large.id: "high"}


def test_plan_says_why_a_dump_copy_cannot_join(libs):  # noqa: F811
    with session_scope() as db:
        lib, book, dumped, item, group = _pair_in_dump(db, libs, "Zzsize Refused")
        plan = lambda: book_versions.versions_plan(db, group)  # noqa: E731
        assert plan()["ok"]
        item.status = "queued"
        assert plan()["reason"] == book_versions.DUMP_BEING_ACCEPTED
        item.status = "proposed"
        saved, item.dest_path = item.dest_path, ""
        assert plan()["reason"] == book_versions.DUMP_NO_TARGET
        item.dest_path = saved
        other = db.scalar(select(Comic.library_id).where(Comic.library_id != lib.id).limit(1))
        item.library_id = other
        assert plan()["reason"] == book_versions.DUMP_OTHER_LIBRARY
        item.library_id = lib.id
        dumped.read_pending = True
        assert plan()["reason"] == book_versions.DUMP_UNREADABLE
        dumped.read_pending = False
        # the format already holds 3 versions: the limit counts the Dump copy too
        root = Path(book.path).parent
        for n in (1, 2):
            v = scanner.process_file(db, lib, p := _epub(root / f"Zzsize Refused (v{n}).epub", "Zzsize Refused", n + 1),
                                     p.stat())
            book_versions.add_version(db, v, book)
        assert plan()["reason"] == book_versions.TOO_MANY_VERSIONS
        # no proposal at all (the Dump has not read the file yet)
        db.delete(item)
        db.flush()
        for v in db.scalars(select(Comic).where(Comic.book_id == book.id)):
            book_files.unlink(db, v)
        db.flush()
        assert plan()["reason"] == book_versions.DUMP_NO_PROPOSAL
        # every copy in the Dump: there is no book to join yet
        twin = import_file(db, _epub(libs / "Dump" / "Books" / "Zzsize Refused (b).epub", "Zzsize Refused", 3,
                                     isbn=ISBN))

        class G:
            reason = "book_isbn"
            members = [type("M", (), {"comic": c})() for c in (dumped, twin)]

        assert book_versions.versions_plan(db, G)["reason"] == book_versions.ALL_IN_DUMP


def test_dump_card_previews_the_size_options(libs):  # noqa: F811
    from app.api.manage import _book_version_hint

    with session_scope() as db:
        _lib, book, dumped, item, _group = _pair_in_dump(db, libs, "Zzsize Card")
        hint = _book_version_hint(db, dumped, item)
        assert hint["book_id"] == book.id and hint["room"]
        assert hint["size_label"] == "high"
        assert hint["book_sizes"] == [{"id": book.id, "size": book.file_size, "label": "low"}]


def test_an_ignored_group_can_be_decided_again(libs):  # noqa: F811
    from app.main import app

    _user("zzsize-admin2", "admin-pass-size2", admin=True)
    with session_scope() as db:
        _lib, _book, _dumped, _item, group = _pair_in_dump(db, libs, "Zzsize Again")
        group_id = group.id
    with TestClient(app) as client:
        _signed_in(client, "zzsize-admin2", "admin-pass-size2")
        assert client.post(f"/api/duplicates/{group_id}/reopen", headers=H).status_code == 409  # not ignored
        assert client.post(f"/api/duplicates/{group_id}/resolve", json={"ignore": True}, headers=H).status_code == 200
        assert not [g for g in client.get("/api/duplicates").json() if g["id"] == group_id]
        ignored = [g for g in client.get("/api/duplicates?status=ignored").json() if g["id"] == group_id]
        assert ignored and ignored[0]["versions"] is None
        assert client.post(f"/api/duplicates/{group_id}/reopen", headers=H).status_code == 200
        back = next(g for g in client.get("/api/duplicates").json() if g["id"] == group_id)
        assert back["versions"]["ok"] is True  # and the new action fits it
        assert client.post("/api/duplicates/999999999/reopen", headers=H).status_code == 404
    with session_scope() as db:
        g = db.get(DuplicateGroup, group_id)
        assert g.status == "pending" and g.resolved_at is None
        # the detection does not make a second group for the pair: its signature is taken by this one
        before = len(list(db.scalars(select(DuplicateGroup.id))))
        duplicates.detect(db)
        db.commit()
        assert not [x for x in db.scalars(select(DuplicateGroup).where(DuplicateGroup.id != group_id,
                                                                       DuplicateGroup.signature == g.signature))]
        assert len(list(db.scalars(select(DuplicateGroup.id)))) >= before
