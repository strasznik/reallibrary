"""0.53 "tag cleanup": the import filter (services/tag_filter.py), the cleanup rules and their apply / AI
review jobs (services/tag_cleanup.py). Made-up names where the library's rows are touched; the typical shapes
("iron-man", "HYBRID", "daredevil-by-chip-zdarsky") only in the pure rule tests. No AI is called."""

import re
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import jobs
from app.db import session_scope
from app.models import Comic, IgnoredTag, Library, Tag, TagCleanupMark, TagMerge, User
from app.services import tag_cleanup, tag_merge
from app.services.filename_parser import default_tags
from app.services.library import apply_default_tags, set_tags
from app.services.tag_cleanup import Evidence, TagInfo, propose
from app.services.tag_filter import junk_reason

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the shared libraries exist first)


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


@pytest.mark.parametrize("name, kind, reason", [
    ("HYBRID", "tag", "marker"), ("CVDBSKIP", "tag", "marker"), ("CVDB123880", "genre", "marker"),
    ("LGBTQ", "genre", None), ("NOADS", "tag", "marker"),
    ("night-rider-067-071", "tag", "numbered"), ("q-squad-003-zqscan-empire", "tag", "numbered"),
    ("tulacz-01-noc-nad-jeziorem-polish-comic-ebook", "tag", "numbered"),
    ("night-rider-epic-collection-v02", "tag", "numbered"), ("joker-2011", "tag", "numbered"),
    ("199412-zq-action-hour-featuring-tinsmith", "tag", "numbered"), ("001", "tag", "numbered"),
    ("daredevil-by-chip-zdarsky", "tag", "collection"), ("judge-dredd-the-complete-case-files", "tag", "collection"),
    ("transformers-40th-anniversary-edition", "tag", "collection"),
    ("x-men-92", "tag", None), ("spider-man-2099", "tag", None), ("28-days-later", "tag", None),
    ("sketchbook", "tag", None), ("transformers", "tag", None),
    ("Spider-Man 2099", "character", None), ("Marvel Masterworks Collection", "tag", None),  # the owner's capitals
])
def test_junk_reason(name, kind, reason):
    assert junk_reason(name, kind) == reason


def test_default_tags_skip_junk():
    assert default_tags("Tulacz 01 - Noc nad jeziorem (Polish comic ebook)") == ["tulacz"]  # the title part goes
    assert default_tags("Tulacz 13 webrip") == []
    assert default_tags("Daredevil by Chip Zdarsky") == []
    assert default_tags("Deadpool & Cable") == ["deadpool", "cable"]


def _info(name, kind="tag", comics=3, books=0, cv=None):
    return TagInfo(name, kind, cv, comics, books)


def test_rules_on_typical_shapes(polish_install):  # the English-to-Polish book tag rule: a Polish install
    infos = [
        _info("Iron Man", "character", 120, cv=91455), _info("Spider-Man", "character", 150, cv=91443),
        _info("Spawn", "character", 90, cv=92000), _info("Avengers", "team", 110, cv=93806),
        _info("Daredevil", "character", 90, cv=92469), _info("Moon Knight", "character", 20, cv=92222),
        _info("Horror", "genre", 30),
        _info("iron-man"), _info("spider-man"), _info("amazing-spider-man"), _info("curse-of-the-spawn"),
        _info("avengers-electric-rain"), _info("daredevil-comics"), _info("moon-knight-vengeance"), _info("HYBRID"), _info("CVDB123880", "genre", 1),
        _info("night-rider-067-071"), _info("daredevil-by-chip-zdarsky"), _info("marvel"), _info("love"),
        _info("transformers", comics=40), _info("what-if"), _info("crime fiction", comics=1, books=1),
        _info("horror", comics=2, books=2), _info("rock music", comics=2, books=1),  # also on a comic: stays
        _info("Polish art", comics=4, books=4), _info("samnee"), _info("romita-jr"),
        _info("My Own Tag"),
    ]
    ev = Evidence(series={"whatif": "What If?"}, creators={"chrissamnee", "johnromitajr", "romitajr"},
                  surnames={"samnee", "jr"}, publishers=set())
    rows = {r["name"]: r for r in propose(infos, ev)}
    assert rows["iron-man"]["rule"] == "same_name" and rows["iron-man"]["target"] == "Iron Man"
    assert "spider-man" not in rows  # one tag with "Spider-Man" on the Tags page already
    assert rows["amazing-spider-man"]["target"] == "Spider-Man" and rows["amazing-spider-man"]["rule"] == "series_of"
    # 0.53: a one-word hero is never merged by a rule ("daredevil-comics" can be another publisher's series of that
    # name): those stay in the judgment bucket for the AI
    for name in ("curse-of-the-spawn", "avengers-electric-rain", "daredevil-comics"):
        assert rows[name]["rule"] == "keep", name
    assert rows["moon-knight-vengeance"]["rule"] == "named_after" and rows["moon-knight-vengeance"]["target"] == "Moon Knight"
    assert rows["HYBRID"]["action"] == rows["CVDB123880"]["action"] == "delete"
    assert rows["night-rider-067-071"]["rule"] == "numbered"
    assert rows["daredevil-by-chip-zdarsky"]["rule"] == "collection"
    assert rows["marvel"]["rule"] == "publisher" and rows["love"]["rule"] == "generic"
    assert rows["samnee"]["rule"] == rows["romita-jr"]["rule"] == "creator"
    assert rows["transformers"] == {**rows["transformers"], "rule": "keep", "action": "rename",
                                    "target": "Transformers"}
    assert rows["what-if"]["target"] == "What If?"  # the library series' own spelling
    assert rows["crime fiction"]["target"] == "Kryminał" and rows["Polish art"]["target"] == "Sztuka polska"
    assert "horror" not in rows  # same tag as the genre "Horror" already
    assert "rock music" not in rows and "My Own Tag" not in rows
    for name in ("Iron Man", "Spawn", "Avengers", "Horror"):
        assert name not in rows  # ComicVine's kinds and genres are never proposed


