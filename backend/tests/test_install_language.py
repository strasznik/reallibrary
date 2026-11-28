"""The install language (app/install_language.py): one language per install, set once, for the names the app writes
on disk (services/own_files.py) and the AI's book-tag vocabulary (services/book_tags.py); the OCR default follows it.

Fresh installs run in a child process on their own data folder (``test_setup_wizard.run_fresh``): the setup wizard
in English, in Polish and without a language answer, an install from before the setting, and a stored value that never
changes. The in-process tests use the shared test database (an English install, nothing stored) and the
``polish_install`` fixture."""

from pathlib import Path

from sqlalchemy import select

from app import install_language, settings_store
from app.db import session_scope
from app.models import Comic, Library, Setting
from app.services import book_classify, book_tags, book_types, data_lists, isbn_lookup, own_files, scanner, tag_cleanup
from tests.test_setup_wizard import FINISH, run_fresh
from tests.test_trash_and_dump import make_cbz

EN_TYPES = list(data_lists.shipped("book_types_en"))
PL_TYPES = list(data_lists.shipped("book_types_pl"))

# a comic filed after the wizard and its note written through the API: the folder names on disk
NOTE = r'''
from app.services import scanner as _scanner
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
body = finish_body(scan_now=False)
LANG
r = client.post("/api/setup/finish", json=body, headers=H)
result["finish"] = r.status_code
path = LIB / "Comics" / "Example Hero" / "Example Hero 001 (2020).cbz"
path.parent.mkdir(parents=True, exist_ok=True)
import zipfile
with zipfile.ZipFile(path, "w") as zf:
    zf.writestr("001.jpg", b"not really a picture")
with session_scope() as db:
    lib = db.query(Library).filter(Library.name == "Comics").one()
    comic = _scanner.process_file(db, lib, path, path.stat())
    db.flush()
    cid = comic.id
r = client.put(f"/api/own/comic/{cid}/note", json={"text": "hello", "base": ""}, headers=H)
result["note"] = r.status_code
result["files"] = sorted(str(p.relative_to(path.parent)) for p in path.parent.rglob("*")
                         if p.is_file() and not p.name.endswith(".json"))
result["level"] = client.get(f"/api/own/comic/{cid}").json()
from app import install_language
from app.services import ai, book_classify, data_lists
result["current"] = install_language.current()
result["prompt"] = ai.book_prompt()
result["classify"] = book_classify.system()
result["schema"] = ai.book_schema([])["properties"]["tags"]["description"]
with session_scope() as db:
    result["stored"] = settings_store.get_setting(db, "install_language")
    result["ai_language"] = settings_store.get_setting(db, "auto_ai_language")
    result["ocr"] = settings_store.get_setting(db, "ocr_langs")
    result["overlays"] = {k: settings_store.get_setting(db, k) for k in data_lists.OVERLAY_KEYS}
    result["overlays_stored"] = [k for k in data_lists.OVERLAY_KEYS if settings_store.is_stored(db, k)]
result["auth_http"] = client.get("/api/auth/status").json()["http_url"]
result["types"] = [t["name"] for t in client.get("/api/book-types").json()["types"]]
with session_scope() as db:
    result["types_stored"] = settings_store.is_stored(db, "book_types")
'''

READ = r'''
from app import install_language
result["current"] = install_language.current()
with session_scope() as db:
    result["stored"] = settings_store.get_setting(db, "install_language")
    result["is_stored"] = settings_store.is_stored(db, "install_language")
    result["ocr"] = settings_store.get_setting(db, "ocr_langs")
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


def _wizard(tmp_path: Path, language: str | None) -> dict:
    lang = f'body["language"] = "{language}"' if language else 'body.pop("language")'
    return run_fresh(tmp_path, FINISH + NOTE.replace("LANG", lang))


def test_a_wizard_in_english_writes_english_names_and_asks_for_english_tags(tmp_path):
    out = _wizard(tmp_path, "en")
    assert out["finish"] == 200 and out["note"] == 200
    assert out["current"] == "en" and out["stored"] == "en" and out["ai_language"] == "en"
    assert out["files"] == ["Example Hero 001 (2020).cbz", "My notes/Example Hero 001 (2020)/Note.md"]
    assert out["level"]["names"] == {"own": "My notes", "note": "Note.md", "images": "Images", "files": "Files"}
    assert out["level"]["images_dir"] == "Images"
    assert "tags in English" in out["prompt"] and "in Polish naming" not in out["prompt"]
    assert "starter_tags" in out["prompt"] and "tags in English" in out["classify"]
    assert out["schema"] == "At most 5 tags in English: genre and subjects"
    assert out["ocr"] == "eng"  # English only, not stored
    assert out["overlays_stored"] == [] and all(v == [] for v in out["overlays"].values())
    assert out["auth_http"].startswith("http://")  # signed in: the plain-http address
    assert out["types"] == EN_TYPES and out["types_stored"] is True  # the shipped English list, stored at Finish


def test_a_wizard_in_polish_writes_polish_names_and_asks_for_polish_tags(tmp_path):
    out = _wizard(tmp_path, "pl")
    assert out["finish"] == 200 and out["note"] == 200
    assert out["current"] == "pl" and out["stored"] == "pl" and out["ai_language"] == "pl"
    assert out["files"] == ["Example Hero 001 (2020).cbz", "Moje/Example Hero 001 (2020)/Notatka.md"]
    assert out["level"]["names"]["own"] == "Moje" and out["level"]["images_dir"] == "Obrazy"
    assert "at most 5 tags in Polish naming the genre" in out["prompt"]
    assert "Literatura faktu" in out["classify"] and "tags in Polish" in out["schema"]
    assert out["ocr"] == "eng+pol"
    assert out["overlays_stored"] == []
    assert out["types"] == PL_TYPES and out["types_stored"] is True  # the shipped Polish list, stored at Finish


def test_a_wizard_without_a_language_answer_is_english(tmp_path):
    out = _wizard(tmp_path, None)
    assert out["finish"] == 200 and out["stored"] == "en"
    assert out["files"][1].startswith("My notes/")


def test_the_language_never_changes_once_stored(tmp_path):
    out = run_fresh(tmp_path, READ)  # the wizard is pending: English in memory, nothing stored
    assert out["current"] == "en" and out["is_stored"] is False
    assert install_language.PASS not in out["passes"]
    out = _wizard(tmp_path, "pl")
    assert out["stored"] == "pl"
    seed = r'''
