"""0.46: server texts shown in the UI have Polish entries and say
where things are; the comic page's trash says when the series went with the comic; Diagnostics sends the numbers of
its checks so the page words them in Polish."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import comicvine, cv_pending, fill_after_ban, health
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

PL = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "locales" / "pl.ts").read_text()


def test_server_texts_have_polish_entries_and_name_the_right_place():
    for text in ("book_source: filename_ai or filename", "send_cover: true or false is required",
                 comicvine.AUTO_OFF_MESSAGE, fill_after_ban.REASONS[fill_after_ban.NO_WEB],
                 *[cv_pending.REASONS[k] for k in (cv_pending.OFF, cv_pending.PAUSED, cv_pending.NO_AI)],
                 "Admin → System → Backups → Back up now", "Use “Scan for changes”", "Admin → Metadata and AI"):
        assert f'"{text}":' in PL, text
    # the global switch sits in Settings -> "Where the data comes from", never in the ComicVine section
    assert "Where the data comes from" in comicvine.AUTO_OFF_MESSAGE
    assert "->" not in fill_after_ban.REASONS[fill_after_ban.NO_WEB]  # arrows like every other path
    assert '"metadata_source: only the books\' source' not in PL  # a text nothing sends any more


def test_trashing_the_last_comic_of_a_series_says_the_series_is_gone(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        made = []
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / "Lastone Saga" / f"Lastone Saga {n:03d} (2011).cbz"))
            c.series_name, c.format, c.number, c.number_value, c.year = "Lastone Saga", "issue", str(n), float(n), 2011
            assign_series(db, c, lib)
            db.flush()
            made.append(c.id)
        sid = db.get(Comic, made[0]).series_id
        db.commit()
    admin = _client(app, "lastone-admin", admin=True)
    try:
        first = admin.post(f"/api/comics/{made[0]}/trash", headers=H)
        assert first.status_code == 200, first.text
        assert first.json()["series_gone"] is False  # another comic keeps it
        last = admin.post(f"/api/comics/{made[1]}/trash", headers=H)
        assert last.status_code == 200 and last.json()["series_gone"] is True
        with session_scope() as db:
            assert db.get(Series, sid) is None
    finally:
        admin.__exit__(None, None, None)


def test_diagnostics_sends_the_numbers_of_the_jobs_check(libs):  # noqa: F811
    with session_scope() as db:
        row = next(c for c in health.run_checks(db) if c["key"] == "jobs")
    assert isinstance(row["stuck"], int) and isinstance(row["failed"], int)
