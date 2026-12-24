"""The first-run setup wizard's logic (``api/setup.py``; state in ``app/setup_state.py``).

What the wizard needs from the machine: the mounted disks (``/proc/mounts``: writable, free space, network share,
SSD or HDD where ``/sys/block`` tells), a path check with library folders found under it, the memory and CPUs the
container gets (for the "create a local AI for me" option, three fixed model configurations), an unsaved AI provider's
model list, the Ollama model download, and the Finish: every choice checked like the admin endpoints check it, then
libraries, folders and settings created in one go. Nothing here moves, renames or deletes a user's file.
"""

import logging
import os
import shutil
import threading
from pathlib import Path

from .. import install_language, settings_store
from ..config import get_config
from ..env_values import listen_ports, public_ports
from ..models import (KIND_WATCH, KIND_ARTBOOK, KIND_ARTICLE, KIND_AUDIOBOOK, KIND_BOOK, KIND_COMIC, KIND_MAGAZINE, KIND_MANGA, KIND_PODCAST,
                      KIND_VIDEO, LIBRARY_IN_PLACE, LIBRARY_KINDS, LIBRARY_MANAGED, LIBRARY_MODES)

log = logging.getLogger(__name__)

# (kind, name, folder under RC_LIBRARY_DIR, sidebar order): the libraries a fresh install offers (all ticked). The
# optional kinds (``OPTIONAL_LIBRARIES``: podcasts) are offered by the wizard unticked and never made by default
DEFAULT_LIBRARIES = (
    (KIND_COMIC, "Comics", "Comics", 0),
    (KIND_MANGA, "Manga", "Manga", 1),
    (KIND_ARTBOOK, "Artbooks", "Artbooks", 2),
    (KIND_BOOK, "Books", "Books", 3),
    (KIND_AUDIOBOOK, "Audiobooks", "Audiobooks", 4),
    (KIND_VIDEO, "Videos", "Videos", 5),
    (KIND_MAGAZINE, "Magazines", "Magazines", 6),
)
OPTIONAL_LIBRARIES = (
    (KIND_PODCAST, "Podcasts", "Podcasts", 7),
)


def _kind_folders() -> dict[str, tuple[str, ...]]:
    """Folder names (any case) that already mean a library kind: the names the one-time library passes accept
    (``library.add_books_library`` & co., ``magazines.LIBRARY_FOLDERS``) and the Dump's kind folders
    (``library.DUMP_HINTS``), plus "Comics"."""
    from .library import DUMP_HINTS
    from .magazines import LIBRARY_FOLDERS

    return {
        KIND_COMIC: ("comics", "comic", "komiksy"),
        KIND_MANGA: DUMP_HINTS["Manga"],
        KIND_ARTBOOK: DUMP_HINTS["Artbooks"],
        KIND_BOOK: tuple(dict.fromkeys(DUMP_HINTS["Books"] + ("ebooks", "e-books"))),
        KIND_AUDIOBOOK: tuple(dict.fromkeys(DUMP_HINTS["Audiobooks"] + ("audio books",))),
        KIND_VIDEO: DUMP_HINTS["Videos"],
        KIND_MAGAZINE: tuple(dict.fromkeys(DUMP_HINTS["Magazines"] + LIBRARY_FOLDERS)),
        KIND_PODCAST: ("podcasts", "podcast", "podcasty"),  # = podcasts.LIBRARY_FOLDERS
        KIND_ARTICLE: ("articles", "article", "artykuly", "artykuły"),  # = articles.LIBRARY_FOLDERS
        KIND_WATCH: ("watch later", "watch-later", "watchlater", "do obejrzenia"),  # = watch_later.LIBRARY_FOLDERS
        "dump": ("dump", "inbox"),
        "trash": ("_trash", "trash"),
    }


# The one-time start passes of main.bootstrap: a fresh install's Finish marks them done (they fix data of older
# versions, and the library ones would add libraries the user did not tick). tests/test_setup_wizard.py checks the
# list against main.bootstrap.
FRESH_INSTALL_PASSES = ("placeholder_numbers", "dump_manga_direction", "volume_authors_rollback",
                        "cached_volume_authors", "books_library", "artbooks_book_format", "audiobooks_library",
                        "videos_library", "magazines_library", "dump_cover_origin", "book_marks",
                        settings_store.OLD_DEFAULTS_PASS, settings_store.BOOK_TYPES_PASS,
                        install_language.PASS)


# --- disks ------------------------------------------------------------------------------------------------------

