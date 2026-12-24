"""A job that asks the AI for hours follows what the admin changes meanwhile: a provider switched off, deleted or left
without its key is not asked again, a new key is used from the next question on, and the automatic jobs stop when
their own switch goes off. No provider is called: httpx.post is mocked. Made-up names only."""

import pytest
from sqlalchemy import delete, select, update

from app import jobs, settings_store
from app.db import session_scope
from app.models import AiFailure, Author, Comic
from app.services import ai, ai_fill, author_bio, book_authors, book_classify, dump_publishers, run_check
from tests.test_ai_failures import P1, Ctx
from tests.test_dump_kind_evidence import (_dump, _forget_rows, _novel, _propose,  # noqa: F401 (fixture)
                                           _run as run_kind_check, _setup_sources)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_43_dump_publishers import _frame, mock_ai  # noqa: F401 (fixture)
from tests.test_v0_47_content_filter import (ANSWER, AZURE, STUDIO, _completion, _has_cover, _pending,  # noqa: F401
                                             _providers, _resp, posts)
from tests.test_v0_50_run_check import _frame as _run_frame, ai as run_ai  # noqa: F401 (fixture)
from tests.test_v0_56_authors_cycles import _book


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    with session_scope() as db:
        settings_store.set_setting(db, "auto_ai_fill", True)
        db.execute(update(Comic).where(Comic.meta_status == "pending").values(meta_status="matched"))
    yield
    with session_scope() as db:
        for key in ("auto_ai_fill", "auto_ai_publishers", run_check.SETTING):
            settings_store.set_setting(db, key, True)
        db.execute(update(Comic).where(Comic.meta_status == "pending").values(meta_status="matched"))
        db.execute(delete(AiFailure))


def _fill_with(posts, monkeypatch, libs, change, name: str):  # noqa: F811
    """Three comics; ``change`` is made while the first one's question is answered. The requests after it, with the
    key each one carried, and the job's result."""
    keys: list[tuple[str, str]] = []
    real = ai.httpx.post

    def post(url, json=None, headers=None, timeout=None):
        keys.append(("azure" if "azure" in url else "studio", (headers or {}).get("Authorization", "")))
        return real(url, json=json, headers=headers, timeout=timeout)

    def answer(who, cover, text):
        if len(posts["posts"]) == 1:
            change()
        return _resp(200, _completion(ANSWER))

    monkeypatch.setattr(ai.httpx, "post", post)
    posts["answer"] = answer
    _pending(libs, [f"{name} 00{i} (1995)" for i in (1, 2, 3)])
    message = jobs.HANDLERS["ai_fill"](Ctx(), {})
    return keys[1:], message


@pytest.mark.parametrize("now", [
    [AZURE | {"enabled": False}],  # switched off
    [AZURE | {"api_key": ""}],  # the key removed
    [],  # deleted
])
def test_a_provider_switched_off_is_not_asked_again(libs, posts, monkeypatch, now):  # noqa: F811
    _providers(AZURE)
    after, message = _fill_with(posts, monkeypatch, libs, lambda: _providers(*now), "Offsaga")
    assert after == [] and message.startswith("Stopped: Azure is unavailable (")
    assert "filled 1" in message and "failed" not in message


def test_the_next_provider_goes_on(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE, STUDIO)
    monkeypatch.setattr(ai, "usable_fallback", lambda settings: True)
    after, message = _fill_with(posts, monkeypatch, libs, lambda: _providers(AZURE | {"enabled": False}, STUDIO),
                                "Nextsaga")
    assert [who for who, _ in after] == ["studio", "studio"] and message.startswith("Filled 3 of 3")


def test_a_new_key_and_the_cover_switch_apply_at_once(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE | {"send_cover": True})
    after, _message = _fill_with(
        posts, monkeypatch, libs,
        lambda: _providers(AZURE | {"api_key": "k-made-up-new-0002", "send_cover": False}), "Keysaga")
    assert after == [("azure", "Bearer k-made-up-new-0002")] * 2
    assert [cover for _, cover, _ in posts["posts"]] == [True, False, False]


