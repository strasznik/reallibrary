"""One person under several spellings: the key of a name (services/authors.py), the people of one role
(``one_each``), the author entities of books (services/book_authors.py: automatic joins, display names, the list of
pairs, the migration of stored keys) and the corrections kind for creators stored before. Made-up names, on a
database of its own."""

import json
from itertools import permutations

import pytest
from sqlalchemy import select, text

from app.models import Author, AuthorAlias, AuthorMerge, AuthorPair, BookAuthor, Comic, Library
from app.services import book_authors, corrections, creator_corrections
from app.services.authors import author_key, glued_initials, name_words, one_each, person_matches
from app.services.comicinfo import parse_comicinfo
from tests.test_universe_cleanup import db  # noqa: F401 (the in-memory database of its own)


@pytest.fixture
def books(db):  # noqa: F811
    lib = Library(name="Books", path="/nowhere/Books", kind="book")
    db.add(lib)
    db.flush()
    return lib


def _book(db, lib, authors, n=[0], **kw):  # noqa: B006, F811 (a counter for unique paths)
    n[0] += 1
    c = Comic(path=f"/nowhere/{lib.name}/one-person-{n[0]}.epub", library_id=lib.id, file_name=f"{n[0]}.epub",
              file_ext="epub", format=kw.pop("format", "book"),
              creators_json=json.dumps(kw.pop("creators", {"author": authors}), ensure_ascii=False), **kw)
    db.add(c)
    db.flush()
    return c


def _names(db, comic) -> list[str]:  # noqa: F811
    return list(db.scalars(select(Author.name).join(BookAuthor, BookAuthor.author_id == Author.id)
                           .where(BookAuthor.comic_id == comic.id).order_by(BookAuthor.position)))


# --- the key ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a,b", [
    ("Ann Example", "Ann Example [12345]"),
    ("Mara O'Zorn", "Mara O’Zorn"),
    ("Mara O'Zorn", "Mara OZorn"),
    ("Jean-Claude Zorn", "Jean Claude Zorn"),
    ("Ho‐Yeon Zim", "Ho-yeon Zim"),  # a typographic hyphen
    ("JRR Zorn", "J.R.R. Zorn"),
    ("CJ Zorn", "C. J. Zorn"),
    ("Zorn CJ", "C.J. Zorn"),
    ("Ng Andrew", "Andrew NG"),
    ("VLK Jan", "Jan Vlk"),
    ("NOWAK PRZ", "Prz Nowak"),  # a catalogue's capitals
])
def test_one_key(a, b):
    assert author_key(a) == author_key(b) != ""


@pytest.mark.parametrize("a,b", [
    ("John Zorn Jr.", "John Zorn"),
    ("JRR Zorn", "J. Zorn"),
    ("IG Zorn", "I. G. Zorn"),  # with a vowel it may be a word: "Al Zorn", "Ed Zorn"
    ("Zorn Studio 12", "Zorn Studio"),
    ("Ann [B.] Example-Zorn", "Ann Example"),
    ("小野 十三", "小野 十四"),
])
def test_two_keys(a, b):
    assert author_key(a) != author_key(b)


def test_initials_written_together():
    assert glued_initials(["JRR", "Zorn"]) == {"JRR"} and glued_initials(["Zorn", "CJ"]) == {"CJ"}
    for name in ("VLK Jan", "John Zorn JR", "NOWAK PRZ", "PRZ", "IG Zorn", "Jrr Zorn", "ZORNAK CJ Ann"):
        assert not glued_initials(name.split()), name


def test_name_words_and_matches():
    assert name_words("JRR Zorn-Example [77]") == ["j", "r", "r", "zorn", "example"]
    assert name_words("DC Comics") == ["d", "c", "comics"] and name_words("DC") == ["dc"]
    assert person_matches("Zorn", "Mara O'Hara-Zorn") and person_matches("J.R.R. Zorn", "JRR Zorn")
    assert not person_matches("Zorn", "Mara Zornak")
    assert book_authors._proper_case("J.R.R. Zorn") and not book_authors._proper_case("ZORNAK Jan")
    assert author_key("[123] " * 4000) and author_key("-" * 20000) == ""  # long input: no quadratic work


