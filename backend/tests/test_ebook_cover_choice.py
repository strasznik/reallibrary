"""The cover of an EPUB is chosen from the pictures it holds: an EPUB has no page images, so the cover dialog's page
thumbnails cannot exist for it (they answered 415). The declared cover comes first; the pick is kept as the book's
``cover_page`` (locked) and a rescan keeps it. Made-up names only."""

import io
import os
import random
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic
from app.services import book_cover_images, images, scanner
from app.services.library import locked_fields
from tests.test_fast_accept import H, _admin_client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _jpeg(seed: int, size=(240, 360)) -> bytes:
    rnd = random.Random(seed)  # noise: a file big enough not to count as an ornament
    img = Image.new("RGB", size)
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(size[0] * size[1])])
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def _icon() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 0, 0)).save(out, "PNG")
    return out.getvalue()


def _epub(path: Path) -> Path:
    """An EPUB 3 with a declared cover, two illustrations (the second listed first) and a tiny ornament."""
    path.parent.mkdir(parents=True, exist_ok=True)
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Zzcover Garden</dc:title>
  <dc:creator>Ann Author</dc:creator><dc:language>en</dc:language><dc:identifier id="uid">zzcover-1</dc:identifier></metadata>
 <manifest>
  <item id="ill2" href="images/plate2.jpg" media-type="image/jpeg"/>
  <item id="ornament" href="images/dot.png" media-type="image/png"/>
  <item id="cover-image" href="images/front.jpg" media-type="image/jpeg" properties="cover-image"/>
  <item id="ill1" href="images/plate1.jpg" media-type="image/jpeg"/>
  <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
 </manifest>
 <spine><itemref idref="ch1"/></spine>
</package>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                    '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                    '</rootfiles></container>')
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/ch1.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>'
                    + "A garden of words. " * 200 + "</p></body></html>")
        zf.writestr("OEBPS/images/front.jpg", _jpeg(1))
        zf.writestr("OEBPS/images/plate1.jpg", _jpeg(2))
        zf.writestr("OEBPS/images/plate2.jpg", _jpeg(3))
        zf.writestr("OEBPS/images/dot.png", _icon())
    return path


def test_the_pictures_of_an_epub_declared_cover_first(tmp_path):
    path = _epub(tmp_path / "Zzcover Garden.epub")
    assert book_cover_images.epub_images(path) == ["OEBPS/images/front.jpg", "OEBPS/images/plate2.jpg",
                                                   "OEBPS/images/plate1.jpg"]  # the ornament is left out
    assert book_cover_images.epub_image(path, 2) == _jpeg(2)
    assert book_cover_images.epub_images(tmp_path / "missing.epub") == []


def test_choose_an_epub_picture_as_cover_and_a_rescan_keeps_it(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _books_lib(db, libs)
        path = _epub(libs / "Books" / "Ann Author" / "Zzcover Garden" / "Zzcover Garden.epub")
        comic = scanner.process_file(db, lib, path, path.stat())
        db.flush()
        cid, own_hash = comic.id, comic.cover_hash
    client = _admin_client(app)
    assert client.get(f"/api/comics/{cid}/thumbs/0", headers=H).status_code == 415  # no page images: the old dialog
    choices = client.get(f"/api/comics/{cid}/cover-choices", headers=H).json()
    assert choices == {"mode": "images", "count": 3, "current": 0}
    pic = client.get(f"/api/comics/{cid}/cover-images/2?w=160", headers=H)
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/webp"
    assert client.get(f"/api/comics/{cid}/cover-images/9", headers=H).status_code == 404
    res = client.put(f"/api/comics/{cid}/cover", json={"page": 2}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.cover_page == 2 and "cover_page" in locked_fields(comic)
        assert comic.cover_hash == images.dhash(_jpeg(2)) != own_hash
    assert client.get(f"/api/comics/{cid}/cover-choices", headers=H).json()["current"] == 2
    # the file changes (a rescan reads it again): the chosen picture stays the cover
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 60))
    with session_scope() as db:
        lib = _books_lib(db, libs)
        comic = scanner.process_file(db, lib, path, path.stat(), force=True)
        db.flush()
        assert comic.cover_page == 2 and comic.cover_hash == images.dhash(_jpeg(2))
    assert client.put(f"/api/comics/{cid}/cover", json={"page": 7}, headers=H).status_code == 400
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zzcover%"))):
            c.missing = True
