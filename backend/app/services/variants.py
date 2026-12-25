"""Series extras (0.29): Specials and variant covers dropped onto a series page.

Where the files go (decided with the folder template in mind):
* a **special** (annual, one-shot, holiday special, #0, #1/2) is a comic archive of the series: it goes into the
  series folder itself, next to the regular issues, under its own name. A "Specials" subfolder would not survive:
  "Tidy up folders" puts every comic of a series where the folder template says (``{publisher}/{series}``), so it
  would move them back out. What makes it a special is the marker ``Comic.special`` (also in its sidecar): the
  series page lists it apart, and the issue numbering (gaps, coverage, runs, "next", same-issue duplicates)
  leaves it out. The comic stays in the series the user dropped it on (``library.assign_series``).
* a **variant cover** is an image (JPEG, PNG, WebP, AVIF): it goes into ``<series folder>/Variant covers/``, a
  folder the scanner and the watcher never enter (``scanner.SKIP_DIRS``), with a row in ``variant_covers``
  (series, optional comic, path, label, size). It moves with its series (``follow``: tidy-up, publisher merge,
  library moves), goes to the trash and back (``trash_variant`` / ``restore_variant``), and its thumbnail lives in
  the thumbnails folder (``variants/``), which moves with the other thumbnails.

Series of comic and manga libraries only: Books and Artbooks have no issue numbering and no variant covers.
Nothing here ever overwrites a file: names are claimed atomically (``upload_guard.publish_upload``,
``safe_move.move_file``), a taken name gets " (n)".
"""

from __future__ import annotations

import json
import os
import logging
import shutil
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..config import get_config
from ..models import (FMT_ANNUAL, FMT_ISSUE, FMT_MANGA, FMT_OMNIBUS, FMT_TPB, KIND_COMIC, KIND_MANGA, VOLUME_FORMATS,
                     Comic, Library, Series, TrashItem, VariantCover, utcnow)
from . import images, safe_move

log = logging.getLogger(__name__)

VARIANT_FOLDER = "Variant covers"
VARIANT_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".avif"}
SPECIAL_EXTS = {".cbz", ".cbr", ".cb7", ".pdf"}
EXTRAS_KINDS = (KIND_COMIC, KIND_MANGA)
THUMB_WIDTH = 480

NOT_FOR_KIND = "Specials and variant covers belong to series of comic and manga libraries"
NOT_AN_IMAGE = "A variant cover is an image: JPEG, PNG, WebP or AVIF"
NOT_A_COMIC = "A special is a comic archive: CBZ, CBR, CB7 or PDF"


def allowed(series: Series | None) -> bool:
    return series is not None and series.library is not None and not series.library.is_dump \
        and series.library.kind in EXTRAS_KINDS


LIVE = (Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None))


def _live_comics(db: Session, series: Series) -> list[Comic]:
    return list(db.scalars(select(Comic).where(Comic.series_id == series.id, *LIVE)))


def _most(folders: Counter) -> Path:
    """The folder with most of the comics (ties: the shortest path)."""
    return max(folders, key=lambda f: (folders[f], -len(str(f))))


def series_folder(db: Session, series: Series) -> Path:
    """The folder that holds the series: where most of its comics are (ties: the shortest path), else the
    folder template's place for it."""
    folders = Counter(Path(c.path).parent for c in _live_comics(db, series))
    if folders:
        return _most(folders)
    from .reorganize import _folder_parts

    template = settings_store.get_setting(db, "folder_template") or "{publisher}/{series}"
    stand_in = SimpleNamespace(series=series, series_name=series.name, file_name=series.name,
                               publisher_name=series.publisher.name if series.publisher else None,
                               year=series.year, title=None)
    return Path(series.library.path, *_folder_parts(db, stand_in, template))


def variant_folder(db: Session, series: Series) -> Path:
    """``<series folder>/Variant covers``; for a series of an in-place library the data folder's
    ``extras/series-<id>/Variant covers`` (the app adds nothing to such a library's folders; specials and other
    comics are not added there at all)."""
    if series.library is not None and series.library.in_place:
        return get_config().data_dir / "extras" / f"series-{series.id}" / VARIANT_FOLDER
    return series_folder(db, series) / VARIANT_FOLDER


# --- thumbnails ------------------------------------------------------------------------------------------------

def _thumbs_dir() -> Path:
    from .pages import _cache_root

    return _cache_root("variants")


def thumb_path(v: VariantCover) -> Path:
    return _thumbs_dir() / f"{v.id}_{int(v.file_mtime)}.webp"


