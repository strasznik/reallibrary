"""Tags are universes (services/universe_tags.py, app/data/universe_tags.json): the shipped list, its checks and the
matching of series names, titles and tags."""

import pytest
from sqlalchemy import select

from app import install_language
from app.db import session_scope
from app.models import Comic, IgnoredTag, Library, Series, Tag
from app.services import autotag, data_lists, universe_tags
from app.services.library import apply_default_tags, set_tags
from app.services.universe_tags import ListError, find, parse
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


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
    # a plain word in front of an edition, a number or a creator is the whole name
    ("Invincible Compendium", ["Invincible"]),
    ("Persona 5", ["Persona"]),
    ("BLAME! Master Edition", ["Blame!"]),
    ("Blade Annual #2", ["Blade"]),
    ("Runaways by Ann Example & Bo Sample", ["Runaways"]),
    ("Saga, Book 3: Qx Return", ["Saga"]),
    ("saga-deluxe-edition", ["Saga"]),
    ("Doom 2099", []),  # a longer number is part of the name
    ("Halo by Night", []),  # no creator: one word
    ("Warhammer 40,000 3", ["Warhammer 40,000"]),
    ("Invincible Summer", []),
    ("Special Edition 5", []),
    # spin-offs and events of a universe, characters of another universe's first name
    ("Spider-Geddon", ["Spider-Man"]),
    ("Spider-Girl: The Next Generation", ["Spider-Man"]),
    ("Flash Thompson", ["Spider-Man"]),
    ("Edge of Venomverse", ["Venom"]),
    ("PunisherMAX", ["Punisher"]),
    ("Ghostrider 5", ["Ghost Rider"]),
    ("The Mask Strikes Back", ["The Mask"]),
    ("Excalibur Special Edition", ["X-Men"]),
    ("Sword of Excalibur", []),
    ("Winter Soldier", ["Captain America"]),
    ("Winter Soldiers of Qx", []),
    ("X-Force: Child's Play", ["X-Men"]),
    ("Child's Play 2", ["Child's Play"]),
    ("GTO - Great Teacher Onizuka", ["Great Teacher Onizuka"]),
    ("Nova: Resurrection", ["Nova"]),
    ("Bossa Nova", []),
    ("Quantum & Woody", ["Quantum and Woody"]),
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
    from app.services.tag_filter import COMMON_NAMES, generic_words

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


# --- the automatic sources (library.set_tags, library.apply_default_tags, autotag) -----------------------------------

def _tags(c: Comic, kind: str = "tag") -> set[str]:
    return {t.name for t in c.tags if t.kind == kind}


