"""Every Dump file of one book (formats, quality versions, attachments) is one
frame (services/dump_book_frames.py), the cached grouping stays exact (dump_cache), the frame's accept files one book.
Made-up names only."""

import json
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update

from app import jobs
from app.api import manage
from app.db import session_scope
from app.models import ROLE_ATTACHMENT, ROLE_FORMAT, AiFrameSuggestion, Comic, DuplicateGroup, OrganizeItem
from app.services import (
    ai_frames,
    book_versions,
    dump_attachments,
    dump_book_frames,
    dump_books,
    dump_cache,
    organizer,
    run_check,
)
from app.services.dump_book_frames import name_info, same_name
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
from tests.test_v0_34_dump_cache import _fresh, _same

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

AUTHOR = "Ewa Zorn"


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    dump_books.forget()
    dump_cache.invalidate("test")
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.file_name.ilike("%zq1%"))):
            c.missing = True  # out of the shared libraries' lists and other modules' passes
    dump_cache.invalidate("test")


def _pdf(path: Path, title: str | None = None, author: str | None = None, size=(300, 420), shade=200) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {k: v for k, v in (("title", title), ("author", author)) if v}
    Image.new("RGB", size, (shade, shade, shade)).save(path, "PDF", **meta)
    return path


def _epub(path: Path, title: str, authors=(AUTHOR,), **kw) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return bookfiles.make_epub(path, title, list(authors), description=str(path), **kw)


def _zip(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("kody.txt", "print('hello') " + str(path))
    return path


def _dump(db, *paths: Path) -> list[tuple[Comic, OrganizeItem]]:
    comics = [import_file(db, p) for p in paths]
    for c in comics:
        organizer.propose(db, c)
    db.flush()
    for c in comics:  # a second round: the files proposed before their siblings existed
        organizer.propose(db, c)
    db.flush()
    return [(c, db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id))) for c in comics]


def _groups(ids) -> dict[int, str]:
    snap = _fresh()
    return {cid: snap.groups.get(cid) for cid in ids}


# --- the name rule ---------------------------------------------------------------------------------------------------

def test_the_name_rule():
    def same(a, b, authors=frozenset()):
        return same_name(name_info(a), name_info(b), set(authors))

    # a shop's suffix on one of them
    assert same("zq1-miasto-snow-jan-zorn-ebookpoint.pdf", "zq1-miasto-snow-jan-zorn.epub")
    assert same("Zq1 Miasto snów - helion.pdf", "Zq1 Miasto snów.epub")
    # a browser's copy, a copy and a quality tag
    assert same("Zq1 Zbrodnia i kara (1).pdf", "Zq1 Zbrodnia i kara.pdf")
    assert same("Zq1 Zbrodnia i kara copy.pdf", "Zq1 Zbrodnia i kara.pdf")
    assert same("Zq1 Zbrodnia i kara - small.pdf", "Zq1 Zbrodnia i kara_300dpi.pdf")
    # diacritics and separators
    assert same("Zq1 Książka o czymś.epub", "zq1_ksiazka_o_czyms.pdf")
    # an Anna's Archive name: its title
    assert same("Zq1 Miasto snow -- Ewa Zorn -- 2019 -- Wyd -- 9788300000012 -- "
                "abcdef0123456789abcdef0123456789 -- Anna's Archive.pdf", "Zq1 Miasto snow.epub")
    # parenthesised extras, the author's name, another order, a typo
    assert same("Zq1 Wielka ksiazka (Polish Edition).epub", "Zq1 Wielka ksiazka.pdf")
    assert same("Zq1 Wielka ksiazka - Ewa Zorn.epub", "Zq1 Wielka ksiazka.pdf", {"ewa zorn"})
    assert same("Ewa Zorn - Zq1 Wielka ksiazka.epub", "Zq1 Wielka ksiazka - Ewa Zorn.pdf")
    assert same("Zq1 Harry Potter i Kamien Filozoficzny.epub", "Zq1 Harry Potter i Kamień Filozficzny.pdf")
    # numbers keep volumes and editions apart
    assert not same("Zq1 Saga tom 1.epub", "Zq1 Saga tom 2.epub")
    assert not same("Zq1 Prawo wydanie ii.pdf", "Zq1 Prawo wydanie iii.pdf")
    assert not same("Zq1 Prawo, wyd. II.pdf", "Zq1 Prawo.pdf")
    assert not same("Zq1 Prawo (2015).pdf", "Zq1 Prawo (2019).pdf")
    assert not same("Zq1 Kalendarz ogrodnika 2019.pdf", "Zq1 Kalendarz ogrodnika 2020.pdf")
    # two books of one cycle sharing its name: neither a prefix of the other nor similar enough
    assert not same("Zq1 Wiedźmin - Ostatnie życzenie.epub", "Zq1 Wiedźmin - Miecz przeznaczenia.epub")
    # another book that starts with this one's name; a bare space is no separator for a tag
    assert not same("Zq1 Diuna.epub", "Zq1 Diuna - Mesjasz Diuny.epub")
    assert not same("Zq1 Body Scan.pdf", "Zq1 Body.pdf")
    assert not same("Zq1 Wielka ksiazka - Ewa Zorn.epub", "Zq1 Wielka ksiazka.pdf")  # no such author known
    assert not same("ab.pdf", "ab (1).pdf")  # too short to stand for a book


