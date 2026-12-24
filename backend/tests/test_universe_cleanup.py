"""1.3: "Tidy tags" (services/universe_cleanup.py): the plan (nothing written), the run with its log, the undo. On a
database of its own (in memory), so the run never touches the tags other test files left in the shared one. Made-up
names ("Qx ...") next to public universes of the shared list."""

import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import jobs, settings_store
from app.models import (Base, Comic, Library, Series, Tag, TagCleanupRun, TagMerge, TagSuggestion, comic_tags)
from app.services import tag_links, universe_cleanup
from app.services.filename_parser import series_key
from app.services.universe_cleanup import Options


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        settings_store.set_setting(session, "write_sidecars", False)  # no files: this database has none
        yield session
    engine.dispose()


def _tag(db, kind, name):
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name)
        db.add(tag)
        db.flush()
    return tag


def _comic(db, lib, series, tags=(), *, locked=None, n=[0]):  # noqa: B006 (a counter for unique paths)
    n[0] += 1
    s = db.scalar(select(Series).where(Series.library_id == lib.id, Series.name == series))
    if s is None:
        s = Series(library_id=lib.id, name=series, key=series_key(series))
        db.add(s)
        db.flush()
    c = Comic(path=f"/nowhere/{lib.name}/{n[0]}.cbz", library_id=lib.id, file_name=f"{n[0]}.cbz", file_ext="cbz",
              series_id=s.id, series_name=series, format="book" if lib.kind == "book" else "issue",
              locked_fields_json=json.dumps(locked or []))
    c.tags = [_tag(db, kind, name) for kind, name in tags]
    db.add(c)
    db.flush()
    return c


def _state(db) -> dict[int, set[tuple[str, str]]]:
    db.expire_all()
    out: dict[int, set] = {}
    for comic_id, kind, name in db.execute(select(comic_tags.c.comic_id, Tag.kind, Tag.name)
                                           .join(Tag, Tag.id == comic_tags.c.tag_id)):
        out.setdefault(comic_id, set()).add((kind, name))
    return out


@pytest.fixture
def library(db):
    comics = Library(name="Comics", path="/nowhere/Comics", kind="comic")
    books = Library(name="Books", path="/nowhere/Books", kind="book")
    db.add_all([comics, books])
    db.flush()
    c = {
        "spidey": _comic(db, comics, "The Amazing Spider-Man", [("tag", "amazing-spider-man"), ("tag", "qx-word"),
                                                               ("tag", "HYBRID"), ("character", "Spider-Man"),
                                                               ("character", "Qx Villain")]),
        "teamup": _comic(db, comics, "Qx Teamup", [("tag", "spider-man-deadpool")]),
        "locked": _comic(db, comics, "Qx Locked", [("tag", "qx-word")], locked=["default_tags"]),
        "accepted": _comic(db, comics, "Qx Accepted", [("tag", "qx-word")]),
        "owner": _comic(db, comics, "Qx Owner", [("tag", "Qx Owner Pick"), ("tag", "qx-owner-slug")]),
        "proper": _comic(db, comics, "Qx Proper", [("tag", "Qx Proper Name"), ("tag", "Mighty Morphin Power Rangers")]),
        "plain": _comic(db, comics, "Qx Plain", [("tag", "qx-plain")]),
        "hulk": _comic(db, comics, "The Incredible Hulk", []),
        "book": _comic(db, books, "Qx Cycle", [("tag", "Fantasy")]),
        "witcher": _comic(db, books, "Saga o Wiedźminie", []),
    }
    db.add(TagSuggestion(tag_name="qx-word", tag_key=series_key("qx-word"), comic_id=c["accepted"].id,
                         status="accepted"))
    db.add(TagSuggestion(tag_name="Qx Villain", tag_key=series_key("Qx Villain"), comic_id=c["plain"].id,
                         tag_kind="character"))
    db.add(TagSuggestion(tag_name="Venom", tag_key=series_key("Venom"), comic_id=c["plain"].id))
    db.add(TagMerge(target="Qx Owner Pick", target_kind="tag", members_json='["qx-owner-pick"]', by="admin"))
    db.commit()
    tag_links.guess(db)  # a library of an older version: who added each tag, as the migration sorts it
    db.commit()
    return {k: v.id for k, v in c.items()}


