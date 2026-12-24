"""Settings that are a list or an object are saved whole. A tab that loaded an older value must not take back what was
added since: the panel sends the stamp of the value it edited and the server refuses the save when it is another one by
now (``settings_store.stamps``, ``api/admin.check_stamps``). The same for the libraries an account may open."""

import json

import pytest
from fastapi import HTTPException

from app import settings_store
from app.api import admin
from app.db import session_scope
from app.models import Library, Setting, User

LINKS = [{"name": "One", "url": "https://one.example/?q={query}", "kind": "all"}]
KEYS = ("search_links", "main_search_link", "ai_providers", "manga_publishers", "web_search_external", "cover_scale")


@pytest.fixture
def db():
    with session_scope() as session:
        yield session
    with session_scope() as session:
        for key in KEYS:
            if (row := session.get(Setting, key)) is not None:
                session.delete(row)


def _put(db, body):
    return admin.put_settings(body, db, None, None)


def _refused(db, body):
    with pytest.raises(HTTPException) as failed:
        _put(db, body)
    db.rollback()
    assert failed.value.status_code == 409 and failed.value.detail == admin.CHANGED_ELSEWHERE


def test_every_list_and_object_has_a_stamp(db):
    out = admin.get_settings(db, None)
    whole = {k for k in settings_store.PUBLIC_KEYS if isinstance(settings_store._defaults()[k], (list, dict))}
    assert set(out["stamps"]) == whole >= {"search_links", "ai_providers", "trusted_proxies", "manga_publishers",
                                           "web_search_job_shares", "extra_book_tags"}
    assert out["stamps"] == admin.get_settings(db, None)["stamps"]


def test_a_list_saved_from_an_old_tab_is_refused_and_nothing_is_lost(db):
    old_tab = admin.get_settings(db, None)["stamps"]["search_links"]
    now = _put(db, {"search_links": LINKS, "stamps": {"search_links": old_tab}})
    _refused(db, {"search_links": [], "cover_scale": 90, "stamps": {"search_links": old_tab}})
    after = admin.get_settings(db, None)
    assert after["search_links"] == LINKS and after["cover_scale"] == now["cover_scale"]
    # with the current stamp it goes through, and so does a caller that sends none (the setup wizard)
    assert _put(db, {"search_links": [], "stamps": {"search_links": now["stamps"]["search_links"]}})["search_links"] == []
    assert _put(db, {"search_links": LINKS})["search_links"] == LINKS


def test_another_setting_changed_meanwhile_is_no_reason_to_refuse(db):
    stamps = admin.get_settings(db, None)["stamps"]
    _put(db, {"manga_publishers": ["Example Press"]})
    assert _put(db, {"search_links": LINKS, "stamps": stamps})["search_links"] == LINKS
    assert admin.get_settings(db, None)["manga_publishers"] == ["Example Press"]


def test_a_provider_and_its_key_added_elsewhere_stay(db):
    old_tab = admin.get_settings(db, None)
    _put(db, {"ai_providers": [*old_tab["ai_providers"], {"kind": "openai", "id": "new-one", "api_key": "sk-example-123456"}]})
    _refused(db, {"ai_providers": old_tab["ai_providers"], "stamps": old_tab["stamps"]})
    assert settings_store.ai_providers(db)[-1]["api_key"] == "sk-example-123456"


def test_the_result_of_a_web_search_test_does_not_make_the_page_old(db):
    page = _put(db, {"ai_providers": [{"kind": "openai", "id": "one", "api_key": "sk-example-123456", "web_search": True}]})
    settings_store.record_web_search_test(db, "one", True, None)
    db.commit()
    assert settings_store.stamps(db)["ai_providers"] == page["stamps"]["ai_providers"]
    settings_store.record_web_search_test(db, "one", False, "no answer")  # this one switches the search off
    db.commit()
    assert settings_store.stamps(db)["ai_providers"] != page["stamps"]["ai_providers"]


def test_a_stamp_is_made_without_the_keys(db):
    """What the panel is sent must not even hold a fingerprint of a key it is not shown."""
    def stamps(key):
        db.merge(Setting(key="ai_providers", value=json.dumps([{"id": "a", "kind": "openai", "label": "A", "api_key": key}])))
        db.merge(Setting(key="web_search_external", value=json.dumps({"kind": "brave", "api_key": key})))
        db.commit()
        return settings_store.stamps(db)

    assert stamps("first-key-0000-abcd") == stamps("other-key-1111-abcd")


def test_library_access_from_an_old_dialog_is_refused(tmp_path):
    from starlette.requests import Request

    request = Request({"type": "http", "headers": [], "method": "PATCH", "path": "/"})
    with session_scope() as db:
        libs = [Library(name=f"Access {i}", path=str(tmp_path / str(i)), kind="comic") for i in range(3)]
        reader, boss = User(username="access-reader", password_hash="x"), User(username="access-boss", password_hash="x", is_admin=True)
        db.add_all([*libs, reader, boss])
        db.commit()
        one, two, three = (lib.id for lib in libs)

        def save(ids, before):
            admin.edit_user(reader.id, admin.UserEdit(library_ids=ids, library_ids_before=before), request, db, boss)
            return next(u for u in admin.list_users(db, boss) if u["id"] == reader.id)["library_ids"]

        try:
            assert save([one], None) == [one]
            assert save([one, two], [one]) == [one, two]
            for ids, before in (([one, three], [one]), (None, None), ([], [])):
                with pytest.raises(HTTPException) as failed:
                    save(ids, before)
                assert failed.value.status_code == 409
                db.rollback()
            assert save([two], [two, one]) == [two]  # the order says nothing
            admin.edit_user(reader.id, admin.UserEdit(library_ids=None), request, db, boss)  # no "before": as always
            assert db.get(User, reader.id).limited_libraries is False
        finally:
            for row in (reader, boss, *libs):
                db.delete(row)
            db.commit()