def drop_thumbs(variant_id: int) -> None:
    for old in _thumbs_dir().glob(f"{variant_id}_*.webp"):
        old.unlink(missing_ok=True)


def store_thumb(v: VariantCover, data: bytes) -> bytes:
    thumb = images.thumbnail(data, THUMB_WIDTH, quality=82)
    drop_thumbs(v.id)
    thumb_path(v).write_bytes(thumb)
    return thumb


def thumb_bytes(v: VariantCover) -> bytes:
    """The stored thumbnail; built once from the image when missing (never while the thumbnails disk is away)."""
    path = thumb_path(v)
    if path.exists():
        return path.read_bytes()
    if get_config().thumbs_fallback:
        raise FileNotFoundError("The thumbnails disk is not available")
    data = Path(v.path).read_bytes()
    iostats.record("variant_read")
    return store_thumb(v, data)


# --- payloads --------------------------------------------------------------------------------------------------

def variant_dict(v: VariantCover, comics: dict[int, Comic] | None = None) -> dict:
    comic = (comics or {}).get(v.comic_id) if v.comic_id else None
    return {
        "id": v.id, "series_id": v.series_id, "comic_id": v.comic_id, "file_name": v.file_name, "label": v.label,
        "file_size": v.file_size, "width": v.width, "height": v.height,
        "added_at": v.added_at.isoformat() + "Z" if v.added_at else None,
        "comic_label": (f"#{comic.number}" if comic.number else (comic.title or comic.file_name)) if comic else None,
        "thumb_url": f"/api/variants/{v.id}/thumb?v={int(v.file_mtime)}",
        "image_url": f"/api/variants/{v.id}/image?v={int(v.file_mtime)}",
    }


def of_series(db: Session, series_id: int) -> list[VariantCover]:
    return list(db.scalars(select(VariantCover).where(VariantCover.series_id == series_id,
                                                      VariantCover.trashed.is_(False))
                           .order_by(VariantCover.added_at, VariantCover.id)))


def of_comic(db: Session, comic_id: int) -> list[VariantCover]:
    return list(db.scalars(select(VariantCover).where(VariantCover.comic_id == comic_id,
                                                      VariantCover.trashed.is_(False))
                           .order_by(VariantCover.added_at, VariantCover.id)))


# --- adding ----------------------------------------------------------------------------------------------------

def check_comic(db: Session, series: Series, comic_id: int | None) -> Comic | None:
    if not comic_id:
        return None
    comic = db.get(Comic, comic_id)
    if comic is None or comic.series_id != series.id or comic.trashed:
        raise ValueError("That comic is not in this series")
    return comic


def add_variant(db: Session, series: Series, part: Path, name: str, *, comic_id: int | None = None,
                label: str | None = None) -> VariantCover:
    """Publishes an uploaded image (``part``, written in the variant folder) under its own name (" (n)" when
    taken) and records it. Commits; a failed commit removes nothing of the user's (the file stays, logged)."""
    from .books import file_ext, file_stem
    from .upload_guard import publish_upload

    ext = file_ext(name)
    if ext not in VARIANT_EXTS:
        raise ValueError(NOT_AN_IMAGE)
    comic = check_comic(db, series, comic_id)
    data = part.read_bytes()
    try:
        width, height = images.open_image(data).size
    except Exception as exc:  # noqa: BLE001 - not an image the app can show
        raise ValueError(f"{NOT_AN_IMAGE} ({exc})") from None
    target = publish_upload(part, part.parent, file_stem(name), ext, db)
    st = target.stat()
    v = VariantCover(series_id=series.id, comic_id=comic.id if comic else None, path=str(target),
                     file_name=target.name, label=(label or "").strip()[:200] or None, file_size=st.st_size,
                     file_mtime=st.st_mtime, width=width, height=height, added_at=utcnow())
    db.add(v)
    try:
        db.commit()
    except BaseException:
        db.rollback()
        log.error("Variant cover %s saved but not recorded; the file stays there", target)
        raise
    audit.record("upload variant cover", comic.id if comic else None, target.name, None, target,
                 series=series.id, variant=v.id)
    try:
        store_thumb(v, data)
    except Exception as exc:  # noqa: BLE001 - the thumbnail is built again when asked for
        log.warning("Variant cover %s: no thumbnail yet: %s", target, exc)
    return v


# --- 0.48: how a dropped comic joins the series -----------------------------------------------

