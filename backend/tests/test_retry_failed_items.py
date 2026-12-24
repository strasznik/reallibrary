"""Every kind of job that records failed items does them again at "Retry failed items". Either the retry names them (and the job
does what is named even when it is marked as done), or they stay "to do" and the same job finds them. Made-up names."""

import ast
import importlib
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job
from app.services import fulltext, retry, unzip
from app.services.books import BookError
from tests.test_ai_providers import Ctx
from tests.test_disk_drops_out import _run, waiting  # noqa: F401 (fixture)
from tests.test_epub_creator_roles import _epub
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_31_unzip import _cbz_bytes, _scan, _zip, run  # noqa: F401 (fixture)

APP = Path(retry.__file__).resolve().parents[1]
# kinds with a branch of their own in ``retry.preflight``
OWN_BRANCH = {"dump_apply", "convert_cbz", "article_import", "trash_comics", "back_to_dump", "apply_proposals",
              "trash_duplicates", "video_subtitles", "video_youtube_subs", "refresh_comic", "move_thumbs"}
# they share a module with a kind that records failed items, and record none themselves
NONE_FAIL = {"article_fetch", "book_titles_pass", "corrections_scan", "duplicates"}


def _failing_kinds() -> dict[str, str]:
    """job type -> the source of its handler, of the helpers and of the service modules it hands its context to, for
    the kinds that record failed items."""
    src = (APP / "jobs.py").read_text()
    functions = {f.name: ast.get_source_segment(src, f) for f in ast.parse(src).body if isinstance(f, ast.FunctionDef)}
    out = {}
    for job_type, handler in jobs.HANDLERS.items():
        text = functions.get(handler.__name__, "")
        for name in re.findall(r"\b(_\w+)\(ctx\b", text):
            text += functions.get(name, "")
        modules = {m.strip().split(" ")[0]: m.strip().split(" ")[-1]
                   for line in re.findall(r"from \.services import (.+)", text) for m in line.split(",")}
        handed = [m for m, alias in modules.items() if re.search(rf"\b{alias}\.\w+\([^)]*(\([^)]*\)[^)]*)*\bctx\b", text)]
        handed += [m for m, names in re.findall(r"from \.services\.(\w+) import (.+)", text)
                   if any(re.search(rf"\b{n.strip(" ()")}\([^)]*(\([^)]*\)[^)]*)*\bctx\b", text) for n in names.split(","))]
        text += "".join((APP / "services" / f"{m}.py").read_text() for m in handed)
        if "fail_item(" in text:
            out[job_type] = text
    return out


def test_every_kind_with_failed_items_says_how_they_are_retried():
    kinds = set(_failing_kinds())
    assert {"isbn_read", "content_hashes", "fulltext_index", "author_bio", "dump_apply"} <= kinds  # the walk works
    known = retry.NAMES_COMICS | set(retry.NAMES_OTHERS) | retry.KEEPS_TO_DO | OWN_BRANCH | NONE_FAIL
    assert sorted(kinds - known) == []
    assert not (retry.NAMES_COMICS | set(retry.NAMES_OTHERS)) & retry.KEEPS_TO_DO


def test_a_kind_that_names_its_items_reads_the_name():
    kinds = _failing_kinds()
    for job_type in retry.NAMES_COMICS:
        assert re.search(r"params(\.get\(|\[)\"comic_ids\"", kinds[job_type]), job_type
    for job_type, param in retry.NAMES_OTHERS.items():
        assert f'"{param}"' in kinds[job_type], job_type


READ_WITH = {  # job -> what reads the file, as the handler finds it
    "isbn_read": "app.services.isbn.read_file", "issn_read": "app.services.issn.read_file",
    "content_hashes": "app.services.hashes.backfill", "page_sizes": "app.services.pages.read_page_size_or_error",
    "page_previews": "app.services.previews.build", "detect_language": "app.services.pages.read_pages_direct",
    "collected": "app.services.collected.find_in_file", "book_quality": "app.services.book_versions.measure_one"}


