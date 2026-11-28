"""0.41: a duplicates group of the same content (the same bytes or the same page images) is one book whatever
language is recorded on its copies, so the language rule never protects a copy there (a library copy
"en" and a Dump copy "ja" with one content hash answered 409 "Another language"). Groups found by other reasons
(same issue, similar cover) keep the language rule: the same volume in another language is another book. Made-up
names only."""

from app.db import session_scope
from app.main import app
from app.models import Comic, DuplicateGroup
from app.services import duplicates
from app.services.duplicates import protected_reason
from tests.test_duplicates_bulk import H, _client, _group
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _comic(i: int, language: str | None) -> Comic:
    return Comic(id=i, language=language, format="issue", book_id=None)


def test_same_content_ignores_the_recorded_language():
    en, ja, unknown = _comic(1, "en"), _comic(2, "ja"), _comic(3, None)
    assert protected_reason(ja, [en], "same_pages") is None
    assert protected_reason(en, [ja], "same_pages") is None
    assert protected_reason(ja, [en], "identical") is None
    assert protected_reason(en, [unknown], "identical") is None


def test_other_reasons_keep_the_language_rule():
    en, pl, unknown = _comic(1, "en"), _comic(2, "pl"), _comic(3, None)
    for reason in ("same_issue", "similar_cover", None):
        assert protected_reason(pl, [en], reason) == "Another language"
        assert protected_reason(en, [pl], reason) == "Another language"
        assert protected_reason(unknown, [en], reason) == "Language not verified"


def test_same_content_still_keeps_book_formats_and_attachments():
    book, fmt, att = _comic(1, "en"), _comic(2, "ja"), _comic(3, "ja")
    fmt.book_id = book.id
    att.format = "attachment"
    assert protected_reason(fmt, [book], "identical") == "Another format of a book"
    assert protected_reason(att, [book], "identical") == "An attachment of a book"
    assert protected_reason(book, [fmt], "identical") == "Another format of a book"


def test_resolve_trashes_the_other_language_copy_of_the_same_pages(libs):  # noqa: F811
    with session_scope() as db:
        g_same, (keep, drop) = _group(db, libs, "Samepagesja", reason="same_pages")
        g_issue, (keep2, drop2) = _group(db, libs, "Sameissueja", reason="same_issue")
        for k, d in ((keep, drop), (keep2, drop2)):
            db.get(Comic, k).language, db.get(Comic, d).language = "en", "ja"
        db.commit()
    admin = _client(app, "admin41", True)
    try:
        res = admin.post(f"/api/duplicates/{g_same}/resolve", json={"trash": [drop]}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["trashed"] == 1
        res = admin.post(f"/api/duplicates/{g_issue}/resolve", json={"trash": [drop2]}, headers=H)
        assert res.status_code == 409 and "Another language" in res.text
        listed = {g["id"]: g for g in admin.get("/api/duplicates", params={"status": "pending"}).json()}
        assert g_same not in listed
        assert {m["protected"] for m in listed[g_issue]["members"]} == {None, "Another language"}
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        assert db.get(Comic, drop).trashed and not db.get(Comic, keep).trashed
        assert not db.get(Comic, drop2).trashed
        assert db.get(DuplicateGroup, g_same).status == "resolved"


def test_bulk_delete_takes_same_content_copies_in_another_language(libs):  # noqa: F811
    with session_scope() as db:
        g, (keep, drop) = _group(db, libs, "Bulksameja", reason="identical")
        db.get(Comic, keep).language, db.get(Comic, drop).language = "en", "ja"
        db.commit()
        out = duplicates.trash_selected(db, [{"group_id": g, "comic_ids": [drop]}])
        assert out["trashed"] == 1 and out["skipped"] == []
        assert db.get(Comic, drop).trashed and not db.get(Comic, keep).trashed
