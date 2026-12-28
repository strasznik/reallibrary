"""Safe retries of failed / interrupted jobs.

Before a job runs again, its preconditions are checked against the *current*
state (files may have moved, items may have been applied meanwhile). Items that
no longer qualify are skipped with a reason; the retry runs only the rest.
The same check runs twice: when the UI asks ("retry-check") and right before
the retry is queued, so nothing changes between the dialog and the click.
"""

import json
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import Comic, Job, OrganizeItem, Proposal

AGAIN = "again"  # param of a retry of failed items: the named ones are done even when they are marked as done
# the failed items are comics, and the job does only those its ``comic_ids`` names
NAMES_COMICS = frozenset({
    "write_comicinfo", "collected", "detect_language", "metadata", "fill_descriptions", "page_previews",
    "content_hashes", "coverage_recalc", "coverage_recalc_ai", "isbn_read", "issn_read", "isbn_lookup",
    "contents_reread", "cover_sizes", "page_sizes", "book_quality", "book_pages", "pdf_recount", "dump_unzip",
    "dump_analyze", "dump_kind_check", "read_retry", "fulltext_index", "fill_creators", "ai_fill", "book_titles_ai"})
# param that names the items of a job whose failed items are something else
NAMES_OTHERS = {"audiobook_covers": "audiobook_ids", "video_category_ai": "course_ids", "corrections_apply": "ids",
                "corrections_undo": "ids"}
# a failed item stays "to do" there: the same job again does everything that still waits, these included
KEEPS_TO_DO = frozenset({
    "author_bio", "book_classify", "cv_pending_fill", "dump_book_types", "dump_publishers", "dump_repropose",
    "fill_after_ban", "podcast_extract", "series_describe", "dump_run_check", "series_run_check",
    "series_run_check_owner", "story_dates_ai", "tag_cleanup", "tag_cleanup_apply", "tag_universe_cleanup",
    "tag_universe_undo"})

RETRYABLE_STATUSES = ("failed", "interrupted", "done", "stopped")  # 0.90: "stopped" is like "done"


def _failed_ids(job: Job) -> list[int]:
    result = json.loads(job.result_json or "{}")
    return [f["id"] for f in result.get("failed", []) if isinstance(f, dict) and "id" in f]


def _check_comics(db: Session, ids: list[int]) -> tuple[list[int], list[dict]]:
    ok, skipped = [], []
    for cid in ids:
        comic = db.get(Comic, cid)
        if comic is None:
            skipped.append({"id": cid, "reason": "The comic no longer exists"})
        elif comic.missing or not Path(comic.path).exists():
            skipped.append({"id": cid, "reason": f"The file is missing: {comic.path}"})
        else:
            ok.append(cid)
    return ok, skipped


RETRY_KEEPS_DONE = "Lessons that got their subtitles after the interrupted run started are not done again"


def _subtitled_since(db: Session, course, since, sources: tuple[str, ...]) -> set[str]:
    """0.90: the course's lessons (rel_paths) with a subtitle file of ``sources`` the app wrote at or after ``since``."""
    from sqlalchemy import select

    from ..models import VideoSubtitleFile

    fresh = set(db.scalars(select(VideoSubtitleFile.rel_path).where(
        VideoSubtitleFile.course_id == course.id, VideoSubtitleFile.created_at >= since,
        VideoSubtitleFile.source.in_(sources))))
    out = set()
    for x in course.lessons:
        try:
            subs = json.loads(x.subtitles_json or "[]")
        except ValueError:
            continue
        if any(isinstance(s, dict) and s.get("rel_path") in fresh for s in subs):
            out.add(x.rel_path)
    return out