@pytest.mark.parametrize("names,people", [
    (["Ann Example [12345]", "Ann Example", "Bob Sample [7]"], ["Ann Example", "Bob Sample"]),
    (["Ana Ibanez", "Bob Sample", "Ana Ibáñez"], ["Ana Ibáñez", "Bob Sample"]),  # the letters are kept
    (["A. B. Zorn", "A.B. Zorn"], ["A. B. Zorn"]),  # else the first one
    (["Bob Sample", "Bob Sample"], ["Bob Sample"]),
    (["Bob Sample Jr.", "Bob Sample"], ["Bob Sample Jr.", "Bob Sample"]),
    (["???", "???", "!"], ["???", "!"]),
    (["", "[12]"], []),
])
def test_the_people_of_a_role(names, people):
    assert one_each(names) == people


def test_comicinfo_creators_lose_the_id():
    info = parse_comicinfo("<ComicInfo><Writer>Ann Example [12345], Bob Sample</Writer>"
                           "<Penciller>Bob Sample [7], Bob Sample</Penciller></ComicInfo>".encode())
    assert info.creators == {"writer": ["Ann Example", "Bob Sample"], "penciller": ["Bob Sample"]}


# --- author entities -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("known,spelling,joined", [
    ("Anton Qwermann", "A. Qwermann", True),
    ("Anton Qwermann", "Qwermann A.", True),
    ("Qwermann, Anton", "A. Qwermann", True),
    ("G.T. Qwerman Sr.", "G T Qwerman", True),  # "Sr." is no family name
    ("Anton Qwermann", "Q. Anton", False),  # the initial would be the family name
    ("Anton Qwermann", "Qwermann", False),
])
def test_an_initial_joins_the_same_family_name_only(db, books, known, spelling, joined):  # noqa: F811
    first, second = _book(db, books, [known]), _book(db, books, [spelling])
    book_authors.sync_all(db)
    ids = [db.scalar(select(BookAuthor.author_id).where(BookAuthor.comic_id == b.id)) for b in (first, second)]
    assert (ids[0] == ids[1]) is joined
    assert len(book_authors.merge_proposals(db)) == (0 if joined else 1)  # not joined: the user is asked


def test_two_possible_people_are_never_joined(db, books):  # noqa: F811
    """"Adam Qwer" and "Qwer Anna" (family name first): "A. Qwer" may be both, also when only one ends alike."""
    for names in (["Adam Qwer"], ["Qwer Anna"], ["A. Qwer"]):
        _book(db, books, names)
    book_authors.sync_all(db)
    assert len(list(db.scalars(select(Author.id)))) == 3


def test_a_list_of_people_is_no_authors_name(db, books):  # noqa: F811
    book = _book(db, books, ["Ann Qwerling"])
    book_authors.sync_all(db)
    author = db.scalar(select(Author))
    db.add(AuthorAlias(author_id=author.id, key="old list", spelling="Ann Qwerling, Bob Qxample, Cid Qwop"))
    author.name = "Ann Qwerling, Bob Qxample, Cid Qwop"
    db.flush()
    book_authors.refresh_names(db, [author.id])
    assert _names(db, book) == ["Ann Qwerling"]
    author.name, author.name_locked = "Ann & Co", True  # the user's name stays
    book_authors.refresh_names(db, [author.id])
    assert author.name == "Ann & Co"


def test_the_pairs_are_the_ones_every_comparison_finds():
    names = ["Ann Zorn", "A. Zorn", "Zorn", "Ann B. Zorn", "Ann Maria Zorn", "Zorn-Example Ann", "Bob Zorn", "Example",
             "Cid Example", "C. Example", "X. Y.", "Ann Maria Zorn of the Long Road to Nowhere and Back Again Twice"]
    spellings = {i: [name] for i, name in enumerate(names)} | {99: ["Bob Zorn", "B. Zorn"]}
    found = {(x, y) for x, y in book_authors._possible_pairs(spellings)
             if book_authors._author_compat(spellings[x], spellings[y])}
    every = {(x, y) for x, y in permutations(spellings, 2)
             if x < y and book_authors._author_compat(spellings[x], spellings[y])}
    assert found == every and len(every) > 5