# the formats the drop dialog offers per library kind, the usual one first ("Special" is offered on top of them)
DROP_FORMATS = {KIND_COMIC: (FMT_ISSUE, FMT_ANNUAL, FMT_TPB, FMT_OMNIBUS), KIND_MANGA: (FMT_MANGA, FMT_ISSUE, FMT_TPB, FMT_OMNIBUS)}
NOT_A_DROP_FORMAT = "Choose Issue, Annual, TPB, Omnibus or Special (Manga volume in a manga library)"
NUMBER_TOO_LONG = "The number is too long (at most 20 characters)"


def drop_choices(library: Library) -> tuple[str, ...]:
    return DROP_FORMATS.get(library.kind, ())


def drop_guess(name: str, library: Library, series_name: str | None = None) -> dict:
    """The drop dialog's defaults for one file, from its name only (``parse_filename``): "Omnibus" -> omnibus,
    "vXX" / "Vol." / "TPB" -> TPB (a manga volume in Manga), "Annual" -> annual (1.7: a format of its own, no
    special), "#NNN" -> issue; special only when the name says one-shot, special, #0, #1/2 (``special_hint``)."""
    from .filename_parser import parse_filename, special_hint

    parsed = parse_filename(name)
    choices = drop_choices(library)
    volume = FMT_MANGA if library.kind == KIND_MANGA else FMT_TPB
    if parsed.format_hint == "omnibus":
        fmt = FMT_OMNIBUS
    elif parsed.format_hint == "tpb" or parsed.number_kind == "vol":
        fmt = volume
    elif parsed.format_hint == FMT_ANNUAL and FMT_ANNUAL in choices:
        fmt = FMT_ANNUAL
    elif parsed.number_kind in ("issue", "chapter"):
        fmt = FMT_ISSUE
    else:
        fmt = choices[0] if choices else FMT_ISSUE
    return {"name": name, "format": fmt if fmt in choices else (choices[0] if choices else None),
            "special": fmt != FMT_ANNUAL and special_hint(name, series_name), "number": parsed.number,
            "year": parsed.year}


def check_drop(library: Library, fmt: str | None, number: str | None) -> tuple[str | None, str | None]:
    """The user's format and number for a dropped comic, checked: a format the dialog offers for this library
    (ValueError otherwise), a number of at most 20 characters (empty = none). Returns them cleaned."""
    if fmt is not None and fmt not in drop_choices(library):
        raise ValueError(NOT_A_DROP_FORMAT)
    number = (number or "").strip() or None
    if number is not None and len(number) > 20:
        raise ValueError(NUMBER_TOO_LONG)
    return fmt, number


def _set_number_kind(comic: Comic) -> None:
    """A volume format counts in "Vol." numbers, any other in issue numbers (a chapter stays a chapter)."""
    if not comic.number:
        comic.number_kind = "none"
    elif comic.format in VOLUME_FORMATS:
        comic.number_kind = "vol"
    elif comic.number_kind != "chapter":
        comic.number_kind = "issue"


def apply_owner_choice(comic: Comic, series: Series, *, special: bool, fmt: str | None = None,
                       number: str | None = None, year: int | None = None, number_given: bool = False,
                       year_given: bool = False) -> None:
    """0.48: what the user chose for a comic dropped onto ``series``: the format, number and year (locked, so
    rescans, ComicVine and the AI keep them), ``special`` only for a special. A regular comic keeps the series'
    name as its own, locked (``series_rules.comic_held``): no automatic path moves it out of the series it was
    dropped on (a special is held by its flag)."""
    from .filename_parser import normalize_number, number_value
    from .library import lock, settle_collected

    comic.special = special
    if fmt is not None:
        comic.format = fmt
        lock(comic, "format")
    if number_given:
        comic.number = normalize_number(number) if number else None
        comic.number_value = number_value(comic.number)
        lock(comic, "number")
    if year_given:
        comic.year = year
        lock(comic, "year")
    if fmt is not None or number_given:
        _set_number_kind(comic)
    settle_collected(comic, comic.library)
    if not special:
        comic.series_name = series.name
        lock(comic, "series_name")


def add_special(db: Session, series: Series, part: Path, name: str) -> Comic:
    """Before 0.48 (and the upload route without the user's choices): the dropped comic is a special."""
    return add_comic(db, series, part, name)


