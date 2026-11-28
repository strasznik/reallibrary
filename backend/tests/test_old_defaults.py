"""New installs get no automatic ISBN lookup and no online audiobook covers unless chosen, while an install that
existed before keeps what it had: ``settings_store.keep_old_defaults`` stores the old values once, before anything
reads them. The book types default to the shipped list of the install language; an install from before that never
saved its list keeps the types its books carry (``keep_book_types``), and a stored list is never replaced. Each case
runs in a child process on its own data folder (``test_setup_wizard.run_fresh``)."""

from app import settings_store
from app.services import data_lists

from tests.test_setup_wizard import FINISH, run_fresh

OLD = {"isbn_lookup_auto": True, "audiobook_web_covers": True}
NEW = {"isbn_lookup_auto": False, "audiobook_web_covers": False}
EN_TYPES = list(data_lists.shipped("book_types_en"))
PL_TYPES = list(data_lists.shipped("book_types_pl"))

READ = r'''
with session_scope() as db:
    result["values"] = {k: settings_store.get_setting(db, k) for k in settings_store.OLD_DEFAULTS}
    result["stored"] = sorted(k for k in settings_store.OLD_DEFAULTS if settings_store.is_stored(db, k))
    result["types"] = settings_store.get_setting(db, "book_types")
    result["types_stored"] = settings_store.is_stored(db, "book_types")
    result["passes"] = settings_store.get_setting(db, "_startup_passes_done") or []
'''

OLD_INSTALL = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
from app.security import hash_password
with session_scope() as db:
    db.add(User(username="old", password_hash=hash_password("password123"), is_admin=True))
    db.add(Library(name="Dump", path=str(LIB / "Dump"), kind="comic", is_dump=True, sort_order=99))
'''


def test_the_defaults_for_new_installs():
    defaults = settings_store._defaults()
    assert {k: defaults[k] for k in NEW} == NEW
    assert settings_store.OLD_DEFAULTS == OLD
    assert defaults["book_types"] == EN_TYPES  # the test install is English
    assert "book_types" not in settings_store.OLD_DEFAULTS  # no install-specific list in the code


def test_an_upgraded_install_keeps_the_old_defaults(tmp_path):
    out = run_fresh(tmp_path, READ, OLD_INSTALL)
    assert out["values"] == OLD
    assert out["stored"] == sorted(OLD)  # stored, so a later change of the defaults cannot move them either
    assert settings_store.OLD_DEFAULTS_PASS in out["passes"]
    assert settings_store.BOOK_TYPES_PASS in out["passes"]
    # no typed book: nothing to keep, the shipped list of the install language (an older install is Polish) applies
    assert out["types"] == PL_TYPES and out["types_stored"] is False


def test_an_install_made_by_an_earlier_wizard_keeps_the_old_defaults(tmp_path):
    # set up by the wizard of 0.102/0.103: marked done, its Finish stored the source switches it was sent, but not
    # book_types, and its list of passes has no keep_old_defaults yet
    seed = OLD_INSTALL + r'''
with session_scope() as db:
    settings_store.set_setting(db, "_setup_done", True)
    settings_store.set_setting(db, "_startup_passes_done", ["placeholder_numbers", "books_library"])
    settings_store.set_setting(db, "isbn_lookup_auto", False)
'''
    out = run_fresh(tmp_path, READ, seed)
    assert out["values"] == {"isbn_lookup_auto": False, "audiobook_web_covers": True}


def test_a_stored_value_is_never_overwritten(tmp_path):
    seed = OLD_INSTALL + r'''
with session_scope() as db:
    settings_store.set_setting(db, "book_types", ["Mine"])
    settings_store.set_setting(db, "isbn_lookup_auto", False)
'''
    out = run_fresh(tmp_path, READ, seed)
    assert out["values"] == {"isbn_lookup_auto": False, "audiobook_web_covers": True}
    assert out["types"] == ["Mine"]  # a stored list stays
    # once only: a value changed after the pass (here back to a default) stays as it is at the next start
    again = run_fresh(tmp_path, r'''
with session_scope() as db:
    settings_store.set_setting(db, "audiobook_web_covers", False)
