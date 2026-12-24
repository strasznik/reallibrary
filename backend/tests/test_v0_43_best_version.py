"""0.43: the best version of a book (services/quality.py): pages first (within 3% equal), then page resolution,
then the source in the file name (Digital > web-rip > scan, a fix mark wins inside one source), then the exact page
count, then the file size; never across languages or format families, never a book's other formats; the Dump frame, the series page
and the Duplicates page show it from stored data only (no file is read on a GET). Made-up names only."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, Library
from app.services import archive, organizer, pages, quality
from tests.test_duplicates_bulk import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _c(cid: int, name: str, pages_: int, size: int, *, lang: str | None = "en", fmt: str = "tpb",
       number: float | None = None, title: str | None = None, page=(0, 0), cover=(0, 0), book_id=None,
       role: str = "") -> Comic:
    return Comic(id=cid, file_name=name, page_count=pages_, file_size=size, language=lang, format=fmt,
                 number_value=number, title=title, page_width=page[0], page_height=page[1], cover_width=cover[0],
                 cover_height=cover[1], book_id=book_id, file_role=role, special=False)


MB = 1024 * 1024
THREE = [
    _c(1, "Lantern Reborn - Tin Courier (2006) (Digital) (Zqscan-Empire).cbr", 296, 120 * MB),
    _c(2, "Lantern Reborn - Tin Courier (2007) (Digital) (F) (Zqscan-Empire).cbz", 306, 480 * MB),
    _c(3, "Lantern Reborn - Tin Courier (2020) (hd-webrip) (Zq-GetComics).cbz", 452, 1050 * MB),
]


def test_three_versions_of_one_book():
    marks = quality.mark_versions(THREE)
    # 452 pages against 306 and 296 is far more than 3%: the 2020 web-rip wins on completeness, the digital
    # copies are clearly worse (fewer pages)
    assert marks[3]["best"] and marks[3]["quality_reason"][0] == quality.MOST_PAGES
    assert "Web-rip" in marks[3]["quality_reason"]
    assert marks[1]["lower_quality"] and marks[2]["lower_quality"]
    assert [c.id for c, _ in quality.ranked(THREE)] == [3, 2, 1]  # 306 vs 296 is 3.4%: pages still decide
    # were the page counts within 3%, the digital source with its fix would win over the web-rip
    close = [_c(1, THREE[0].file_name, 446, 120 * MB), _c(2, THREE[1].file_name, 449, 480 * MB),
             _c(3, THREE[2].file_name, 452, 1050 * MB)]
    assert [c.id for c, _ in quality.ranked(close)] == [2, 1, 3]
    assert quality.mark_versions(close)[2]["quality_reason"] == ["Digital (F)"]


def test_ties_fall_through_rule_by_rule():
    # equal pages (within 3%): resolution decides
    a = _c(1, "X (Digital).cbz", 100, 10, page=(1988, 3056))
    b = _c(2, "X (Digital).cbz", 101, 99, page=(2560, 3900))
    assert quality.best_of([a, b])[2]["best"] and quality.best_of([a, b])[1]["lower_quality"]
    assert "2560×3900" in quality.best_of([a, b])[2]["quality_reason"]
    # equal resolution: the source decides; inside one source the fix mark
    a = _c(1, "X (c2c) (scan).cbz", 100, 99, page=(2000, 3000))
    b = _c(2, "X (webrip).cbz", 100, 10, page=(2010, 3010))
    assert quality.best_of([a, b])[2]["best"]
    a = _c(1, "X (Digital).cbz", 100, 99)
    b = _c(2, "X (Digital) (F2).cbz", 100, 10)
    assert quality.best_of([a, b])[2]["best"]
    # everything equal but the size: the bigger file is best, the other is not "lower quality" (no clear loss)
    a, b = _c(1, "X.cbz", 100, 10), _c(2, "X.cbz", 100, 20)
    out = quality.best_of([a, b])
    assert out[2]["best"] and out[2]["quality_reason"] == [quality.LARGEST] and not out[1]["lower_quality"]
    # a full tie names no best one
    a, b = _c(1, "X.cbz", 100, 10), _c(2, "X.cbz", 100, 10)
    assert not any(m["best"] or m["lower_quality"] for m in quality.best_of([a, b]).values())
    # mixed data: one has inside-page sizes, the other only a cover size: covers compared for both
    a = _c(1, "X.cbz", 100, 10, page=(3000, 4000), cover=(1000, 1500))
    b = _c(2, "X.cbz", 100, 20, cover=(2000, 3000))
    assert quality.best_of([a, b])[2]["best"]


@pytest.mark.parametrize("blurry_pages, sharp_pages, best, why", [
    (24, 23, 2, "1988×3056"),  # one page (a second cover, a scanner's page) is no more complete issue
    (25, 23, 2, "1988×3056"),
    (49, 47, 2, "1988×3056"),
    (26, 23, 1, quality.MOST_PAGES),  # three pages of an issue are pages of the story
    (100, 97, 2, "1988×3056"),  # 3% as before
    (100, 96, 1, quality.MOST_PAGES),
    (10, 9, 1, quality.MOST_PAGES),  # a short file: one page is a tenth of it
])
def test_a_page_or_two_more_never_beats_the_sharper_scan(blurry_pages, sharp_pages, best, why):
    blurry = _c(1, "Lantern Reborn 001.cbz", blurry_pages, 40, page=(988, 1500))
    sharp = _c(2, "Lantern Reborn 001 (digital).cbz", sharp_pages, 90, page=(1988, 3056))
    for pair in ([blurry, sharp], [sharp, blurry]):
        marks = quality.best_of(pair)
        assert marks[best]["best"] and why in marks[best]["quality_reason"]
        assert marks[3 - best]["lower_quality"]
        assert quality.ranked(pair)[0][0].id == best
    a, b = quality.score(blurry), quality.score(sharp)
    assert (quality.compare(a, b)[0] > 0) == (best == 1)


def test_the_page_count_breaks_a_tie_before_the_size():
    a = _c(1, "X (Digital).cbz", 24, 10, page=(1988, 3056))
    b = _c(2, "X (Digital).cbz", 23, 99, page=(1988, 3056))
    out = quality.best_of([a, b])
    assert out[1]["best"] and quality.MOST_PAGES in out[1]["quality_reason"]
    assert not out[2]["lower_quality"]  # as good: one page is no clear loss
    assert quality.compare(quality.score(a), quality.score(b)) == (1, 4)


def test_languages_formats_and_books_are_never_versions():
    en = _c(1, "Saga v01 (Digital).cbz", 200, 10, number=1)
    pl = _c(2, "Saga v01 (Digital).cbz", 100, 99, number=1, lang="pl")
    assert quality.mark_versions([en, pl]) == {}
    issue = _c(3, "Saga 001.cbz", 30, 5, number=1, fmt="issue")
    assert quality.mark_versions([en, issue]) == {}  # an issue is no version of a TPB
    unknown = _c(4, "Saga v01.cbz", 200, 10, number=1, lang=None)
    assert quality.mark_versions([en, unknown]) == {}  # unknown only with unknown
    other_title = _c(5, "Other.cbz", 200, 10, title="Something Else")
    assert quality.mark_versions([THREE[0], other_title]) == {}  # unnumbered with another title: another book
    fmt = _c(6, "Book.pdf", 300, 10, fmt="book")
    att = _c(7, "Book extra.cbz", 300, 10, book_id=6, role="attachment")
    epub = _c(8, "Book.epub", 300, 10, fmt="book")
    assert quality.mark_versions([fmt, att, epub]) == {}


@pytest.fixture
def no_file_reads(monkeypatch):
    opened: list[str] = []

    def refuse(*args, **kwargs):
        opened.append(str(args[0]) if args else "?")
        raise AssertionError("a GET read a comic file")

    for module in (archive, pages):
        monkeypatch.setattr(module, "open_container", refuse)
    monkeypatch.setattr(pages, "read_pages_direct", refuse)
    monkeypatch.setattr(pages, "read_page_direct", refuse)
    return opened


def test_dump_series_and_duplicates_show_the_best_from_stored_data(libs, no_file_reads):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        dump = [import_file(db, make_cbz(libs / "Dump" / "Bestv" / n, pages=p)) for n, p in (
            ("Bestv Saga v01 (2019) (Digital).cbz", 3), ("Bestv Saga v01 (2021) (webrip).cbz", 6))]
        for c in dump:
            c.language = "en"
        db.flush()
        for c in dump:
            item = organizer.propose(db, c)
            item.number, item.format = "1", "tpb"
        lib = [import_file(db, make_cbz(libs / "Comics" / "Bestlib" / n, pages=p)) for n, p in (
            ("Bestlib 001 (2020) (Digital).cbz", 3), ("Bestlib 001 (2020) (c2c).cbz", 6))]
        for c in lib:
            c.language = "en"
        db.flush()
        assert lib[0].series_id == lib[1].series_id and lib[0].number_value == lib[1].number_value
        series_id = lib[0].series_id
        group = DuplicateGroup(reason="same_issue", signature=f"same_issue:{lib[0].id},{lib[1].id}")
        group.members = [DuplicateMember(comic_id=c.id) for c in lib]
        db.add(group)
        db.commit()
        dump_ids, lib_ids, group_id = [c.id for c in dump], [c.id for c in lib], group.id
        # the smaller file has more pages: "largest first" would keep the other one
        assert db.get(Comic, lib_ids[1]).file_size > 0
    admin = _client(app, "bestv-admin", admin=True)
    try:
        items = {e["comic"]["id"]: e for e in admin.get("/api/dump", headers=H).json()["items"]}
        assert items[dump_ids[1]]["best"] and items[dump_ids[0]]["lower_quality"]
        # the worse file names the better one, so the Dump lists it right below it
        assert items[dump_ids[0]]["better_id"] == dump_ids[1]
        assert "better_id" not in items[dump_ids[1]]
        assert items[dump_ids[1]]["quality_reason"][0] == quality.MOST_PAGES
        series = {c["id"]: c for c in admin.get(f"/api/series/{series_id}", headers=H).json()["comics"]}
        assert series[lib_ids[1]]["best"] and series[lib_ids[0]]["lower_quality"]
        groups = admin.get("/api/duplicates", headers=H).json()
        g = next(x for x in groups if x["id"] == group_id)
        assert g["best_id"] == lib_ids[1] and g["members"][0]["id"] == lib_ids[1]  # best first, kept by default
        assert g["members"][1]["lower_quality"]
    finally:
        admin.__exit__(None, None, None)
    assert no_file_reads == []
    with session_scope() as db:  # the page sizes come from the page_sizes job (it wants these comics)
        from app import jobs

        wanted = set(db.scalars(jobs.page_sizes_query()))
        assert set(dump_ids) | set(lib_ids) <= wanted
        assert db.scalar(select(Library.id).where(Library.is_dump.is_(True)))


def test_the_page_sizes_job_reads_the_headers(libs, monkeypatch):  # noqa: F811
    from app import jobs

    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())  # ids other tests left in the lane: not waiting here

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Bestsize" / "Bestsize v01.cbz", pages=7))
        cid = comic.id
    job_id = jobs.enqueue("page_sizes")
    jobs._run(job_id)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.page_width, comic.page_height) == (60, 90)  # make_cbz's pages
        assert cid not in set(db.scalars(jobs.page_sizes_query()))
    assert pages.sample_indexes(7) == [1, 2, 3, 4, 5] and pages.sample_indexes(40)[0] == 1
    assert len(pages.sample_indexes(40)) == 5 and pages.sample_indexes(2) == [0, 1]