NETWORK_FS = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "sshfs", "fuse.rclone", "davfs", "fuse.davfs2",
              "glusterfs", "fuse.glusterfs", "ceph", "fuse.s3fs", "9p", "afs")


def is_network(fstype: str) -> bool:
    return fstype.lower() in NETWORK_FS


def read_mounts(text: str | None = None) -> list[dict]:
    """Every line of /proc/mounts as {mount, source, fstype} (``text`` for tests)."""
    if text is None:
        try:
            text = Path("/proc/mounts").read_text()
        except OSError:
            return []
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        out.append({"mount": parts[1].replace("\\040", " "), "source": parts[0], "fstype": parts[2]})
    return out


def _exists(path: Path) -> bool:
    """``path.exists()`` that answers False instead of raising (a path under a folder the app may
    not enter raised PermissionError, a 500 of check-path)."""
    return os.path.exists(path)


def _existing(path: Path) -> Path:
    """``path`` or its nearest existing parent."""
    p = path
    while not _exists(p) and p != p.parent:
        p = p.parent
    return p


def mount_of(path: str | Path, mounts: list[dict] | None = None) -> dict:
    """The mount a path lives on (the longest mount point above it; resolved, so symlinks count)."""
    mounts = read_mounts() if mounts is None else mounts
    p = Path(os.path.normpath(Path(path)))
    try:
        found = _existing(p)
        real = os.path.join(os.path.realpath(found), str(p.relative_to(found))) if p != found \
            else os.path.realpath(found)
    except (OSError, ValueError):
        real = str(p)
    real = os.path.normpath(real)
    best = {"mount": "/", "source": "", "fstype": ""}
    for m in mounts:
        mp = m["mount"].rstrip("/") or "/"
        if (real == mp or real.startswith(mp.rstrip("/") + "/") or mp == "/") and len(mp) >= len(best["mount"]):
            best = m | {"mount": mp}
    return best


def rotational(source: str, sys_root: str = "/sys") -> str:
    """"ssd", "hdd" or "unknown" for a mount's source device (a partition asks its disk; LVM/RAID devices answer
    for themselves when the kernel knows; anything else, a ZFS dataset, an overlay: unknown)."""
    if not source.startswith("/dev/"):
        return "unknown"
    try:
        name = Path(os.path.realpath(source)).name
        block = Path(sys_root) / "class" / "block" / name
        if (block / "partition").is_file():
            name = Path(os.path.realpath(block)).parent.name
        value = (Path(sys_root) / "block" / name / "queue" / "rotational").read_text().strip()
    except OSError:
        return "unknown"
    return {"0": "ssd", "1": "hdd"}.get(value, "unknown")


def writable(path: Path) -> bool:
    """The app's user may create files there (the folder, or for a missing one the parent it would be made in)."""
    p = _existing(path)
    return os.path.isdir(p) and os.access(p, os.W_OK | os.X_OK)


def _usage(path: Path) -> tuple[int, int] | None:
    try:
        u = shutil.disk_usage(_existing(path))
        return u.free, u.total
    except OSError:
        return None


def describe_path(path: str | Path, mounts: list[dict] | None = None) -> dict:
    """Where a folder lives: its mount, file system, network share, SSD/HDD, free space, writable, and whether it is
    only inside the container (Docker's overlay root: lost with the next image)."""
    mounts = read_mounts() if mounts is None else mounts
    p = Path(path)
    m = mount_of(p, mounts)
    usage = _usage(p)
    return {
        "path": str(p),
        "exists": os.path.isdir(p),
        "writable": writable(p),
        "mount": m["mount"],
        "fstype": m["fstype"],
        "network": is_network(m["fstype"]),
        "disk": rotational(m["source"]),
        "free": usage[0] if usage else None,
        "total": usage[1] if usage else None,
        "in_container": m["mount"] == "/" and m["fstype"] == "overlay",
    }


def mounts() -> dict:
    """GET /api/setup/mounts: the disks the container sees (the reader cache's list: data folder plus every other
    mounted volume), each described, plus the data folder (SQLite on a network share is a warning) and the app user."""
    from .reader_cache import _mount_points

    cfg = get_config()
    table = read_mounts()
    seen: set[str] = set()
    disks = []
    for mount in [*_mount_points()]:
        if mount in seen or not os.path.isdir(mount):
            continue
        seen.add(mount)
        disks.append(describe_path(mount, table))
    data = describe_path(cfg.data_dir, table)
    return {
        "disks": disks,
        "data": data | {"sqlite_warning": data["network"]},
        "library": describe_path(cfg.library_dir, table),
        "uid": os.getuid() if hasattr(os, "getuid") else None,
        "gid": os.getgid() if hasattr(os, "getgid") else None,
    }


