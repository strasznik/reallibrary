"""Volume and chapter numbers of other languages, scripts and habits in file names (services/volume_words.py).

``fixtures/volume_words.tsv`` holds the names: "read" is what the words must find, "kept" are names of comics,
magazines and books with the same words in their titles. A new word needs rows in both."""

import time
from pathlib import Path

import pytest

from app.services import data_lists, volume_words
from app.services.filename_parser import ParsedName, parse_filename

ROWS = [line.split("\t") for line in (Path(__file__).parent / "fixtures" / "volume_words.tsv")
        .read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]


def said(p: ParsedName) -> str:
    out = [p.series]
    if p.number is not None:
        out.append(f"{p.number_kind} {p.number}" + (f"-{p.last}" if p.last else ""))
    if p.volume is not None:
        out.append(f"of volume {p.volume}")
    if p.year:
        out.append(f"{p.year}" + (f"-{p.month:02d}" if p.month else ""))
    if p.count:
        out.append(f"of {p.count}")
    if p.format_hint:
        out.append(p.format_hint)
    if p.title:
        out.append(f'"{p.title}"')
    return " | ".join(out)


@pytest.mark.parametrize("name, expected", ROWS, ids=[name for name, _ in ROWS])
def test_names(name, expected):
    assert said(parse_filename(name)) == expected


def test_the_table_is_whole():
    assert len(ROWS) == len({name for name, _ in ROWS}) >= 450


@pytest.mark.parametrize("name, number, kind, series", [
    ("Silver Fox Diary c001-010.cbz", "1", "chapter", "Silver Fox Diary"),
    ("Renard Argent Tome 5.cbz", "5", "issue", "Renard Argent Tome"),
    ("銀色のきつね 第05巻.cbz", None, "none", "銀色のきつね 第05巻"),
    ("Silver Fox Diary v01 [2004].cbz", "1", "vol", "Silver Fox Diary"),
    ("Silver Fox Diary_re v01.cbz", "1", "vol", "Silver Fox Diary're"),
])
def test_a_library_file_is_read_as_when_it_came_in(name, number, kind, series):
    p = parse_filename(name, new_forms=False)
    assert (p.number, p.number_kind, p.series, p.last, p.year) == (number, kind, series, None, None)


@pytest.mark.parametrize("name, series", [
    ("Heaven_s Lantern v01.cbz", "Heaven's Lantern"), ("Don_t Wake the Fox v02.cbz", "Don't Wake the Fox"),
    ("You_re Next v01.cbz", "You're Next"), ("We_ll Always Have Foxes v01.cbz", "We'll Always Have Foxes"),
    ("I_m a Fox v01.cbz", "I'm a Fox"), ("Silver Fox_re v01.cbz", "Silver Fox re"),
    ("Fox la Fox_d v01.cbz", "Fox la Fox d"), ("some_book-publisher_m.cbz", "some book-publisher m"),
])
def test_underscores_for_apostrophes(name, series):
    assert parse_filename(name).series == series


def test_letters_in_two_pieces():
    """macOS writes "が" and "é" as two characters."""
    import unicodedata

    for name in ("きつねが村 第05巻.cbz", "Zorro Plateado Capítulo 12.cbz", "Srebrny Lis Rozdział 12.cbz"):
        assert parse_filename(unicodedata.normalize("NFD", name)) == parse_filename(name)


def test_long_names_take_no_time():
    started = time.monotonic()
    for part in ("Vol. 1 - ", "c001-", "第1", "3-in-1 ", "[2004", "(v1 ", "T05 ", "S1 ", "you_", "a-", "0" * 9, "卷", "ch. 1a",
                 "nr 1 ", "Issue #", "1 - ", "the last ", "Book One ", "the jungle book 1 ", "(2016) Digital "):
        parse_filename(part * (4000 // len(part)) + ".cbz")
    assert time.monotonic() - started < 5


def test_every_word_of_the_data_file_is_read():
    table = data_lists.shipped("volume_words")
    ordinary = dict(table.ordinary)
    for kind, words, mark in (("vol", table.volume, "Vol."), ("chapter", table.chapter, "Ch.")):
        for word in words:
            tail = "1-3" if ordinary.get(word) == ("range",) else "3"
            found = ParsedName()
            text = volume_words.canonical(f"Silver Fox - {word} {tail}", found)
            assert f"{mark} {tail[0]}" in " ".join(text.split()), (kind, word, text)


@pytest.mark.parametrize("name", ["Silver Fox Diary nr 12.cbz", "Silver Fox Diary Issue 12.cbz", "Srebrny Lis zeszyt 12.cbz",
                                  "Silver Fox Diary Book 12.cbz"])
def test_a_library_file_keeps_the_issue_word_in_its_series(name):
    p = parse_filename(name, new_forms=False)
    assert (p.series, p.number) == (name[:-len(" 12.cbz")], "12")


def test_numbered_files_of_a_book_folder_stay_its_own_series():
    """"Book One/001" and "Book Two/001" are two issues 1 of two series, not one issue twice."""
    from types import SimpleNamespace

    from app.services.scanner import _folder_hints

    library = SimpleNamespace(path="/comics", is_dump=False)
    for folder in ("Silver Fox Diary Book One", "Silver Fox Diary Volume Two", "Silver Fox Diary Nr.3"):
        assert _folder_hints(library, Path(f"/comics/House/{folder}/001.cbz"))[1] == folder
