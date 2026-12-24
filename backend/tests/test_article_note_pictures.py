"""The pictures of Markdown notes dropped into the articles' inbox: from any folder beside the note, also one called
"images" like the article's own; one that several notes show; one that is not there."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Article
from app.services import article_html as ah
from app.services import articles
from tests.test_articles import _aged, _import_inbox, lib  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

COLOURS = {"red": (250, 0, 0), "blue": (0, 0, 250)}


def _picture(path: Path, colour: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 30), COLOURS[colour]).save(path, "PNG")
    return _aged(path)


def _note(path: Path, title: str, *links: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n\n".join([f"# {title}", "Some words about it.", *(f"![{x}]({x})" for x in links)])
    path.write_text(text + "\n", encoding="utf-8")
    return _aged(path)


def _article(db, title: str) -> Article:
    return db.scalar(select(Article).where(Article.title == title))


def _shown(a: Article) -> dict[str, str]:
    """{the picture's label: the colour the article's page shows for it}."""
    out = {}
    for name in ah.lhtml.fragment_fromstring(ah.markdown_html(articles.body_of(a)), create_parent="div").iter("img"):
        with Image.open(io.BytesIO(articles.image_file(a, name.get("src").split("/", 1)[1]).read_bytes())) as im:
            pixel = im.convert("RGB").getpixel((5, 5))
        out[name.get("alt")] = next(k for k, v in COLOURS.items() if v == pixel)
    return out


def _left(root: Path) -> list[str]:
    return sorted(p.relative_to(root / "Inbox").as_posix() for p in (root / "Inbox").rglob("*") if p.is_file())


@pytest.mark.parametrize("red, blue", [("images/plan.png", "assets/lamp.png"), ("images/001.png", "assets/b.png"),
                                       ("images/002.png", "images/001.png")])
def test_pictures_in_a_folder_called_images(lib, red, blue):  # noqa: F811
    _picture(lib / "Inbox" / red, "red")
    _picture(lib / "Inbox" / blue, "blue")
    _note(lib / "Inbox" / "Zed.md", "Zed", red, blue)
    with session_scope() as db:
        assert not _import_inbox(db).failed
        a = _article(db, "Zed")
        assert _shown(a) == {red: "red", blue: "blue"} and a.images_skipped == 0
        assert _left(lib) == [] and (Path(a.path) / "original" / red).is_file()


def test_the_pictures_an_article_has_stay_when_more_are_stored(lib, monkeypatch):  # noqa: F811
    _picture(lib / "Inbox" / "images/plan.png", "red")
    _note(lib / "Inbox" / "Zed.md", "Zed", "images/plan.png", "https://example.com/lamp.png")
    blue = _picture(lib / "blue.png", "blue").read_bytes()
    monkeypatch.setattr(articles, "fetch_allowed", lambda db: True)
    monkeypatch.setattr(articles, "_web_resolver", lambda *a: lambda src: blue)
    with session_scope() as db:
        _import_inbox(db)
        a = _article(db, "Zed")
        assert articles.store_pictures(db, a, fetcher=object()) == (1, 0)
        assert _shown(a) == {"images/plan.png": "red", "https://example.com/lamp.png": "blue"}
        assert len(json.loads((Path(a.path) / "article.json").read_text(encoding="utf-8"))["images"]) == 2