@pytest.mark.parametrize("job", READ_WITH)
def test_a_retry_reads_the_failed_files_again(waiting, monkeypatch, job):  # noqa: F811
    """The reader fails once for every file (a share answering with errors), the job marks them; the retry reads them."""
    from app.services.archive import ArchiveError

    _shelf, ids, _still = waiting(job)
    error = ArchiveError("Corrupt archive")

    def broken(*_a, **_kw):
        if job == "page_sizes":
            return (0, 0), error
        raise error

    with monkeypatch.context() as m:
        m.setattr(READ_WITH[job], broken)
        row, failed = _run(job, ids)
    assert sorted(f["id"] for f in failed) == sorted(ids)
    with session_scope() as db:
        check = retry.preflight(db, db.get(Job, row.id), only_failed=True)
    assert check["retryable"] and check["items"] == 3 and sorted(check["params"]["comic_ids"]) == sorted(ids)
    read = []
    module, _, name = READ_WITH[job].rpartition(".")
    real = getattr(importlib.import_module(module), name)
    monkeypatch.setattr(READ_WITH[job], lambda *a, **kw: read.append(1) or real(*a, **kw))
    job_id = jobs.enqueue(job, check["params"], dedupe=False, retry_of=row.id, by_owner=True)
    jobs._run(job_id)
    with session_scope() as db:
        again = db.get(Job, job_id)
        assert again.status == "done" and not json.loads(again.result_json or "{}").get("failed") and len(read) == 3


def test_a_job_whose_items_stay_to_do_runs_as_it_was():
    with session_scope() as db:
        job = Job(type="book_classify", status="done", params_json="{}", result_json=json.dumps(
            {"failed": [{"id": 1, "error": "The answer was no JSON"}]}))
        db.add(job)
        db.flush()
        check = retry.preflight(db, job, only_failed=True)
        assert check["retryable"] and check["items"] is None and check["params"] == {}
        db.rollback()


def test_a_zip_that_failed_is_unpacked_by_the_retry(libs, run, monkeypatch):  # noqa: F811
    path = _zip(libs / "Dump" / "Again.zip", {"Again 001.cbz": _cbz_bytes("again")})
    comic_id = _scan(path)
    with monkeypatch.context() as m:
        m.setattr(unzip, "extract", lambda *_a: (_ for _ in ()).throw(OSError("No space left on device")))
        run()
    assert path.exists()
    run(comic_ids=[comic_id])  # a scheduled run leaves it alone
    assert path.exists()
    run(comic_ids=[comic_id], again=True)
    assert not path.exists() and (libs / "Dump" / "Again" / "Again 001.cbz").is_file()


def test_a_book_the_text_index_failed_on_is_read_by_the_retry(shelf, monkeypatch):  # noqa: F811
    s = shelf("Retry text", kind="book", files=0)
    s.root.mkdir(exist_ok=True)
    _epub(s.root / "Slow Tide.epub", "<dc:creator>Ada Zorn</dc:creator>")
    s.scan()
    with session_scope() as db:
        book_id = db.scalar(select(Comic.id).where(Comic.library_id == s.id))
    ctx = Ctx()
    with monkeypatch.context() as m:
        m.setattr(fulltext, "index_one", lambda _t: (_ for _ in ()).throw(BookError("Cannot open EPUB")))
        fulltext.run(ctx, {"comic_ids": [book_id]})
    assert [i for i, _e in ctx.failed] == [book_id]
    read, real = [], fulltext.index_one
    monkeypatch.setattr(fulltext, "index_one", lambda target: read.append(target.comic_id) or real(target))
    fulltext.run(Ctx(), {})
    assert book_id not in read  # marked: no automatic pass reads it
    read.clear()
    fulltext.run(Ctx(), {"comic_ids": [book_id]})
    assert read == [book_id]
    with session_scope() as db:
        assert db.get(Comic, book_id).read_stamp is None  # and it is not listed as unreadable any more
