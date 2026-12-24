"""A tag typed or taken away on a comic's page: only that tag changes, whatever the page thought the others were.
Made-up names."""

from fastapi.testclient import TestClient

from app.db import session_scope
from app.models import Comic
from app.services.library import locked_fields, set_tags
from app.services.tag_links import AUTO, MANUAL
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_tag_sources import _sources
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _tags(comic_id: int) -> set[str]:
    with session_scope() as db:
        return {t.name for t in db.get(Comic, comic_id).tags if t.kind == "tag"}


def test_each_edit_changes_its_own_tag_only(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Zq Lamps" / "Zq Lamps 001.cbz"))
        set_tags(db, comic, {"tag": ["Zqalpha", "Zqbeta", "Zqgamma"], "character": ["Zqbeta"]}, manual=True)
        db.commit()
        comic_id = comic.id
    _user("zq-tagger", "zq-tagger-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "zq-tagger", "zq-tagger-pass-1")

        def edit(**body):
            res = client.patch(f"/api/comics/{comic_id}", json=body, headers=H)
            assert res.status_code == 200, res.text
            return set(res.json()["tags"].get("tag", []))

        # two pages (or two quick clicks) that both still show the three tags
        assert edit(remove_tags=["Zqalpha"]) == {"Zqbeta", "Zqgamma"}
        assert edit(remove_tags=["zqBETA"]) == {"Zqgamma"}
        assert edit(add_tags=["Zqone"]) == {"Zqgamma", "Zqone"}
        assert edit(add_tags=["  Zqtwo ", " "]) == {"Zqgamma", "Zqone", "Zqtwo"}
        assert edit(add_tags=["zqone"]) == {"Zqgamma", "Zqone", "Zqtwo"}  # there already
        assert edit(add_tags=["Zqthree"], remove_tags=["Zqgamma"]) == {"Zqone", "Zqtwo", "Zqthree"}
        # the character of that name is no tag of the user's: it stays
        assert client.get(f"/api/comics/{comic_id}").json()["tags"]["character"] == ["Zqbeta"]
    assert _tags(comic_id) == {"Zqone", "Zqtwo", "Zqthree"}
    with session_scope() as db:
        assert "default_tags" in locked_fields(db.get(Comic, comic_id))  # a removed tag is not added back by a scan


def test_one_edit_does_not_make_the_automatic_tags_the_users(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Zq Lanes" / "Zq Lanes 001.cbz"))
        set_tags(db, comic, {"tag": ["Usagi Yojimbo"]})  # an automatic source: a universe of the shared list
        db.commit()
        comic_id = comic.id
    _user("zq-tagger", "zq-tagger-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "zq-tagger", "zq-tagger-pass-1")
        assert client.patch(f"/api/comics/{comic_id}", json={"add_tags": ["Zqmine"]}, headers=H).status_code == 200
    with session_scope() as db:
        assert _sources(db, db.get(Comic, comic_id)) == {"Usagi Yojimbo": AUTO, "Zqmine": MANUAL}