def preflight(db: Session, job: Job, only_failed: bool = False) -> dict:
    params = json.loads(job.params_json or "{}")
    for key in ("rest_ids", "failed_before", "done_before"):  # a paused job's bookkeeping (0.45, 0.46)
        params.pop(key, None)
    failed = _failed_ids(job)
    use_failed = only_failed and bool(failed)
    out: dict = {"job_id": job.id, "type": job.type, "params": dict(params), "skipped": [], "warnings": [],
                 "items": None, "retryable": True}
    if job.status not in RETRYABLE_STATUSES:
        return out | {"retryable": False, "warnings": ["This job is still queued or running"]}
    if job.status in ("done", "stopped") and not failed:  # 0.90: a stopped job's rest waits for the next run
        return out | {"retryable": False, "warnings": ["The job finished without errors"]}

    if job.type == "dump_apply":
        ids = failed if use_failed else params.get("item_ids", [])
        ok = []
        for item_id in ids:
            item = db.get(OrganizeItem, item_id)
            comic = db.get(Comic, item.comic_id) if item else None
            if item is None or comic is None:
                out["skipped"].append({"id": item_id, "reason": "The Dump entry no longer exists"})
            elif item.status == "applied" or not comic.library.is_dump:
                out["skipped"].append({"id": item_id, "reason": "Already moved to the library"})
            elif comic.trashed or comic.missing or item.status == "trashed":  # never pulled out of the trash
                out["skipped"].append({"id": item_id, "reason": "The file is in the trash or gone"})
            elif item.status == "queued":  # accepted again meanwhile: another job moves it
                out["skipped"].append({"id": item_id, "reason": "Already being moved to the library"})
            elif not Path(comic.path).exists():
                out["skipped"].append({"id": item_id, "reason": f"The file is gone from Dump: {comic.path}"})
            elif not item.dest_path:
                out["skipped"].append({"id": item_id, "reason": "No target library chosen"})
            else:
                ok.append(item_id)
        out["params"]["item_ids"] = ok
        out["params"]["write_comicinfo_items"] = [i for i in params.get("write_comicinfo_items", []) if i in ok]
        if "allow_duplicates" in params:
            out["params"]["allow_duplicates"] = [i for i in params["allow_duplicates"] if i in ok]
        out["items"] = len(ok)
    elif job.type == "convert_cbz":
        from .comicinfo_writer import CONVERTIBLE, is_comic_archive

        ok, skipped = _check_comics(db, failed if use_failed else params.get("comic_ids", []))
        not_archives = [cid for cid in ok if not is_comic_archive(db.get(Comic, cid))]
        still = [cid for cid in ok if db.get(Comic, cid).file_ext in CONVERTIBLE and cid not in not_archives]
        out["skipped"] += skipped + [{"id": cid, "reason": "Not a comic archive" if cid in not_archives
                                      else "Already converted"} for cid in ok if cid not in still]
        out["params"]["comic_ids"] = still
        out["items"] = len(still)
    elif job.type in NAMES_COMICS and (use_failed or params.get("comic_ids")):
        ok, skipped = _check_comics(db, failed if use_failed else params["comic_ids"])
        out["params"]["comic_ids"] = ok
        if use_failed:
            out["params"][AGAIN] = True
            out["params"].pop("all", None)  # read_retry: not every unreadable file
        out["skipped"] += skipped
        out["items"] = len(ok)
        if job.type == "write_comicinfo":
            out["warnings"].append("Archives are rewritten again only where the metadata differs")
    elif job.type == "article_import":
        # files dropped into the Articles inbox: only those still there (an imported one has moved into its article)
        ok = []
        for p in params.get("paths") or []:
            if Path(p).is_file():
                ok.append(p)
            else:
                out["skipped"].append({"id": p, "reason": "No longer in the inbox (saved or taken away)"})
        out["params"]["paths"] = ok
        out["items"] = len(ok)
    elif job.type == "article_fetch" and params.get("incoming"):
        # the page the browser sent is kept after a save that failed; the address alone gives another page
        from .articles import PAGE_NOT_KEPT, incoming_page

        if (page := incoming_page(params["incoming"])) is None or not page.is_file():
            out["skipped"].append({"id": 0, "reason": PAGE_NOT_KEPT})
            out["items"] = 0
    elif job.type == "trash_comics":
        # 0.45: never trash again what is in the trash or what changed since the job started (a comic restored
        # from the trash meanwhile is "changed": the user brought it back)
        since = job.started_at or job.created_at
        ok = []
        for cid in failed if use_failed else params.get("comic_ids") or []:
            comic = db.get(Comic, cid)
            if comic is None:
                out["skipped"].append({"id": cid, "reason": "The comic no longer exists"})
            elif comic.trashed:
                out["skipped"].append({"id": cid, "reason": "Already in the trash"})
            elif comic.missing or not Path(comic.path).exists():
                out["skipped"].append({"id": cid, "reason": f"The file is missing: {comic.path}"})
            elif since is not None and comic.updated_at is not None and comic.updated_at > since \
                    and cid not in failed:
                out["skipped"].append({"id": cid, "reason": "Restored or changed since the job ran"})
            else:
                ok.append(cid)
        out["params"]["comic_ids"] = ok
        out["items"] = len(ok)
    elif job.type == "back_to_dump":
        # only what is still in its library and may go (services/back_to_dump.refusal, checked again by the job)
        from .back_to_dump import refusal

        ok = []
        for cid in failed if use_failed else params.get("comic_ids") or []:
            why = refusal(db, db.get(Comic, cid), job_id=job.id)
            if why is not None:
                out["skipped"].append({"id": cid, "reason": why[1]})
            else:
                ok.append(cid)
        out["params"]["comic_ids"] = ok
        out["items"] = len(ok)
    elif job.type == "apply_proposals":
        ok = []
        for pid in failed if use_failed else params.get("ids", []):
            row = db.get(Proposal, pid)
            if row is None:
                out["skipped"].append({"id": pid, "reason": "The proposal no longer exists"})
            elif row.status != "pending":
                out["skipped"].append({"id": pid, "reason": "Already applied or rejected"})
            else:
                comic_ok, comic_skipped = _check_comics(db, [row.comic_id])
                if comic_ok:
                    ok.append(pid)
                else:
                    out["skipped"].append({"id": pid, "reason": comic_skipped[0]["reason"]})
        out["params"]["ids"] = ok
        out["items"] = len(ok)
    elif job.type in NAMES_OTHERS and use_failed:
        out["params"][NAMES_OTHERS[job.type]] = failed  # the job checks each one again
        out["items"] = len(failed)
    elif job.type == "trash_duplicates":
        groups, n = [], 0
        for g in params.get("groups") or []:
            ok, skipped = _check_comics(db, [i for i in g.get("comic_ids") or []
                                             if not use_failed or i in failed])
            out["skipped"] += skipped  # already in the trash (missing) or gone
            if ok:
                groups.append({"group_id": g.get("group_id"), "comic_ids": ok,
                               "allow_remove_all": g.get("allow_remove_all") is True})  # the user's choice (0.34)
                n += len(ok)
        out["params"]["groups"] = groups
        out["items"] = n
        out["warnings"].append("Each file is checked again: protected files and a group's last copy stay")
    elif job.type == "metadata":
        out["params"]["include_errors"] = True  # also retry comics that failed last time
    elif job.type == "refresh_comic":
        ok, skipped = _check_comics(db, [params.get("comic_id")])
        out["skipped"] += skipped
        out["items"] = len(ok)
    elif job.type in ("move_thumbs", "move_reader_cache"):
        folder = Path(params.get("folder", ""))
        if not folder.is_dir():
            out["skipped"].append({"id": 0, "reason": f"The target folder is not available: {folder}"})
            out["items"] = 0
        else:
            out["warnings"].append("Files already in the new folder are skipped")
    elif job.type in ("library_move", "library_move_scan"):  # services/library_move.py: driven by its rows
        out["warnings"].append("The move continues where it stopped: files already verified are not copied again")
    elif job.type == "disk_cleanup":  # not resumed on its own (it deletes files): the folders are scanned again
        out["warnings"].append("The folders are scanned again; only what is still junk or a leftover goes")
    elif job.type == "trash_purge":
        out["warnings"].append("Only trash items past the retention period are deleted, checked again now")
    elif job.type in ("video_subtitles", "video_youtube_subs"):  # subtitles from Whisper / YouTube
        from ..models import VideoCourse

        course = db.get(VideoCourse, params.get("course_id"))
        if course is None or course.trashed or course.missing:
            out["skipped"].append({"id": params.get("course_id") or 0,
                                   "reason": "The course is in the trash or missing from disk"})
            out["items"] = 0
        else:
            rels = {x.rel_path for x in course.lessons}
            wanted = failed if use_failed else params.get("lessons")
            if params.get("overwrite") and job.started_at is not None:
                # 0.90: "overwrite" redoes lessons that have subtitles: the lessons the crashed run finished (a file
                # the app wrote after it started) are not done again
                done = _subtitled_since(db, course, job.started_at,
                                        ("youtube", "youtube_auto", "youtube_translated")
                                        if job.type == "video_youtube_subs" else ("whisper", "embedded"))
                if done:
                    keep = [x.rel_path for x in course.lessons if x.rel_path not in done]
                    wanted = [r for r in (wanted if wanted is not None else keep) if r not in done]
                    out["warnings"].append(RETRY_KEEPS_DONE)
            if wanted is not None:
                out["params"]["lessons"] = [r for r in wanted if r in rels]
                out["items"] = len(out["params"]["lessons"])
            else:
                out["items"] = len(rels)
            out["warnings"].append("Lessons that have subtitles by now are skipped; your own subtitle files are never "
                                   "overwritten")
    elif job.type == "restore":
        from .backup import resolve

        try:
            resolve(params.get("name", ""))
            out["warnings"].append("The current database will be replaced by the backup (a safety backup is made first)")
        except (ValueError, FileNotFoundError):
            out["skipped"].append({"id": 0, "reason": "The backup file no longer exists"})
            out["items"] = 0
    if out["items"] == 0:
        out["retryable"] = False
        out["warnings"].append("Nothing left to retry")
    return out