def add_comic(db: Session, series: Series, part: Path, name: str, *, special: bool = True, fmt: str | None = None,
              number: str | None = None, year: int | None = None, number_given: bool = False,
              year_given: bool = False) -> Comic:
    """Publishes an uploaded comic archive (``part``, written in the series folder) under its own name and imports
    it into THIS series (the user's explicit choice, like a pinned series; never ``_pick_run``): a special, or
    (0.48) a regular issue / TPB / omnibus / manga volume with the user's format, number and year
    (``apply_owner_choice``). Holds DUMP_LOCK as the user from the name claim to the commit, so the watcher's scan
    of the new file finds the row ready."""
    from .. import locks
    from .books import file_ext, file_stem
    from .library import cleanup_empty_series, save_sidecar
    from .organizer import check_format_for_library
    from .scanner import process_file
    from .upload_guard import publish_upload

    ext = file_ext(name)
    if ext not in SPECIAL_EXTS:
        raise ValueError(NOT_A_COMIC)
    library = series.library
    check_format_for_library(library, fmt)
    if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
        raise locks.DumpBusy(locks.DUMP_BUSY)
    try:
        target = publish_upload(part, part.parent, file_stem(name), ext, db)
        audit.record("upload special" if special else "upload comic", None, target.name, None, target,
                     series=series.id)
        try:
            comic = process_file(db, library, target, target.stat())
            apply_owner_choice(comic, series, special=special, fmt=fmt, number=number, year=year,
                               number_given=number_given, year_given=year_given)
            comic.series_id = series.id  # the series it was dropped on, whatever its file name says
            db.flush()
            cleanup_empty_series(db)  # a series the name alone had started meanwhile
            save_sidecar(db, comic)
            db.commit()
        except BaseException:
            db.rollback()
            # 0.32: the upload did not happen: the published file goes back to the working file the request
            # removes, so trying again does not make "Name (2).cbz" next to an orphan "Name.cbz"
            try:
                if not part.exists():
                    os.rename(target, part)
                    audit.record(f"upload {'special' if special else 'comic'} undone", None, target.name, target, None, series=series.id)
                    log.error("Comic %s could not be imported; the upload was undone", target)
                else:
                    log.error("Comic %s saved but not imported; the next scan reads it", target)
            except OSError:
                log.error("Comic %s saved but not imported; the next scan reads it", target)
            raise
        return comic
    finally:
        locks.DUMP_LOCK.release()


def set_special(db: Session, comic: Comic, special: bool, fmt: str | None = None) -> None:
    """The user marks a comic of a series as a special (or back as a regular one). Database and sidecar.
    0.48: back as a regular one it may take a format at once (``fmt``: one the drop dialog offers, locked), and it
    stays in its series as the user placed it (the series' name locked as its own, ``series_rules.comic_held``):
    a TPB v01 joins the series' "Vol." numbering, never another series."""
    from .library import assign_series, lock, save_sidecar, settle_collected

    if comic.library is None or comic.library.kind not in EXTRAS_KINDS or comic.library.is_dump:
        raise ValueError(NOT_FOR_KIND)
    if special and fmt is not None:
        raise ValueError("A format is chosen only for a regular comic")
    if fmt is not None:
        check_drop(comic.library, fmt, None)
    if bool(comic.special) == special and (fmt is None or fmt == comic.format):
        return
    comic.special = special
    if fmt is not None and fmt != comic.format:
        comic.format = fmt
        lock(comic, "format")
        _set_number_kind(comic)
        settle_collected(comic, comic.library)
    if not special:
        series = db.get(Series, comic.series_id) if comic.series_id else None
        if series is None:
            assign_series(db, comic, comic.library)
        else:
            comic.series_name = series.name
            lock(comic, "series_name")
    db.flush()
    save_sidecar(db, comic)


# --- moving with the series ------------------------------------------------------------------------------------

def follow(db: Session, series: Series) -> int:
    """Moves the series' variant covers into ``<series folder>/Variant covers`` when they are elsewhere (the comics
    moved: tidy-up, publisher merge, another library). One commit per file; the folder left behind goes when empty.
    Returns how many moved."""
    from .folders import prune_empty

    moved = 0
    target_dir = variant_folder(db, series)
    for v in of_series(db, series.id):
        src = Path(v.path)
        if safe_move.same_entry(src, target_dir / src.name) or not src.is_file():
            continue
        before = safe_move.stamp(src)
        try:
            dest = safe_move.move_file(src, target_dir / src.name, db=db)
        except OSError as exc:
            log.warning("Variant cover %s not moved to %s: %s", src, target_dir, exc)
            continue
        iostats.record("file_move")
        v.path, v.file_name = str(dest), dest.name
        try:
            safe_move.commit_or_move_back(db, [(src, dest, before)])
        except Exception as exc:  # noqa: BLE001 - moved back; the next tidy-up tries again
            log.warning("Variant cover %s: the move was not recorded (%s); moved back", src, exc)
            continue
        audit.record("move variant cover", v.comic_id, dest.name, src, dest, variant=v.id)
        moved += 1
        root = _library_root(db, src)
        if root is not None:
            prune_empty(src.parent, root)
    return moved


