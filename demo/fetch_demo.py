#!/usr/bin/env python3
"""Fetch the RealLibrary demo library: works that are free in the United States and in the European Union.

Everything this script downloads is listed in ``manifest.json`` next to it, with the address it comes from, its
SHA-256 and the reason it is free. The script is a developer tool for screenshots and try-outs; it is not part of
the application, which downloads no content.

    python3 demo/fetch_demo.py --dest ./demo-library

What it does, one file after another (no parallel requests):

* downloads each file to ``<name>.part``, checks its SHA-256 and only then gives it its name; a wrong hash stops the
  run and leaves no half file behind;
* skips files that are already there with the right hash, so an interrupted run can simply be started again;
* builds the files the manifest describes as built: comic archives (CBZ) from single page scans, and silent films
  cut from a longer file with ``ffmpeg`` (sound track and modern leader removed).

Standard library only (Python 3.11+). ``ffmpeg`` is needed only for the entries with the ``ffmpeg`` recipe.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

USER_AGENT = "reallibrary-demo-fetch/1.0 (python-urllib)"
HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / "manifest.json"
KINDS = ("comic", "book", "magazine", "audiobook", "video")
RECIPES = ("cbz", "ffmpeg")
CHUNK = 1 << 20
RETRY_STATUS = (429, 500, 502, 503, 504)
RETRY_WAITS = (5, 20, 60)  # seconds before the 2nd, 3rd and 4th try
# the rule the list was checked against (see README.md): every creator died in or before this year (EU: life + 70),
# and the work was published before the second year (US: 95 years after publication)
EU_LAST_DEATH_YEAR = 1955
US_PUBLISHED_BEFORE = 1931
ZIP_TIME = (1980, 1, 1, 0, 0, 0)  # the same archive bytes on every machine


class FetchError(Exception):
    """A problem the user should read as one plain line."""


# --- manifest -----------------------------------------------------------------------------------------------------

def load_manifest(path: Path) -> dict:
    try:
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise FetchError(f"cannot read the manifest {path}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise FetchError(f"the manifest {path} is not valid JSON: {exc}") from exc
    problems = validate_manifest(manifest)
    if problems:
        raise FetchError("the manifest is not valid:\n  " + "\n  ".join(problems))
    return manifest


def _is_sha256(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _is_http(value) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://")) and " " not in value


def _safe_relative(value) -> bool:
    """A path that stays inside the destination folder: relative, forward slashes, no ``..``."""
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        return False
    parts = value.split("/")  # the raw parts: PurePosixPath would drop "." and doubled slashes
    return all(part not in ("", ".", "..") for part in parts) and ":" not in parts[0]


def validate_manifest(manifest) -> list[str]:
    """Every problem of a manifest as a plain sentence; an empty list means it can be used."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list) or not manifest["items"]:
        return ["the manifest must be an object with a non-empty \"items\" list"]
    problems: list[str] = []
    seen: dict[str, int] = {}
    for number, item in enumerate(manifest["items"], 1):
        if not isinstance(item, dict):
            problems.append(f"item {number}: not an object")
            continue
        where = f"item {number} ({item.get('dest') or item.get('title') or '?'})"

        def bad(text: str) -> None:
            problems.append(f"{where}: {text}")

        if item.get("kind") not in KINDS:
            bad(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(item.get("title"), str) or not item["title"].strip():
            bad("title is missing")
        if not isinstance(item.get("published"), int):
            bad("published must be a year")
        if not _is_http(item.get("page_url")):
            bad("page_url must be an http(s) address")
        dest = item.get("dest")
        if not _safe_relative(dest):
            bad("dest must be a relative path inside the library (no .., no backslashes)")
        elif dest.casefold() in seen:
            bad(f"dest is used twice (also by item {seen[dest.casefold()]})")
        else:
            seen[dest.casefold()] = number
        status = item.get("status")
        if status != "CC0" and not (isinstance(status, dict) and all(
                isinstance(status.get(key), str) and status[key].strip() for key in ("us", "eu"))):
            bad("status must be \"CC0\" or an object with the sentences \"us\" and \"eu\"")
        creators = item.get("creators")
        if not isinstance(creators, list) or not creators:
            bad("creators must be a non-empty list")
        else:
            for creator in creators:
                if not isinstance(creator, dict) or not isinstance(creator.get("name"), str) or not creator["name"]:
                    bad("every creator needs a name")
                elif any(creator.get(key) is not None and not isinstance(creator[key], int)
                         for key in ("died", "died_before")):
                    bad(f"creator {creator['name']}: died must be a year or null")
        recipe = item.get("recipe")
        sources = item.get("built_from")
        if recipe is None:
            if sources is not None:
                bad("built_from needs a recipe")
            if not _is_http(item.get("source_url")):
                bad("source_url must be an http(s) address")
            if not _is_sha256(item.get("sha256")):
                bad("sha256 must be 64 lowercase hex digits")
            if not isinstance(item.get("size"), int) or item["size"] <= 0:
                bad("size must be a positive number of bytes")
            continue
        if recipe not in RECIPES:
            bad(f"recipe must be one of {', '.join(RECIPES)}")
            continue
        if not isinstance(sources, list) or not sources:
            bad("a built file needs a non-empty built_from list")
            continue
        for source in sources:
            if not isinstance(source, dict) or not _is_http(source.get("url")) or not _is_sha256(source.get("sha256")):
                bad("every built_from entry needs an http(s) url and a sha256")
                break
        if recipe == "ffmpeg":
            if len(sources) != 1:
                bad("the ffmpeg recipe takes exactly one source")
            options = item.get("ffmpeg", {})
            if not isinstance(options, dict) or any(key not in ("start", "end", "crop", "crf") for key in options):
                bad("ffmpeg options are start, end, crop and crf")
            elif any(not isinstance(options[key], (int, float)) for key in ("start", "end", "crf") if key in options):
                bad("ffmpeg start, end and crf must be numbers")
            elif "crop" in options and not (isinstance(options["crop"], str)
                                            and all(part.isdigit() for part in options["crop"].split(":"))):
                bad("ffmpeg crop must look like 960:720 or 960:720:160:0")
        elif not _is_sha256(item.get("sha256")):
            bad("a built comic archive needs its sha256 (the build is the same on every machine)")
    return problems


def rule_problems(manifest: dict) -> list[str]:
    """Entries that do not meet the rule of the demo library on their recorded facts: a creator without a death
    year or one after EU_LAST_DEATH_YEAR, or a publication year from US_PUBLISHED_BEFORE on. A creator may carry
    ``"dedication"`` instead of a death year (a living reader who gave the recording to the public domain), or
    ``"died_before"`` when no single year exists (the unsigned contributors of an 1857 magazine)."""
    problems = []
    for item in manifest["items"]:
        if item.get("status") == "CC0":
            continue
        if item["published"] >= US_PUBLISHED_BEFORE:
            problems.append(f"{item['dest']}: published in {item['published']}")
        for creator in item["creators"]:
            if creator.get("dedication"):
                continue
            died = creator.get("died")
            before = creator.get("died_before")  # no single year (unsigned contributors of an old issue): a limit
            if died is None and isinstance(before, int) and before <= EU_LAST_DEATH_YEAR + 1:
                continue
            if died is None or died > EU_LAST_DEATH_YEAR:
                problems.append(f"{item['dest']}: {creator['name']} died {died if died is not None else 'unknown'}")
    return problems


# --- files --------------------------------------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def has_hash(path: Path, sha256: str) -> bool:
    return path.is_file() and sha256_file(path) == sha256


def _open(url: str, *, sleep=time.sleep):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for wait in (*RETRY_WAITS, None):
        try:
            return urllib.request.urlopen(request, timeout=120)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS or wait is None:
                raise FetchError(f"download failed: HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if wait is None:
                raise FetchError(f"download failed: {getattr(exc, 'reason', exc)} for {url}") from exc
        print(f"  the server asked to wait, next try in {wait} s", flush=True)
        sleep(wait)
    raise AssertionError("unreachable")


def download(url: str, dest: Path, sha256: str, *, sleep=time.sleep) -> int:
    """``url`` into ``dest``, through ``<dest>.part``; the name appears only when the SHA-256 is right. Returns the
    size. A wrong hash or a broken transfer raises FetchError and leaves nothing behind."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    size = 0
    try:
        with _open(url, sleep=sleep) as response, open(part, "wb") as handle:
            while chunk := response.read(CHUNK):
                handle.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    except FetchError:
        part.unlink(missing_ok=True)
        raise
    except (OSError, urllib.error.URLError) as exc:
        part.unlink(missing_ok=True)
        raise FetchError(f"download failed: {exc} for {url}") from exc
    except BaseException:  # Ctrl-C included: no half file
        part.unlink(missing_ok=True)
        raise
    if digest.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise FetchError(
            f"wrong SHA-256 for {url}\n  expected {sha256}\n  got      {digest.hexdigest()} ({size} bytes)\n"
            "  The file at the source changed or the transfer was damaged; nothing was kept.")
    part.replace(dest)
    return size


def build_cbz(pages: list[tuple[str, Path]], dest: Path) -> None:
    """A comic archive of ``pages`` (name in the archive, file) in the given order. Stored without compression (the
    pages are already compressed) and with fixed dates and attributes, so the same pages give the same bytes."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as archive:
            for name, path in pages:
                info = zipfile.ZipInfo(name, ZIP_TIME)
                info.compress_type = zipfile.ZIP_STORED
                info.create_system = 3
                info.external_attr = 0o644 << 16
                archive.writestr(info, Path(path).read_bytes())
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    part.replace(dest)


def page_names(sources: list[dict]) -> list[str]:
    """Names of the pages inside a built archive: the ``name`` of each source, else 001.jpg, 002.jpg, ... with the
    extension of its address."""
    names = []
    for number, source in enumerate(sources, 1):
        suffix = PurePosixPath(source["url"].split("?")[0]).suffix.lower() or ".jpg"
        names.append(source.get("name") or f"{number:03d}{suffix}")
    return names


def ffmpeg_command(source: Path, dest: Path, options: dict) -> list[str]:
    """The ffmpeg call of the ``ffmpeg`` recipe: no sound, an optional cut (``start``/``end`` in seconds) and crop.
    Without a cut or crop the picture is copied as it is; with one it is encoded again (H.264)."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    if "start" in options:
        command += ["-ss", str(options["start"])]
    if "end" in options:
        command += ["-to", str(options["end"])]
    command += ["-i", str(source), "-an", "-sn", "-map_metadata", "-1", "-map_chapters", "-1"]
    if any(key in options for key in ("start", "end", "crop")):
        if "crop" in options:
            command += ["-vf", f"crop={options['crop']}"]
        command += ["-c:v", "libx264", "-preset", "medium", "-crf", str(options.get("crf", 22)), "-pix_fmt", "yuv420p"]
    else:
        command += ["-c:v", "copy"]
    return command + ["-movflags", "+faststart", "-f", "mp4", str(dest)]


def build_ffmpeg(source: Path, dest: Path, options: dict, *, run=subprocess.run) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        result = run(ffmpeg_command(source, part, options), capture_output=True, text=True)
        if result.returncode != 0 or not part.is_file() or part.stat().st_size == 0:
            raise FetchError(f"ffmpeg could not build {dest.name}: {(result.stderr or '').strip()[-400:] or 'no output'}")
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    part.replace(dest)


# --- the run ------------------------------------------------------------------------------------------------------

def cache_path(cache: Path, source: dict) -> Path:
    suffix = PurePosixPath(source["url"].split("?")[0]).suffix.lower()
    return cache / (source["sha256"] + suffix)


def needs_ffmpeg(items: list[dict], dest: Path) -> bool:
    return any(item.get("recipe") == "ffmpeg" and not (dest / item["dest"]).is_file() for item in items)


def fetch_item(item: dict, dest_root: Path, cache: Path, *, delay: float = 1.0, sleep=time.sleep,
               log=print) -> str:
    """One manifest entry into the library. Returns what happened: "kept", "downloaded" or "built"."""
    dest = dest_root / item["dest"]
    recipe = item.get("recipe")
    if recipe is None:
        if has_hash(dest, item["sha256"]):
            return "kept"
        download(item["source_url"], dest, item["sha256"], sleep=sleep)
        sleep(delay)
        return "downloaded"
    if recipe == "cbz" and has_hash(dest, item["sha256"]):
        return "kept"
    if recipe == "ffmpeg" and dest.is_file() and dest.stat().st_size > 0:
        return "kept"  # an encoder's output differs between versions: its source was checked when it was built
    files = []
    for source in item["built_from"]:
        path = cache_path(cache, source)
        if not has_hash(path, source["sha256"]):
            download(source["url"], path, source["sha256"], sleep=sleep)
            sleep(delay)
        files.append(path)
    if recipe == "cbz":
        build_cbz(list(zip(page_names(item["built_from"]), files)), dest)
        got = sha256_file(dest)
        if got != item["sha256"]:
            dest.unlink(missing_ok=True)
            raise FetchError(f"the built archive {item['dest']} has the SHA-256 {got}, the manifest says "
                             f"{item['sha256']}; nothing was kept.")
    else:
        build_ffmpeg(files[0], dest, item.get("ffmpeg", {}))
        if item.get("sha256") and sha256_file(dest) != item["sha256"]:
            log("  note: this ffmpeg wrote other bytes than the one the manifest was made with (the source matched)")
    return "built"


def fetch_all(manifest: dict, dest_root: Path, *, kinds: set[str] | None = None, cache: Path | None = None,
              keep_cache: bool = False, delay: float = 1.0, sleep=time.sleep, log=print) -> dict:
    items = [item for item in manifest["items"] if not kinds or item["kind"] in kinds]
    if needs_ffmpeg(items, dest_root) and shutil.which("ffmpeg") is None:
        raise FetchError("ffmpeg was not found, and the manifest has films that are cut with it. Install ffmpeg, or "
                         "leave the films out with --kind (for example: --kind comic --kind book).")
    cache = cache or dest_root.with_name(dest_root.name + ".fetch-cache")
    counts = {"kept": 0, "downloaded": 0, "built": 0}
    for number, item in enumerate(items, 1):
        log(f"[{number}/{len(items)}] {item['dest']}")
        done = fetch_item(item, dest_root, cache, delay=delay, sleep=sleep, log=log)
        counts[done] += 1
        log(f"  {done}")
    if not keep_cache and cache.is_dir():
        shutil.rmtree(cache)
    return counts


def check_all(manifest: dict, dest_root: Path, *, kinds: set[str] | None = None, log=print) -> list[str]:
    """Compare a fetched library with the manifest without any network access. Returns the problems."""
    problems = []
    for item in manifest["items"]:
        if kinds and item["kind"] not in kinds:
            continue
        dest = dest_root / item["dest"]
        if not dest.is_file():
            problems.append(f"missing: {item['dest']}")
        elif item.get("recipe") == "ffmpeg":
            log(f"present (built with ffmpeg, not compared): {item['dest']}")
        elif sha256_file(dest) != item["sha256"]:
            problems.append(f"wrong SHA-256: {item['dest']}")
        else:
            log(f"ok: {item['dest']}")
    return problems


# --- the table of README.md -----------------------------------------------------------------------------------------

KIND_HEADINGS = {"comic": "Comics", "book": "E-books", "magazine": "Magazines", "audiobook": "Audiobooks",
                 "video": "Films"}


def _creator_text(creator: dict) -> str:
    role = f", {creator['role']}" if creator.get("role") else ""
    if creator.get("died") is not None:
        return f"{creator['name']} (d. {creator['died']}{role})"
    if creator.get("died_before") is not None:
        return f"{creator['name']} (d. before {creator['died_before']}{role})"
    return f"{creator['name']} ({creator.get('dedication') or 'no year'}{role})"


def manifest_table(manifest: dict) -> str:
    """The Markdown tables of README.md, one per kind, one row per work (files of one work are counted)."""
    out = []
    for kind in KINDS:
        works: dict[tuple, dict] = {}
        for item in manifest["items"]:
            if item["kind"] != kind:
                continue
            key = (item.get("work") or item["title"], item["page_url"])
            row = works.setdefault(key, {"item": item, "files": 0, "bytes": 0})
            row["files"] += 1
            row["bytes"] += item.get("size") or 0
        if not works:
            continue
        out += [f"### {KIND_HEADINGS[kind]}", "", "| Title | Creators | Year | Files | Source |", "|---|---|---|---|---|"]
        for (title, page), row in works.items():
            item = row["item"]
            creators = "; ".join(_creator_text(c) for c in item["creators"])
            out.append(f"| {title} | {creators} | {item['published']} | {row['files']} | <{page}> |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# --- command line ---------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch the RealLibrary demo library (works free in the United States and the European Union, "
                    "or CC0) as listed in manifest.json, checking every SHA-256.")
    parser.add_argument("--dest", type=Path, default=Path("demo-library"), help="folder to fill (default: ./demo-library)")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="manifest to use (default: next to this script)")
    parser.add_argument("--kind", action="append", choices=KINDS, help="only this kind; can be given several times")
    parser.add_argument("--check", action="store_true", help="only compare the folder with the manifest, no downloads")
    parser.add_argument("--table", action="store_true", help="print the Markdown table of README.md and exit")
    parser.add_argument("--keep-cache", action="store_true",
                        help="keep the downloaded sources of built files (<dest>.fetch-cache) after a complete run")
    parser.add_argument("--delay", type=float, default=1.0, help="pause between downloads in seconds (default: 1)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)  # progress lines show at once in a pipe or a log file too
    try:
        manifest = load_manifest(args.manifest)
        if args.table:
            print(manifest_table(manifest), end="")
            return 0
        kinds = set(args.kind) if args.kind else None
        if args.check:
            problems = check_all(manifest, args.dest, kinds=kinds)
            for problem in problems:
                print(problem)
            print(f"{len(problems)} problem(s)" if problems else "the folder matches the manifest")
            return 1 if problems else 0
        counts = fetch_all(manifest, args.dest, kinds=kinds, keep_cache=args.keep_cache, delay=max(0.0, args.delay))
    except FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted; start again to continue where it stopped", file=sys.stderr)
        return 130
    print(f"done: {counts['downloaded']} downloaded, {counts['built']} built, {counts['kept']} already there, in {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