def suggestions(path: Path) -> list[dict]:
    """Folders right under ``path`` whose names say a library kind ("Komiksy", "ebooks", "Audiobooki", "Dump")."""
    out = []
    try:
        entries = sorted((e for e in path.iterdir() if e.is_dir()), key=lambda e: e.name.lower())
    except OSError:
        return out
    table = _kind_folders()
    for entry in entries:
        for kind, names in table.items():
            if entry.name.lower() in names:
                out.append({"kind": kind, "name": entry.name, "path": str(entry)})
                break
    return out


# the problems ``check_path`` answers with ok: false (the frontend translates them)
ABSOLUTE_PATH = "Use an absolute path (e.g. /library/Comics)"
BAD_CHARACTER = "The path contains a character a folder name cannot have"
NOT_A_FOLDER = "This is a file, not a folder"
MUST_EXIST = "An in-place library uses a folder that is already there: the app creates nothing in it"
CANNOT_READ = "The app cannot read this folder (check PUID/PGID or the folder's owner)"
CANNOT_CREATE = "The folder does not exist and the app cannot create it (no write access to the folder above it)"


def _expanded(raw: str) -> Path:
    """``raw`` with ``~`` expanded. A NUL byte (ValueError from every file call) and an unknown
    user's ``~name`` (RuntimeError) were 500s: SetupError with the problem now."""
    if "\x00" in raw:
        raise SetupError(BAD_CHARACTER)
    try:
        return Path(raw).expanduser()
    except RuntimeError:  # "~nosuchuser/x": no such home folder, so not an absolute path either
        raise SetupError(ABSOLUTE_PATH) from None


def check_path(value: str, library_root: str | None = None, mode: str = LIBRARY_MANAGED) -> dict:
    """POST /api/setup/check-path: an absolute folder described, whether it shares a file system with
    ``library_root`` (the trash must, and so should the Dump: a move there is a rename, not a copy), and the folders
    under it that look like libraries. Ok false with the ``problem`` for a path that is a file, or
    a missing folder whose nearest existing parent the app cannot create it in."""
    try:
        p = _expanded(str(value or "").strip())
    except SetupError as exc:
        return {"ok": False, "problem": str(exc)}
    if not p.is_absolute():
        return {"ok": False, "problem": ABSOLUTE_PATH}
    p = Path(os.path.normpath(p))
    problem = None
    if os.path.lexists(p) and not os.path.isdir(p):
        problem = NOT_A_FOLDER
    elif mode == LIBRARY_IN_PLACE:  # read only: the folder must be there; it never has to be writable
        if not _exists(p):
            problem = MUST_EXIST
        elif not os.access(p, os.R_OK | os.X_OK):
            problem = CANNOT_READ
    elif not _exists(p) and not writable(p):
        problem = CANNOT_CREATE
    out = describe_path(p) | {"ok": problem is None, "problem": problem,
                              "suggestions": suggestions(p) if os.path.isdir(p) else []}
    if library_root:
        try:
            root = _expanded(str(library_root).strip())
            out["same_fs"] = os.stat(_existing(p)).st_dev == os.stat(_existing(root)).st_dev
        except (OSError, ValueError):  # SetupError is a ValueError
            out["same_fs"] = None
    return out


def prefills() -> dict:
    """The folders the RC_* environment gives (the wizard's starting values)."""
    cfg = get_config()
    lib = cfg.library_dir
    return {
        "library_dir": str(lib),
        "dump_dir": str(cfg.dump_dir or lib / "Dump"),
        "trash_dir": str(cfg.trash_dir or lib / "_Trash"),
        "data_dir": str(cfg.data_dir),
        "reader_cache_dir": str(cfg.reader_cache_dir) if cfg.reader_cache_dir else None,
        "thumbs_dir": str(cfg.thumbs_dir) if cfg.thumbs_dir else None,
        "comicvine_key_set": bool(cfg.comicvine_api_key),
        "allow_registration": cfg.allow_registration,
        "watch_enabled": cfg.watch_enabled,
        # the optional kinds too (the wizard offers them unticked)
        "libraries": [{"kind": kind, "name": name, "path": str(lib / folder)}
                      for kind, name, folder, _order in DEFAULT_LIBRARIES + OPTIONAL_LIBRARIES],
        # Articles: asked by a question of its own (yes/no), never in the list of library kinds
        "articles_path": str(lib / "Articles"),
        # EXPERIMENTAL Watch later: asked by a question of its own (yes/no, off by default)
        "watch_later_path": str(lib / "YouTube"),  # = watch_later.DEFAULT_FOLDER
        # Extras: the defaults the extra screens start from
        "ocr_langs": cfg.ocr_langs,  # RC_OCR_LANGS; empty = the wizard offers English + the chosen language
        "ocr_available": ocr_languages(),
        "cookie_secure": cfg.cookie_secure,
        "https_supervised": os.environ.get("RC_SUPERVISED") == "1",
        "https_port": public_ports()[1],
        "https_listen_port": listen_ports()[1],  # inside the container: the wizard shows the line that publishes it
        "auto_backup_days": _setting_default("auto_backup_days"),
        "backup_keep": _setting_default("backup_keep"),
    }


