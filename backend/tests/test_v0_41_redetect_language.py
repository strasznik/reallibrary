"""0.41: Diagnostics "Languages detected by OCR" -> "Detect again": the ``detect_language`` job with
``{"force": true, "language": X}`` reads again only the comics whose language X came from OCR; a language set by
hand (locked), by ComicInfo, the file name or the sidecar of a hand edit is never touched. The new answer
replaces the old one in the database and in the sidecar (a rescan reads the sidecar first). Made-up names only."""

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.main import app
from app.models import Comic, User
from app.services import language, pages, sidecar
from app.services.library import lock
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


class Ctx:
    def update(self, **_kw): ...

    def fail_item(self, *a):
        raise AssertionError(a)


def _comics(db, libs, name: str, setups: dict) -> dict[str, int]:
    ids = {}
    for key, (lang, source, locked) in setups.items():
        comic = import_file(db, make_cbz(libs / "Comics" / name / f"{name} {key} 001.cbz"))
        comic.language, comic.language_source = lang, source
        if locked:
            lock(comic, "language")
        ids[key] = comic.id
    db.commit()
    return ids


def _run(monkeypatch, answer, params):
    seen = []
    monkeypatch.setattr(language, "from_page_images", lambda data: seen.append(1) or answer)
    monkeypatch.setattr(pages, "read_pages_direct", lambda comic, picks, width: [(b"x", ".jpg") for _ in picks])
    out = jobs.HANDLERS["detect_language"](Ctx(), params)
    return out, len(seen)


def test_detect_again_reads_only_ocr_rows_of_that_language(monkeypatch, libs):  # noqa: F811
    with session_scope() as db:
        ids = _comics(db, libs, "Redetect", {
            "ocr": ("ja", "ocr", False), "hand": ("ja", "manual", True), "info": ("ja", "comicinfo", False),
            "locked": ("ja", "ocr", True), "other": ("pl", "ocr", False), "unknown": (None, None, False),
        })
    out, reads = _run(monkeypatch, "en", {"force": True, "language": "ja"})
    assert reads == 1 and out.startswith("Detected 1 of 1")
    with session_scope() as db:
        got = {k: (db.get(Comic, i).language, db.get(Comic, i).language_source) for k, i in ids.items()}
        path = db.get(Comic, ids["ocr"]).path
    assert got == {"ocr": ("en", "ocr"), "hand": ("ja", "manual"), "info": ("ja", "comicinfo"),
                   "locked": ("ja", "ocr"), "other": ("pl", "ocr"), "unknown": (None, None)}
    side = sidecar.read(sidecar.sidecar_path(path))
    assert side and side["language"] == "en" and side["language_source"] == "ocr"


def test_unsure_answer_gives_the_default_or_unknown(monkeypatch, libs):  # noqa: F811
    with session_scope() as db:
        a = _comics(db, libs, "Redetectdef", {"a": ("ja", "ocr", False)})["a"]
    _run(monkeypatch, None, {"force": True, "language": "ja"})
    with session_scope() as db:
        assert (db.get(Comic, a).language, db.get(Comic, a).language_source) == ("en", "default")
        c = db.get(Comic, a)
        c.language, c.language_source = "ja", "ocr"
        settings_store.set_setting(db, "default_language", "")
        path = c.path
    try:
        _run(monkeypatch, None, {"force": True, "language": "ja"})
        with session_scope() as db:
            assert (db.get(Comic, a).language, db.get(Comic, a).language_source) == (None, None)
        side = sidecar.read(sidecar.sidecar_path(path))
        assert side is not None and not side.get("language")  # a rescan does not bring "ja" back
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "default_language", "en")


def test_ids_with_force_still_need_an_ocr_language(monkeypatch, libs):  # noqa: F811
    # a requeue keeps the params: a comic set by hand meanwhile is not read again
    with session_scope() as db:
        ids = _comics(db, libs, "Redetectids", {"ocr": ("ja", "ocr", False), "hand": ("ja", "manual", True)})
    _out, reads = _run(monkeypatch, "pl", {"force": True, "language": "ja", "comic_ids": list(ids.values())})
    assert reads == 1
    with session_scope() as db:
        assert db.get(Comic, ids["ocr"]).language == "pl" and db.get(Comic, ids["hand"]).language == "ja"


def test_force_without_a_language_does_nothing(monkeypatch, libs):  # noqa: F811
    out, reads = _run(monkeypatch, "en", {"force": True})
    assert reads == 0 and out == "No language to detect again"


def _admin() -> TestClient:
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "lang41")) is None:
            db.add(User(username="lang41", password_hash=hash_password("lang41-pass-1"), is_admin=True))
    client = TestClient(app)
    client.__enter__()
    assert client.post("/api/auth/login", json={"username": "lang41", "password": "lang41-pass-1"}, headers=H).status_code == 200
    return client


def test_diagnostics_counts_and_queues(monkeypatch, libs):  # noqa: F811
    with session_scope() as db:
        _comics(db, libs, "Redetectapi", {"a": ("ja", "ocr", False), "b": ("ja", "ocr", False), "c": ("ja", "manual", True),
                                          "d": ("ja", "ocr", True), "e": ("en", "comicinfo", False)})
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or 41)
    client = _admin()
    try:
        data = client.get("/api/admin/detected-languages").json()
        counts = {r["language"]: r["count"] for r in data["items"]}
        with session_scope() as db:
            expected = sum(1 for c in db.scalars(select(Comic).where(Comic.language == "ja", Comic.language_source == "ocr",
                                                                     Comic.missing.is_(False)))
                           if "language" not in json.loads(c.locked_fields_json or "[]"))
        assert counts.get("ja") == expected >= 2
        res = client.post("/api/admin/detected-languages/redetect", json={"language": "jpn"}, headers=H)
        assert res.status_code == 200 and res.json() == {"job_id": 41}
        assert queued == [("detect_language", {"force": True, "language": "ja"})]
        assert client.post("/api/admin/detected-languages/redetect", json={"language": "??"}, headers=H).status_code == 400
    finally:
        client.__exit__(None, None, None)