def _library_root(db: Session, path: Path) -> Path | None:
    from .scanner import library_for_path

    lib = library_for_path(list(db.scalars(select(Library))), path)
    return Path(lib.path) if lib is not None else None


def follow_all(db: Session, moved: bool = True) -> int:
    """``follow`` for every series with variant covers out of place (a handful of rows; files move only then).
    The user's own notes and files (``own_files.follow_all``, which says what ``moved`` is) follow their series and items
    too: every place that moves series folders calls this. 1.7: nothing inside ``db_only.scope()`` (no file moves)."""
    from . import db_only

    if db_only.active():
        return 0
    covers: dict[int, list[Path]] = {}  # series -> its covers
    for series_id, path in db.execute(select(VariantCover.series_id, VariantCover.path).where(
            VariantCover.trashed.is_(False))):
        covers.setdefault(series_id, []).append(Path(path))
    ids, folders = list(covers), {}  # series -> how many of its comics each folder holds
    for at in range(0, len(ids), 900):
        for series_id, path in db.execute(select(Comic.series_id, Comic.path).where(
                Comic.series_id.in_(ids[at:at + 900]), *LIVE)):
            folders.setdefault(series_id, Counter())[Path(path).parent] += 1
    count = 0
    for series_id, held in folders.items():
        place = _most(held) / VARIANT_FOLDER  # (another one in an in-place library: ``follow`` looks at each cover)
        if any(path.parent != place for path in covers[series_id]) and (series := db.get(Series, series_id)) is not None:
            count += follow(db, series)
    from . import own_files

    try:
        own_files.follow_all(db, moved)
    except Exception as exc:  # noqa: BLE001 - never fails the move that called it; the next write settles them
        db.rollback()
        log.warning("Own notes and files did not follow: %s", exc)
    return count


def rehome(db: Session) -> int:
    """A series whose comics all went elsewhere (renamed into another series, moved to another library): its variant
    covers go where its comics went, the ones of a comic with that comic, the others to the series most of the
    comics went to. Database only (``follow`` moves the files). Called by ``library.cleanup_empty_series``."""
    rows = list(db.scalars(select(VariantCover)))
    if not rows:
        return 0
    with db.no_autoflush:
        empty = set(db.scalars(select(VariantCover.series_id).where(
            ~select(Comic.id).where(Comic.series_id == VariantCover.series_id).exists()).distinct()))
    changed = 0
    for sid in empty:
        mine = [v for v in rows if v.series_id == sid]
        went: Counter = Counter()
        for v in mine:
            comic = db.get(Comic, v.comic_id) if v.comic_id else None
            if comic is not None and comic.series_id and comic.series_id != sid:
                went[comic.series_id] += 1
        if not went:
            continue  # nowhere known to go: the series stays (hidden while it has no comics)
        main = went.most_common(1)[0][0]
        for v in mine:
            comic = db.get(Comic, v.comic_id) if v.comic_id else None
            v.series_id = comic.series_id if comic is not None and comic.series_id else main
            changed += 1
    if changed:
        db.flush()
    return changed


# --- the series are gone ----------------------------------------------------------------------------------------

def library_gone(db: Session, library_id: int) -> None:
    """The library is being removed (``left_behind.let_go``): its series' variant covers are forgotten, the images
    stay where they are. Series ids come back: a row that stayed would show, and move, the image on another series."""
    _forget_covers(db, VariantCover.series_id.in_(select(Series.id).where(Series.library_id == library_id)))


def drop_strays(db: Session) -> int:
    """The same for covers whose series is gone already (``left_behind.settle_up``). Returns how many."""
    n = _forget_covers(db, VariantCover.series_id != NO_SERIES, VariantCover.series_id.not_in(select(Series.id)))
    db.execute(update(VariantCover).where(VariantCover.comic_id.not_in(select(Comic.id))).values(comic_id=None))
    return n


NO_SERIES = 0  # a cover in the trash whose series went with its library: never the next series of the id