def _setting_default(key: str):
    from ..settings_store import _defaults

    return _defaults()[key]


# the tesseract languages the image installs (Dockerfile: tesseract-ocr-eng, -pol, -jpn); used when the
# tesseract command cannot be asked (a development machine without it)
IMAGE_OCR_LANGS = ("eng", "pol", "jpn")
_ocr_cache: list[str] | None = None  # asked once per process, not on every status call


def ocr_languages(run=None) -> list[str]:
    """The languages tesseract has here (``tesseract --list-langs``; "osd" is not a language), else the image's.
    ``GET /api/setup/status`` (anonymous while setup is pending) asked tesseract on every call; the
    answer is kept for the process's lifetime now (``run``, tests only, bypasses the cache)."""
    import subprocess

    global _ocr_cache
    if run is None and _ocr_cache is not None:
        return list(_ocr_cache)
    found = list(IMAGE_OCR_LANGS)
    try:
        proc = (run or subprocess.run)(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=10)
        lines = (proc.stdout or "").splitlines()[1:]  # the first line is "List of available languages ..."
        langs = sorted({ln.strip() for ln in lines if ln.strip() and ln.strip() != "osd" and " " not in ln.strip()})
        if langs:
            found = langs
    except (OSError, subprocess.SubprocessError):
        pass
    if run is None:
        _ocr_cache = found
    return list(found)


# --- memory and the local AI configurations ---------------------------------------------------------------------

GB = 1024 ** 3


def _read_int(path: Path) -> int | None:
    try:
        raw = path.read_text().strip()
    except OSError:
        return None
    if raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 < value < 2 ** 60 else None  # cgroup v1 says "no limit" with a huge number


def memory_info(meminfo: str = "/proc/meminfo", cgroup: str = "/sys/fs/cgroup") -> dict:
    """The memory the container may use, in bytes: /proc/meminfo's total and available, each capped by the cgroup
    limit when it is lower (v2 ``memory.max`` / ``memory.current``, v1 ``memory/memory.limit_in_bytes`` /
    ``memory.usage_in_bytes``). ``limited``: a cgroup limit is the cap."""
    total = available = None
    try:
        for line in Path(meminfo).read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                kb = int(rest.split()[0]) * 1024
                if key == "MemTotal":
                    total = kb
                else:
                    available = kb
    except (OSError, ValueError, IndexError):
        pass
    root = Path(cgroup)
    limit = _read_int(root / "memory.max")
    used = _read_int(root / "memory.current") if limit else None
    if limit is None:
        limit = _read_int(root / "memory" / "memory.limit_in_bytes")
        used = _read_int(root / "memory" / "memory.usage_in_bytes") if limit else None
    limited = bool(limit and (total is None or limit < total))
    if limited:
        total = limit
        if used is not None:
            available = min(available, limit - used) if available is not None else limit - used
        elif available is not None:
            available = min(available, limit)
    return {"total": total, "available": available, "limited": limited}


def gpu_hint(dev: str = "/dev") -> dict:
    """Only a hint: an NVIDIA device or a DRI render node passed into the container."""
    root = Path(dev)
    try:
        nvidia = any(p.name.startswith("nvidia") for p in root.iterdir())
    except OSError:
        nvidia = False
    return {"nvidia": nvidia, "dri": (root / "dri").is_dir()}


