import pytest

from app.services.collected import parse_collected
from app.services.filename_parser import parse_filename, series_key


@pytest.mark.parametrize(
    "name, series, number, kind, year, fmt",
    [
        ("The Amazing Spider-Man 001 (2018) (Digital) (Zqscan-Empire).cbr", "The Amazing Spider-Man", "1", "issue", 2018, None),
        ("Amazing Spider-Man #1 (2018).cbz", "Amazing Spider-Man", "1", "issue", 2018, None),
        ("Saga Vol. 1 TPB (2012).cbz", "Saga", "1", "vol", 2012, "tpb"),
        ("Spider man Vol1.cbz", "Spider man", "1", "vol", None, None),
        ("Spider man Vol2.pdf", "Spider man", "2", "vol", None, None),
        ("X-Men Omnibus Vol. 2 (2020).cbz", "X-Men", "2", "vol", 2020, "omnibus"),
        ("Berserk v01 (2003) (Digital) (Zqdank-Empire).cbz", "Berserk", "1", "vol", 2003, None),
        ("Chainsaw Man - Ch. 097.cbz", "Chainsaw Man", "97", "chapter", None, None),
        ("One Piece c1050.cbz", "One Piece", "1050", "chapter", None, None),
        ("Naruto Tom 05.pdf", "Naruto", "5", "vol", None, None),
        ("King Spawn 001 (2021).cbz", "King Spawn", "1", "issue", 2021, None),
        ("Star Wardens Prime #3 (2025).cbz", "Star Wardens Prime", "3", "issue", 2025, None),
        ("Hellboy 012.5 (2000).cbr", "Hellboy", "12.5", "issue", 2000, None),
        ("Batman - The Killing Joke (1988).cbz", "Batman - The Killing Joke", None, "none", 1988, None),
        ("Batman The Killing Joke One-Shot (1988).cbz", "Batman The Killing Joke", None, "none", 1988, "one_shot"),
        ("Thor_001_(2020).cbz", "Thor", "1", "issue", 2020, None),
        ("The.Walking.Dead.001.cbz", "The Walking Dead", "1", "issue", None, None),
        ("Kaiju No. 8 v03.cbz", "Kaiju No. 8", "3", "vol", None, None),
        ("Spider-Man 2099 001 (2015).cbz", "Spider-Man 2099", "1", "issue", 2015, None),
        ("Spider-Man 2099 (2015).cbz", "Spider-Man 2099", None, "none", 2015, None),
        ("2000 AD 2350 (2023).cbz", "2000 AD", "2350", "issue", 2023, None),
        ("Batman (2016) 001.cbz", "Batman", "1", "issue", 2016, None),
        ("[Group] Vagabond v12.cbz", "Vagabond", "12", "vol", None, None),
        ("Absolute Batman #1 (2024).cbz", "Absolute Batman", "1", "issue", 2024, None),
        ("Spider-Man - Deadpool 001 (2016).cbz", "Spider-Man - Deadpool", "1", "issue", 2016, None),
        ("Deadpool & Cable 001 (2024).cbz", "Deadpool & Cable", "1", "issue", 2024, None),
    ],
)
def test_parse_filename(name, series, number, kind, year, fmt):
    p = parse_filename(name)
    assert p.series == series
    assert p.number == number
    assert p.number_kind == kind
    assert p.year == year
    assert p.format_hint == fmt


def test_volume_and_issue():
    p = parse_filename("Amazing Spider-Man v2 #036.cbz")
    assert (p.series, p.volume, p.number) == ("Amazing Spider-Man", 2, "36")
    p = parse_filename("Amazing Spider-Man v2 036.cbz")
    assert (p.series, p.volume, p.number) == ("Amazing Spider-Man", 2, "36")


def test_title_after_number():
    p = parse_filename("Batman 001 - The Court of Owls (2011).cbz")
    assert (p.series, p.number, p.title) == ("Batman", "1", "The Court of Owls")


def test_series_key_groups_variants():
    assert series_key("Spider man") == series_key("Spider-Man") == series_key("The Spider-Man")
    assert series_key("Amazing Spider-Man") == series_key("The Amazing Spider-Man")
    assert series_key("Batman & Robin") == series_key("Batman and Robin")
    assert series_key("Spider man") != series_key("Batman")


def labels(text):
    return [
        (r.title, r.start, r.end) for r in parse_collected(text)[0]
    ]


def test_collected_marvel():
    text = (
        "SPIDER-MAN: BLUE. Contains material originally published in magazine form as "
        "SPIDER-MAN: BLUE #1-6. First printing 2004. ISBN 0-7851-1071-7."
    )
    assert labels(text) == [("Spider-Man: Blue", "1", "6")]


