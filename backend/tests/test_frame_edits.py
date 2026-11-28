"""0.27: a Dump edit travels only inside the frame the Dump page shows (target library +
series + language + run, ``organizer.dump_group_keys``). Proven case: an English and a Polish copy of one series
in two frames, a publisher edit on the English frame reached the Polish copy."""

from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _rows(db, comics):
    return [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)), c) for c in comics]


def _two_languages(db, dump, name):
    en = [import_file(db, make_cbz(dump / f"{name} v{n:02d} (2020).cbz")) for n in (1, 2)]
    pl = [import_file(db, make_cbz(dump / "pl" / f"{name} v{n:02d} (2020).cbz")) for n in (1, 2)]
    for c in en:
        c.language = "en"
    for c in pl:
        c.language = "pl"
    db.flush()
    items = [organizer.propose(db, c) for c in en + pl]
    groups = organizer.dump_group_keys(db, _rows(db, en + pl))
    assert groups[en[0].id] == groups[en[1].id] != groups[pl[0].id] == groups[pl[1].id]
    return en, pl, items


def test_an_edit_stays_in_its_language_frame(libs):  # noqa: F811
    with session_scope() as db:
        en, pl, items = _two_languages(db, libs / "Dump", "Langframe Saga")
        organizer.update_item(db, items[0], {"publisher": "English Press"})
        assert items[1].publisher == "English Press"  # the other English volume follows
        assert items[2].publisher != "English Press" and items[3].publisher != "English Press"  # PL never


def test_frame_edit_sends_its_members_only(libs):  # noqa: F811
    with session_scope() as db:
        en, pl, items = _two_languages(db, libs / "Dump", "Memberframe Saga")
        en_ids = [items[0].id, items[1].id]
        pl_ids = [items[2].id, items[3].id]
    out = None
    with session_scope() as db:
        out = manage.edit_frame(manage.FrameEdit(item_ids=en_ids, changes=manage.ItemEdit(publisher="Frame Press")),
                                db=db, user=None)
    assert out["applied"] and out["edited"] == 2 and not out["errors"]
    with session_scope() as db:
        for i in en_ids:
            item = db.get(OrganizeItem, i)
            assert item.publisher == "Frame Press" and "publisher" in item.edited_json  # the user's own edit
        for i in pl_ids:
            assert db.get(OrganizeItem, i).publisher != "Frame Press"


def test_a_new_file_follows_only_its_own_language(libs):  # noqa: F811
    dump = libs / "Dump"
    with session_scope() as db:
        en, pl, items = _two_languages(db, dump, "Leadframe Saga")
        organizer.update_item(db, items[0], {"publisher": "Lead Press"})
        new_pl = import_file(db, make_cbz(dump / "pl" / "Leadframe Saga v03 (2020).cbz"))
        new_pl.language = "pl"
        new_en = import_file(db, make_cbz(dump / "Leadframe Saga v03 (2020).cbz"))
        new_en.language = "en"
        db.flush()
        assert organizer.propose(db, new_pl).publisher != "Lead Press"
        assert organizer.propose(db, new_en).publisher == "Lead Press"


def test_a_publisher_is_shared_only_inside_the_frame(libs):  # noqa: F811
    """_share_publisher (a volume that has a publisher gives it to siblings that have none) follows the frame too."""
    dump = libs / "Dump"
    with session_scope() as db:
        pl = import_file(db, make_cbz(dump / "pl" / "Shareframe Saga v01 (2020).cbz"))
        pl.language = "pl"
        db.flush()
        pl_item = organizer.propose(db, pl)
        assert not pl_item.publisher
        en = import_file(db, make_cbz(dump / "Shareframe Saga v01 (2020).cbz"))
        en.language, en.publisher_name = "en", "Shared Press"
        db.flush()
        assert organizer.propose(db, en).publisher == "Shared Press"
        assert not pl_item.publisher