# The three local AI configurations of "Create one for me": FIXED, never computed. Tags checked on
# ollama.com/library at the time of writing (gemma3:4b 3.4 GB, qwen2.5vl:7b 6.0 GB, gemma3:27b 17 GB, all "Text, Image").
# min_ram_gb = the memory the machine running RealLibrary + Ollama should have: the model loaded, plus room for the
# app, the operating system and the host's own services (a NAS runs its own). docs/setup.md lists the same table.
LOCAL_AI_CONFIGS = (
    {"id": "small", "name": "Small", "model": "gemma3:4b", "download_gb": 3.4, "min_ram_gb": 8, "vision": True,
     "good_for": "File names, series and numbers, short descriptions; reads covers.",
     "limits": "Slow on a CPU (often a minute or more per comic); makes more mistakes with unusual names; "
               "no web search."},
    {"id": "medium", "name": "Medium", "model": "qwen2.5vl:7b", "download_gb": 6.0, "min_ram_gb": 16, "vision": True,
     "good_for": "Better at reading covers and at strict JSON answers; a good default for a home server.",
     "limits": "Minutes per comic on a CPU without a graphics card; no web search."},
    {"id": "large", "name": "Large", "model": "gemma3:27b", "download_gb": 17.0, "min_ram_gb": 32, "vision": True,
     "good_for": "The best quality of the three: descriptions, tricky names, covers.",
     "limits": "Very slow without a graphics card (several minutes per comic); needs a lot of memory; "
               "no web search."},
)


def local_ai_proposals(total_bytes: int | None) -> dict:
    """The three configurations marked for a machine with ``total_bytes`` of memory: the largest that fits is
    "recommended", the ones needing more are "not supported" (with the reason). Below the Small minimum nothing can
    be created (``can_create`` false). Unknown memory: none recommended, all offered."""
    have = round(total_bytes / GB, 1) if total_bytes else None
    out = []
    fits = [c for c in LOCAL_AI_CONFIGS if have is not None and have >= c["min_ram_gb"]]
    best = fits[-1]["id"] if fits else None
    for c in LOCAL_AI_CONFIGS:
        entry = dict(c)
        if have is None:
            entry |= {"status": "unknown", "reason": "The memory could not be read."}
        elif c["id"] == best:
            entry |= {"status": "recommended",
                      "reason": f"Fits in your {have:g} GB with room for the app and the operating system."}
        elif have >= c["min_ram_gb"]:
            entry |= {"status": "supported", "reason": f"Fits in your {have:g} GB."}
        else:
            entry |= {"status": "not_supported", "reason": f"Needs {c['min_ram_gb']} GB, you have {have:g} GB."}
        out.append(entry)
    return {"ram_gb": have, "can_create": have is None or have >= LOCAL_AI_CONFIGS[0]["min_ram_gb"],
            "configs": out}


def machine() -> dict:
    """GET /api/setup/machine: memory, CPUs and a GPU hint of the machine RealLibrary runs on, with the marked local
    AI configurations."""
    mem = memory_info()
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count()
    return {"memory": mem, "cpus": cpus, "gpu": gpu_hint(), **local_ai_proposals(mem["total"])}


# --- AI: an unsaved provider, Ollama ----------------------------------------------------------------------------

def test_ai(kind: str, base_url: str = "", api_key: str = "", model: str = "") -> list[str]:
    """POST /api/setup/ai/test: the model list of a provider that is not saved yet (also the connection test).
    Raises ai.AIError with the reason."""
    from .. import settings_store
    from . import ai

    if kind not in settings_store.AI_KINDS:
        raise ai.AIError("Unknown AI provider")
    settings = {"ai_provider": kind, "ai_api_key": api_key.strip(), "ai_model": model.strip(),
                "ai_base_url": base_url.strip(), "_provider_id": "setup-test",
                "_provider_label": settings_store.AI_KINDS[kind]}
    return ai.list_models(settings)


def test_ai_details(kind: str, api_key: str = "") -> list[dict]:
    """OpenRouter's model list with prices, context and image input (the wizard's picker)."""
    from . import ai

    return ai.openrouter_models({"ai_provider": "openrouter", "ai_api_key": api_key.strip()})


def ollama_root(url: str) -> str:
    """Ollama's own API lives at the server root; the app talks to its OpenAI-compatible "/v1"."""
    url = (url or "").strip().rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


def ollama_status(url: str, *, client=None) -> dict:
    """Is an Ollama server answering at ``url``: {reachable, version, models, error}."""
    import httpx

    client = client or httpx
    root = ollama_root(url)
    try:
        version = client.get(f"{root}/api/version", timeout=5).json().get("version")
        tags = client.get(f"{root}/api/tags", timeout=10).json().get("models") or []
    except Exception as exc:  # noqa: BLE001 - any failure means "not there (yet)"
        return {"reachable": False, "version": None, "models": [], "error": str(exc)[:200]}
    return {"reachable": True, "version": version, "models": [m.get("name") for m in tags if m.get("name")],
            "error": None}