with session_scope() as db:
    settings_store.set_setting(db, "auto_ai_language", "en")  # the descriptions' language may change
'''
    out = run_fresh(tmp_path, READ, seed)
    assert out["current"] == "pl" and out["stored"] == "pl"
    # the admin settings API cannot change it (not a public key)
    out = run_fresh(tmp_path, r'''
client.post("/api/auth/login", json={"username": "admin", "password": "password123"}, headers=H)
r = client.put("/api/admin/settings", json={"install_language": "en", "auto_ai_language": "en"}, headers=H)
result["put"] = r.status_code
result["shown"] = r.json().get("install_language")
''' + READ)
    assert out["put"] == 200 and out["shown"] == "pl" and out["stored"] == "pl" and out["current"] == "pl"


def test_an_install_from_before_the_setting_keeps_polish(tmp_path):
    out = run_fresh(tmp_path, READ, OLD_INSTALL)
    assert out["current"] == "pl" and out["stored"] == "pl" and out["is_stored"] is True
    assert install_language.PASS in out["passes"]
    assert out["ocr"] == "eng+pol"  # the OCR languages it had (the old default)


def test_an_install_from_before_with_a_stored_value_keeps_it(tmp_path):
    seed = OLD_INSTALL + r'''
with session_scope() as db:
    settings_store.set_setting(db, "install_language", "en")
    settings_store.set_setting(db, "ocr_langs", "eng+jpn")
