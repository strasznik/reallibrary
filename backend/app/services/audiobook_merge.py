"""Merging Dump audiobooks into one (tick several in the Dump and merge them into one).

A download often comes as one folder per part ("Book/1", "Book/2", ...): each is a Dump audiobook of its own, because
``audiobooks._walk`` joins only disc folders ("CD1"). The user ticks the parts and merges them; nothing is guessed for
the libraries (an existing audiobook is never regrouped by a scan).

How a merge works:

* IN PLACE: the ticked audiobooks are all the audiobooks of one folder (direct subfolders, each a whole folder unit),
  that folder holds no audio of its own and is not the intake folder itself. Nothing moves: the folder gets a
  ``audiobooks.PARTS_FILE`` naming the parts in the user's order (with each part's chapter title and the result's
  title/author) and becomes ONE folder audiobook; its tracks are the parts' tracks ("1/01.mp3", ...), part by part.
* MOVED: any other choice (unrelated folders, loose files, a few of a folder's audiobooks). A new folder named after
  the result is claimed in the intake folder (" (n)" when taken), each part moves into it as a subfolder (a folder
  whole, a loose file into a subfolder of its stem): one ``audiobooks.Move`` with a journal, never over anything,
  undone on any failure; then the same marker.

The first part's row is kept (its id, listening positions and links); the other parts' rows go, their positions and
links carried over (``_carry_progress``, ``_carry_links``). Tracks already read are not opened again (only the first
track, as every read does). The marker travels with the folder (accept, trash, restore), so the library sees one
audiobook too. ``split`` undoes a merge while the audiobook is in the Dump: the marker goes, moved parts go back to
where they were (never over anything), every part is its own row again (the stored names and locks come back)."""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..models import Audiobook, AudioLink, AudioProgress, Library, utcnow
from . import audiobooks as ab
from .audiobook_known import Known

log = logging.getLogger(__name__)

VERSION = 1
# a part folder's name: only a number, or a number leading a name ("1", "02", "1 - Wiedźmin", "3. Title"), never a
# year-like "1984 ..." (four digits)
NUMBERED = re.compile(r"^\s*\d{1,3}(?:\s*$|\s*[.)]\s*$|\s*[-–.)_]\s*\S|\s+\S)")
MIN_PARTS = 2
MAX_PARTS = 200


class MergeError(ValueError):
    """The ticked audiobooks cannot be merged (or split) as asked: the message says why (API: 400)."""


@dataclass
class Part:
    row: Audiobook
    unit: ab.Unit
    name: str  # its subfolder in the merged audiobook
    title: str  # its chapter title
    src: Path  # where it is now (a folder, or a loose file)
    rel: str  # src relative to the Dump folder


@dataclass
class Plan:
    mode: str  # "in_place" | "moved"
    dump: Library
    intake: Path
    folder: Path  # the merged audiobook's folder (planned name for "moved": claimed at merge time)
    parts: list[Part] = field(default_factory=list)
    title: str = ""
    author: str = ""


# --- planning ------------------------------------------------------------------------------------------------

def _intake_of(dump: Library, path: Path) -> Path | None:
    return next((f for f in ab.dump_folders(dump) if ab._inside(path, f)), None)


def _rel(dump: Library, path: Path) -> str:
    try:
        return Path(path).relative_to(dump.path).as_posix()
    except ValueError:
        return Path(path).name


def _common(values: list[str | None]) -> str:
    vals = [ab.one_line(v) for v in values]
    return vals[0] if vals and vals[0] and all(v == vals[0] for v in vals) else ""


def _word_prefix(titles: list[str]) -> str:
    """The words every title starts with ("Story Part 1", "Story Part 2" -> "Story Part"), trailing separators and
    numbers taken off; "" when that leaves fewer than 3 letters."""
    split = [t.split() for t in titles if t]
    if len(split) < 2:
        return ""
    out = []
    for words in zip(*split):
        if any(w.lower() != words[0].lower() for w in words):
            break
        out.append(words[0])
    text = re.sub(r"[\s\-–:.,(#]*(?:\d+|[ivx]+)?[\s\-–:.,(#]*$", "", " ".join(out), flags=re.I).strip()
    return text if len(re.sub(r"\W", "", text)) >= 3 else ""