# --- the migration of the keys ---------------------------------------------------------------------------------------

def _old(db, name, key, books_n=0, lib=None, source="auto", **kw):  # noqa: F811
    author = Author(name=name, **kw)
    db.add(author)
    db.flush()
    db.add(AuthorAlias(author_id=author.id, key=key, spelling=name, source=source))
    for _ in range(books_n):
        book = _book(db, lib, [name])
        db.add(BookAuthor(comic_id=book.id, author_id=author.id, position=0, spelling=name))
        book.authors_dirty = False
    db.flush()
    return author


def _keys(db):  # noqa: F811
    db.expire_all()
    return {a.key: a.author_id for a in db.scalars(select(AuthorAlias))}


def test_stored_keys_follow_the_rule_once(db, books):  # noqa: F811
    plain = _old(db, "Ann Qwerling", "ann qwerling", 1, books)
    hyphen = _old(db, "Jean-Claude Qwop", "jean-claude qwop", 1, books)
    few = _old(db, "CJ Qwer", "cj qwer", 1, books, bio="A made-up person", bio_source="owner")
    many = _old(db, "C.J. Qwer", "c j qwer", 2, books)
    db.add(AuthorPair(key_a="ann qwerling", key_b="jean-claude qwop"))
    db.add(AuthorPair(key_a="cj qwer", key_b="gone o'hara"))
    db.add(AuthorPair(key_a="c j qwer", key_b="cj qwer"))  # one key now: they cannot be kept apart
    db.add(AuthorMerge(target_id=few.id, source_id=999, source_json="{}"))
    db.commit()
    ids = plain.id, hyphen.id, few.id, many.id

    assert book_authors.rekey(db.connection()) > 0
    db.commit()
    assert _keys(db) == {"ann qwerling": ids[0], "claude jean qwop": ids[1], "c j qwer": ids[3]}
    assert db.get(Author, ids[2]) is None and db.get(Author, ids[3]).bio == "A made-up person"
    assert db.scalar(select(AuthorMerge.target_id)) == ids[3]
    assert {(p.key_a, p.key_b) for p in db.scalars(select(AuthorPair))} == {
        ("ann qwerling", "claude jean qwop"), ("c j qwer", "gone ohara")}
    assert len(list(db.scalars(select(Comic.id).where(Comic.authors_dirty.is_(True))))) == 3  # the joined ones only
    assert book_authors.rekey(db.connection()) == 0  # a second start changes nothing
    book_authors.sync_all(db)
    assert _names(db, db.scalar(select(Comic).order_by(Comic.id.desc()))) == ["C.J. Qwer"]
    assert len(list(db.scalars(select(BookAuthor).where(BookAuthor.author_id == ids[3])))) == 3


def test_the_users_author_wins_a_shared_key(db, books):  # noqa: F811
    mine = _old(db, "JRR Qwer", "jrr qwer", 0, books, source="owner", name_locked=True)
    _old(db, "J.R.R. Qwer", "j qwer r r", 3, books)
    db.commit()
    mine_id = mine.id
    book_authors.rekey(db.connection())
    db.commit()
    assert _keys(db) == {"j qwer r r": mine_id} and db.get(Author, mine_id).name == "JRR Qwer"


def test_a_new_key_may_be_another_rows_old_key(db, books):  # noqa: F811
    one = _old(db, "Qwop Ann-Bea", "ann-bea qwop")
    two = _old(db, "Cid Qwop", "ann bea qwop")  # a key made by nobody's rule, taken until this run
    db.commit()
    ids = one.id, two.id
    book_authors.rekey(db.connection())
    db.commit()
    assert _keys(db) == {"ann bea qwop": ids[0], "cid qwop": ids[1]}


