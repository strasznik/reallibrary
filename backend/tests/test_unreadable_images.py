"""0.39: pages taller than WebP allows are scaled down for covers and previews."""
import io

from PIL import Image

from app.services import images


def _png(w, h):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, "PNG")
    return buf.getvalue()


def test_fit_size_keeps_both_sides_within_the_webp_limit():
    w, h = images.fit_size(1245, 57600, 400)
    assert w <= 400 and h <= images.WEBP_MAX
    assert images.fit_size(1000, 1500, 400) == (400, 600)  # ordinary pages: as before
    assert images.fit_size(300, 400, 400) == (300, 400)
    w, h = images.fit_size(40000, 100, 50000)
    assert w <= images.WEBP_MAX


def test_a_very_tall_page_gets_a_webp_thumbnail():
    data = images.thumbnail(_png(400, 20000), 400)
    img = Image.open(io.BytesIO(data))
    assert img.format == "WEBP" and img.height <= images.WEBP_MAX


def test_a_comicinfo_saved_as_page_one_is_no_page(libs):  # noqa: F811
    import json
    import os
    import time
    import zipfile

    from app.db import session_scope
    from tests.test_trash_and_dump import import_file

    path = libs / "Dump" / "Mislabeled Cover v01 (2004).cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Book/Book-001.jpg", "<?xml version='1.0'?>\n<ComicInfo><Series>Mislabeled Cover</Series>"
                                         "<Writer>Someone</Writer></ComicInfo>")
        for i in range(2, 5):
            zf.writestr(f"Book/Book-{i:03d}.jpg", _jpeg(i))
    old = time.time() - 3600
    os.utime(path, (old, old))
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error is None
        assert comic.page_count == 3
        assert json.loads(comic.pages_json)[0] == "Book/Book-002.jpg"
        assert comic.cover_page == 0 and comic.cover_width == 60
        assert "Someone" in comic.creators_json  # the stray ComicInfo.xml is the file's metadata
        comic.missing = True  # leaves the shared test Dump as it was (later tests list it)
    path.unlink()


def _jpeg(i):
    buf = io.BytesIO()
    Image.new("RGB", (60, 90), (i * 30, 10, 10)).save(buf, "JPEG", comment=b"mislabeled %d" % i)
    return buf.getvalue()


from tests.test_trash_and_dump import libs  # noqa: E402,F401 (fixture)