def _part_name(part_src: Path, is_folder: bool) -> str:
    from .organizer import _safe_component

    return _safe_component(part_src.name if is_folder else part_src.stem) or "Part"


def _unique(names: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for name in names:
        cand, n = name, 2
        while cand.casefold() in seen:
            cand, n = f"{name} ({n})", n + 1
        seen.add(cand.casefold())
        out.append(cand)
    return out


def _rows(db: Session, ids: list[int]) -> list[Audiobook]:
    order: list[int] = []
    for i in ids:
        if i not in order:
            order.append(i)
    if len(order) < MIN_PARTS:
        raise MergeError("Tick at least two audiobooks to merge")
    if len(order) > MAX_PARTS:
        raise MergeError("Too many parts at once")
    rows = {a.id: a for a in db.scalars(select(Audiobook).where(Audiobook.id.in_(order)))}
    out = []
    for i in order:
        a = rows.get(i)
        if a is None or a.trashed:
            raise MergeError("An audiobook to merge is gone: reload the Dump")
        if not a.library.is_dump or a.missing:
            raise MergeError(f"Not waiting in the Dump: {a.title}")
        out.append(a)
    if len({a.library_id for a in out}) != 1:
        raise MergeError("The audiobooks are in different Dump folders")
    return out


def plan(db: Session, ids: list[int], *, natural: bool = True, title: str | None = None,
         author: str | None = None, part_titles: dict[int, str] | None = None) -> Plan:
    """What a merge of these Dump audiobooks would do (disk: listings and stat only). ``natural``: parts in the
    natural order of their paths (the dialog's default), else in the order of ``ids`` (the user's)."""
    from .audiobook_covers import known_people
    from .filename_parser import natural_key
    from .organizer import _safe_component

    rows = _rows(db, ids)
    dump = rows[0].library
    if natural:
        rows.sort(key=lambda a: natural_key(_rel(dump, Path(a.path))))
    parts: list[Part] = []
    for a in rows:
        src = Path(a.path)
        if _intake_of(dump, src) is None:
            raise MergeError(f"Not in the Dump's audiobook folder: {a.title}")
        unit = ab.unit_of(a)
        if unit is None:
            raise MergeError(f"Not on disk any more: {_rel(dump, src)}")
        if unit.parts:
            raise MergeError(f"Already merged from parts (split it first): {a.title}")
        if unit.is_folder and not unit.exclusive:
            raise MergeError(f"Holds other audiobooks in its subfolders (move them out first): {_rel(dump, src)}")
        parts.append(Part(a, unit, "", "", src, _rel(dump, src)))
    parents = {p.src.parent for p in parts}
    intake = _intake_of(dump, parts[0].src)
    mode = "moved"
    if len(parents) == 1 and all(p.unit.is_folder for p in parts):
        parent = next(iter(parents))
        if parent not in ab.dump_folders(dump) and _intake_of(dump, parent) is not None:
            listed: list[Path] = []
            audio, _img, _pl, _dirs = ab._list(parent, listed)
            found: list[ab.Unit] = []
            ab._walk(parent, False, found, Known(db))
            taken = db.scalar(select(Audiobook.id).where(Audiobook.path == str(parent)).limit(1))
            if not audio and not listed and taken is None and {u.path for u in found} == {p.src for p in parts}:
                mode, intake = "in_place", _intake_of(dump, parent)
    # names: the result's (the shared tags, else the folder's), each part's chapter title (its own title; the folder
    # name when every part has the same one)
    own_titles = [ab.one_line(p.row.title) for p in parts]
    distinct = len({t.casefold() for t in own_titles}) == len(own_titles)
    for p, own in zip(parts, own_titles):
        given = (part_titles or {}).get(p.row.id)
        p.title = ab.one_line(given) or (own if distinct and own else ab.clean_name(p.src.stem if not p.unit.is_folder
                                                                                     else p.src.name))
    if mode == "in_place":
        folder = next(iter(parents))
        hints = ab._hints(intake, ab.Unit(folder, True), known_people(db))
        for p in parts:
            p.name = p.src.name
        d_title = _common(own_titles) or hints.title
        d_author = _common([p.row.author for p in parts]) or hints.author
    else:
        for p, name in zip(parts, _unique([_part_name(p.src, p.unit.is_folder) for p in parts])):
            p.name = name
        d_title = _common(own_titles) or _word_prefix(own_titles) or own_titles[0]
        d_author = _common([p.row.author for p in parts]) or next((p.row.author for p in parts if p.row.author), "")
    title = ab.one_line(title if title is not None else d_title)
    author = ab.one_line(author if author is not None else d_author)
    if mode == "moved":
        folder = intake / (_safe_component(title) or "Audiobook")
    return Plan(mode, dump, intake, folder, parts, title, author)


def preview(db: Session, ids: list[int]) -> dict:
    p = plan(db, ids)
    users = {u for u in db.scalars(select(AudioProgress.user_id).where(
        AudioProgress.audiobook_id.in_([x.row.id for x in p.parts])))}
    return {"mode": p.mode, "folder": _rel(p.dump, p.folder), "title": p.title, "author": p.author,
            "listeners": len(users),
            "parts": [{"id": x.row.id, "rel_path": x.rel, "name": x.name, "title": x.title, "own_title": x.row.title,
                       "author": x.row.author, "is_folder": x.unit.is_folder, "track_count": x.row.track_count,
                       "duration_s": x.row.duration_s} for x in p.parts]}


# --- merging ---------------------------------------------------------------------------------------------------

def _marker_data(p: Plan, from_place: bool) -> dict:
    return {"version": VERSION, "title": p.title, "author": p.author, "mode": p.mode,
            "made": utcnow().isoformat() + "Z",
            "parts": [{"dir": x.name, "title": x.title, "id": x.row.id,
                       # its disc folders whose names alone do not say so ("Winter Ferry CD1")
                       "discs": [d.name for d in x.unit.discs if not ab.DISC_DIR.match(d.name)],
                       # where a moved part came from (relative to the Dump folder): a split puts it back there
                       "from": x.rel if from_place else None, "file": None if x.unit.is_folder else x.src.name,
                       "meta": {"title": x.row.title, "author": x.row.author, "narrator": x.row.narrator,
                                "year": x.row.year, "locked": sorted(ab.locked(x.row))}} for x in p.parts]}


def _write_marker(folder: Path, data: dict) -> Path:
    from . import atomic

    marker = folder / ab.PARTS_FILE
    atomic.write_bytes(marker, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"), fsync=True)
    return marker


def _old_tracks(p: Plan) -> dict[str, SimpleNamespace]:
    """The parts' tracks as read before, under their paths in the merged folder: nothing is opened again."""
    old = {}
    for x in p.parts:
        for t in x.row.tracks:
            old[f"{x.name}/{t.rel_path}"] = SimpleNamespace(size=t.size, mtime=t.mtime, duration_s=t.duration_s,
                                                            title=t.title)
    return old


_RANK = {"linked": 3, "rejected": 2, "suggested": 1}


def _carry_links(db: Session, kept: Audiobook, others: list[Audiobook]) -> None:
    """The other parts' book links go to the kept row; two links to one book: the user's decision wins (linked over
    rejected over a suggestion)."""
    mine = {link.book_id: link for link in db.scalars(select(AudioLink).where(AudioLink.audiobook_id == kept.id))}
    for row in others:
        for link in list(db.scalars(select(AudioLink).where(AudioLink.audiobook_id == row.id))):
            have = mine.get(link.book_id)
            if have is None:
                link.audiobook_id = kept.id
                mine[link.book_id] = link
                continue
            if _RANK.get(link.status, 0) > _RANK.get(have.status, 0):
                have.status, have.source, have.confidence, have.note, have.decided_at = (
                    link.status, link.source, link.confidence, link.note, link.decided_at)
            db.delete(link)


def _carry_progress(db: Session, kept: Audiobook, before: dict[int, list[str]], prefix: dict[int, str],
                    order: list[int]) -> None:
    """Listening positions of the parts (an admin can listen to a Dump audiobook): per user the most recent one,
    pointed at the same track of the merged book (by its path). A part listened to the end points at the next part's
    start; the last part's end stays "finished"."""
    new_index = {t.rel_path: t.idx for t in kept.tracks}
    first_of = {}
    for t in kept.tracks:
        first_of.setdefault(t.rel_path.split("/", 1)[0], t.idx)
    rows = list(db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id.in_(order))))
    newest: dict[int, AudioProgress] = {}
    for p in rows:
        if p.user_id not in newest or (p.updated_at or utcnow()) > (newest[p.user_id].updated_at or utcnow()):
            newest[p.user_id] = p
    for p in rows:
        if p is not newest[p.user_id] and p.audiobook_id != kept.id:
            db.delete(p)
    db.flush()
    for user_id, p in newest.items():
        pos = order.index(p.audiobook_id)
        old = before.get(p.audiobook_id, [])
        rel = f"{prefix[p.audiobook_id]}/{old[p.track]}" if p.track < len(old) else None
        track, position, completed = new_index.get(rel, first_of.get(prefix[p.audiobook_id], 0)), p.position, False
        if p.completed:
            if pos + 1 < len(order):
                track, position = first_of.get(prefix[order[pos + 1]], track), 0.0
            else:
                completed = True
        values = {"track": track, "position": position, "completed": completed, "updated_at": p.updated_at,
                  "completed_at": p.completed_at if completed else None}
        if p.audiobook_id == kept.id:
            target = p
        else:
            target = db.get(AudioProgress, (user_id, kept.id))
            db.delete(p)
            if target is None:
                target = AudioProgress(user_id=user_id, audiobook_id=kept.id)
                db.add(target)
        for k, v in values.items():
            setattr(target, k, v)
    db.flush()


