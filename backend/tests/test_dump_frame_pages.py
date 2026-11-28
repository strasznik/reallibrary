"""0.39: Dump pages are a fixed number of frames, whatever their size; a frame is never cut."""
from app.services.dump_cache import dump_frame_pages, dump_pages


def test_a_big_frame_no_longer_fills_a_page_alone():
    ids = list(range(1, 234))  # newest first; ids 1..180 one frame (a long series), the rest single files
    groups = {i: "series|1|longseries|en" for i in range(1, 181)}
    by_files = dump_pages(ids, groups, 100)
    assert len(by_files[0]) == 180  # before: page 1 = that one frame
    pages = dump_frame_pages(ids, groups, 20)
    assert pages[0] == list(range(1, 181)) + list(range(181, 200))  # the frame + 19 single files = 20 frames
    assert sum(len(p) for p in pages) == len(ids)
    assert pages[1][0] == 200 and len(pages) == 3


def test_a_frame_is_listed_where_its_newest_file_is_and_never_split():
    ids = [10, 11, 12, 13, 14]
    groups = {10: "a", 12: "a", 14: "a", 11: "b"}
    pages = dump_frame_pages(ids, groups, 1)
    assert pages == [[10, 12, 14], [11], [13]]


def test_get_dump_pages_by_frames(monkeypatch):
    from app.api import manage
    from app.services import dump_cache

    snap = dump_cache.Snapshot.__new__(dump_cache.Snapshot)
    snap.ids, snap.groups, snap.unproposed, snap._pages, snap._existing = [1, 2, 3], {1: "g", 3: "g"}, [], {}, {}
    assert snap.frame_count() == 2
    assert snap.frame_pages(1) == [[1, 3], [2]]
    assert snap.pages(100) == [[1, 3, 2]]  # the file pages are kept apart from the frame pages
    assert "frames" in manage.get_dump.__code__.co_varnames
