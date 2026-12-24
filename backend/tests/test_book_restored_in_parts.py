"""A book went to the trash with its files; they come back one by one, in any order, and belong to it again. Made-up names
only."""

from itertools import permutations
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, TrashItem
from app.services import book_files, book_versions, bulk_trash, trash
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_59_book_versions import _book_with_versions
from tests.test_v0_59_book_versions import _clean  # noqa: F401 (fixture: the shared Books library stays as it was)


def _in_the_trash(libs, name: str) -> dict[str, int]:  # noqa: F811
    """A book with a second version (the default one), and two attachments linked by hand, all trashed: their ids."""
    from app.services import scanner

    with session_scope() as db:
        lib, main, (version,) = _book_with_versions(db, libs, name)
        folder = Path(main.path).parent
        (folder / "listings.zip").write_bytes(b"PK\\x05\\x06" + b"\\0" * 18)
        listings = scanner.process_file(db, lib, folder / "listings.zip", (folder / "listings.zip").stat())
        book_files.link(db, listings, main, "attachment", "Listings")
        book_versions.set_default(db, version)
        db.commit()
        ids = {"book": main.id, "version": version.id, "listings": listings.id}
        bulk_trash.trash_comic(db, main, with_files=True, by="u1")
        db.commit()
        assert all(db.get(Comic, i).trashed for i in ids.values())
        return ids


def _restore(comic_id: int) -> None:
    with session_scope() as db:
        trash.restore_item(db, db.scalar(select(TrashItem).where(TrashItem.comic_id == comic_id)), commit=True)


@pytest.mark.parametrize("order", list(permutations(("book", "version", "listings"))), ids="-".join)
def test_every_order_brings_the_whole_book_back(libs, order):  # noqa: F811
    ids = _in_the_trash(libs, "Zz059 Parts " + "".join(k[0] for k in order))
    for key in order:
        _restore(ids[key])
        with session_scope() as db:
            c = db.get(Comic, ids[key])
            assert not c.trashed and (c.book_id is not None) == (key != "book" and not db.get(Comic, ids["book"]).trashed)
            if key == "version" and c.book_id is None:
                assert c.series_id  # in the lists meanwhile, as a book of its own
    with session_scope() as db:
        main, version, listings = (db.get(Comic, ids[k]) for k in ("book", "version", "listings"))
        assert main.book_id is None and main.series_id and not main.version_default
        assert (version.book_id, version.file_role, version.version_default) == (main.id, "format", True)
        assert (listings.book_id, listings.file_role, listings.attachment_label) == (main.id, "attachment", "Listings")
        assert version.series_id is None and not version.book_ref and not listings.book_ref


def test_a_file_linked_to_another_book_meanwhile_stays_there_and_is_not_its_default(libs):  # noqa: F811
    ids = _in_the_trash(libs, "Zz059 Elsewhere")
    _restore(ids["version"])
    with session_scope() as db:
        _lib, other, (_v,) = _book_with_versions(db, libs, "Zz059 Second")
        book_files.link(db, db.get(Comic, ids["version"]), other, "format")
        other_id = other.id
    _restore(ids["book"])
    with session_scope() as db:
        version = db.get(Comic, ids["version"])
        assert version.book_id == other_id and not version.version_default