OLD = Options(owner_too=False, books_to_genre=False)  # the defaults before 1.3's follow-ups


def test_the_plan_writes_nothing_and_decides_each_tag(db, library):
    before = _state(db)
    plan = universe_cleanup.make_plan(db, OLD)
    assert _state(db) == before
    by_name = {d.name: (d.action, d.reason, d.targets) for d in plan.decisions}
    assert by_name["amazing-spider-man"] == ("merge", "universe", ["Spider-Man"])
    assert by_name["spider-man-deadpool"] == ("merge", "universe", ["Spider-Man", "Deadpool"])
    assert by_name["HYBRID"][:2] == ("remove", "junk")
    assert by_name["qx-word"][:2] == ("remove", "other") and by_name["qx-plain"][:2] == ("remove", "other")
    assert by_name["Qx Owner Pick"][:2] == ("keep", "owner")  # a merge the user made
    assert by_name["Qx Proper Name"][:2] == ("keep", "owner")  # written with capitals: a person's
    assert by_name["Mighty Morphin Power Rangers"][:2] == ("keep", "owner")  # theirs: re-spelled only when asked
    assert by_name["Fantasy"][:2] == ("keep", "book_subject")
    word = next(d for d in plan.decisions if d.name == "qx-word")
    assert sorted(word.kept_on) == sorted([library["locked"], library["accepted"]])  # the user's decisions stay
    # the series' universes are added where missing; a book by its cycle named like a universe, as a whole
    assert (library["hulk"], "Hulk") in plan.adds and (library["witcher"], "The Witcher") in plan.adds
    assert not any(comic_id == library["spidey"] for comic_id, _ in plan.adds)  # gets Spider-Man by the merge
    # the pending suggestion of a character is dismissed, the one of a universe waits
    names = {db.get(TagSuggestion, i).tag_name for i in plan.suggestions}
    assert names == {"Qx Villain"}

    preview = universe_cleanup.preview(db, OLD)
    assert preview["merge"]["tags"] == 2 and preview["remove"]["tags"] == 3 and preview["junk"]["tags"] == 1
    assert {r["name"]: r["targets"] for r in preview["remove"]["rows"]}["qx-plain"] == ["Qx Plain"]
    kept = universe_cleanup.preview(db, Options(owner_too=False, books_to_genre=False, keep=["qx-plain"]))
    assert kept["remove"]["tags"] == 2 and [r["name"] for r in kept["kept"]["rows"]] == ["qx-plain"]
    assert kept["comics_losing_all"] == 0
    assert preview["kept_on_comics"] == 2 and preview["suggestions"] == 1
    assert preview["after"]["tags"] < preview["before"]["tags"]
    assert preview["comics_losing_all"] == 1  # "qx-plain" was the only tag of its comic

    # the defaults since the follow-ups: the user's spelling of a universe is re-spelled, a book's subject is a genre;
    # a name of the user's that names no universe stays
    default = {d.name: d.action for d in universe_cleanup.make_plan(db).decisions}
    assert default["Mighty Morphin Power Rangers"] == "merge" and default["Qx Proper Name"] == "keep"
    assert default["Fantasy"] == "genre"