# --- the frames ------------------------------------------------------------------------------------------------------

def test_formats_versions_and_attachment_of_one_book_are_one_frame(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        # Dump/Books itself (a subfolder holding books of two titles by one author is their cycle,
        # services/dump_book_folders.py, and one cycle is one frame)
        base = libs / "Dump" / "Books"
        rows = _dump(
            db,
            _pdf(base / "zq1-miasto-snow-jan-zorn-ebookpoint.pdf", "Zq1 Miasto snów", AUTHOR),
            _epub(base / "zq1-miasto-snow-jan-zorn.epub", "Zq1 Miasto Snów. Opowieść", language="pl"),
            _pdf(base / "zq1-miasto-snow-jan-zorn-ebookpoint (1).pdf", "Zq1 Miasto snów", AUTHOR, size=(200, 280)),
            _zip(base / "zq1-miasto-snow-jan-zorn.zip"),
            # two books of one cycle by the same author: never this book, never one another
            _epub(base / "Zq1 Wiedźmin - Ostatnie życzenie.epub", "Zq1 Wiedźmin - Ostatnie życzenie"),
            _epub(base / "Zq1 Wiedźmin - Miecz przeznaczenia.epub", "Zq1 Wiedźmin - Miecz przeznaczenia"),
        )
        (pdf, ipdf), (epub, iepub), (small, _), (zipped, izip), (w1, _), (w2, _) = rows
        assert len({series for series in (ipdf.series_key, iepub.series_key, izip.series_key)}) >= 2  # keys differ
        db.commit()
        ids = [c.id for c, _ in rows]
    groups = _groups(ids)
    book = {groups[pdf.id], groups[epub.id], groups[small.id], groups[zipped.id]}
    assert len(book) == 1
    assert len({groups[w1.id], groups[w2.id], *book}) == 3
    with session_scope() as db:
        # the frame is the lead's (the EPUB's metadata title), so it shows the book's name
        iepub = db.get(OrganizeItem, iepub.id)
        assert book == {organizer.dump_group_keys(db, [(iepub, db.get(Comic, epub.id))])[epub.id]}
        # nothing asks the user about runs for a book frame
        assert run_check.unchecked_frames(db, [ipdf.id, iepub.id, izip.id]) == []


def test_one_book_by_metadata_across_folders_and_the_guards(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        root = libs / "Dump" / "Books"
        rows = _dump(
            db,
            _epub(root / "Zq1 a" / "zq1alpha.epub", "Zq1alpha Book: A Story", language="pl", isbn="9780000000026"),
            _epub(root / "Zq1 b" / "something else zq1.epub", "Zq1alpha Book", language="pl"),
            _epub(root / "Zq1 c" / "zq1alpha english.epub", "Zq1alpha Book", language="en"),  # a translation
            _epub(root / "Zq1 d" / "zq1alpha other.epub", "Zq1alpha Book: A Story", language="pl",
                  isbn="9780000000033"),  # another edition: another ISBN
        )
        (a, _), (b, _), (c, _), (d, idd) = rows
        # its own series (the same title would be the same series key, one frame before, too)
        organizer.update_item(db, idd, {"series": "Zq1 Other Shelf"}, propagate=False)
        db.commit()
    groups = _groups([a.id, b.id, c.id, d.id])
    assert groups[a.id] == groups[b.id]
    assert groups[c.id] != groups[a.id] and groups[d.id] != groups[a.id]


def test_the_cached_grouping_follows_an_edit_of_one_member(libs):  # noqa: F811
    """Patched, not regrouped from scratch: a typed title that keeps the link keeps one frame, another title splits
    it, the book's title again joins it back (the other file untouched: the patch takes it in by its tokens)."""
    with session_scope() as db:
        _books_lib(db, libs)
        root = libs / "Dump" / "Books"
        (a, ia), (b, ib) = _dump(
            db,
            _epub(root / "Zq1 e" / "zq1gamma story.epub", "Zq1gamma Book: A Story", language="pl"),
            _epub(root / "Zq1 f" / "zq1 another name.pdf.epub", "Zq1gamma Book", language="pl"),
        )
        db.commit()
    with session_scope() as db:
        first = dump_cache.snapshot(db)
    assert first.groups[a.id] == first.groups[b.id]

    def edit(title: str) -> dump_cache.Snapshot:
        patches, fallbacks = dump_cache.stats["patches"], dump_cache.stats["patch_fallbacks"]
        with session_scope() as db:
            organizer.update_item(db, db.get(OrganizeItem, ib.id), {"title": title}, propagate=False)
        with session_scope() as db:
            cached = dump_cache.snapshot(db)
        fresh = _fresh()
        assert _same(cached, fresh) and cached.keys == fresh.keys and cached.books == fresh.books
        assert dump_cache.stats["patches"] > patches and dump_cache.stats["patch_fallbacks"] == fallbacks
        return cached

    snap = edit("Zq1gamma Book: A Story")  # the book's title typed: still one book
    assert snap.groups[a.id] == snap.groups[b.id]
    snap = edit("Zq1 Something Else")  # another title typed: the user's book of its own
    assert snap.groups[a.id] != snap.groups[b.id]
    snap = edit("zq1gamma book: a story")  # back: one frame again
    assert snap.groups[a.id] == snap.groups[b.id] and snap.books[a.id] == snap.books[b.id]


def test_lower_quality_version_is_marked_in_the_book_frame(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq1 q"
        (big, ibig), (small, ismall) = _dump(
            db,
            _pdf(base / "Zq1 Delta Book.pdf", "Zq1 Delta Book", AUTHOR, size=(900, 1300), shade=120),
            _pdf(base / "Zq1 Delta Book (1).pdf", "Zq1 Delta", AUTHOR, size=(300, 420)),  # other title, other name
        )
        db.commit()
    with session_scope() as db:
        snap = dump_cache.snapshot(db)
        assert snap.groups[big.id] == snap.groups[small.id]
        comics = [db.get(Comic, big.id), db.get(Comic, small.id)]
        items = {c.id: db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)) for c in comics}
        entries = [{"comic": {"id": c.id}, "group": snap.groups[c.id]} for c in comics]
        manage._mark_best_versions(entries, comics, items, snap.books)
    marks = {e["comic"]["id"]: e for e in entries}
    assert marks[big.id]["best"] and marks[small.id]["lower_quality"]
    assert marks[small.id]["better_id"] == big.id


def test_frame_edit_leaves_the_attachment_its_own(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq1 edit"
        (pdf, ipdf), (zipped, izip) = _dump(db, _pdf(base / "zq1-epsilon-ebookpoint.pdf", "Zq1 Epsilon", AUTHOR),
                                            _zip(base / "zq1-epsilon.zip"))
        series, fmt = izip.series, izip.format
        db.commit()
    with session_scope() as db:
        out = manage.edit_frame(manage.FrameEdit(item_ids=[ipdf.id, izip.id],
                                                 changes=manage.ItemEdit(series="Zq1 Cycle", format="book")), db, None)
        assert out["edited"] == 1 and not out["errors"]
    with session_scope() as db:
        assert db.get(OrganizeItem, ipdf.id).series == "Zq1 Cycle"
        it = db.get(OrganizeItem, izip.id)
        assert (it.series, it.format) == (series, fmt) == (series, "attachment")
        assert Path(it.dest_path).parent == Path(db.get(OrganizeItem, ipdf.id).dest_path).parent
    groups = _groups([pdf.id, zipped.id])
    assert groups[pdf.id] == groups[zipped.id]


def test_frame_ai_never_changes_an_attachment(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq1 ai"
        (pdf, ipdf), (zipped, izip) = _dump(db, _pdf(base / "zq1-zeta.pdf", "Zq1 Zeta", AUTHOR),
                                            _zip(base / "zq1-zeta.zip"))
        row = AiFrameSuggestion(payload_json=json.dumps({"series": "Zq1 AI Cycle", "files": {
            str(izip.id): {"title": "Nonsense", "format": "book"}, str(ipdf.id): {"title": "Zq1 Zeta!"}}}))
        changes = ai_frames.changes_for(row, [(ipdf, pdf), (izip, zipped)], frame=True,
                                        file_ids={ipdf.id, izip.id})
        assert izip.id not in changes and changes[ipdf.id]["series"] == "Zq1 AI Cycle"


# --- the accept ------------------------------------------------------------------------------------------------------

def test_accepting_the_frame_files_one_book(libs):  # noqa: F811
    """No ISBN, no author: one book by its names. The lead (an EPUB: its metadata title) first, the PDF joins it as a
    format, a PDF copy as a quality version, two more EPUBs as versions while the format has room (MAX_VERSIONS),
    the ZIP moves once as the book's attachment."""
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq1 accept"
        rows = _dump(
            db,
            _pdf(base / "zq1-omega-ebookpoint.pdf"),
            _zip(base / "zq1-omega.zip"),
            _epub(base / "zq1-omega (3).epub", "Zq1 Omega", ()),
            _pdf(base / "zq1-omega-ebookpoint (1).pdf", size=(200, 280)),
            _epub(base / "zq1-omega.epub", "Zq1 Omega", ()),
            _epub(base / "zq1-omega (1).epub", "Zq1 Omega", ()),
            _epub(base / "zq1-omega (2).epub", "Zq1 Omega", ()),
        )
        db.commit()
        ids = {c.file_name: c.id for c, _ in rows}
        item_ids = [it.id for _, it in rows]
    groups = _groups(list(ids.values()))
    assert len(set(groups.values())) == 1
    with session_scope() as db:
        assert run_check.unchecked_frames(db, item_ids) == []
    job_id = jobs.enqueue("dump_apply", {"item_ids": item_ids}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        c = {name: db.get(Comic, cid) for name, cid in ids.items()}
        lead = db.get(Comic, c["zq1-omega-ebookpoint.pdf"].book_id)
        assert lead.file_ext == ".epub" and lead.book_id is None and not lead.library.is_dump
        assert all(db.scalar(select(OrganizeItem.status).where(OrganizeItem.comic_id == x.id)) == "applied"
                   for x in c.values())
        pdf = c["zq1-omega-ebookpoint.pdf"]
        assert (pdf.book_id, pdf.file_role) == (lead.id, ROLE_FORMAT)
        assert c["zq1-omega-ebookpoint (1).pdf"].book_id == lead.id
        assert book_versions.is_version(db, c["zq1-omega-ebookpoint (1).pdf"])
        epubs = [e for e in (c["zq1-omega.epub"], *(c[f"zq1-omega ({n}).epub"] for n in (1, 2, 3))) if e is not lead]
        joined = [e for e in epubs if e.book_id == lead.id]
        assert len(joined) == book_versions.MAX_VERSIONS - 1  # the format holds 3 files: the lead + 2
        assert [e.book_id for e in epubs if e not in joined] == [None]  # no room: a book of its own
        z = c["zq1-omega.zip"]
        assert (z.book_id, z.file_role) == (lead.id, ROLE_ATTACHMENT)
        folder = Path(lead.path).parent
        assert len(list(folder.glob("*.zip"))) == 1 and Path(z.path).exists()
        assert not base.exists() or not any(base.iterdir())


def test_accept_order_puts_the_lead_first_and_attachments_last(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq1 order"
        rows = _dump(db, _zip(base / "zq1-psi.zip"), _pdf(base / "zq1-psi.pdf"),
                     _epub(base / "zq1-psi.epub", "Zq1 Psi"))
        items = [it for _, it in rows]
        ordered, leads = dump_book_frames.accept_order(db, items)
        (_, izip), (pdf, ipdf), (epub, iepub) = rows
        assert [it.id for it in ordered] == [iepub.id, ipdf.id, izip.id]
        assert leads == {ipdf.id: epub.id}


def test_patched_book_frames_equal_a_full_pass(libs):  # noqa: F811
    """Random edits on Dump books whose frames cross series keys: after each one the cached grouping (patched)
    equals a full pass, books included."""
    import random

    names = ["zq1-orbit", "zq1-orbit-ebookpoint", "zq1-orbit (1)", "Zq1 Orbit tom 2", "Zq1 Nova - Ewa Zorn",
             "Zq1 Nova", "Zq1 Nova (Polish Edition)", "Zq1 Nova copy", "Ewa Zorn - Zq1 Nova"]
    titles = ["Zq1 Orbit", "Zq1 Orbit: Part", "Zq1 Nova", "Zq1 Nova. Story", "Zq1 Other"]
    with session_scope() as db:
        _books_lib(db, libs)
        root = libs / "Dump" / "Books"
        rnd = random.Random(7)
        paths = []
        for n, name in enumerate(names):
            folder = root / ("Zq1 r1" if n % 3 else "Zq1 r2")
            title = rnd.choice(titles)
            paths.append(_epub(folder / f"{name}.epub", title) if n % 2
                         else _pdf(folder / f"{name}.pdf", title, AUTHOR))
        paths += [_zip(root / "Zq1 r1" / "zq1-orbit.zip"), _zip(root / "Zq1 r2" / "Zq1 Nova - maps.zip")]
        rows = _dump(db, *paths)
        db.commit()
        items = [it.id for _, it in rows]
        comics = [c.id for c, _ in rows]
    with session_scope() as db:
        dump_cache.snapshot(db)
    patched, fallbacks = 0, dump_cache.stats["patch_fallbacks"]
    for step in range(40):
        patches = dump_cache.stats["patches"]
        with session_scope() as db:
            op = rnd.choice(["title", "series", "language", "own_book", "isbn"])
            item = db.get(OrganizeItem, rnd.choice(items))
            comic = db.get(Comic, item.comic_id)
            if op == "title":
                organizer.update_item(db, item, {"title": rnd.choice(titles)}, propagate=False)
            elif op == "series":
                organizer.update_item(db, item, {"series": rnd.choice(titles)}, propagate=False)
            elif op == "own_book":
                organizer.update_item(db, item, {"own_book": rnd.random() < 0.5}, propagate=False)
            elif op == "language":
                comic.language, comic.language_source = rnd.choice(["pl", "en"]), "file"
            else:
                comic.isbn = rnd.choice([None, "9780000000026", "9780000000033"])
        with session_scope() as db:
            cached = dump_cache.snapshot(db)
        fresh = _fresh()
        mine = set(comics)
        assert {k: v for k, v in cached.groups.items() if k in mine} == \
            {k: v for k, v in fresh.groups.items() if k in mine}, (step, op)
        assert _same(cached, fresh) and cached.books == fresh.books, (step, op)
        patched += dump_cache.stats["patches"] > patches
    assert patched >= 25 and dump_cache.stats["patch_fallbacks"] == fallbacks


def test_the_attachment_of_a_book_with_a_quality_version(libs):  # noqa: F811
    """A typical case: an EPUB, the shop's PDF and its "(1)" copy, and the ZIP named like
    the PDF without the shop: two PDF names fit the ZIP, but they are ONE book, so the ZIP goes with it: one frame,
    its card names the book's lead, the frame's accept carries it once next to the lead, the "(1)" joins as a
    version."""
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books"
        rows = _dump(
            db,
            _epub(base / "Jan Kowalski - Zq1 Mechanika pogody.epub", "Zq1 Mechanika pogody", ("Jan Kowalski",),
                  language="pl"),
            _pdf(base / "jan-kowalski-zq1-mechanika-pogody-ebookpoint.pdf", size=(900, 1300), shade=120),
            _pdf(base / "jan-kowalski-zq1-mechanika-pogody-ebookpoint (1).pdf", size=(300, 420)),
            _zip(base / "jan-kowalski-zq1-mechanika-pogody.zip"),
        )
        (epub, iepub), (pdf, ipdf), (copy, icopy), (zipped, izip) = rows
        assert dump_attachments.book_for(db, zipped).id == epub.id  # the lead, not "no guess"
        card = manage._item_dict(izip, zipped, db)["book_attachment"]
        assert card is not None and card["comic_id"] == epub.id
        assert Path(izip.dest_path).parent == Path(iepub.dest_path).parent
        assert dump_attachments.attachments_of(db, epub) == [zipped]
        db.commit()
        ids = [c.id for c, _ in rows]
        item_ids = [it.id for _, it in rows]
    with session_scope() as db:
        snap = dump_cache.snapshot(db)
        assert len({snap.groups[cid] for cid in ids}) == 1
        comics = [db.get(Comic, cid) for cid in ids]
        items = {c.id: db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)) for c in comics}
        entries = [{"comic": {"id": c.id}, "group": snap.groups[c.id]} for c in comics]
        manage._mark_best_versions(entries, comics, items, snap.books)
        marks = {e["comic"]["id"]: e for e in entries}
        assert marks[copy.id]["lower_quality"] and marks[copy.id]["better_id"] == pdf.id
    jobs._run(jobs.enqueue("dump_apply", {"item_ids": item_ids}, dedupe=False))
    with session_scope() as db:
        lead, p, cp, z = (db.get(Comic, c.id) for c in (epub, pdf, copy, zipped))
        assert lead.book_id is None and not lead.library.is_dump
        assert (p.book_id, cp.book_id) == (lead.id, lead.id) and book_versions.is_version(db, cp)
        assert (z.book_id, z.file_role) == (lead.id, ROLE_ATTACHMENT) and Path(z.path).parent == Path(lead.path).parent
        assert len(list(Path(lead.path).parent.glob("*.zip"))) == 1
        assert all(db.get(OrganizeItem, i).status == "applied" for i in item_ids)


def test_books_suggest_the_zip_for_one_book_with_two_names(libs):  # noqa: F811
    """The Books library: "X.zip" next to "X-ebookpoint.pdf" and its quality version "X-ebookpoint (1).pdf" (linked to
    it): the book is suggested, the version is no second book."""
    from app.services import book_files, scanner

    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = Path(lib.path) / "Zq1 Shelf"
        main = _pdf(root / "zq1-shelf-book-ebookpoint.pdf", "Zq1 Shelf Book", size=(900, 1300))
        copy = _pdf(root / "zq1-shelf-book-ebookpoint (1).pdf", "Zq1 Shelf Book")
        zipped = _zip(root / "zq1-shelf-book.zip")
        cm, cc, cz = (scanner.process_file(db, lib, p, p.stat()) for p in (main, copy, zipped))
        book_versions.add_version(db, cc, cm)
        book_files.regroup(db, lib, root)
        db.flush()
        assert cz.book_id is None and cz.suggested_book_id == cm.id
