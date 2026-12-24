"""Sample items for a fresh install: the setup wizard's last question, "Add sample items?" (``api/setup.py`` Finish
with ``samples: true``).

A few small public-domain files ship inside the app (``app/samples/``, sources and status in ``app/samples/NOTICE.md``):
an old comic (PDF), an e-book (EPUB) and a short silent film (MP4). Finish copies each one into the first library of
its kind that the wizard created, in the layout the wizard proposes (``Comics/<Publisher>/<Series>/``,
``Books/<Author>/<Title>/``, ``Videos/<Author>/<Course>/<Chapter>/``), then queues one ``scan_paths`` job for the
copies: the items enter the library through the normal scan, exactly as if the user had put the files there.

Rules: a kind without a library is skipped; nothing is ever overwritten (a file already at the destination with the
same bytes counts as present, one with other bytes is left alone); running it again adds nothing new; a folder that
cannot be written (a read-only mount, missing permissions) is reported (logged at WARNING and returned to the wizard),
never raised, and the folders made for that item are taken away again. Nothing is downloaded.
"""

import hashlib
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, KIND_COMIC, KIND_VIDEO, Library

log = logging.getLogger(__name__)

SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples"


@dataclass(frozen=True)
class Sample:
    file: str  # the file in SAMPLES_DIR
    kind: str  # the library kind it goes to
    dest: str  # where it goes, relative to that library's folder
    title: str
    creators: str
    year: int
    sha256: str
    size: int


SAMPLES: tuple[Sample, ...] = (
    Sample("the-hole-book-1908.pdf", KIND_COMIC, "Harper & Brothers/The Hole Book/The Hole Book (1908).pdf",
           "The Hole Book", "Peter Newell", 1908,
           "6f2516ef9c572a8367c33084e9a042f938077cecb7ffb4ede613ba6f78c04242", 3057184),
    Sample("h-g-wells_the-time-machine.epub", KIND_BOOK, "H. G. Wells/The Time Machine/h-g-wells_the-time-machine.epub",
           "The Time Machine", "H. G. Wells", 1895,
           "e27f560ac86ace1562b5bed6af83d80add46ce6afb97f951de2c3d04b9e2168c", 535522),
    Sample("workers-leaving-the-lumiere-factory-1895.mp4", KIND_VIDEO,
           "Film Pioneers/Early Cinema/1 - The Lumière Brothers/01 - Workers Leaving the Lumière Factory (1895).mp4",
           "Workers Leaving the Lumière Factory", "Louis Lumière", 1895,
           "ce28fb4ce4bd78407ea8ca8ea2d82b6973cd9e51c5f4188df75c40c70487adb3", 2086315),
)


def catalogue() -> list[dict]:
    """The samples as the wizard shows them (what, which kind, where under the library)."""
    return [{"kind": s.kind, "title": s.title, "creators": s.creators, "year": s.year, "dest": s.dest, "size": s.size}
            for s in SAMPLES]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def targets(db: Session) -> dict[str, Library]:
    """The library each sample kind goes to: the first switched-on library of that kind (sidebar order)."""
    out: dict[str, Library] = {}
    libs = db.scalars(select(Library).where(Library.is_dump.is_(False), Library.enabled.is_(True))
                      .order_by(Library.sort_order, Library.id))
    for lib in libs:
        out.setdefault(lib.kind, lib)
    return out


def _place(src: Path, dest: Path, sha256: str) -> str:
    """Copies ``src`` to ``dest`` without ever replacing a file: "added", "present" (the same bytes are there
    already) or "exists" (another file has that name: left alone). Raises OSError for a folder that cannot be
    written; the folders it made are removed again then."""
    from .safe_move import keep_stat
    from .setup import _mkdirs, remove_created

    if dest.is_symlink() or dest.exists():
        return "present" if dest.is_file() and sha256_of(dest) == sha256 else "exists"
    made: list[Path] = []
    try:
        _mkdirs(dest.parent, made)
        try:
            out = open(dest, "xb")  # exclusive: a file that appeared meanwhile is never replaced
        except FileExistsError:
            return "exists"
        try:
            with out, open(src, "rb") as inp:
                shutil.copyfileobj(inp, out, 1 << 20)
            # the shipped file's time: a scan does not take the fresh copy for one still being written
            keep_stat(src, dest)
        except BaseException:
            dest.unlink(missing_ok=True)  # our own half-written copy
            raise
    except BaseException:
        remove_created(made)
        raise
    return "added"


def install(db: Session) -> dict:
    """Copies every sample into the library of its kind and queues one scan of the copies (``scan_paths``, the
    user's priority). Returns {added, present, skipped, errors, job_id}: titles added or found there already, the
    ones skipped with the reason ("no_library" or "exists": another file has the name), and the ones that failed
    with the folder and the reason. Never raises for a disk problem."""
    from .. import jobs

    libs = targets(db)
    out: dict = {"added": [], "present": [], "skipped": [], "errors": [], "job_id": None}
    paths: list[str] = []
    for s in SAMPLES:
        lib = libs.get(s.kind)
        if lib is None:
            out["skipped"].append({"title": s.title, "kind": s.kind, "reason": "no_library"})
            continue
        if lib.in_place:  # nothing is ever added to an in-place library's folder
            out["skipped"].append({"title": s.title, "kind": s.kind, "reason": "in_place"})
            continue
        dest = Path(lib.path) / s.dest
        try:
            state = _place(SAMPLES_DIR / s.file, dest, s.sha256)
        except OSError as exc:
            reason = exc.strerror or str(exc)
            log.warning("Sample item %r not added to %s: %s", s.title, dest.parent, reason)
            out["errors"].append({"title": s.title, "kind": s.kind, "folder": str(dest.parent), "error": reason})
            continue
        if state == "added":
            log.info("Sample item added: %s", dest)
            out["added"].append(s.title)
            paths.append(str(dest))
        elif state == "present":
            out["present"].append(s.title)
        else:
            log.info("Sample item %r not added: another file is at %s", s.title, dest)
            out["skipped"].append({"title": s.title, "kind": s.kind, "reason": "exists"})
    if paths:
        out["job_id"] = jobs.enqueue("scan_paths", {"paths": paths}, by_owner=True)
    return out


def kinds() -> set[str]:
    return {s.kind for s in SAMPLES}