def test_run_and_undo(db, library):
    before = _state(db)
    ctx = Ctx()
    out = universe_cleanup.run(db, ctx, {"by": "admin", "books_to_genre": True, "keep": ["qx-plain"]})
    assert not ctx.failed, ctx.failed
    assert "3 merged into universes, 1 kept as your tags" in out
    after = _state(db)
    tags = lambda key: {n for k, n in after.get(library[key], set()) if k == "tag"}  # noqa: E731
    assert tags("spidey") == {"Spider-Man"}
    assert ("character", "Spider-Man") in after[library["spidey"]]  # details stay
    assert ("character", "Qx Villain") in after[library["spidey"]]
    assert tags("teamup") == {"Spider-Man", "Deadpool"}
    assert tags("locked") == {"qx-word"} and tags("accepted") == {"qx-word"}
    assert tags("owner") == {"Qx Owner Pick"}
    assert tags("proper") == {"Qx Proper Name", "Power Rangers"}  # the user's spelling of a listed universe
    # "qx-plain" names no universe, but the user ticked it: kept under its series' spelling
    assert tags("plain") == {"Qx Plain"} and tags("hulk") == {"Hulk"} and tags("witcher") == {"The Witcher"}
    assert after[library["book"]] == {("genre", "Fantasy")}
    assert db.scalar(select(Tag).where(Tag.kind == "tag", Tag.name == "qx-plain")) is None  # the tag row went
    pending = {s.tag_name for s in db.scalars(select(TagSuggestion).where(TagSuggestion.status == "pending"))}
    assert pending == {"Venom"}
    from app.services.tag_merge import aliases

    assert "amazing-spider-man" not in aliases(db)  # the shared list maps it
    run_row = db.scalar(select(TagCleanupRun))
    assert run_row.summary_json and json.loads(run_row.merge_ids_json)

    # a second run finds nothing more to do
    again = universe_cleanup.preview(db, Options(books_to_genre=True))
    assert again["merge"]["tags"] == again["remove"]["tags"] == again["junk"]["tags"] == again["add"]["links"] == 0
    assert [r["name"] for r in again["user"]["rows"]] == ["qx-word"]  # kept where the user decided so

    ctx = Ctx()
    universe_cleanup.undo(db, ctx, {"run_id": run_row.id})
    assert not ctx.failed, ctx.failed
    assert _state(db) == before
    pending = {s.tag_name for s in db.scalars(select(TagSuggestion).where(TagSuggestion.status == "pending"))}
    assert pending == {"Venom", "Qx Villain"}
    with pytest.raises(ValueError, match="undone already"):
        universe_cleanup.undo(db, Ctx(), {"run_id": run_row.id})


def test_a_second_run_has_nothing_left_after_the_users_merges(db):
    """Names the user merged earlier into another spelling of a universe ("The Flash" for the list's "Flash"): the run
    reads the kept tag as the universe, so what it adds is not merged by the next run; the undo gives the list of
    merged names back."""
    from app.services import tag_merge

    lib = Library(name="Comics", path="/nowhere/Comics", kind="comic")
    db.add(lib)
    db.flush()
    flash = _comic(db, lib, "Flash", [("tag", "flash")])
    mine = _comic(db, lib, "Qx Runner", [("tag", "qx-runner")])
    tag_merge.merge(db, "The Flash", ["flash"], of_kind="tag")
    tag_merge.merge(db, "Qx Swift", ["qx-runner"], of_kind="tag")
    later = [_comic(db, lib, name) for name in ("Flash", "Qx Runner")]
    db.commit()
    before, names = _state(db), dict(tag_merge.aliases(db))
    assert names == {"flash": "The Flash", "qx-runner": "Qx Swift"}

    old = universe_cleanup.make_plan(db, OLD)  # the user's spelling stays when the option is off
    assert (later[0].id, "The Flash") in old.adds and not old.aliases
    plan = universe_cleanup.make_plan(db)
    assert set(plan.adds) == {(later[0].id, "Flash"), (later[1].id, "Qx Swift")}
    ctx = Ctx()
    universe_cleanup.run(db, ctx, {"by": "admin"})
    assert not ctx.failed, ctx.failed
    after = _state(db)
    assert after[flash.id] == after[later[0].id] == {("tag", "Flash")}
    assert after[mine.id] == after[later[1].id] == {("tag", "Qx Swift")}
    assert tag_merge.aliases(db) == {"qx-runner": "Qx Swift"}
    again = universe_cleanup.preview(db)
    assert again["merge"]["tags"] == again["remove"]["tags"] == again["add"]["links"] == 0
    [run_row] = universe_cleanup.runs(db)
    assert set(run_row["summary"]) == {"merged", "added", "comics"}

    universe_cleanup.undo(db, ctx, {"run_id": run_row["id"]})
    assert not ctx.failed, ctx.failed
    assert _state(db) == before and tag_merge.aliases(db) == names


