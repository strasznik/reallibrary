"""0.73, the Tags page loaded only the 1,000 most used tags (a large library has far more), and its filter
ran over those alone. GET /api/tags now filters on the server (``q``, case and diacritics ignored), pages
(``offset`` + ``limit``) and tells the total (``with_total``). Made-up names only."""

from sqlalchemy import insert, select

from app.db import session_scope
from app.models import Comic, Tag, comic_tags
from tests.test_delete_tag import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MANY = 1205  # more than the old page of 1,000


def _seed(folder) -> None:
    with session_scope() as db:
        first = import_file(db, make_cbz(folder / "Qzx Tales 001.cbz"))
        second = import_file(db, make_cbz(folder / "Qzx Tales 002.cbz"))
        db.flush()
        ids = [first.id, second.id]
        assert db.scalar(select(Tag.id).where(Tag.name == "Qzxtag 0000")) is None
        db.execute(insert(Tag), [{"kind": "tag", "name": f"Qzxtag {i:04d}"} for i in range(MANY)]
                   + [{"kind": "character", "name": "Żółwik Qzx"}])
        tags = dict(db.execute(select(Tag.name, Tag.id).where(
            Tag.name.like("Qzxtag %") | (Tag.name == "Żółwik Qzx"))).all())  # not the scan's own series tag
        assert len(tags) == MANY + 1
        rows = [{"comic_id": ids[0], "tag_id": tid} for tid in tags.values()]
        rows.append({"comic_id": ids[1], "tag_id": tags["Qzxtag 0007"]})  # the most used of them
        db.execute(insert(comic_tags), rows)
        assert db.get(Comic, ids[0]) is not None


def test_tags_search_pages_and_total(libs):  # noqa: F811
    from app.main import app

    _seed(libs / "Comics" / "Qzx Tales")
    client = _client(app, "tagreader", admin=False)

    # the plain list stays as it was for other callers
    plain = client.get("/api/tags?limit=1000").json()
    assert isinstance(plain, list) and len(plain) == 1000

    first = client.get("/api/tags", params={"q": "qzxtag", "limit": 500, "with_total": True}).json()
    assert first["total"] == MANY and first["offset"] == 0 and len(first["items"]) == 500
    assert first["items"][0]["name"] == "Qzxtag 0007" and first["items"][0]["count"] == 2  # most used first
    last = client.get("/api/tags", params={"q": "qzxtag", "limit": 500, "offset": 1000, "with_total": True}).json()
    assert last["total"] == MANY and len(last["items"]) == MANY - 1000
    seen = {e["name"] for e in first["items"]} | {e["name"] for e in last["items"]}
    middle = client.get("/api/tags", params={"q": "qzxtag", "limit": 500, "offset": 500, "with_total": True}).json()
    seen |= {e["name"] for e in middle["items"]}
    assert len(seen) == MANY  # every tag is reachable, none twice

    # a tag far beyond the first 1,000 is found by name
    one = client.get("/api/tags", params={"q": "QZXTAG 1204", "with_total": True}).json()
    assert [e["name"] for e in one["items"]] == ["Qzxtag 1204"] and one["total"] == 1

    # diacritics and case ignored, every word must appear
    turtle = client.get("/api/tags", params={"q": "zolwik", "with_total": True}).json()
    assert [e["name"] for e in turtle["items"]] == ["Żółwik Qzx"]
    assert client.get("/api/tags", params={"q": "qzx żółwik"}).json()[0]["name"] == "Żółwik Qzx"
    nothing = client.get("/api/tags", params={"q": "qzx nosuchword", "with_total": True}).json()
    assert nothing == {"items": [], "total": 0, "offset": 0}
    assert client.get("/api/tags", params={"q": "x" * 201}, headers=H).status_code == 400
