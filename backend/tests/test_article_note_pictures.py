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
from tests.test_articles import _library as articles_library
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


# --- one picture, several notes ---------------------------------------------------------------------------------------

def test_two_notes_with_one_picture_both_get_it(lib):  # noqa: F811
    """The last note takes the file along; until then it waits in the inbox."""
    _picture(lib / "Inbox" / "assets/plan.png", "red")
    _picture(lib / "Inbox" / "assets/own.png", "blue")
    _note(lib / "Inbox" / "First.md", "First", "assets/plan.png", "assets/own.png")
    _note(lib / "Inbox" / "deeper" / "Second.md", "Second", "../assets/plan.png")
    with session_scope() as db:
        articles.import_file(db, articles_library(db), lib / "Inbox" / "First.md")
        assert _left(lib) == ["assets/plan.png", "deeper/Second.md"]
        first = _article(db, "First")
        assert _shown(first) == {"assets/plan.png": "red", "assets/own.png": "blue"}
        assert sorted(p.name for p in (Path(first.path) / "original" / "assets").iterdir()) == ["own.png", "plan.png"]
        assert not _import_inbox(db).failed
        second = _article(db, "Second")
        assert _shown(second) == {"../assets/plan.png": "red"} and first.images_skipped == second.images_skipped == 0
        assert _left(lib) == [] and (Path(second.path) / "original" / "assets" / "plan.png").is_file()


def test_a_waiting_note_that_changed_is_read_again(lib):  # noqa: F811
    _picture(lib / "Inbox" / "plan.png", "red")
    for title in ("One", "Two"):
        _note(lib / "Inbox" / f"{title}.md", title, "plan.png")
    other = _note(lib / "Inbox" / "Zed.md", "Zed", "plan.png")
    with session_scope() as db:
        articles.import_file(db, articles_library(db), lib / "Inbox" / "One.md")
        assert "plan.png" in _left(lib)
        _note(other, "Zed without")
        articles.import_file(db, articles_library(db), lib / "Inbox" / "Two.md")
        assert _left(lib) == ["Zed.md"]


def test_a_failed_import_leaves_the_shared_picture_once(lib, monkeypatch):  # noqa: F811
    _picture(lib / "Inbox" / "plan.png", "red")
    for title in ("One", "Two"):
        _note(lib / "Inbox" / f"{title}.md", title, "plan.png")
    monkeypatch.setattr(articles, "write_record", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
    with session_scope() as db:
        with pytest.raises(OSError):
            articles.import_file(db, articles_library(db), lib / "Inbox" / "One.md")
        assert _left(lib) == ["One.md", "Two.md", "plan.png"]
        assert [p.name for p in lib.iterdir()] == ["Inbox"]


@pytest.mark.parametrize("link", ["gone.png", "../../outside.png", "notes.txt", "//example.com/a.png"])
def test_a_picture_that_cannot_be_had_is_counted(lib, link):  # noqa: F811
    _picture(lib / "outside.png", "red")
    _note(lib / "Inbox" / "Zed.md", "Zed", link, "https://example.com/lamp.png")
    with session_scope() as db:
        assert not _import_inbox(db).failed
        a = _article(db, "Zed")
        assert a.images_skipped == 1 and "lamp.png" in articles.body_of(a) and "gone.png" not in articles.body_of(a)
    (lib / "outside.png").unlink()