def test_an_ignored_universe_is_neither_a_target_nor_added(db, library):
    from app.models import IgnoredTag

    db.add(IgnoredTag(key="hulk", name="Hulk"))
    db.add(IgnoredTag(key="deadpool", name="Deadpool"))
    db.commit()
    plan = universe_cleanup.make_plan(db)
    assert (library["hulk"], "Hulk") not in plan.adds
    assert next(d for d in plan.decisions if d.name == "spider-man-deadpool").targets == ["Spider-Man"]


def test_the_api_previews_and_queues_the_job(monkeypatch):
    """Admins only; the preview answers without writing, "Apply" queues the job with the options."""
    from app import jobs
    from app.main import app
    from tests.test_delete_tag import H, _client

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or 4242)
    admin = _client(app, "tidy-admin", admin=True)
    guest = _client(app, "tidy-guest", admin=False)
    try:
        assert guest.post("/api/tags/universe-cleanup/preview", json={}, headers=H).status_code == 403
        res = admin.post("/api/tags/universe-cleanup/preview", json={"books_to_genre": True}, headers=H)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["options"]["books_to_genre"] is True
        assert {"before", "after", "merge", "remove", "kept", "add", "runs"} <= set(body)
        res = admin.post("/api/tags/universe-cleanup/apply", json={"owner_too": True, "keep": ["qx-x"]}, headers=H)
        assert res.json() == {"job_id": 4242}
        assert [q for q in queued if q[0] == "tag_universe_cleanup"] == [
            ("tag_universe_cleanup", {"books_to_genre": True, "owner_too": True, "dismiss_suggestions": True,
                                      "keep": ["qx-x"], "by": "tidy-admin"})]
        assert admin.post("/api/tags/universe-cleanup/runs/999999/undo", headers=H).status_code == 404
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)


def test_automatic_tags_over_the_limit_are_trimmed_and_come_back_on_undo(db):
    """At most ``MAX_AUTO_TAGS`` automatic tags: the series' universe first, then one the title names, then the rest
    in order; the user's own tags (not counted), a user's merge target and a comic with a tag lock are never
    trimmed."""
    lib = Library(name="Comics", path="/nowhere/Comics", kind="comic")
    db.add(lib)
    db.flush()
    slugs = [("tag", "batman"), ("tag", "superman"), ("tag", "wonder-woman"), ("tag", "flash"), ("tag", "aquaman")]
    crowd = _comic(db, lib, "Justice League", slugs)
    crowd.title = "Qx Aquaman Rises"
    mine = _comic(db, lib, "Qx Mine", [("tag", "Qx Mine One"), ("tag", "Qx Mine Two"), ("tag", "Qx Mine Three"),
                                      ("tag", "batman"), ("tag", "superman")])
    locked = _comic(db, lib, "Qx Locked", slugs, locked=["tags"])
    db.commit()
    tag_links.guess(db)
    db.commit()
    before = _state(db)

    plan = universe_cleanup.make_plan(db)
    trimmed = sorted((i, n) for i, n in plan.trims)
    assert trimmed == sorted([(crowd.id, "Flash"), (crowd.id, "Superman"), (crowd.id, "Wonder Woman")])
    assert plan.after_names[crowd.id] == {"Justice League", "Aquaman", "Batman"}
    # the user's own tags are not counted: their two automatic tags stay
    assert plan.after_names[mine.id] == {"Qx Mine One", "Qx Mine Two", "Qx Mine Three", "Batman", "Superman"}
    assert len(plan.after_names[locked.id]) == 5  # the user's lock: re-spelled by the merges, never trimmed
    assert plan.over_limit == {"before": 1, "after": 0, "limit": 3}  # more than 3 automatic: the crowd only
    preview = universe_cleanup.preview(db)
    assert preview["trim"]["links"] == 3 and preview["trim"]["comics"] == 1
    assert preview["over_limit"]["before"] == 1

    ctx = Ctx()
    out = universe_cleanup.run(db, ctx, {"by": "admin"})
    assert not ctx.failed, ctx.failed
    assert "3 over the limit trimmed" in out
    after = _state(db)
    for comic_id, names in plan.after_names.items():  # the run does what the preview showed
        assert {n for k, n in after.get(comic_id, set()) if k == "tag"} == names, comic_id
    again = universe_cleanup.make_plan(db)
    assert not again.trims and again.over_limit["before"] == 0

    ctx = Ctx()
    universe_cleanup.undo(db, ctx, {"run_id": db.scalar(select(TagCleanupRun.id))})
    assert not ctx.failed, ctx.failed
    assert _state(db) == before


