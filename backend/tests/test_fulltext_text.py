"""The text the full-text index keeps: words broken at a line end of a PDF, and scripts written without spaces."""

import pytest

from app.services import fulltext
from app.services.fulltext import build_query, joined_lines, spaced


@pytest.mark.parametrize("raw, text", [
    ("the lan\ufffeterns of the harbour", "the lanterns of the harbour"),
    ("the lan-\nterns of the harbour", "the lanterns of the harbour"),
    ("the lan- \n terns", "the lanterns"),
    ("the lan\u00ad\nterns", "the lanterns"),
    ("the lan\u2010\nterns", "the lanterns"),
    ("zażół\ufffeć gęślą", "zażółć gęślą"),
    ("THE LAN-\nTERNS", "THE LANTERNS"),
    # not a broken word
    ("Smith\ufffeJones", "Smith-Jones"),
    ("Smith-\nJones", "Smith-Jones"),
    ("T\ufffeshirt", "T-shirt"),
    ("1990-\n1995", "1990-\n1995"),
    ("1990\ufffe1995", "1990-1995"),
    ("- first\n- second", "- first\n- second"),
    ("he said -\nand left", "he said -\nand left"),
    ("well-known", "well-known"),
])
def test_words_broken_at_a_line_end(raw, text):
    assert joined_lines(raw) == text


def test_breaks_only_around_characters_without_spaces():
    assert spaced("猫の本 2 vol3").split("\u200b") == ["猫", "の", "本 2 vol3"]
    assert spaced("第3巻").split("\u200b") == ["第", "3", "巻"]
    for text in ("The harbour lanterns", "Żółw i gęś", "Москва",
                 "한국어 책", "หนังสือ"):  # Korean has spaces, Thai is left as it is
        assert spaced(text) == text
    once = spaced("図書館で読む")
    assert spaced(once) == once


def test_queries():
    assert build_query("図書館") == '"図 書 館"'
    assert build_query("猫") == '"猫"'
    assert build_query("第3巻 manga") == '"第 3 巻" "manga"*'
    assert build_query('"猫の本 東京"') == '"猫 の 本 東 京"'


@pytest.fixture()
def index(tmp_path, monkeypatch):
    monkeypatch.setattr(fulltext, "db_path", lambda: tmp_path / "fulltext.db")
    fulltext.reset_for_tests()
    yield fulltext.connect
    fulltext.reset_for_tests()


def _write(connect, comic_id, text, kind="epub"):
    conn = connect()
    with conn:
        fulltext._replace(conn, fulltext.Target(comic_id=comic_id, book_id=comic_id, path=f"/b/{comic_id}.{kind}",
                                                  ext=f".{kind}", stamp="1"),
                          [(0, None, text)], "ok", None)
    conn.close()


def _found(query):
    return {b["comic_id"]: b["hits"][0] for b in fulltext.search(None, query, readable_ids=lambda ids: set(ids))["books"]}


CLAUSE = "昨日は図書館で猫の本を読んだ。東京の夜。"


def test_a_word_inside_a_japanese_clause(index):
    _write(index, 1, CLAUSE)
    _write(index, 2, "書図館 and the harbour")  # the same characters in another order
    for word in ("図書館", "猫", "本を読んだ", "東京"):
        hit = _found(word)
        assert list(hit) == [1], word
        assert hit[1]["match"] == word
        assert "".join(p[0] for p in hit[1]["snippet"]).strip("…") in CLAUSE  # no invisible breaks on the page
    assert list(_found("harbour")) == [2]


def test_old_rows_get_their_breaks_once_without_reading_a_file(index, monkeypatch):
    with monkeypatch.context() as older:  # as an older version wrote them
        older.setattr(fulltext, "spaced", lambda text: text)
        _write(index, 1, CLAUSE)
        _write(index, 2, "The harbour lanterns")
        _write(index, 3, "One more lan\ufffetern of the moun-\ntains", "pdf")
        _write(index, 4, "A line of verse moun-\ntains", "epub")
    assert _found("\u732b") == {} and fulltext._old_rows()
    monkeypatch.setattr(fulltext, "read_text", lambda *a, **k: pytest.fail("a book file was read"))
    assert fulltext.renew_old_rows() == 2
    assert list(_found("\u732b")) == [1] and list(_found("lanterns")) == [2]
    assert sorted(_found("lantern")) == [2, 3] and list(_found("mountains")) == [3]
    assert not fulltext._old_rows() and fulltext.renew_old_rows() == 0
    conn = index()
    conn.execute("INSERT INTO chunks (chunks, rank) VALUES ('integrity-check', 1)")
    conn.close()


def test_an_empty_index_has_no_old_rows(index):
    assert not fulltext._old_rows()