def test_rule_labels_match_the_frontend():
    src = (FRONTEND / "tagCleanup.ts").read_text()
    body = src[src.index("RULE_LABELS"):]
    body = body[:body.index("\n};")]
    labels = set(re.findall(r"^\s+([a-z_]+): \"", body, re.M))
    assert labels == set(tag_cleanup.RULES)


@pytest.fixture
def tagged(libs, tmp_path, monkeypatch):  # noqa: F811
    """Comics with made-up tags: a character "Zz053 Blorp" (ComicVine), its slug "zz053-blorp", a marker
    "ZZFIFTYTHREE", a numbered slug; cleaned up after."""
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids = []
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.is_dump.is_(False), Library.kind == "comic"))
        if lib is None:
            lib = Library(name="Comics", path=str(tmp_path / "Comics"), kind="comic")
            db.add(lib)
            db.flush()
        hero = Tag(kind="character", name="Zz053 Blorp", cv_id=990531)
        slug = Tag(kind="tag", name="zz053-blorp")
        marker = Tag(kind="tag", name="ZZFIFTYTHREE")
        numbered = Tag(kind="tag", name="zz053-blorp-067-071")
        for i in range(2):
            path = tmp_path / f"zz053 blorp {i}.cbz"
            path.write_bytes(b"x")
            c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".cbz", format="issue",
                      series_name="Zz053 Blorp")
            c.tags = [slug, marker, numbered] + ([hero] if i == 0 else [])
            db.add(c)
            db.flush()
            ids.append(c.id)
    yield ids
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            c.tags = []
            db.delete(c)
        db.flush()
        db.execute(delete(Tag).where(Tag.name.like("zz053%") | Tag.name.like("Zz053%") | (Tag.name == "ZZFIFTYTHREE")))
        db.execute(delete(IgnoredTag).where(IgnoredTag.key.like("zz%")))
        db.execute(delete(TagCleanupMark).where(TagCleanupMark.key.like("zz%")))


def test_import_filter_and_universes(tagged):
    """1.3: an automatic tag is a universe of the shared list (services/universe_tags.py): a slug naming one becomes
    its name, other slugs and markers stay out; a ComicVine character of the same name is no tag."""
    with session_scope() as db:
        c = db.get(Comic, tagged[1])
        c.tags = []
        set_tags(db, c, {"tag": ["HYBRID", "zz053-blorp", "zz053-x-by-someone", "amazing-spider-man"],
                         "genre": ["CVDB123"]})
        assert {(t.kind, t.name) for t in c.tags} == {("tag", "Spider-Man")}
        c.tags = []
        set_tags(db, c, {"tag": ["HYBRID"]}, manual=True)  # the owner's own edit is never filtered
        assert [t.name for t in c.tags] == ["HYBRID"]
        c.tags = []
        c.series_name = "Zz053 Blorp"  # a ComicVine character, no universe: no tag
        assert apply_default_tags(db, c) is False and not c.tags
        c.series_name = "The Amazing Spider-Man"
        apply_default_tags(db, c)
        assert {(t.kind, t.name) for t in c.tags} == {("tag", "Spider-Man")}
        assert apply_default_tags(db, c) is False  # nothing added twice
        db.rollback()