def _forget_covers(ids: list[int]) -> None:
    for i in ids:
        try:
            ab.cover_file(i).unlink(missing_ok=True)
        except OSError:
            pass


def merge(db: Session, ids: list[int], *, title: str, author: str | None = None,
          part_titles: dict[int, str] | None = None) -> Audiobook:
    """Merges the Dump audiobooks ``ids`` (in this order) into one. The caller holds FILES_LOCK and DUMP_LOCK with no
    write open; commits. Any failure leaves the files and the rows as they were."""
    from .folders import prune_empty

    title = ab.one_line(title)
    if not title:
        raise MergeError("The title cannot be empty")
    p = plan(db, ids, natural=False, title=title, author=author or "", part_titles=part_titles)
    for x in p.parts:
        ab.check_ready(x.row, x.unit, stamp=True)
    kept, others = p.parts[0].row, [x.row for x in p.parts[1:]]
    before = {x.row.id: [t.rel_path for t in x.row.tracks] for x in p.parts}
    prefix = {x.row.id: x.name for x in p.parts}
    old = _old_tracks(p)
    data = _marker_data(p, from_place=p.mode == "moved")
    db.commit()  # nothing open while files move
    move = None
    if p.mode == "in_place":
        folder = p.folder
    else:
        folder = ab._claim(p.folder, db)
        steps = []
        for x in p.parts:
            if x.unit.is_folder:
                steps.append((x.src, folder / x.name))
            else:  # a loose file into a subfolder of its own, with whatever belongs to it (``own_files``)
                steps += [(f, folder / x.name / f.name) for f in ab.own_files(x.unit)]
        move = ab.Move(folder, steps, claimed=[folder], kind="audiobook")
        try:
            move.write_journal(kept.id)
        except BaseException:
            move.undo()  # nothing moved yet: only the claimed folder goes
            raise
        move.run()  # a failure moves back what moved and removes the claimed folder
    marker = None
    try:
        marker = _write_marker(folder, data)
        unit = ab.unit_at(folder, True, Known(db))
        if unit is None or [d.name for d in unit.parts] != [x.name for x in p.parts]:
            raise MergeError("The parts are not where the merge put them: nothing was changed")
        stamp = ab.unit_stamp(unit)  # empty tracks count, as in a scan
        skipped = ab.split_empty(unit)
        result = ab.read_unit(unit, old)
        ab.apply_read(kept, unit, p.intake, result, dump=True)
        kept.title, kept.author = title, p.author or None
        ab.lock(kept, ["title", "author"])
        kept.path, kept.is_folder, kept.missing, kept.stamp = str(folder), True, False, stamp
        kept.skipped_json = json.dumps(skipped, ensure_ascii=False)
        db.flush()
        _carry_links(db, kept, others)
        _carry_progress(db, kept, before, prefix, [x.row.id for x in p.parts])
        for row in others:
            db.delete(row)
        db.commit()
    except BaseException:
        db.rollback()
        if marker is not None:
            marker.unlink(missing_ok=True)
        if move is not None:
            move.undo()
        raise
    if move is not None:
        move.finish()
    for x in p.parts:
        dest = folder / x.name if x.unit.is_folder else folder / x.name / x.src.name
        audit.record("audiobook merge", None, x.src.name, x.src, dest, audiobook=kept.id)  # one line per part
        if p.mode == "moved" and x.src.parent != p.intake:
            prune_empty(x.src.parent, p.intake)  # a folder the part left empty (never the intake folder)
    db.refresh(kept)
    ab.store_cover(kept, result.cover)
    _forget_covers([r for r in prefix if r != kept.id])
    log.info("Audiobooks merged (%s): %d parts -> %s", p.mode, len(p.parts), folder)
    return kept


