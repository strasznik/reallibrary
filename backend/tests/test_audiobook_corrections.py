"""Corrections of stored audiobook values (services/audiobook_corrections.py): what each kind proposes, what it leaves
alone, applying and undoing. Rows of an earlier version, no files; invented names."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, AudioLink, AudioTrack
from app.services import audiobook_corrections as review
from app.services import audiobook_series, audiobooks, corrections
from tests.test_audiobooks import _audio_lib, _book, _dump
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def shelf(libs):  # noqa: F811
    """``add(name, title=..., tracks=[...], ...)`` -> id of an audiobook row; the rows go afterwards."""
    ids: list[int] = []

    def add(name: str, *, tracks=("One", "Two"), chapters=None, locks=(), dump=False, **values) -> int:
        with session_scope() as db:
            lib = _dump(db) if dump else _audio_lib(db, libs)
            a = Audiobook(path=str(Path(lib.path) / "Zz Corrections" / name), library_id=lib.id, track_count=len(tracks),
                          locked_fields_json=json.dumps(list(locks)), stamp="1", **{"title": name} | values)
            a.tracks = [AudioTrack(idx=i, rel_path=f"{i}.mp3", title=t) for i, t in enumerate(tracks)]
            if chapters is None:
                chapters = [{"title": t, "start": 60.0 * i, "track": i, "offset": 0.0} for i, t in enumerate(tracks)]
            a.chapters_json = json.dumps(chapters, ensure_ascii=False)
            db.add(a)
            db.flush()
            ids.append(a.id)
            return a.id

    yield add
    with session_scope() as db:
        for a in db.scalars(select(Audiobook).where(Audiobook.id.in_(ids))):
            db.delete(a)


def _fixes(kind: str, aid: int) -> list[corrections.Fix]:
    with session_scope() as db:
        return [f for f in corrections.KINDS[kind].propose(db) if f.entity_id == aid]


def _run(kind: str, action: str, fix: corrections.Fix) -> None:
    """As the review does it: only while the stored values are the expected ones."""
    with session_scope() as db:
        k = corrections.KINDS[kind]
        assert k.current(db, fix) == (fix.old if action == "apply" else fix.new)
        getattr(k, action)(db, fix)
        db.flush()
        assert k.current(db, fix) == (fix.new if action == "apply" else fix.old)


def _stored(aid: int) -> dict:
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        return {"title": a.title, "author": a.author, "narrator": a.narrator, "description": a.description,
                "series": (a.series, a.series_index), "tracks": [t.title for t in a.tracks],
                "chapters": [c["title"] for c in json.loads(a.chapters_json)]}


def test_broken_letters_of_names_tracks_and_chapters(shelf):
    tracks = ("Rozdzia³ 1", "Rozdzia³ 2 - £ódka", "Epilog")
    aid = shelf("Zc letters", title="Legêdy z rzeki", author="Jaros³aw Zewski", tracks=tracks, locks=("title", "author"))
    names, titles = _fixes("audiobook_letters", aid)
    assert names.new == {"title": "Legędy z rzeki", "author": "Jarosław Zewski"} and not names.sure  # locked
    assert titles.new == {"tracks": {"1": "Rozdział 1", "2": "Rozdział 2 - Łódka"}} and titles.sure
    assert titles.old == {"tracks": {"1": "Rozdzia³ 1", "2": "Rozdzia³ 2 - £ódka"}}
    before = _stored(aid)
    with session_scope() as db:
        old = audiobooks.cover_file(aid).read_bytes() if audiobooks.cover_file(aid).is_file() else None
    _run("audiobook_letters", "apply", names)
    _run("audiobook_letters", "apply", titles)
    now = _stored(aid)
    assert (now["title"], now["author"]) == ("Legędy z rzeki", "Jarosław Zewski")
    assert now["tracks"] == now["chapters"] == ["Rozdział 1", "Rozdział 2 - Łódka", "Epilog"]  # a chapter is its track
    assert audiobooks.cover_file(aid).read_bytes() != old  # the drawn cover shows the title
    assert _fixes("audiobook_letters", aid) == []
    _run("audiobook_letters", "undo", titles)
    _run("audiobook_letters", "undo", names)
    assert _stored(aid) == before


def test_broken_letters_of_the_chapters_of_one_file(shelf):
    chapters = [{"title": t, "start": 60.0 * i, "track": 0, "offset": 60.0 * i}
                for i, t in enumerate(("Wstêp", "Zdrój", "ród³o rzeki"))]
    aid = shelf("Zc one file", tracks=("Zc one file",), chapters=chapters)
    [fix] = _fixes("audiobook_letters", aid)
    assert fix.new == {"chapters": {"1": "Wstęp", "3": "ródło rzeki"}}
    _run("audiobook_letters", "apply", fix)
    assert _stored(aid)["chapters"] == ["Wstęp", "Zdrój", "ródło rzeki"] and _stored(aid)["tracks"] == ["Zc one file"]
    _run("audiobook_letters", "undo", fix)
    assert _stored(aid)["chapters"] == ["Wstêp", "Zdrój", "ród³o rzeki"]


def test_good_letters_are_left_alone(shelf):
    for title in ("Żółta łódź", "Élise à la plage", "Größe 9 ³/₄", "¿Qué hora es?", "Müller® 10 £"):
        assert _fixes("audiobook_letters", shelf(f"Zc {title[:3]}", title=title, tracks=("Kapitel 1", "10 m³"))) == []


def test_notes_in_the_title_and_authors_that_name_nobody(shelf):
    aid = shelf("Zc noted", title="Winter Ferry (Unabridged) [MP3 128]", author="Nora Vale")
    [fix] = _fixes("audiobook_names", aid)
    assert (fix.new, fix.sure, fix.reason) == ({"title": "Winter Ferry"}, True, review.TITLE_NOTE)
    [fix] = _fixes("audiobook_names", shelf("Zc read", title="Winter Ferry (czyta Jan Zewski)", locks=("title",)))
    assert (fix.new, fix.sure) == ({"title": "Winter Ferry", "narrator": "Jan Zewski"}, False)
    [fix] = _fixes("audiobook_names", shelf("Zc nobody", title="Night Train", author="Unknown Artist"))
    assert (fix.old, fix.new, fix.reason) == ({"author": "Unknown Artist"}, {"author": None}, review.NOBODY)
    for title in ("Winter Ferry", "And Then...", "Winter Ferry (Harbour Tales 2)", "1984", "The Lektor Affair"):
        assert _fixes("audiobook_names", shelf(f"Zc keep {title}", title=title, author="M.D.")) == [], title


def test_a_note_instead_of_a_description(shelf):
    [fix] = _fixes("audiobook_notes", shelf("Zc a", description="Czyta: Jan Zewski"))
    assert (fix.new, fix.sure) == ({"description": None, "narrator": "Jan Zewski"}, True)
    [fix] = _fixes("audiobook_notes", shelf("Zc b", description="Czyta: Jan Zewski", narrator="J. Zewski"))
    assert (fix.new, fix.sure) == ({"description": None}, True)  # the stored narrator stays
    [fix] = _fixes("audiobook_notes", shelf("Zc c", description="Ripped by NightOwl"))
    assert (fix.new, fix.sure) == ({"description": None}, False)
    [fix] = _fixes("audiobook_notes", shelf("Zc d", description="czyta Jan Zewski", locks=("description",)))
    assert not fix.sure
    aid = shelf("Zc e", description="A traveller goes far into the future.")
    assert _fixes("audiobook_notes", aid) == []


def test_a_series_is_only_a_proposal_from_the_linked_book_or_the_title(shelf, libs):  # noqa: F811
    linked = shelf("Zc linked", title="Winter Ferry - Tom 7")
    with session_scope() as db:
        book = _book(db, libs, "Zseries Night Train", "Nora Vale")
        book.series_name, book.number = "Zseries Harbour Tales", "2"
        db.add(AudioLink(book_id=book.id, audiobook_id=linked, status="linked", source="owner"))
    [fix] = _fixes("audiobook_series", linked)
    assert fix.new == {"series": "Zseries Harbour Tales", "series_index": 2.0} and fix.reason == review.FROM_BOOK
    assert not fix.sure and _stored(linked)["series"] == (None, None)
    _run("audiobook_series", "apply", fix)
    assert _stored(linked)["series"] == ("Zseries Harbour Tales", 2.0) and _fixes("audiobook_series", linked) == []
    _run("audiobook_series", "undo", fix)
    assert _stored(linked)["series"] == (None, None)
    [fix] = _fixes("audiobook_series", shelf("Zc titled", title="Harbour Tales - Vol. 3. The Lock", locks=("title",)))
    assert fix.new == {"series": "Harbour Tales", "series_index": 3.0} and not fix.sure
    # a series the user emptied, one that is there, the Dump (its own proposals), a title that names none
    assert _fixes("audiobook_series", shelf("Zc emptied", title="Harbour Tales - Tom 3", locks=("series",))) == []
    assert _fixes("audiobook_series", shelf("Zc has", title="Harbour Tales - Tom 3", series="Harbour")) == []
    assert _fixes("audiobook_series", shelf("Zc dump", title="Harbour Tales - Tom 3", dump=True)) == []
    assert _fixes("audiobook_series", shelf("Zc none", title="The Harbour")) == []


@pytest.mark.parametrize("title, found", [
    ("Harbour Tales - Tom 4", ("Harbour Tales", 4.0)), ("Harbour Tales. Tom IV", ("Harbour Tales", 4.0)),
    ("Harbour Tales - Vol. 2. The Lock", ("Harbour Tales", 2.0)), ("The Lock (Harbour Tales, Book 3)", ("Harbour Tales", 3.0)),
    ("The Lock (Harbour Tales #3)", ("Harbour Tales", 3.0)),
    ("The Jungle Book 2", None), ("Tom 3", None), ("Harbour Tales", None), ("1984", None), ("", None), (None, None),
    ("Uncle Tom", None), ("The Lock", None),
])
def test_a_series_in_a_title(title, found):
    assert audiobook_series.from_title(title) == found


def test_missing_and_trashed_rows_get_no_proposals(shelf):
    for state in ("missing", "trashed"):
        aid = shelf(f"Zc {state}", title="Winter Ferry (Unabridged)", description="Ripped by NightOwl", **{state: True})
        assert not any(_fixes(kind, aid) for kind in corrections.KINDS if kind.startswith("audiobook"))


def test_the_kinds_are_complete():
    kinds = [k for k in corrections.KINDS.values() if k.key.startswith("audiobook")]
    assert [k.key for k in sorted(kinds, key=lambda k: k.order)] == [
        "audiobook_letters", "audiobook_names", "audiobook_notes", "audiobook_series"]
    polish = Path(__file__).resolve().parents[2].joinpath("frontend/src/locales/pl.ts").read_text(encoding="utf-8")
    texts = [t for k in kinds for t in (k.label, k.hint)]
    texts += [review.LETTERS, review.TITLE_NOTE, review.NOBODY, review.READER_NOTE, review.SHORT_NOTE, review.FROM_BOOK,
              review.FROM_TITLE]
    assert [t for t in texts if json.dumps(t, ensure_ascii=False) + ":" not in polish] == []