def test_comicinfo_tags_come_in_as_universes_only(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qx13 Glow" / "Qx13 Glow 001.cbz"))
        assert not _tags(c)  # "Qx13 Glow" names no universe
        set_tags(db, c, {"tag": ["Amazing Spider-Man", "Qx13 Sparkle", "x-force", "Spooky", "HYBRID"],
                         "character": ["Qx13 Hero", "Spider-Man"], "genre": ["Horror"]})
        assert _tags(c) == {"Spider-Man", "X-Men"}
        assert _tags(c, "character") == {"Qx13 Hero", "Spider-Man"} and _tags(c, "genre") == {"Horror"}  # details stay
        # a tag the library already uses on a comic as the user writes tags is the library's own vocabulary
        other = import_file(db, make_cbz(libs / "Comics" / "Qx13 Other" / "Qx13 Other 001.cbz"))
        other.tags = [Tag(kind="tag", name="Qx13 Sparkle")]
        db.flush()
        set_tags(db, c, {"tag": ["qx13 sparkle", "Qx13 Sparkle"]})
        assert _tags(c) == {"Spider-Man", "X-Men", "Qx13 Sparkle"}
        # a sidecar is the app's own record: its tags come in as they are
        c.tags = []
        set_tags(db, c, {"tag": ["Qx13 Favourite"]}, curated=True)
        assert _tags(c) == {"Qx13 Favourite"}
        # an ignored universe is not added by an automatic source; the user's own edit may add it
        db.add(IgnoredTag(key="venom", name="Venom"))
        db.flush()
        set_tags(db, c, {"tag": ["Venom"]})
        assert "Venom" not in _tags(c)
        set_tags(db, c, {"tag": ["Venom"]}, manual=True)
        assert "Venom" in _tags(c)
        db.rollback()


def test_default_tags_are_the_universes_of_the_series_name(libs):  # noqa: F811
    with session_scope() as db:
        hulk = import_file(db, make_cbz(libs / "Comics" / "She-Hulk" / "She-Hulk 001.cbz"))
        assert _tags(hulk) == {"She-Hulk"}  # not "Hulk"
        team = import_file(db, make_cbz(libs / "Comics" / "Spider-Man & Venom" / "Spider-Man & Venom 001.cbz"))
        assert _tags(team) == {"Spider-Man", "Venom"}
        assert hulk.tags_defaulted and team.tags_defaulted  # filed: decided, a scan never adds to them again
        assert apply_default_tags(db, hulk) is False
        team.tags = [t for t in team.tags if t.name != "Venom"]
        team.tags_defaulted = False  # as a new item would be
        db.add(IgnoredTag(key="venom", name="Venom"))  # deleted on the Tags page: not added back
        db.flush()
        assert apply_default_tags(db, team) is False and _tags(team) == {"Spider-Man"}
        # the ComicVine character of the same name does not stand for the tag
        hulk.tags = [Tag(kind="character", name="She-Hulk")]
        hulk.tags_defaulted = False
        db.flush()
        assert apply_default_tags(db, hulk) and _tags(hulk) == {"She-Hulk"}
        db.rollback()


def test_books_get_the_universe_of_their_series(libs, polish):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books U", path=str(libs / "Books U"), kind="book")
            db.add(lib)
            db.flush()
        from app.services.filename_parser import series_key

        def series(name: str, **kw) -> Series:
            return Series(library_id=lib.id, name=name, key=series_key(name), **kw)

        cycle = series("Qx13 Opowiadania", universe="witcher")
        lone = series("Qx13 Saga Wiedźmina Rodu")
        named = series("Saga o Wiedźminie")
        db.add_all([cycle, lone, named])
        db.flush()
        books = []
        for s in (cycle, lone, named):
            c = Comic(path=str(libs / "Books U" / f"{s.name}.epub"), library_id=lib.id, file_name=f"{s.name}.epub",
                      file_ext="epub", format="book", series_id=s.id, series_name=s.name)
            db.add(c)
            books.append(c)
        db.flush()
        for c in books:
            apply_default_tags(db, c)
        # the user's universe (in the list's spelling), a cycle named like a universe; never a word of a title
        assert [_tags(c) for c in books] == [{"Wiedźmin"}, set(), {"Wiedźmin"}]
        db.rollback()


def test_suggestions_offer_universes_not_every_character(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qx13 Crossover" / "Qx13 Crossover 001.cbz"))
        c.title = "Qx13 Villain meets Kaczor Donald"
        db.add(Tag(kind="character", name="Qx13 Villain"))
        db.flush()
        vocab = autotag.vocabulary(db)
        assert "qx13villain" not in vocab and vocab["spiderman"] == ("Spider-Man", "tag")
        assert {vocab[k][0] for k in autotag.found_in(c.title, vocab, {})} == {"Donald Duck"}
        db.rollback()


def test_suggestions_read_plain_words_like_the_list_and_own_tags_as_words(libs):  # noqa: F811
    """A listed name that is a plain word counts as a whole name only; the library's own tags are found as words
    anywhere, whatever letters they are written with."""
    own = ["Qx20 Złota Era", "Qx20 Énigme", "Ночной Курьер", "黄昏の配達人"]
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qx20 Words" / "Qx20 Words 001.cbz"))
        c.tags = [_tag_row(db, "tag", name) for name in own]
        db.flush()
        vocab = autotag.vocabulary(db)
        mine = autotag.own_words(db, vocab)

        def found(text):
            return {vocab[k][0] for k in autotag.found_in(text, vocab, mine)}

        assert found("Invincible Iron Man") == {"Iron Man"}
        assert found("The Darkness Falls on Qx20") == set() and found("She-Hulk and the Doom Squad") == {"She-Hulk"}
        assert found("Invincible") == {"Invincible"} and found("Invincible 5") == {"Invincible"}
        assert found("Return of the Qx20 Zlota Era") == found("QX20 ZŁOTA ERA: powrót") == {"Qx20 Złota Era"}
        assert found("Qx20 enigme") == {"Qx20 Énigme"}
        assert found("Ночной курьер: начало") == {"Ночной Курьер"}
        assert found("黄昏の配達人 3") == {"黄昏の配達人"}
        assert found("Qx20 Złota") == set()  # whole names only
        db.rollback()


def test_manual_adds_give_a_tag_next_to_a_character_of_that_name(libs):  # noqa: F811
    """The Tags page's "add to", the bulk editor and an accepted suggestion add the tag (kind "tag") also to a comic
    that carries the ComicVine character of that name."""
    from types import SimpleNamespace

    from app.api.comics import BulkEdit, bulk_edit
    from app.api.library import SuggestionDecision, _accept_groups
    from app.models import TagSuggestion, User
    from app.services import tags as tags_svc
    from app.services.filename_parser import series_key

    with session_scope() as db:
        comics = [import_file(db, make_cbz(libs / "Comics" / "Qx14 Mix" / f"Qx14 Mix {n:03d}.cbz")) for n in (1, 2, 3)]
        hero = _tag_row(db, "character", "Spider-Man")
        for c in comics:
            c.tags = [hero]
        db.flush()
        tags_svc.add_to(db, "Spider-Man", [comics[0].id])
        user = db.scalar(select(User)) or SimpleNamespace(username="u", is_admin=True)
        bulk_edit(BulkEdit(comic_ids=[comics[1].id], add_tags=["Spider-Man"]), db, user)
        group = series_key("Qx14 Spider-Man")  # an older suggestion of the character
        db.add(TagSuggestion(tag_name="Spider-Man", tag_key=group, tag_kind="character", comic_id=comics[2].id))
        db.commit()
        _accept_groups(db, [SuggestionDecision(key=group)])
        for c in comics:
            db.refresh(c)
            assert _tags(c) == {"Spider-Man"} and _tags(c, "character") == {"Spider-Man"}, c.id
        for c in comics:
            c.tags = []
        db.commit()


def _tag_row(db, kind: str, name: str) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name)
        db.add(tag)
        db.flush()
    return tag


def test_book_subjects_are_no_vocabulary_of_comics(libs):  # noqa: F811
    """"Qx15 Subject" on a book only (a subject from the book AI) is no tag a comic's ComicInfo.xml or title brings;
    the same name on a comic is the library's own tag."""
    from app.services.library import own_tag

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books Q", path=str(libs / "Books Q"), kind="book")
            db.add(lib)
            db.flush()
        book = Comic(path=str(libs / "Books Q" / "qx15.epub"), library_id=lib.id, file_name="qx15.epub",
                     file_ext="epub", format="book", series_name="Qx15 Book")
        book.tags = [_tag_row(db, "tag", "Qx15 Subject")]
        db.add(book)
        comic = import_file(db, make_cbz(libs / "Comics" / "Qx15 Comic" / "Qx15 Comic 001.cbz"))
        db.flush()
        assert not own_tag(db, "Qx15 Subject") and "qx15subject" not in autotag.vocabulary(db)
        set_tags(db, comic, {"tag": ["Qx15 Subject"]})
        assert "Qx15 Subject" not in _tags(comic)
        comic.tags = [_tag_row(db, "tag", "Qx15 Subject")]
        db.flush()
        assert own_tag(db, "Qx15 Subject") and "qx15subject" in autotag.vocabulary(db)
        db.rollback()