def test_the_automatic_fill_stops_when_it_is_switched_off(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE)

    def off():
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", False)

    after, message = _fill_with(posts, monkeypatch, libs, off, "Fillsaga")
    assert after == [] and message == "Stopped: the automatic AI was switched off (filled 1)"
    # the user's own run is not the automatic one
    jobs.HANDLERS["ai_fill"](Ctx(tier=2), {})
    assert len(posts["posts"]) == 3


def _set(key, value):
    with session_scope() as db:
        settings_store.set_setting(db, key, value)


def _off(key):
    _set(key, False)


def test_author_notes_and_book_types_stop_too(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: list(P1))
    asked = []

    def bio(settings, info, web):
        asked.append(info["author"])
        _off("auto_ai_fill")
        return {"bio": "A made-up note.", "confidence": 0.9}

    def types(settings, comic, names, in_use):
        asked.append(comic.file_name)
        _off("auto_ai_fill")
        return {"book_type": None, "tags": [], "confidence": 0.9}

    monkeypatch.setattr(author_bio, "ask", bio)
    monkeypatch.setattr(book_classify, "ask", types)
    with session_scope() as db:
        waiting = list(db.scalars(select(Author).where(Author.bio_source.is_(None))))
        for a in waiting:
            a.bio_source = "none"
        for c in db.scalars(book_classify.candidates_query()):
            c.book_classified = True
        settings_store.set_setting(db, "book_types", ["Novel", "Guide"])
        for i in (1, 2):
            c = _book(db, libs, "Zzswitch", f"Zz Switch {i}", [f"Switch{i} Zzauthor"])
            c.meta_status, c.book_classified = "matched", False
        db.commit()
        book_authors.sync_all(db)
        settings_store.set_setting(db, author_bio.USED, None)
        db.commit()
        assert author_bio.run(db, Ctx()).startswith("Stopped: the automatic AI was switched off. Author notes: 1 ")
        assert len(asked) == 1
        settings_store.set_setting(db, "auto_ai_fill", True)
        db.commit()
        assert book_classify.run(db, Ctx()).startswith("Stopped: the automatic AI was switched off. Book types")
        assert len(asked) == 2


def test_run_checks_and_publishers_stop_too(libs, run_ai, monkeypatch):  # noqa: F811
    real = run_check.ask

    def ask(settings, context):
        _off(run_check.SETTING)
        return real(settings, context)

    monkeypatch.setattr(run_check, "ask", ask)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: list(P1))
    with session_scope() as db:
        _run_frame(db, libs, "Switchoff Grimx")
        _run_frame(db, libs, "Switchoff Second Grimx")
        db.commit()
        assert run_check.run_frames(db, Ctx()).startswith("Stopped: the automatic AI was switched off. Run check")
    assert len(run_ai["asked"]) == 1


def test_publishers_stop_too(libs, mock_ai, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dump_publishers, "BATCH", 1)
    _frame(libs, "Pubswitch Saga")
    _frame(libs, "Pubswitch Other Saga")
    real = dump_publishers.ask

    def ask(*args):
        _off("auto_ai_publishers")
        return real(*args)

    monkeypatch.setattr(dump_publishers, "ask", ask)
    with session_scope() as db:
        assert dump_publishers.run(db, Ctx()).startswith("Stopped: the automatic AI was switched off. Publishers")
    assert len(mock_ai) == 1


def test_the_kind_check_stops_asking(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _setup_sources(db, mode="always", cv=False)
        ids = [_propose(db, _novel(_dump(libs, f"Nell Avery - Switch Cove {i}.pdf")))[0].id for i in (1, 2)]

    class Answers(list):
        def pop(self, _i=0):
            _set("ai_kind_vote", "off")
            return {"kind": "book", "confidence": 0.9}

    message, asked = run_kind_check(monkeypatch, None, Answers([1]), ids=ids)
    assert len(asked) == 1 and "the AI stopped: its switch was turned off" in message
