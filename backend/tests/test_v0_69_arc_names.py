"""0.69: story arcs lose ComicVine's quoted series prefix ('"Avengers" Fear Itself' -> 'Fear
Itself', '"Atlantis Attacks"' -> 'Atlantis Attacks') on every path a story arc comes in (ComicVine credits, ComicInfo.xml
StoryArc, sidecars, tags added by hand) and, for the arcs stored before, once at every start through the tag merge
(one "Recent merges" row with its Undo each, sidecars rewritten, never redone after an undo). Apostrophes stay; other
kinds of the clean name (a team, a location, a user tag) stay apart. Made-up names only."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, IgnoredTag, Tag, TagMerge
from app.services import sidecar, tag_merge
from app.services.comicvine import metadata_from_issue
from app.services.library import get_or_create_tag, save_sidecar, set_tags
from app.services.tags import clean_arc_name, clean_tag_name
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.mark.parametrize("name, clean", [
    ('"Avengers" Fear Of Toast', "Fear Of Toast"),
    ('"Atlantis Waffles"', "Atlantis Waffles"),
    ('"Super-Heroes" Jaspers\' Warpage', "Jaspers' Warpage"),
    ('"What If...?" Timeslip', "Timeslip"),
    ('"Night Courier: Fist of Kale" Fist of Kale', "Fist of Kale"),
    ("“X-Teens” Apocalypse Snacks", "Apocalypse Snacks"),  # curly quotes
    ("„Brand” Polish Quotes", "Polish Quotes"),  # Polish low-9 opening quote
    ('  "Brand"   Spaced Out  ', "Spaced Out"),
    ('"Avengers" Fear Of Toast [56288]', "Fear Of Toast [56288]"),  # the ComicVine id written after the name stays
    ('"Atlantis Waffles" [42]', "Atlantis Waffles [42]"),
    # not the pattern: as they are
    ("Ra's al Gool", "Ra's al Gool"),
    ("Hell's Pantry", "Hell's Pantry"),
    ("Shi'ar Snacks", "Shi'ar Snacks"),
    ('The "Death" of Toast', 'The "Death" of Toast'),
    ('"Glued"Together', '"Glued"Together'),
    ('""', '""'),
    ("Plain Arc", "Plain Arc"),
    ("", ""),
])
def test_clean_arc_name(name, clean):
    assert clean_arc_name(name) == clean
    assert clean_arc_name(clean_arc_name(name)) == clean_arc_name(name)  # idempotent


def test_only_story_arcs_are_cleaned():
    assert clean_tag_name("arc", '"Avengers" Fear Of Toast') == "Fear Of Toast"
    for kind in ("character", "team", "location", "concept", "tag", "genre"):
        assert clean_tag_name(kind, '"Avengers" Fear Of Toast') == '"Avengers" Fear Of Toast'


def _arcs(comic: Comic) -> dict[str, int | None]:
    return {t.name: t.cv_id for t in comic.tags if t.kind == "arc"}


def test_comicvine_credits_come_in_clean(libs):  # noqa: F811
    issue = {"id": 9101, "name": "Part 1", "issue_number": "1", "volume": {"id": 1, "name": "Quotey Tales"},
             "story_arc_credits": [{"id": 690001, "name": '"Avengers" Quote Fear'},
                                   {"id": 690002, "name": '"Atlantis Quotes"'},
                                   {"id": 690003, "name": "Ra's Quote Hunt"}],
             "team_credits": [{"id": 690004, "name": '"Odd" Team Name'}]}
    meta = metadata_from_issue(issue, None)
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Quotey Tales" / "Quotey Tales 001.cbz"))
        set_tags(db, comic, meta.tags, ids=meta.tag_ids)
        db.flush()
        assert _arcs(comic) == {"Quote Fear": 690001, "Atlantis Quotes": 690002, "Ra's Quote Hunt": 690003}
        assert {t.name for t in comic.tags if t.kind == "team"} == {'"Odd" Team Name'}  # other kinds as they are
        # a second match of the same issue adds nothing new
        set_tags(db, comic, meta.tags, ids=meta.tag_ids)
        db.flush()
        assert len([t for t in comic.tags if t.kind == "arc"]) == 3


def _cbz_with_comicinfo(path: Path, story_arc: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(2):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 40, 30, 30)).save(buf, "JPEG", comment=str(path).encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        zf.writestr("ComicInfo.xml", (
            '<?xml version="1.0"?><ComicInfo><Series>Infoquote</Series><Number>1</Number>'
            f"<StoryArc>{story_arc}</StoryArc></ComicInfo>"))
    return path


def test_comicinfo_story_arc_comes_in_clean(libs):  # noqa: F811
    path = _cbz_with_comicinfo(libs / "Comics" / "Infoquote" / "Infoquote 001.cbz",
                               "&quot;X-Teens&quot; Apocalypse Quotes, “Brand” Curly Quote, Hell's Quote")
    with session_scope() as db:
        comic = import_file(db, path)
        assert set(_arcs(comic)) == {"Apocalypse Quotes", "Curly Quote", "Hell's Quote"}


def test_sidecar_and_hand_added_arcs_come_in_clean(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Sidequote" / "Sidequote 001.cbz"))
        set_tags(db, comic, {"arc": ['"Sidecar" Side Quote']})  # what a scan does with a sidecar's "tags"
        assert set(_arcs(comic)) == {"Side Quote"}
        tag = get_or_create_tag(db, "arc", '"By Hand" Hand Quote', 690010)
        assert (tag.name, tag.cv_id) == ("Hand Quote", 690010)


def test_a_different_comicvine_arc_keeps_its_prefix(libs):  # noqa: F811
    """ComicVine keeps two arcs of one name apart by the prefix: never folded into the other arc."""
    with session_scope() as db:
        other = get_or_create_tag(db, "arc", "Conquote", 690020)
        comic = import_file(db, make_cbz(libs / "Comics" / "Conquote" / "Conquote 001.cbz"))
        set_tags(db, comic, {"arc": ['"Annihilation" Conquote']}, ids={"arc": {'"Annihilation" Conquote': 690021}})
        assert _arcs(comic) == {'"Annihilation" Conquote': 690021}
        # the same arc (same id) or an arc without an id joins it
        set_tags(db, comic, {"arc": ['"Other" Conquote']}, ids={"arc": {'"Other" Conquote': 690020}})
        assert _arcs(comic)["Conquote"] == 690020 and other in comic.tags


def test_the_ignored_list_keeps_only_tags_away(libs):  # noqa: F811
    """1.3: a name deleted on the Tags page is a tag the user does not want; a ComicVine story arc of that name is a
    detail and still comes in (clean)."""
    with session_scope() as db:
        db.add(IgnoredTag(key="ignored quote", name="Ignored Quote"))
        comic = import_file(db, make_cbz(libs / "Comics" / "Ignquote" / "Ignquote 001.cbz"))
        set_tags(db, comic, {"arc": ['"Prefix" Ignored Quote']})
        assert _arcs(comic) == {"Ignored Quote": None}
        set_tags(db, comic, {"tag": ["Ignored Quote"]})
        assert not any(t.kind == "tag" for t in comic.tags)


# --- the start-up fix ------------------------------------------------------------------------------------------

def _tag(db, kind, name, cv_id=None) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name, cv_id=cv_id)
        db.add(tag)
        db.flush()
    return tag


def _setup_startup(libs):  # noqa: F811
    """Comic 0: '"Avengers" Startquote Fear' (cv) + the plain arc "Startquote Fear" (no cv);
    comic 1: '"Avengers" Startquote Fear' + '"Thor" Startquote Fear' (no cv) + "Startquote Hell's Kitchen";
    comic 2: '"Symbiote" Startquote Black' (cv) + the TEAM "Startquote Black";
    comic 3: '"Startquote Attacks"' only."""
    folder = libs / "Comics" / "Startquote"
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"Startquote {n:03d}.cbz")) for n in range(4)]
        comics[0].tags += [_tag(db, "arc", '"Avengers" Startquote Fear', 690100), _tag(db, "arc", "Startquote Fear")]
        comics[1].tags += [_tag(db, "arc", '"Avengers" Startquote Fear'), _tag(db, "arc", '"Thor" Startquote Fear'),
                           _tag(db, "arc", "Startquote Hell's Kitchen", 690101)]
        comics[2].tags += [_tag(db, "arc", '"Symbiote" Startquote Black', 690102),
                           _tag(db, "team", "Startquote Black", 690103)]
        comics[3].tags.append(_tag(db, "arc", '"Startquote Attacks"', 690104))
        db.flush()
        for c in comics:
            save_sidecar(db, c)
        return [c.id for c in comics], [c.path for c in comics]


def _tags_of(cid) -> set[tuple[str, str, int | None]]:
    with session_scope() as db:
        return {(t.kind, t.name, t.cv_id) for t in db.get(Comic, cid).tags if t.kind != "tag"}  # no default tags


def test_startup_fix_merges_undo_and_never_redoes(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import _clean_arc_names

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(sorted(ids)))
    ids, paths = _setup_startup(libs)
    before = {cid: _tags_of(cid) for cid in ids}

    with session_scope() as db:
        plan = {r["target"]: r for r in tag_merge.arc_names_plan(db) if "Startquote" in r["target"]}
    assert set(plan) == {"Startquote Fear", "Startquote Black", "Startquote Attacks"}
    assert plan["Startquote Fear"]["target_id"] is not None  # the plain arc of that name is the target
    assert plan["Startquote Black"]["target_id"] is None  # the team of that name is no target: a new arc
    assert {m["name"] for m in plan["Startquote Fear"]["members"]} == {'"Avengers" Startquote Fear',
                                                                      '"Thor" Startquote Fear'}

    _clean_arc_names()

    assert _tags_of(ids[0]) == {("arc", "Startquote Fear", 690100)}  # the plain arc took the ComicVine id
    assert _tags_of(ids[1]) == {("arc", "Startquote Fear", 690100), ("arc", "Startquote Hell's Kitchen", 690101)}
    assert _tags_of(ids[2]) == {("arc", "Startquote Black", 690102), ("team", "Startquote Black", 690103)}
    assert _tags_of(ids[3]) == {("arc", "Startquote Attacks", 690104)}
    with session_scope() as db:
        names = set(db.scalars(select(Tag.name).where(Tag.name.like("%Startquote%"))))
        assert not any(n.startswith('"') for n in names)
        rows = {m.target: m for m in db.scalars(select(TagMerge).where(TagMerge.by == tag_merge.ARC_NAMES_BY))
                if "Startquote" in m.target}
        assert set(rows) == {"Startquote Fear", "Startquote Black", "Startquote Attacks"}
        assert rows["Startquote Black"].target_kind == "arc"
        listed = {m["target"] for m in tag_merge.merges(db, limit=200)}  # Duplicate tags -> Recent merges
        assert {"Startquote Fear", "Startquote Black", "Startquote Attacks"} <= listed
        undo_id = rows["Startquote Fear"].id
    # sidecars rewritten, files where they were
    for path in paths:
        assert Path(path).is_file()
    side = json.loads(sidecar.sidecar_path(paths[1]).read_text())
    assert sorted(side["tags"]["arc"]) == ["Startquote Fear", "Startquote Hell's Kitchen"]
    assert sorted(queued[-1]) == sorted(ids)

    # a quoted name from an automatic source comes in as the clean arc from now on
    with session_scope() as db:
        comic = db.get(Comic, ids[3])
        set_tags(db, comic, {"arc": ['"Avengers" Startquote Fear']})
        assert {t.name for t in comic.tags if t.kind == "arc"} == {"Startquote Attacks", "Startquote Fear"}
        db.rollback()

    # idempotent: nothing more to do
    queued.clear()
    with session_scope() as db:
        assert not [r for r in tag_merge.arc_names_plan(db) if "Startquote" in r["target"]]
    _clean_arc_names()
    assert not queued
    with session_scope() as db:
        assert len(list(db.scalars(select(TagMerge.id).where(TagMerge.by == tag_merge.ARC_NAMES_BY,
                                                             TagMerge.target.like("%Startquote%"))))) == 3

    # the owner's undo puts the quoted names back exactly, and the next starts leave them so
    with session_scope() as db:
        tag_merge.undo(db, undo_id)
    assert _tags_of(ids[0]) == {("arc", '"Avengers" Startquote Fear', 690100), ("arc", "Startquote Fear", 690100)}
    assert ("arc", '"Thor" Startquote Fear', None) in _tags_of(ids[1])
    for _ in range(2):
        _clean_arc_names()
        assert ("arc", '"Thor" Startquote Fear', None) in _tags_of(ids[1])
        assert ("arc", '"Avengers" Startquote Fear', 690100) in _tags_of(ids[0])
    with session_scope() as db:
        plan = {r["target"]: r for r in tag_merge.arc_names_plan(db) if "Startquote" in r["target"]}
        assert not plan["Startquote Fear"]["members"]
        assert {s["why"] for s in plan["Startquote Fear"]["skipped"]} == {"undone"}
        # a rescan of the comic with the undone name does not add the clean arc next to it
        comic = db.get(Comic, ids[1])
        set_tags(db, comic, {"arc": ['"Thor" Startquote Fear']})
        assert {t.name for t in comic.tags if t.kind == "arc"} == {'"Avengers" Startquote Fear',
                                                                  '"Thor" Startquote Fear',
                                                                  "Startquote Hell's Kitchen"}
        db.rollback()
    assert before  # the set-up had the quoted names


def test_startup_fix_skips_another_comicvine_arc_and_ignored_names(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Skipquote" / "Skipquote 001.cbz"))
        comic.tags += [_tag(db, "arc", "Skipquote War", 690200), _tag(db, "arc", '"Other" Skipquote War', 690201),
                       _tag(db, "arc", '"Prefix" Skipquote Gone', 690202)]
        db.add(IgnoredTag(key="skipquote gone", name="Skipquote Gone"))
        db.flush()
        out = tag_merge.clean_arc_names(db)
        why = {s["name"]: s["why"] for s in out["skipped"] if "Skipquote" in s["name"]}
        assert why == {'"Other" Skipquote War': "other_arc", '"Prefix" Skipquote Gone': "ignored"}
        assert not [m for m in out["merged"] if "Skipquote" in m["target"]]
        assert set(_arcs(comic)) == {"Skipquote War", '"Other" Skipquote War', '"Prefix" Skipquote Gone'}
        db.rollback()


def test_tag_page_add_of_a_quoted_arc_adds_the_clean_one(libs):  # noqa: F811
    """``tags.add_to`` (a tag's page, ticked comics) keeps the kind of the tag of that name: a story arc comes in
    clean, once, also on a comic that carries the clean arc already."""
    from app.services.tags import add_to

    with session_scope() as db:
        quoted = _tag(db, "arc", '"Pagequote" Page War', 690300)
        comics = [import_file(db, make_cbz(libs / "Comics" / "Pagequote" / f"Pagequote {n:03d}.cbz")) for n in range(2)]
        comics[1].tags.append(get_or_create_tag(db, "arc", "Page War"))
        db.flush()
        out = add_to(db, quoted.name, [c.id for c in comics])
        assert out["added"] == 1
        assert set(_arcs(comics[0])) == {"Page War"} and set(_arcs(comics[1])) == {"Page War"}
        db.rollback()