def test_an_old_merge_is_undone_under_todays_keys(db, books):  # noqa: F811
    _book(db, books, ["Jean Qwop"])
    second = _book(db, books, ["Jean-Claude Qwop"])
    book_authors.sync_all(db)
    target, source = (db.scalar(select(Author).where(Author.name == n)) for n in ("Jean Qwop", "Jean-Claude Qwop"))
    row = book_authors.merge(db, target, source)
    snapshot = json.loads(row.source_json)
    snapshot["aliases"][0]["key"] = "jean-claude qwop"  # as an older version kept it
    row.source_json = json.dumps(snapshot)
    db.flush()
    back = book_authors.undo_merge(db, row)
    book_authors.sync_all(db)
    assert back.name == "Jean-Claude Qwop" and _names(db, second) == ["Jean-Claude Qwop"]


def test_the_startup_step_runs_on_an_old_database(db, books):  # noqa: F811
    from app.migrations import AUTHOR_NAMES_PASS, _author_keys

    author = _old(db, "Ann Qwerling", "ann qwerling", 1, books)
    db.add(AuthorAlias(author_id=author.id, key="ann bob qwerling qxample", spelling="Ann Qwerling, Bob Qxample"))
    author.name = "Ann Qwerling, Bob Qxample"
    lone = _old(db, "Jean-Claude Qwop", "jean-claude qwop", 1, books)
    db.commit()
    lone_id = lone.id
    _author_keys(db.connection())
    db.commit()
    assert _keys(db)["claude jean qwop"] == lone_id
    book_authors.sync_all(db)
    db.commit()
    assert db.get(Author, author.id).name == "Ann Qwerling"
    assert db.connection().execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": AUTHOR_NAMES_PASS}).first()
    _author_keys(db.connection())
    assert db.scalar(select(Comic.id).where(Comic.authors_dirty.is_(True))) is None  # the names are read again once


# --- creators stored before ------------------------------------------------------------------------------------------

def test_corrections_of_creators(db, books):  # noqa: F811
    kind = corrections.KINDS["creator_names"]
    comics = Library(name="Comics", path="/nowhere/Comics", kind="comic")
    db.add(comics)
    db.flush()

    def comic(creators, **kw):
        return _book(db, comics, None, format="issue", creators=creators, series_name="Qx Series", number="3", **kw).id

    numbered = comic({"writer": ["Ann Example [12345]", "Ann Example"], "inker": ["Bob Sample"]})
    twice = comic({"cover": ["Ana Ibanez", "Bob Sample", "Ana Ibáñez"]})
    locked = comic({"writer": ["Ann Example [12345]"]}, locked_fields_json='["creators"]')
    comic({"writer": ["Ann Example", "Bob Sample"], "penciller": ["Ann Example"]})  # two roles are no double
    comic({"writer": ["Ann Example "]})
    comic({"writer": ["Ann Example [12345]"]}, missing=True)
    odd = comic({"writer": "Ann Example [12345]"})  # not a list: left alone
    db.commit()

    fixes = {f.entity_id: f for f in kind.propose(db)}
    assert set(fixes) == {numbered, twice, locked} and odd not in fixes
    new = {i: json.loads(f.new["creators_json"]) for i, f in fixes.items()}
    assert new[numbered] == {"writer": ["Ann Example"], "inker": ["Bob Sample"]}
    assert new[twice] == {"cover": ["Ana Ibáñez", "Bob Sample"]}
    assert [fixes[i].reason for i in (numbered, twice)] == [creator_corrections.WITH_ID, creator_corrections.TWICE]
    assert fixes[numbered].sure and not fixes[locked].sure  # the user's own list: only when they tick it
    assert fixes[numbered].label == "Qx Series #3"
    assert all(db.get(Comic, i).creators_json == f.old["creators_json"] for i, f in fixes.items())

    for i, fix in fixes.items():
        db.get(Comic, i).creators_json = fix.new["creators_json"]
    db.flush()
    assert not list(kind.propose(db))  # applied: nothing left