_pull_lock = threading.Lock()
_pull: dict = {"state": "idle"}
# the download had no timeout, so a dead connection stayed "running" for ever and every later
# start answered with that stale state. Connect 10 s; read: the longest silence between two progress lines (Ollama
# sends one every fraction of a second while downloading; checking the sha256 of a 17 GB model on a slow disk is the
# longest quiet part, hence more than the 120 s first thought of)
PULL_CONNECT_TIMEOUT = 10.0
PULL_READ_TIMEOUT = 300.0
PULL_BUSY = "Another model is being downloaded; wait until it ends, then try again."


class PullBusy(RuntimeError):
    pass


def pull_state() -> dict:
    with _pull_lock:
        return dict(_pull)


def _set_pull(**values) -> None:
    with _pull_lock:
        _pull.update(values)


def pull_model(url: str, model: str, *, client=None) -> dict:
    """Downloads ``model`` into the Ollama server at ``url`` (its POST /api/pull, streamed lines of progress) in this
    thread, keeping the progress for ``pull_state``. Returns the final state."""
    import json

    import httpx

    client = client or httpx
    root = ollama_root(url)
    _set_pull(state="running", model=model, url=root, status="starting", completed=0, total=0, error=None)
    timeout = httpx.Timeout(PULL_READ_TIMEOUT, connect=PULL_CONNECT_TIMEOUT)
    try:
        with client.stream("POST", f"{root}/api/pull", json={"model": model, "stream": True}, timeout=timeout) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"Ollama answered {resp.status_code}")
            for line in resp.iter_lines():
                if not line.strip():
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    raise RuntimeError(str(msg["error"]))
                _set_pull(status=msg.get("status") or "", completed=int(msg.get("completed") or 0),
                          total=int(msg.get("total") or 0))
                if msg.get("status") == "success":
                    _set_pull(state="done")
        if pull_state()["state"] != "done":
            raise RuntimeError("The download ended without success")
    except Exception as exc:  # noqa: BLE001 - shown to the user, who can try again
        log.warning("Ollama model download %s failed: %s", model, exc)
        _set_pull(state="error", error=str(exc)[:300])
    return pull_state()


def start_pull(url: str, model: str) -> dict:
    """Starts ``pull_model`` in a thread of its own (the job queue does not run during setup); one at a time. The same
    model on the same server while it runs: its state (a second click). Another model or server
    while one runs raises PullBusy (``PULL_BUSY``) instead of answering with the other download's state."""
    root = ollama_root(url)
    with _pull_lock:
        if _pull.get("state") == "running":
            if _pull.get("model") == model and _pull.get("url") == root:
                return dict(_pull)
            raise PullBusy(PULL_BUSY)
        _pull.clear()
        _pull.update(state="running", model=model, url=root, status="starting", completed=0, total=0, error=None)
    threading.Thread(target=pull_model, args=(url, model), name="ollama-pull", daemon=True).start()
    return pull_state()


# --- Finish -----------------------------------------------------------------------------------------------------

class SetupError(ValueError):
    pass


def _norm(value, what: str) -> Path:
    raw = str(value or "").strip()
    if not raw:
        raise SetupError(f"{what}: a folder is required")
    try:
        p = _expanded(raw)  # a NUL byte or "~nosuchuser" was a 500
    except SetupError as exc:
        raise SetupError(f"{what}: {str(exc)[:1].lower()}{str(exc)[1:]}") from None
    if not p.is_absolute():
        raise SetupError(f"{what}: use an absolute path (e.g. /library/Comics)")
    p = Path(os.path.normpath(p))
    if p == Path(p.anchor):
        raise SetupError(f"{what}: the root folder cannot be used")
    return p


