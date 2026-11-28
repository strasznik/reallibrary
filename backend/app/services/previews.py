"""Page previews ("Allow spoilers"): three inside pages of a comic, to see the art style.

Built once, like covers, and kept in the thumbnails folder (``<thumbs root>/previews``): the three pages are
read in one pass (from the reader cache when the comic is extracted there, otherwise one archive open — a
solid archive is decompressed once) by the ``page_previews`` job. Serving them never touches the library.
``Comic.preview_json`` records what was built (``{"mtime": .., "pages": [..]}``), so "has previews" is a
column check, not a stat; a changed file (new mtime) needs new previews.
"""

import json
import random
from pathlib import Path

from sqlalchemy.orm import object_session

from ..config import get_config
from ..models import Comic
from . import atomic, images, pages

COUNT = 3
WIDTH = 900
MIN_PAGES = 4  # fewer pages: nothing inside worth showing (cover, a page, back cover)


def preview_pages(comic: Comic) -> list[int]:
    """Up to three stable pseudo-random page indexes from the 15 %-85 % range of the comic (the cover and
    the back matter are skipped), seeded by the comic id. Fewer for short comics, none under MIN_PAGES."""
    count = comic.page_count or 0
    if count < MIN_PAGES:
        return []
    lo, hi = int(count * 0.15), int(count * 0.85)
    lo = max(lo, 1)  # never the first page (usually the cover)
    hi = min(max(hi, lo + 1), count - 1)  # never the last page
    pool = [i for i in range(lo, hi) if i != comic.cover_page]
    want = COUNT if count >= 8 else max(1, count // 3)
    rng = random.Random(comic.id)
    return sorted(rng.sample(pool, min(want, len(pool))))


def preview_path(comic: Comic, index: int) -> Path:
    return pages._cache_root("previews") / f"{comic.id}_{index}_{int(comic.file_mtime)}.webp"


def stored(comic: Comic) -> list[int]:
    """Page indexes of the previews built for the current file (empty: none, or the file changed)."""
    if not comic.preview_json:
        return []
    try:
        data = json.loads(comic.preview_json)
    except ValueError:
        return []
    if not isinstance(data, dict) or data.get("mtime") != int(comic.file_mtime):
        return []
    return [int(i) for i in data.get("pages") or []]


def is_done(comic: Comic) -> bool:
    """The job has handled the current file (previews built, or none possible / the file was unreadable)."""
    if not comic.preview_json:
        return False
    try:
        data = json.loads(comic.preview_json)
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("mtime") == int(comic.file_mtime)


def has_previews(comic: Comic) -> bool:
    # during a thumbnails-disk fallback the stored previews are on the missing disk: show none
    return bool(stored(comic)) and not get_config().thumbs_fallback


def build(comic: Comic) -> list[int]:
    """Reads the chosen pages in one pass and stores them as webp. Sets ``preview_json``. Returns the pages."""
    picks = preview_pages(comic)
    mtime = int(comic.file_mtime)
    if not picks:
        comic.preview_json = json.dumps({"mtime": mtime, "pages": []})
        return []
    if pages.is_cached(comic):  # extracted for reading already: no library access at all
        data = [pages.read_page(comic, i, pdf_width=WIDTH * 2) for i in picks]
    else:
        data = pages.read_pages_direct(comic, picks, pdf_width=WIDTH * 2)  # one archive open
    drop(comic.id)
    for index, (raw, _ext) in zip(picks, data, strict=True):
        path = preview_path(comic, index)
        atomic.write_bytes(path, images.thumbnail(raw, WIDTH, quality=82))  # same encoder/quality as covers
    comic.preview_json = json.dumps({"mtime": mtime, "pages": picks})
    return picks


def mark_failed(comic: Comic) -> None:
    """An unreadable file: tried once for this version of the file (a retry or a changed file tries again)."""
    comic.preview_json = json.dumps({"mtime": int(comic.file_mtime), "pages": [], "error": True})


def drop(comic_id: int) -> None:
    folder = get_config().thumbs_root / "previews"
    if folder.is_dir():
        for p in folder.glob(f"{comic_id}_*.webp"):
            p.unlink(missing_ok=True)


def forget(comic: Comic) -> None:
    """The file changed or left the library: its previews are dropped and built again when needed."""
    comic.preview_json = None
    drop(comic.id)


def retag(comic: Comic, old_mtime: float, new_mtime: float) -> None:
    """The file was rewritten but its pages did not change (ComicInfo.xml added): keep the previews."""
    picks = stored(comic)
    if not picks or int(old_mtime) == int(new_mtime):
        return
    folder = get_config().thumbs_root / "previews"
    for index in picks:
        src = folder / f"{comic.id}_{index}_{int(old_mtime)}.webp"
        if src.exists():
            src.rename(folder / f"{comic.id}_{index}_{int(new_mtime)}.webp")
    comic.preview_json = json.dumps({"mtime": int(new_mtime), "pages": picks})


def enabled(db=None, comic: Comic | None = None) -> bool:
    from ..settings_store import get_setting

    db = db if db is not None else (object_session(comic) if comic is not None else None)
    return bool(db is not None and get_setting(db, "allow_spoilers"))


def detail(comic: Comic) -> list[dict]:
    """``previews`` of the comic detail: DB only (the setting and the column)."""
    if not enabled(comic=comic) or not has_previews(comic):
        return []
    return [{"page": idx, "url": f"/api/comics/{comic.id}/preview/{n}?v={int(comic.file_mtime)}"}
            for n, idx in enumerate(stored(comic))]


def file_for(comic: Comic, n: int) -> Path | None:
    picks = stored(comic) if has_previews(comic) else []
    if not 0 <= n < len(picks):
        return None
    path = preview_path(comic, picks[n])
    if path.is_file():
        return path
    left = get_config().cache_dir / "previews" / path.name  # not yet carried to a new thumbnails folder
    return left if left.is_file() else None