class Killed(BaseException):
    """The app ends in the middle of a job."""


class JobCtx(jobs.JobContext):
    """The context of a real job, with what it kept for its next start (``kept``) instead of a row of the database."""

    def __init__(self, params: dict | None = None, stop: bool = False):
        super().__init__(0, "tag_universe_cleanup")
        self.done_before, self.kept, self.stop = dict((params or {}).get(jobs.DONE_BEFORE) or {}), {}, stop

    def keep_rest(self, rest_ids, done=None):
        self.kept = self._left(rest_ids, done)

    def should_yield(self):
        return self.stop


@pytest.fixture
def sidecars(monkeypatch):
    from app.services import tags

    written: list[int] = []
    monkeypatch.setattr(tags, "write_sidecars", lambda _db, comics: written.extend(c.id for c in comics))
    return written


def _changed(before: dict, after: dict) -> list[int]:
    return sorted(i for i in before.keys() | after.keys() if before.get(i, set()) != after.get(i, set()))


@pytest.mark.parametrize("killed", [False, True])
def test_the_sidecars_are_written_after_a_restart(db, library, sidecars, monkeypatch, killed):
    """The app ended while the job wrote the sidecars: the tags of the rest stayed as before in them, for good."""
    from app.services import tags

    before, params, first = _state(db), {"by": "admin"}, JobCtx(stop=not killed)
    if killed:
        writer = tags.write_sidecars
        monkeypatch.setattr(tags, "write_sidecars", lambda *_a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            universe_cleanup.run(db, first, params)
        monkeypatch.setattr(tags, "write_sidecars", writer)
        left = first.kept
    else:
        with pytest.raises(jobs.JobYielded) as stopped:
            universe_cleanup.run(db, first, params)
        left = stopped.value.params
    assert sidecars == [] and {"tag_universe_cleanup", "tag_universe_undo"} <= jobs.AUTO_RESUME
    changed = _changed(before, _state(db))
    out = universe_cleanup.run(db, JobCtx(left), params | left)
    assert sidecars == changed and f"({len(changed)} comics)" in out and "3 merged into universes" in out
    assert len(list(db.scalars(select(TagCleanupRun)))) == 1


def test_a_run_cut_off_goes_on_in_its_own_row(db, library, sidecars, monkeypatch):
    """Killed before its last steps: the second start made a second run, so one Undo took back only a part, and the
    sidecars of the first part were never written."""
    from app.services import genre_names, tag_merge

    before, params, propose = _state(db), {"by": "admin"}, genre_names.propose
    monkeypatch.setattr(genre_names, "propose", lambda _db: (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):
        universe_cleanup.run(db, JobCtx(), params)
    db.rollback()
    monkeypatch.setattr(genre_names, "propose", propose)
    out = universe_cleanup.run(db, JobCtx(), params)
    changed = _changed(before, _state(db))
    assert sidecars == changed and f"({len(changed)} comics)" in out and "3 merged into universes" in out
    row = db.scalars(select(TagCleanupRun)).one()

    sidecars.clear()
    undo, calls = tag_merge.undo, []
    monkeypatch.setattr(tag_merge, "undo", lambda *a, **kw: undo(*a, **kw) if not calls.append(1) and len(calls) != 2
                        else (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):  # the undo, cut off after its first merge
        universe_cleanup.undo(db, JobCtx(), {"run_id": row.id})
    db.rollback()
    ctx = JobCtx()
    assert f"({len(changed)} comics)" in universe_cleanup.undo(db, ctx, {"run_id": row.id})
    assert not ctx.failed and _state(db) == before and sidecars == changed