def test_collected_multiple_titles():
    text = (
        "Originally published in single magazine form as THE AMAZING SPIDER-MAN (2018) #1-6 "
        "and FREE COMIC BOOK DAY 2018 (AVENGERS/SPIDER-MAN) #1. Copyright 2018 Marvel."
    )
    got = parse_collected(text)[0]
    assert got[0].title == "The Amazing Spider-Man" and got[0].year == 2018
    assert (got[0].start, got[0].end) == ("1", "6")
    assert len(got) == 2


def test_collected_dc_without_hash():
    text = "Originally published in single magazine form in BATMAN 1-7. Copyright © 2012 DC Comics."
    assert labels(text) == [("Batman", "1", "7")]


def test_collected_polish():
    text = "Zawiera materiały opublikowane pierwotnie w zeszytach SAGA #1-6 oraz SAGA #7-12. Wszelkie prawa zastrzeżone."
    assert labels(text) == [("Saga", "1", "6"), ("Saga", "7", "12")]


def test_collected_none():
    assert parse_collected("Copyright 2020 Image Comics. All rights reserved.")[0] == []


def test_omnibus_in_the_name_refines_a_comicinfo_tpb():
    from app.services.formats import detect_format

    kw = dict(page_count=481, number="1", number_kind="issue")
    assert detect_format(filename_hint="omnibus", comicinfo_format="Trade Paper Back", **kw) == "omnibus"
    assert detect_format(filename_hint="tpb", comicinfo_format="Trade Paper Back", **kw) == "tpb"
    assert detect_format(filename_hint="omnibus", comicinfo_format="One-Shot", **kw) == "one_shot"


@pytest.mark.parametrize("name, series", [
    ("Batman - Shadows of the Harbor - The Deluxe Edition (2026) (digital) (Zq Group-Empire).cbr", "Batman - Shadows of the Harbor"),
    ("Saga - The Deluxe Edition v01 (2019).cbz", "Saga"),
    ("Watchmen - The Absolute Edition (2005).cbz", "Watchmen"),
    ("The Amazing Spider-Man - The Omnibus (2020).cbz", "The Amazing Spider-Man"),
    ("Batman - The Dark Knight Returns - Deluxe Edition (2026).cbr", "Batman - The Dark Knight Returns"),
    ("Batman - The Long Halloween (1996).cbz", "Batman - The Long Halloween"),
    ("The Walking Dead Deluxe 001 (2018).cbz", "The Walking Dead"),
])
def test_edition_words_take_their_article_with_them(name, series):
    assert parse_filename(name).series == series


@pytest.mark.parametrize("series, publisher, tags", [
    ("Star Wardens Prime", "Boom Entertainment", ["star-wardens"]),
    ("Deadpool", "Marvel", ["deadpool"]),
    ("Deadpool & Cable", "Marvel", ["deadpool", "cable"]),
    ("Spider-Man/Deadpool", "Marvel", ["spider-man", "deadpool"]),
    ("Ghost Rider Epic Collection", "Marvel", ["ghost-rider"]),
    ("Max Zorn, Agent of S.T.O.R.M. Classic", "Marvel", ["max-zorn"]),
    ("Batman - Shadows of the Harbor", "DC Comics", ["batman"]),
    ("The Amazing Spider-Man", "Marvel", ["amazing-spider-man"]),
    ("Marvel: Zq Anniversary Omnibus", "Marvel", []),
    ("Moonbeam Comics", "Marvel", ["moonbeam-comics"]),
    ("Berserk", None, ["berserk"]),
    ("Doodlebook Vol. 2 (2019)", None, ["doodlebook"]),
])
def test_default_tags_from_series_name(series, publisher, tags):
    from app.services.filename_parser import default_tags

    assert default_tags(series, publisher) == tags


def test_comicinfo_placeholders_are_not_numbers():
    from app.services.comicinfo import parse_comicinfo
    from app.services.filename_parser import real_number, real_volume

    xml = b"<ComicInfo><Series>Moonbeam Comics</Series><Number>[nn]</Number><Volume>71234</Volume></ComicInfo>"
    info = parse_comicinfo(xml)
    assert info.number is None and info.volume is None  # a release group's unfilled template, a ComicVine id
    assert [real_number(v) for v in ("[nn]", "NN", "xx", "#", "??", "1", "12a", "0", "-1", "1/2")] == \
        [None, None, None, None, None, "1", "12a", "0", "-1", "1/2"]
    assert [real_volume(v) for v in (1, 2016, 71234)] == [1, 2016, None]


@pytest.mark.parametrize("written, month", [("-1", None), ("0", None), ("13", None), ("May", None), ("1", 1), ("12", 12)])
def test_comicinfo_month_is_a_month(written, month):
    from app.services.comicinfo import parse_comicinfo

    xml = f"<ComicInfo><Series>Moonbeam Comics</Series><Year>1999</Year><Month>{written}</Month></ComicInfo>".encode()
    info = parse_comicinfo(xml)
    assert (info.year, info.month) == (1999, month)