# --- splitting back (Dump only) -------------------------------------------------------------------------------

def split(db: Session, a: Audiobook) -> list[Audiobook]:
    """Undoes a merge while the audiobook waits in the Dump: every part its own audiobook again, at the place it
    came from (a moved part goes back there, never over anything), with the names and locks it had. The kept row
    becomes the first part (its id and links stay); listening positions follow their track. Caller: as ``merge``."""
    if a.trashed or a.missing or not a.library.is_dump:
        raise MergeError("Only an audiobook waiting in the Dump can be split")
    dump = a.library
    folder = Path(a.path)
    unit = ab.unit_of(a) if a.is_folder else None
    if unit is None or not unit.parts:
        raise MergeError("This audiobook is not merged from parts")
    data = ab.read_parts(folder / ab.PARTS_FILE) or {}
    by_dir = {p["dir"]: p for p in data.get("parts", [])}
    names = [d.name for d in unit.parts]
    loose = [rel for p, _st in unit.tracks if (rel := unit.rel(p)).split("/", 1)[0] not in names or "/" not in rel]
    if loose:
        raise MergeError("Files were added next to the parts: move them into a part folder first")
    ab.check_ready(a, unit, stamp=True)
    intake = _intake_of(dump, folder) or Path(dump.path)
    places: list[tuple[str, Path, bool]] = []  # (part dir, where it goes, is a folder)
    steps: list[tuple[Path, Path]] = []
    for name in names:
        spec = by_dir.get(name, {})
        src = folder / name
        back = spec.get("from")
        file_name = spec.get("file")
        if back and isinstance(back, str) and ".." not in Path(back).parts and not Path(back).is_absolute():
            dest = Path(dump.path) / back
            if file_name and isinstance(file_name, str):  # a loose file before the merge: it goes back, with
                # the files of its name next to it (a "<stem>.jpg" cover); anything else stays in the part folder
                if "/" in file_name or not (src / file_name).is_file():
                    raise MergeError(f"A part's file is not in its folder any more: {name}")
                steps.append((src / file_name, dest))
                stem = Path(file_name).stem.casefold()
                steps += [(Path(e.path), dest.parent / e.name) for e in sorted(os.scandir(src), key=lambda e: e.name)
                          if e.name != file_name and e.is_file(follow_symlinks=False)
                          and Path(e.name).stem.casefold() == stem]
                places.append((name, dest, False))
            else:
                steps.append((src, dest))
                places.append((name, dest, True))
        else:  # merged in place: the part folder stays where it is
            places.append((name, src, True))
    for _src, dest in steps:
        if dest.exists() or dest.is_symlink():
            raise MergeError(f"Its old place is taken now: {_rel(dump, dest)}")
    merged_tracks = [(t.rel_path, SimpleNamespace(size=t.size, mtime=t.mtime, duration_s=t.duration_s, title=t.title))
                     for t in a.tracks]
    progress = list(db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id == a.id)))
    positions = [(p.user_id, merged_tracks[p.track][0] if p.track < len(merged_tracks) else None, p.position,
                  p.completed, p.updated_at, p.completed_at) for p in progress]
    added_at = a.added_at
    db.commit()
    move = None
    marker = folder / ab.PARTS_FILE
    marker_bytes = marker.read_bytes()
    if steps:
        made = []
        for _src, dest in steps:
            made += ab._make_parents(dest.parent)
        # the journal names the first part's place: the row points there once the split is committed
        move = ab.Move(places[0][1], steps, claimed=made, kind="audiobook")
        try:
            move.write_journal(a.id)
        except BaseException:
            move.undo()
            raise
        move.run()
    rows: list[Audiobook] = []
    covers: list[bytes | None] = []
    try:
        marker.unlink()
        known = Known(db)
        for i, (name, place, is_folder) in enumerate(places):
            old = {rel.split("/", 1)[1]: t for rel, t in merged_tracks if rel.split("/", 1)[0] == name}
            if is_folder:
                known.hold(place, old)  # its own tracks, whatever its folder is called
            part_unit = ab.unit_at(place, is_folder, known)
            if part_unit is None:
                raise MergeError(f"A part is not on disk: {name}")
            if not is_folder:
                old = {place.name: t for t in old.values()}
            stamp = ab.unit_stamp(part_unit)
            skipped = ab.split_empty(part_unit)
            result = ab.read_unit(part_unit, old)
            row = a if i == 0 else Audiobook(path=str(place), library_id=dump.id, added_at=added_at)
            if i:
                db.add(row)
            ab.apply_read(row, part_unit, intake, result, dump=True)
            meta = (by_dir.get(name) or {}).get("meta") or {}
            for f in ("title", "author", "narrator", "year"):
                if f in meta and (meta[f] or f != "title"):
                    setattr(row, f, meta[f])
            locked = meta.get("locked")
            row.locked_fields_json = json.dumps(sorted(x for x in locked if x in ab.LOCKABLE)) \
                if isinstance(locked, list) else "[]"
            row.path, row.is_folder, row.missing, row.stamp = str(place), is_folder, False, stamp
            row.skipped_json = json.dumps(skipped, ensure_ascii=False)
            db.flush()
            rows.append(row)
            covers.append(result.cover)
        # positions: the part holding the track listened to
        where = {}
        for row, (name, _place, is_folder) in zip(rows, places):
            for t in row.tracks:
                where[f"{name}/{t.rel_path}"] = (row, t.idx)
        for p in progress:
            db.delete(p)
        db.flush()
        for user_id, rel, position, completed, updated_at, completed_at in positions:
            row, idx = where.get(rel, (rows[0], 0)) if rel else (rows[0], 0)
            db.add(AudioProgress(user_id=user_id, audiobook_id=row.id, track=idx, position=position,
                                 completed=completed, updated_at=updated_at, completed_at=completed_at))
        db.commit()
    except BaseException:
        db.rollback()
        if move is not None:
            move.undo()  # the parts back into the merged folder
        if not marker.exists():
            from . import atomic

            try:
                atomic.write_bytes(marker, marker_bytes, fsync=True)
            except OSError as exc:
                log.error("Audiobook split: the parts file of %s could not be put back: %s", folder, exc)
        raise
    if move is not None:
        move.finish()
        ab._prune(folder)  # the merged folder, when nothing else is left in it
    for (name, place, _f), row in zip(places, rows):
        audit.record("audiobook split", None, name, folder / name, place, audiobook=row.id)
    for row, cover in zip(rows, covers):
        db.refresh(row)
        ab.store_cover(row, cover)
    log.info("Audiobook split: %s -> %d parts", folder, len(rows))
    return rows


