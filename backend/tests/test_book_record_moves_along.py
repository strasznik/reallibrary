"""``metadata.opf`` and ``cover.jpg`` beside a book (Calibre's folder of one book) go along when the book moves to
another folder, and stay when a folder is not only this book's. Made-up names only."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import book_files, organizer, reorganize
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

PAIR = ["metadata.opf", "cover.jpg"]


@pytest.fixture
def books(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book"))
        if lib is None:
            lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(lib)
        db.flush()
        return Path(lib.path)


def _pair(folder: Path, title: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.opf").write_text(
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title></metadata></package>')
    (folder / "cover.jpg").write_bytes(title.encode())


def _book(db, path: Path, title: str, author: str, cycle: str | None = None) -> Comic:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".pdf":
        bookfiles.make_text_pdf(path, [f"{title} page one"], title=title)
    else:
        bookfiles.make_epub(path, title, [author], **({"series": cycle, "index": "1"} if cycle else {}))
    comic = import_file(db, path)
    comic.creators_json = json.dumps({"author": [author]})
    if cycle:
        comic.series_name = cycle
    if not comic.library.is_dump:
        assign_series(db, comic, comic.library)
    db.commit()
    return comic


def _names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir() if not p.name.endswith(".comicvine.json")} if folder.is_dir() else set()


def _plan(db, *comics) -> dict[int, dict]:
    ids = {c.id for c in comics}
    return {i["comic_id"]: i for i in reorganize.plan(db) if i["comic_id"] in ids}


def test_tidy_up_takes_the_record_and_the_cover_of_one_book_along(books):
    old, new = books / "Rower, Odd" / "Saltmarsh Bell (12)", books / "Odd Rower" / "Saltmarsh Bell"
    with session_scope() as db:
        epub = _book(db, old / "Saltmarsh Bell - Odd Rower.epub", "Saltmarsh Bell", "Odd Rower")
        pdf = _book(db, old / "Saltmarsh Bell - Odd Rower.pdf", "Saltmarsh Bell", "Odd Rower")
        book_files.regroup(db, epub.library, old)
        _pair(old, "Saltmarsh Bell")
        (old / ".DS_Store").write_bytes(b"junk")
        db.commit()
        main = book_files.book_of(db, epub) or epub
        items = _plan(db, epub, pdf)
        assert items[main.id]["along"] == PAIR
        assert [i for i in items.values() if "stay" in i] == [] and len([i for i in items.values() if "along" in i]) == 1
        assert reorganize.apply(db)["failed"] == 0
        assert _names(new) == {"Saltmarsh Bell.epub", "Saltmarsh Bell.pdf", *PAIR}
        assert (new / "cover.jpg").read_bytes() == b"Saltmarsh Bell" and not old.parent.exists()
        assert not _plan(db, epub, pdf)


def test_tidy_up_leaves_them_when_a_folder_is_not_only_this_books(books):
    with session_scope() as db:
        shared = books / "Mixed"  # two books, one record
        one = _book(db, shared / "Copper Lantern.epub", "Copper Lantern", "Ada Quill")
        two = _book(db, shared / "Paper Harbor.epub", "Paper Harbor", "Ben Quill")
        _pair(shared, "Copper Lantern")
        extra = books / "Extra"  # a file the app does not know
        three = _book(db, extra / "Glass Orchard.epub", "Glass Orchard", "Cyd Quill")
        _pair(extra, "Glass Orchard")
        (extra / "my list.ods").write_bytes(b"mine")
        taken = books / "Taken"  # the new folder has a cover of its own
        four = _book(db, taken / "Slate Meadow.epub", "Slate Meadow", "Dov Quill")
        _pair(taken, "Slate Meadow")
        _pair(books / "Dov Quill" / "Slate Meadow", "Another")
        items = _plan(db, one, two, three, four)
        assert len(items) == 4 and not any("along" in i for i in items.values())
        assert items[three.id]["stay"] == items[four.id]["stay"] == PAIR
        assert [i.get("stay") for i in (items[one.id], items[two.id])].count(PAIR) == 1  # said once per folder
        assert reorganize.apply(db)["failed"] == 0
        assert _names(shared) == _names(taken) == set(PAIR) and _names(extra) == {*PAIR, "my list.ods"}
        assert (books / "Dov Quill" / "Slate Meadow" / "cover.jpg").read_bytes() == b"Another"
        assert Path(one.path).parent == books / "Ada Quill" / "Copper Lantern"


def test_tidy_up_into_a_folder_of_a_cycle_leaves_them(books):
    with session_scope() as db:
        cycle = "Tin Harbour"
        first = _book(db, books / "Eve Quill" / cycle / "Rust.epub", "Rust", "Eve Quill", cycle)
        second = _book(db, books / "Loose" / "Brine.epub", "Brine", "Eve Quill", cycle)
        _pair(books / "Loose", "Brine")
        items = _plan(db, first, second)
        assert Path(items[second.id]["to"]).parent == Path("Eve Quill", "Tin Harbour")
        assert items[second.id]["stay"] == PAIR
        reorganize.apply(db)
        assert _names(books / "Loose") == set(PAIR) and not _names(books / "Eve Quill" / "Tin Harbour") & set(PAIR)


def test_the_accept_takes_them_along_with_the_last_file_of_the_book(libs, books):  # noqa: F811
    folder = libs / "Dump" / "Books" / "Winter Kiln (7)"

    def accept(db, comic):
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)) or organizer.propose(db, comic)
        db.add(item)
        db.commit()
        organizer.apply_item(db, item, allow_duplicate=True)
        db.commit()

    with session_scope() as db:
        epub = _book(db, folder / "Winter Kiln.epub", "Winter Kiln", "Fay Quill")
        other = _book(db, folder / "Summer Loom.epub", "Summer Loom", "Gus Quill")
        _pair(folder, "Winter Kiln")
        accept(db, epub)
        home = Path(epub.path).parent
        assert _names(folder) == {"Summer Loom.epub", *PAIR} and _names(home) == {epub.file_name}
        accept(db, other)  # nothing else is left, but the record is another book's
        assert _names(folder) == set(PAIR) and _names(Path(other.path).parent) == {other.file_name}
        (folder / "metadata.opf").unlink()
        (folder / "cover.jpg").unlink()

        folder = libs / "Dump" / "Books" / "Autumn Forge (8)"
        alone = _book(db, folder / "Autumn Forge.epub", "Autumn Forge", "Hal Quill")
        _pair(folder, "Autumn Forge")
        accept(db, alone)
        assert _names(Path(alone.path).parent) == {alone.file_name, *PAIR} and not folder.exists()