'''
    out = run_fresh(tmp_path, READ, seed)
    assert out["current"] == "en" and out["stored"] == "en" and out["ocr"] == "eng+jpn"


def test_the_names_of_each_language():
    assert own_files.NAMES["pl"].own == "Moje" and own_files.NAMES["pl"].note == "Notatka.md"
    en = own_files.NAMES["en"]
    assert (en.own, en.note, en.images, en.files, en.chapters, en.lessons, en.root_chapter, en.shared_prefix) == \
        ("My notes", "Note.md", "Images", "Files", "Chapters", "Lessons", "(main)", "Series - ")
    # no name of one language is a name of the other (a moved library never mixes them up)
    pl = own_files.NAMES["pl"]
    assert not {en.own, en.note, en.images, en.files, en.chapters, en.lessons} & \
        {pl.own, pl.note, pl.images, pl.files, pl.chapters, pl.lessons}
    # no own name is a word of the library layout
    layout = {"Comics", "Manga", "Books", "Audiobooks", "Videos", "Magazines", "Artbooks", "Dump", "_Trash",
              "Variant covers"}
    assert not {n.own for n in own_files.NAMES.values()} & layout
    assert own_files.own_names() is own_files.NAMES["en"]  # the shared test database is an English install


def test_the_polish_fixture_switches_the_names(polish_install):
    assert own_files.own_names().own == "Moje" and book_tags.polish()


def test_the_scanner_skips_the_own_folders_of_both_languages(tmp_path):
    assert {"Moje", "My notes"} <= scanner.SKIP_DIRS
    root = Path(settings_store.get_config().library_dir) / "Zzlang Comics"
    make_cbz(root / "Example Hero" / "Example Hero 001 (2020).cbz")
    make_cbz(root / "Example Hero" / "Moje" / "Example Hero 001 (2020)" / "Pliki" / "scan.cbz")
    make_cbz(root / "Example Hero" / "My notes" / "Example Hero 001 (2020)" / "Files" / "scan.cbz")
    with session_scope() as db:
        lib = Library(name="Zzlang Comics", path=str(root), kind="comic")
        db.add(lib)
        db.flush()
        scanner.scan_library(db, lib)
        names = sorted(c.path for c in db.scalars(select(Comic).where(Comic.library_id == lib.id)))
        for c in db.scalars(select(Comic).where(Comic.library_id == lib.id)):
            db.delete(c)
        db.delete(lib)
    assert names == [str(root / "Example Hero" / "Example Hero 001 (2020).cbz")]
    from app import watcher

    assert not watcher._interesting(None, str(root / "Example Hero" / "Moje" / "x" / "Pliki" / "scan.cbz"))
    assert not watcher._interesting(None, str(root / "Example Hero" / "My notes" / "x" / "Files" / "scan.cbz"))


def test_tag_rules_follow_the_language(polish_install):
    assert "tags in Polish" in book_classify.system()
    assert book_tags.starter_tags()[:2] == ["Fantasy", "Fantastyka naukowa"]
    with session_scope() as db:
        assert isbn_lookup.subject_tags(db, ["Science Fiction", "Short stories"], vocab={}) == \
            ["Fantastyka naukowa", "Opowiadania"]
    tag = tag_cleanup.TagInfo(name="crime fiction", kind="tag", cv_id=None, comics=2, books=2)
    rule = tag_cleanup.rule_for(tag, {}, set(), tag_cleanup.Evidence.empty())
    assert rule == {"rule": "polish", "target": "Kryminał"}


def test_tag_rules_in_english():
    assert "tags in English" in book_classify.system() and "Science fiction" in book_tags.starter_tags()
    with session_scope() as db:
        assert isbn_lookup.subject_tags(db, ["Science Fiction", "kryminał"], vocab={}) == ["Science fiction", "Crime"]
    tag = tag_cleanup.TagInfo(name="crime fiction", kind="tag", cv_id=None, comics=2, books=2)
    assert tag_cleanup.rule_for(tag, {}, set(), tag_cleanup.Evidence.empty()) is None  # no Polish names


def test_the_ocr_default_follows_the_language(monkeypatch):
    assert settings_store.default_ocr_langs("en") == "eng"
    assert settings_store.default_ocr_langs("pl") == "eng+pol"
    assert settings_store._defaults()["ocr_langs"] == "eng"  # RC_OCR_LANGS empty, English install
    monkeypatch.setattr(settings_store.get_config(), "ocr_langs", "eng+jpn")
    assert settings_store._defaults()["ocr_langs"] == "eng+jpn"


def test_the_default_book_types_follow_the_language(polish_install):
    assert settings_store.default_book_types("en") == EN_TYPES
    assert settings_store.default_book_types("pl") == PL_TYPES
    assert EN_TYPES[0] == "Fiction" and PL_TYPES[0] == "Beletrystyka" and len(EN_TYPES) == len(PL_TYPES) == 12
    assert settings_store._defaults()["book_types"] == PL_TYPES  # the install's language: Polish here
    with session_scope() as db:  # other tests of the shared database may have stored a list: put aside
        row = db.get(Setting, "book_types")
        kept = row.value if row is not None else None
        if row is not None:
            db.delete(row)
    try:
        with session_scope() as db:
            assert book_types.type_list(db) == PL_TYPES
            settings_store.set_setting(db, "book_types", ["Mine", "IT"])
        with session_scope() as db:  # a stored list wins over the language's default
            assert book_types.type_list(db) == ["Mine", "IT"]
    finally:
        with session_scope() as db:
            db.query(Setting).filter(Setting.key == "book_types").delete()
            if kept is not None:
                db.add(Setting(key="book_types", value=kept))


def test_a_restored_backup_brings_its_own_language(tmp_path):
    # a backup of an install from before the setting (no value stored), restored into a fresh English install
    old = run_fresh(tmp_path / "old", r'''
from app.services import backup
from app.models import Setting
with session_scope() as db:
    db.query(Setting).filter(Setting.key == "install_language").delete()
    passes = [p for p in settings_store.get_setting(db, "_startup_passes_done") if p != "install_language_kept"]
    settings_store.set_setting(db, "_startup_passes_done", passes)
result["path"] = str(backup.create_backup("old"))
''', OLD_INSTALL)
    out = run_fresh(tmp_path / "new", FINISH + r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
body = finish_body(scan_now=False)
body["language"] = "en"
client.post("/api/setup/finish", json=body, headers=H)
from app import install_language
from app.services import backup, own_files
result["before"] = install_language.current()
backup.restore_backup(Path(OLD_BACKUP))
result["after"] = install_language.current()
result["own"] = own_files.own_names().own
'''.replace("OLD_BACKUP", repr(old["path"])))
    assert out["before"] == "en"
    assert out["after"] == "pl" and out["own"] == "Moje"  # at once, without a restart