def _forget_covers(db: Session, *where) -> int:
    rows = list(db.scalars(select(VariantCover).where(*where)))
    for v in rows:
        if v.trashed:  # the trash still holds the image; restoring says that its series is gone
            v.series_id, v.comic_id = NO_SERIES, None
        else:
            drop_thumbs(v.id)
            db.delete(v)
    return len(rows)


def any_below(db: Session, folder: Path) -> bool:
    return db.scalar(select(VariantCover.id).where(VariantCover.path.startswith(f"{folder}/", autoescape=True))
                     .limit(1)) is not None


# --- trash -----------------------------------------------------------------------------------------------------

def trash_variant(db: Session, v: VariantCover) -> TrashItem:
    """Moves the image into the trash (never over a file) and records a restorable TrashItem. Commits; a failed
    commit moves the file back (verified)."""
    from .trash import cover_file

    if v.trashed:
        existing = db.scalar(select(TrashItem).where(TrashItem.variant_id == v.id).order_by(TrashItem.id.desc()))
        if existing is not None:
            return existing
        raise FileNotFoundError("Already in the trash")
    src = Path(v.path)
    series = db.get(Series, v.series_id)
    library = series.library if series is not None else None
    trash_root = settings_store.trash_dir(db)
    try:
        dest = trash_root / _safe(library.name) / src.relative_to(library.path) if library else trash_root / src.name
    except ValueError:
        dest = trash_root / src.name
    if not src.is_file():
        raise FileNotFoundError(f"The file is missing from disk: {src}")
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, dest, db=db)
    iostats.record("file_move")
    try:
        comic = db.get(Comic, v.comic_id) if v.comic_id else None
        item = TrashItem(comic_id=None, variant_id=v.id, original_path=str(src), trash_path=str(dest),
                         file_name=src.name, file_size=v.file_size, library_name=library.name if library else "",
                         reason="variant", trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({
                             "series": series.name if series else None, "variant": True, "label": v.label,
                             "number": comic.number if comic else None, "format": "variant",
                         }, ensure_ascii=False))
        db.add(item)
        v.trashed = True
        v.path = str(dest)
        db.flush()
        thumb = thumb_path(v)
        if thumb.exists():
            cover_file(item.id).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(thumb, cover_file(item.id))
        else:  # 0.49: never an older trash item's cover under a reused id
            cover_file(item.id).unlink(missing_ok=True)
        db.commit()
    except BaseException:
        db.rollback()
        safe_move.move_back(src, dest, before, sidecar=False)
        raise
    audit.record("trash variant cover", v.comic_id, src.name, src, dest, variant=v.id)
    from .folders import prune_empty

    root = Path(library.path) if library else None
    if root is not None:
        prune_empty(src.parent, root)
    return item


def _safe(text: str) -> str:
    from .organizer import _safe_component

    return _safe_component(text)


def restore_variant(db: Session, item: TrashItem) -> VariantCover:
    """Moves a trashed variant cover back into its series' variant folder (where the series is now; its old place
    when the series has no comics). Never over a file; a failed commit puts it back into the trash."""
    v = db.get(VariantCover, item.variant_id) if item.variant_id else None
    if v is None:
        raise ValueError("The variant cover's record is gone")
    src = Path(item.trash_path)
    if not src.is_file():
        raise FileNotFoundError(f"File is no longer in the trash: {src}")
    series = db.get(Series, v.series_id)
    if series is None:
        raise ValueError("The series of this variant cover is gone")
    if v.comic_id:
        comic = db.get(Comic, v.comic_id)
        if comic is None or comic.series_id != series.id:
            v.comic_id = None  # its issue is gone or elsewhere: a cover of the series
    target_dir = variant_folder(db, series) if _live_comics(db, series) else Path(item.original_path).parent
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, target_dir / item.file_name, db=db)
    iostats.record("file_move")
    try:
        v.trashed = False
        v.path, v.file_name = str(dest), dest.name
        from .trash import cover_file

        cover_file(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        safe_move.move_back(src, dest, before, sidecar=False)
        raise
    audit.record("restore variant cover", v.comic_id, dest.name, src, dest, variant=v.id)
    return v


def forget(db: Session, item: TrashItem) -> None:
    """The trash item of a variant cover is deleted for good: its row and thumbnail go too."""
    v = db.get(VariantCover, item.variant_id) if item.variant_id else None
    if v is not None and v.trashed:
        drop_thumbs(v.id)
        db.delete(v)