def _overlap(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def plan_libraries(libraries: list, dump_path, trash_path, existing: list[tuple[str, str]],
                   mode: str = LIBRARY_MANAGED) -> dict:
    """The libraries to create, checked without touching the disk: kinds, names, absolute paths, no two overlapping
    (also with ``existing`` (name, path) rows not named again), the trash apart from all of them. Unticked entries
    (``enabled`` false) are left out. ``mode``: the mode of every library (an entry's own ``mode`` wins). With no
    managed library the Dump is left out (``dump`` None: nothing could be filed from it) and the trash is optional
    (empty: ``<data>/trash``, used only for the user's own files and notes kept in the data folder). Raises
    SetupError."""
    if not isinstance(libraries, list):
        raise SetupError("libraries: a list is required")
    if mode not in LIBRARY_MODES:
        raise SetupError("mode: managed or in_place")
    chosen = []
    for entry in libraries:
        if not isinstance(entry, dict):
            raise SetupError("libraries: each entry must be an object")
        if entry.get("enabled") is False:
            continue
        kind = entry.get("kind")
        if kind not in LIBRARY_KINDS:
            raise SetupError(f"Unknown library kind: {kind}")
        name = str(entry.get("name") or "").strip()[:128]
        if not name:
            raise SetupError("Every library needs a name")
        lib_mode = entry.get("mode") or mode
        if lib_mode not in LIBRARY_MODES:
            raise SetupError("mode: managed or in_place")
        if kind in (KIND_ARTICLE, KIND_WATCH):  # the app writes every saved article / video into it: always managed
            lib_mode = LIBRARY_MANAGED
        chosen.append({"kind": kind, "name": name, "path": _norm(entry.get("path"), name), "mode": lib_mode,
                       **({"language": entry["language"]} if entry.get("language") in ("en", "pl") else {})})
    if not chosen:
        raise SetupError("Choose at least one library")
    if sum(1 for c in chosen if c["kind"] == KIND_ARTICLE) > 1:
        raise SetupError("Only one Articles library")
    if sum(1 for c in chosen if c["kind"] == KIND_WATCH) > 1:
        raise SetupError("Only one YouTube library")
    # the Dump files into the other libraries (an Articles library has its own inbox); the trash takes an article
    # deleted from any managed library
    managed = any(c["mode"] == LIBRARY_MANAGED and c["kind"] not in (KIND_ARTICLE, KIND_WATCH) for c in chosen)
    dump = _norm(dump_path, "Dump") if managed else None
    if managed or str(trash_path or "").strip() or any(c["kind"] in (KIND_ARTICLE, KIND_WATCH) for c in chosen):
        trash = _norm(trash_path, "Trash")
    else:
        trash = Path(os.path.normpath(get_config().data_dir / "trash"))
    named = [(c["name"], c["path"]) for c in chosen] + ([("Dump", dump)] if dump is not None else [])
    paths = {str(p) for _n, p in named}
    named += [(n, Path(p)) for n, p in existing if p not in paths]
    for i, (n1, p1) in enumerate(named):
        for n2, p2 in named[i + 1:]:
            if _overlap(p1, p2):
                raise SetupError(f"Folders overlap: \"{n1}\" ({p1}) and \"{n2}\" ({p2})")
    for n, p in named:
        if _overlap(trash, p):
            raise SetupError(f"The trash folder overlaps \"{n}\" ({p})")
    return {"libraries": chosen, "dump": dump, "trash": trash}


# Record identity after creation. A path may already belong to another process on a shared disk.
Created = tuple[Path, os.stat_result]


def _mkdirs(folder: Path, created: list[Created]) -> None:
    if folder.is_dir():
        return
    if folder != folder.parent:
        _mkdirs(folder.parent, created)
    try:
        folder.mkdir()
    except FileExistsError:
        if not folder.is_dir():
            raise
    else:
        created.append((folder, folder.lstat()))


def remove_created(created: list[Created]) -> None:
    """Only undo our own successful creations, deepest first. Never follow or remove a link."""
    import stat

    for p, original in reversed(created):
        try:
            current = p.lstat()
            if not os.path.samestat(current, original) or stat.S_ISLNK(current.st_mode):
                continue
            if stat.S_ISDIR(original.st_mode):
                p.rmdir()
            elif stat.S_ISREG(original.st_mode) and current.st_mtime_ns == original.st_mtime_ns:
                p.unlink()
        except OSError:
            pass
    created.clear()


def make_folders(plan: dict, created: list[Created] | None = None) -> list[Created]:
    """Creates the library folders, the Dump with its kind folders and the trash, and checks the trash is on the disk
    of a library (a move to the trash is a rename there). Raises SetupError naming the folder. Returns (in ``created``) what it made, and on a refusal takes it away again before raising."""
    from .library import missing_dump_hints

    created = [] if created is None else created
    mine = len(created)
    try:
        for entry in plan["libraries"]:  # in place: the folder must be there and readable; nothing is made in it
            if entry.get("mode") != LIBRARY_IN_PLACE:
                continue
            folder = entry["path"]
            if not os.path.isdir(folder):
                raise SetupError(f"{folder}: {MUST_EXIST}")
            if not os.access(folder, os.R_OK | os.X_OK):
                raise SetupError(f"The app cannot read {folder}: check PUID/PGID or the folder's owner")
        folders = [c["path"] for c in plan["libraries"] if c.get("mode") != LIBRARY_IN_PLACE]
        folders += [plan["dump"]] if plan.get("dump") is not None else []
        for folder in folders:
            try:
                _mkdirs(folder, created)
            except (OSError, ValueError) as exc:
                raise SetupError(f"Cannot create {folder}: {getattr(exc, 'strerror', None) or exc}") from None
            if not os.access(folder, os.W_OK | os.X_OK):
                raise SetupError(f"The app cannot write to {folder}: check PUID/PGID or the folder's owner")
        for entry in plan["libraries"]:  # an Articles library's inbox (files dropped there are saved)
            if entry["kind"] == KIND_ARTICLE:
                from .articles import inbox_of

                try:
                    _mkdirs(inbox_of(entry["path"], entry.get("language")), created)
                except OSError as exc:
                    log.warning("Cannot create the inbox of %s: %s", entry["path"], exc)
        if plan.get("dump") is not None:
            kinds = {c["kind"] for c in plan["libraries"] if c.get("mode") != LIBRARY_IN_PLACE}
            for folder in missing_dump_hints(plan["dump"], kinds):
                try:
                    _mkdirs(folder, created)
                except OSError as exc:
                    log.warning("Cannot create %s: %s", folder, exc)
        trash = plan["trash"]
        try:
            device = os.stat(_existing(trash)).st_dev
        except (OSError, ValueError) as exc:
            raise SetupError(f"Cannot read the trash folder: {exc}") from None
        if folders and device not in {os.stat(f).st_dev for f in folders}:
            raise SetupError("The trash folder must be on the same disk as a library (a folder elsewhere, e.g. inside "
                             "the container, would be lost on the next update)")
        try:
            _mkdirs(trash, created)
        except (OSError, ValueError) as exc:
            raise SetupError(f"Cannot create {trash}: {getattr(exc, 'strerror', None) or exc}") from None
    except SetupError:
        undo = created[mine:]
        remove_created(undo)
        del created[mine:]
        raise
    return created


def pick_disk(library_paths: list[str], kind: str, mount: str | None) -> dict | None:
    """The listed disk ``mount`` for the reader cache (kind "reader") or the thumbnails folder ("thumbs"), checked
    without touching it (before anything of the Finish is made). None / "" = leave the default."""
    from . import reader_cache

    if not mount:
        return None
    disk = next((d for d in reader_cache.candidates(library_paths, kind) if d["mount"] == mount), None)
    if disk is None:
        raise SetupError("That disk is not available to the app")
    return disk


def apply_disk(db, kind: str, disk: dict | None, created: list[Created]) -> str | None:
    """The reader cache or the thumbnails folder on ``disk`` (from ``pick_disk``): the folder marked (what it makes is
    noted in ``created``) and the settings stored (no commit). A fresh install has nothing to move. Returns the value
    for ``use_disk`` (the in-memory folder, set after the commit), or None when ``disk`` is None."""
    from .. import settings_store
    from ..config import READER_MARKER, THUMBS_MARKER
    from . import reader_cache

    if disk is None:
        return None
    cfg = get_config()
    folder = Path(disk["folder"])
    marker = folder / (READER_MARKER if kind == "reader" else THUMBS_MARKER)
    try:
        _mkdirs(folder, created)
        if not os.path.lexists(marker):
            reader_cache.mark(folder, kind, exclusive=True)
            created.append((marker, marker.lstat()))
        elif marker.is_symlink() or not marker.is_file():
            raise SetupError(f"Invalid cache marker: {marker}")
    except OSError as exc:
        raise SetupError(f"Cannot write to {folder}: {exc.strerror or exc}") from None
    env_dir = cfg.reader_cache_dir if kind == "reader" else cfg.thumbs_dir
    value = "" if disk["is_data"] and not env_dir else str(folder)
    if kind == "reader":
        settings_store.set_setting(db, "reader_cache_path", value)
        settings_store.set_setting(db, "_reader_cache_marked", str(folder))
    else:
        settings_store.set_setting(db, "thumbs_path", value)
        settings_store.set_setting(db, "_thumbs_marked", str(folder))
    return value


def use_disk(kind: str, value: str | None) -> None:
    """The folder ``apply_disk`` stored, in use at once (memory; after the Finish's commit)."""
    from ..config import set_reader_override, set_thumbs_override

    if value is None:
        return
    (set_reader_override if kind == "reader" else set_thumbs_override)(value or None)