def test_listing_apply_and_undo(tagged):
    with session_scope() as db:
        listing = tag_cleanup.listing(db)
        rows = {r["name"]: r for g in listing["groups"] for r in g["rows"]}
        assert rows["zz053-blorp"]["target"] == "Zz053 Blorp" and rows["ZZFIFTYTHREE"]["rule"] == "marker"
        assert rows["zz053-blorp-067-071"]["rule"] == "numbered"
        user = db.scalar(select(User))
        items = [{"name": "zz053-blorp", "action": "merge", "target": "Zz053 Blorp"},
                 {"name": "ZZFIFTYTHREE", "action": "delete", "target": None},
                 {"name": "Zz053 Blorp", "action": "delete", "target": None}]  # ComicVine's: refused
        ctx = Ctx()
        out = tag_cleanup.run_apply(db, ctx, {"items": items, "by": user.username if user else None})
    assert "1 merged or renamed, 1 deleted" in out
    assert ctx.failed and "never changed" in ctx.failed[0][1]
    with session_scope() as db:
        names = [{t.name for t in db.get(Comic, i).tags} for i in tagged]
        assert all("Zz053 Blorp" in n and "zz053-blorp" not in n and "ZZFIFTYTHREE" not in n for n in names)
        assert db.scalar(select(IgnoredTag).where(IgnoredTag.key == "zzfiftythree")) is not None
        merge = db.scalar(select(TagMerge).where(TagMerge.target == "Zz053 Blorp").order_by(TagMerge.id.desc()))
        tag_merge.undo(db, merge.id)
        db.commit()
        assert "zz053-blorp" in {t.name for t in db.get(Comic, tagged[1]).tags}  # Undo brings it back


def test_reject_and_ai_review(tagged, monkeypatch):
    with session_scope() as db:
        assert tag_cleanup.reject(db, ["ZZFIFTYTHREE"]) == 1
        db.commit()
        rows = {r["name"] for g in tag_cleanup.listing(db)["groups"] for r in g["rows"]}
        assert "ZZFIFTYTHREE" not in rows
        db.add(Tag(kind="tag", name="zz053-wibble"))
        c = db.get(Comic, tagged[0])
        c.tags.append(db.scalar(select(Tag).where(Tag.name == "zz053-wibble")))
        db.commit()
        assert any(r["name"] == "zz053-wibble" for r in tag_cleanup.review_rows(db))

    prompts = []

    def fake_ask(settings, prompt, cover, system, schema):
        assert system == tag_cleanup.REVIEW_SYSTEM
        prompts.append(prompt)
        if "zz053-wibble" not in prompt:  # other tests' tags share the database: another batch
            return {"decisions": []}
        return {"decisions": [{"name": "zz053-wibble", "action": "delete", "target": None, "reason": "a plain word"},
                              {"name": "not-in-the-batch", "action": "delete", "target": None, "reason": None}]}

    monkeypatch.setattr("app.services.ai._ask", fake_ask)
    monkeypatch.setattr("app.settings_store.provider_chain",
                        lambda db, p, lang=None: [{"_provider_id": "p1", "ai_provider": "local"}])
    with session_scope() as db:
        out = tag_cleanup.run_review(db, Ctx(), None, "en")
        assert "reviewed" in out and any("zz053-wibble" in p for p in prompts)
        rows = {r["name"]: r for g in tag_cleanup.listing(db)["groups"] for r in g["rows"]}
        assert rows["zz053-wibble"]["rule"] == "ai_delete" and rows["zz053-wibble"]["note"] == "a plain word"
        assert db.scalar(select(TagCleanupMark).where(TagCleanupMark.key == "not-in-the-batch")) is None
        assert tag_cleanup.allow_again(db) == 1
        db.commit()


def test_clean_decisions_keep_only_respells():
    batch = [{"name": "usagi-yojimbo"}, {"name": "witcher"}]
    out = tag_cleanup.clean_decisions({"decisions": [
        {"name": "usagi-yojimbo", "action": "keep", "target": "Usagi Yojimbo", "reason": None},
        {"name": "witcher", "action": "keep", "target": "Geralt", "reason": None},
    ]}, batch)
    assert [d["target"] for d in out] == ["Usagi Yojimbo", None]


def test_jobs_registered():
    assert "tag_review_ai" in jobs.AI_LANE and "tag_cleanup_apply" not in jobs.AI_LANE
    assert "tag_cleanup_apply" not in jobs.AUTO_RESUME and "tag_cleanup_apply" not in jobs.FILE_CHANGING
    for t in ("tag_cleanup_apply", "tag_review_ai", "book_classify"):
        assert t in jobs.JOB_LABELS and t in jobs.HANDLERS
