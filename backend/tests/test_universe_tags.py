"""Tags are universes (services/universe_tags.py, app/data/universe_tags.json): the shipped list, its checks and the
matching of series names, titles and tags."""

import pytest

from app import install_language
from app.services import data_lists, universe_tags
from app.services.universe_tags import ListError, find, parse


@pytest.fixture
def polish():
    before = install_language.current()
    install_language.set_current("pl")
    yield
    install_language.set_current(before)


def test_the_shipped_list_loads_and_is_general():
    data_lists.load_all()
    entries = universe_tags.entries()
    assert len(entries) >= 200
    names = {u.name for u in entries}
    for name in ("Spider-Man", "Hulk", "Venom", "Power Rangers", "Star Wars", "The Witcher", "Dune", "Middle-earth",
                 "Harry Potter", "Discworld", "Transformers", "Dragon Ball"):
        assert name in names


def test_every_built_in_book_universe_is_a_universe_of_the_list(polish):
    """One spelling per universe across the app: the book "Universe" field's built-in names are the list's names."""
    from app.services.book_universes import BUILT_IN

    shown = set(universe_tags.display_names())
    assert [name for name in BUILT_IN if name not in shown] == []


@pytest.mark.parametrize("text, tags", [
    ("The Amazing Spider-Man (2018)", ["Spider-Man"]),
    ("amazing-spider-man", ["Spider-Man"]),
    ("Spider-Man/Deadpool", ["Spider-Man", "Deadpool"]),
    ("Batman/Superman", ["Batman", "Superman"]),
    ("The Incredible Hulk", ["Hulk"]),
    ("Venom", ["Venom"]),
    ("Mighty Morphin Power Rangers", ["Power Rangers"]),
    ("x-force", ["X-Men"]),
    ("Death of Wolverine", ["Wolverine"]),
    ("Batman Beyond", ["Batman"]),
    ("Blade: Vampire Hunter (1994)", ["Blade"]),
    ("Saga", ["Saga"]),
    ("Invincible", ["Invincible"]),
    ("what-if", ["What If"]),
    ("Warhammer 40,000: Dawn of War", ["Warhammer 40,000"]),
    ("Strażnicy Galaktyki", ["Guardians of the Galaxy"]),
    ("Aliens: Colonial Marines", ["Alien"]),
    # a longer name wins over a shorter one inside it, and plain words count only as a whole name
    ("She-Hulk", ["She-Hulk"]),
    ("Spider-Woman", ["Spider-Woman"]),
    ("Iron Fist", ["Iron Fist"]),
    ("Doctor Doom", ["Doctor Doom"]),
    ("Death Note", ["Death Note"]),
    ("Blade Runner 2049", ["Blade Runner"]),
    ("Blade of the Immortal", []),
    ("Vinland Saga", ["Vinland Saga"]),
    ("Invincible Iron Man", ["Iron Man"]),
    ("Detective Conan", ["Detective Conan"]),
    ("Conan the Barbarian", ["Conan"]),
    ("Fundacja i Imperium", []),
    ("Usagi Yojimbo", ["Usagi Yojimbo"]),
    ("Gwiezdne wojny", ["Star Wars"]),
    ("", []),
    ("Tulacz 01 - Noc nad jeziorem", []),
])
def test_find(text, tags):
    assert find(text) == tags


def test_polish_installs_use_the_polish_names(polish):
    assert find("The Witcher") == ["Wiedźmin"]
    assert find("Saga o Wiedźminie") == ["Wiedźmin"]
    assert find("Donald Duck") == find("Kaczor Donald") == ["Kaczor Donald"]
    assert find("Dune Messiah") == ["Diuna"]
    assert universe_tags.canonical("witcher") == "Wiedźmin"
    assert find("Spider-Man") == ["Spider-Man"]  # no Polish name listed: the name everyone uses


def test_canonical_is_a_whole_name_only():
    assert universe_tags.canonical("The Hulk") == "Hulk"
    assert universe_tags.canonical("Bruce Banner") == "Hulk"
    assert universe_tags.canonical("Amazing Spider-Man") is None  # found by find(), not a spelling of the name
    assert universe_tags.canonical("Fantasy") is None


def test_one_word_spellings_found_anywhere_are_no_plain_words():
    """A one-word alias matched inside any name must be a name, never a word a title uses for something else:
    such names go to 'titles' (whole names only)."""
    from app.services.tag_cleanup import COMMON_NAMES, generic_words

    plain = set(generic_words()) | {w for w in COMMON_NAMES if " " not in w} | {
        "saga", "invincible", "blade", "storm", "robin", "monster", "alien", "aliens", "predator", "doom", "halo",
        "matrix", "fallout", "bone", "cable", "logan", "gambit", "lucifer", "preacher", "fables", "foundation",
        "fundacja", "titans", "spirit", "phantom", "shadow", "goon", "darkness", "akira", "bleach", "vagabond",
        "archie", "runaways", "blame", "sonic", "mario", "uzumaki", "watchmen", "straznicy", "basnie", "obcy"}
    scan = universe_tags.index()["scan"]
    single = sorted(k[0] for k in scan if len(k) == 1)
    assert [w for w in single if w in plain] == []


@pytest.mark.parametrize("items, problem", [
    ([], "must be a list"),
    ([{"aliases": ["X"]}], "needs a 'name'"),
    ([{"name": "Hulk", "color": "green"}], "unknown field 'color'"),
    ([{"name": "Hulk", "aliases": ["The Hulk"]}], "listed twice"),
    ([{"name": "Hulk", "aliases": ["Hulk!"]}], "listed twice"),
    ([{"name": "Hulk"}, {"name": "She-Hulk", "aliases": ["Hulk"]}], "already a spelling of 'Hulk'"),
    ([{"name": "Hulk", "aliases": ["!!!"]}], "no letter or digit"),
    ([{"name": "Hulk", "aliases": ["Hulk Smash"], "titles": ["Hulk Smash"]}], "listed twice"),
    ([{"name": "Hulk", "pl": ""}], "'pl' must be a name"),
    ([{"name": "Hulk", "aliases": "Banner"}], "must be a list"),
])
def test_the_loader_refuses_a_broken_list(items, problem):
    with pytest.raises(ListError, match=problem):
        parse(items)


def test_a_name_may_be_its_own_title():
    """'Saga' as name and title: matched only as a whole name."""
    (u,) = parse([{"name": "Saga", "titles": ["Saga"]}])
    assert u.titles == ("Saga",)