# --- the Dump's hint: "these look like parts of one audiobook" ------------------------------------------------

def suggestions(dump: Library, rows: list[Audiobook]) -> dict[int, dict]:
    """Dump audiobooks that look like the parts of one: every audiobook of a folder (not the intake folder) is a
    direct subfolder named by a number ("1", "02", "1 - Name"), at least two, nothing else of it is an audiobook (no
    loose audio, nothing deeper). Database only (no disk access). {audiobook id: {"parent", "ids"}}."""
    from .filename_parser import natural_key

    intakes = set(ab.dump_folders(dump)) if rows else set()
    groups: dict[Path, list[Audiobook]] = {}
    for a in rows:
        groups.setdefault(Path(a.path).parent, []).append(a)
    paths = [Path(a.path) for a in rows]
    out: dict[int, dict] = {}
    for parent, kids in groups.items():
        if len(kids) < MIN_PARTS or parent in intakes or not any(ab._inside(parent, f) for f in intakes):
            continue
        if any(not k.is_folder or k.parts_json or not NUMBERED.match(Path(k.path).name) for k in kids):
            continue
        if any(p == parent or (ab._inside(p, parent) and p.parent != parent) for p in paths):
            continue
        ids = [k.id for k in sorted(kids, key=lambda k: natural_key(Path(k.path).name))]
        group = {"parent": _rel(dump, parent), "ids": ids}
        for k in kids:
            out[k.id] = group
    return out