''')
    assert again == {}
    out = run_fresh(tmp_path, READ)
    assert out["values"] == {"isbn_lookup_auto": False, "audiobook_web_covers": False}
    assert out["types"] == ["Mine"]
    assert out["passes"].count(settings_store.OLD_DEFAULTS_PASS) == 1


def test_a_fresh_install_gets_the_new_defaults(tmp_path):
    out = run_fresh(tmp_path, READ)  # the wizard is pending: nothing kept, nothing stored
    assert out["values"] == NEW and out["stored"] == []
    assert settings_store.OLD_DEFAULTS_PASS not in out["passes"]
    assert out["types"] == EN_TYPES and out["types_stored"] is False  # no wizard answer: the shipped list, unstored
    # the wizard's Finish stores only what it was sent and marks the pass done
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
body = finish_body()
body.pop("sources")
result["finish"] = client.post("/api/setup/finish", json=body, headers=H).status_code
''' + READ)
    assert out["finish"] == 200
    assert out["values"] == NEW and out["stored"] == []
    assert settings_store.OLD_DEFAULTS_PASS in out["passes"] and settings_store.BOOK_TYPES_PASS in out["passes"]
    # the book types of the wizard's language are stored at Finish: a later shipped list never changes them
    assert out["types"] == PL_TYPES and out["types_stored"] is True
    # and a restart after the wizard keeps the new defaults
    out = run_fresh(tmp_path, READ)
    assert out["values"] == NEW and out["stored"] == []
    assert out["types"] == PL_TYPES and out["types_stored"] is True


TYPED = OLD_INSTALL + r"""
from app.models import Comic
with session_scope() as db:
    books = Library(name="Books", path=str(LIB / "Books"), kind="book", sort_order=3)
    db.add(books)
    db.flush()
    for i, kind in enumerate(["Mind", "Stories", "stories", "Stories", None, "Mind", "Tech  notes"]):
        db.add(Comic(library_id=books.id, path=str(LIB / "Books" / f"b{i}.epub"), file_name=f"b{i}.epub",
                     file_ext=".epub", format="book", book_type=kind))
"""


def test_an_upgraded_install_keeps_the_types_its_books_carry(tmp_path):
    out = run_fresh(tmp_path, READ, TYPED)
    # most used first, then by name; a spelling per type (the most used one); nothing added, nothing renamed
    assert out["types"] == ["Stories", "Mind", "Tech notes"] and out["types_stored"] is True
    assert settings_store.BOOK_TYPES_PASS in out["passes"]
    # once only: a list the admin changes afterwards stays as it is at the next start
    run_fresh(tmp_path, r"""
with session_scope() as db:
    settings_store.set_setting(db, "book_types", ["Mind"])
""")
    out = run_fresh(tmp_path, READ)
    assert out["types"] == ["Mind"] and out["passes"].count(settings_store.BOOK_TYPES_PASS) == 1


def test_a_stored_type_list_is_kept_even_with_typed_books(tmp_path):
    out = run_fresh(tmp_path, READ, TYPED + r"""
with session_scope() as db:
    settings_store.set_setting(db, "book_types", ["Mine"])
""")
    assert out["types"] == ["Mine"]


def test_an_install_that_ran_the_old_defaults_pass_still_keeps_its_book_types(tmp_path):
    # set up by a version that had keep_old_defaults but not the shipped type lists
    out = run_fresh(tmp_path, READ, TYPED + r"""
with session_scope() as db:
    settings_store.set_setting(db, "_setup_done", True)
    settings_store.set_setting(db, "_startup_passes_done", [settings_store.OLD_DEFAULTS_PASS])
""")
    assert out["stored"] == [] and out["types"] == ["Stories", "Mind", "Tech notes"]


def test_the_wizard_keeps_a_type_list_stored_already(tmp_path):
    """A database that has a list already (stored before the Finish) keeps it; the shipped list is not written."""
    seed = r'''
from app.db import init_engine, create_schema
init_engine(); create_schema()
with session_scope() as db:
    settings_store.set_setting(db, "book_types", ["Mine"])
'''
    out = run_fresh(tmp_path, FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["finish"] = client.post("/api/setup/finish", json=finish_body(), headers=H).status_code
''' + READ, seed)
    assert out["finish"] == 200 and out["types"] == ["Mine"]
