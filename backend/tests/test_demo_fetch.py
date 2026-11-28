"""The demo library tools (demo/fetch_demo.py): hash check, resume, built comic archives, manifest validation, and the
committed manifest itself. No network: downloads use file:// addresses of files made by the test."""
import copy
import hashlib
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

DEMO = Path(__file__).resolve().parents[2] / "demo"


def _load():
    spec = importlib.util.spec_from_file_location("fetch_demo", DEMO / "fetch_demo.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["fetch_demo"] = module
    spec.loader.exec_module(module)
    return module


fd = _load()


def _no_sleep(_seconds):
    return None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _jpeg(colour, size=(40, 60)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


def _source(tmp_path: Path, name: str, data: bytes) -> dict:
    """A file the "server" offers, as a built_from/source entry with its file:// address and hash."""
    path = tmp_path / "server" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"url": path.as_uri(), "sha256": _sha(data), "size": len(data)}


def _item(**over) -> dict:
    item = {"kind": "book", "title": "A Book", "creators": [{"name": "An Author", "died": 1900}], "published": 1890,
            "source_url": "https://example.org/a.epub", "page_url": "https://example.org/a",
            "status": {"us": "Published before 1931.", "eu": "The author died in 1900."},
            "sha256": "a" * 64, "size": 10, "dest": "Books/An Author/a.epub"}
    item.update(over)
    return item


def _plain(tmp_path: Path, dest: str, data: bytes) -> dict:
    source = _source(tmp_path, Path(dest).name, data)
    return _item(dest=dest, sha256=source["sha256"], size=source["size"], source_url="https://example.org/x") | {
        "_file_url": source["url"]}


# --- download: hash check, no half file ------------------------------------------------------------------------------

def test_download_keeps_a_file_with_the_right_hash(tmp_path):
    source = _source(tmp_path, "a.bin", b"hello demo")
    dest = tmp_path / "lib" / "sub" / "a.bin"
    assert fd.download(source["url"], dest, source["sha256"], sleep=_no_sleep) == 10
    assert dest.read_bytes() == b"hello demo"
    assert not list(dest.parent.glob("*.part"))


def test_download_with_a_wrong_hash_stops_and_leaves_nothing(tmp_path):
    source = _source(tmp_path, "a.bin", b"changed at the source")
    dest = tmp_path / "lib" / "a.bin"
    with pytest.raises(fd.FetchError) as error:
        fd.download(source["url"], dest, "0" * 64, sleep=_no_sleep)
    assert "wrong SHA-256" in str(error.value) and "0" * 64 in str(error.value) and source["sha256"] in str(error.value)
    assert not dest.exists() and not list(dest.parent.glob("*"))


def test_download_of_a_missing_file_is_one_plain_error_and_no_half_file(tmp_path):
    dest = tmp_path / "lib" / "a.bin"
    with pytest.raises(fd.FetchError) as error:
        fd.download((tmp_path / "server" / "nothing.bin").as_uri(), dest, "0" * 64, sleep=_no_sleep)
    assert "download failed" in str(error.value)
    assert not dest.exists() and not list(dest.parent.glob("*.part"))


def test_a_wrong_hash_does_not_replace_a_good_older_file(tmp_path):
    source = _source(tmp_path, "a.bin", b"new bytes")
    dest = tmp_path / "lib" / "a.bin"
    dest.parent.mkdir()
    dest.write_bytes(b"the file from the last run")
    with pytest.raises(fd.FetchError):
        fd.download(source["url"], dest, "1" * 64, sleep=_no_sleep)
    assert dest.read_bytes() == b"the file from the last run"


# --- resume --------------------------------------------------------------------------------------------------------

def _use_file_urls(manifest: dict) -> dict:
    for item in manifest["items"]:
        if "_file_url" in item:
            item["source_url"] = item.pop("_file_url")
    return manifest


def test_a_second_run_downloads_nothing(tmp_path, monkeypatch):
    manifest = _use_file_urls({"items": [_plain(tmp_path, "Books/A/a.epub", b"first"), _plain(tmp_path, "Books/B/b.epub", b"second")]})
    lib = tmp_path / "lib"
    lines = []
    assert fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lines.append) == {"kept": 0, "downloaded": 2, "built": 0}
    assert (lib / "Books/A/a.epub").read_bytes() == b"first"

    def no_network(*_args, **_kwargs):
        raise AssertionError("a file that is already there with the right hash must not be downloaded again")

    monkeypatch.setattr(fd, "download", no_network)
    assert fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lines.append) == {"kept": 2, "downloaded": 0, "built": 0}


def test_a_damaged_file_is_fetched_again_and_the_rest_is_kept(tmp_path):
    manifest = _use_file_urls({"items": [_plain(tmp_path, "Books/A/a.epub", b"first"), _plain(tmp_path, "Books/B/b.epub", b"second")]})
    lib = tmp_path / "lib"
    fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None)
    (lib / "Books/B/b.epub").write_bytes(b"cut off")
    assert fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None) == {"kept": 1, "downloaded": 1, "built": 0}
    assert (lib / "Books/B/b.epub").read_bytes() == b"second"


def test_a_failed_run_keeps_what_was_done_and_can_be_continued(tmp_path):
    good = _plain(tmp_path, "Books/A/a.epub", b"first")
    broken = _plain(tmp_path, "Books/B/b.epub", b"second")
    right_hash = broken["sha256"]
    broken["sha256"] = "2" * 64
    manifest = _use_file_urls({"items": [good, broken]})
    lib = tmp_path / "lib"
    with pytest.raises(fd.FetchError):
        fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None)
    assert (lib / "Books/A/a.epub").is_file() and not (lib / "Books/B").exists() or not list((lib / "Books/B").glob("*"))
    broken["sha256"] = right_hash
    assert fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None) == {"kept": 1, "downloaded": 1, "built": 0}


def test_kind_filter_fetches_only_that_kind(tmp_path):
    book = _plain(tmp_path, "Books/A/a.epub", b"first")
    magazine = _plain(tmp_path, "Magazines/M/m.pdf", b"issue") | {"kind": "magazine"}
    lib = tmp_path / "lib"
    counts = fd.fetch_all(_use_file_urls({"items": [book, magazine]}), lib, kinds={"magazine"}, sleep=_no_sleep,
                          log=lambda _line: None)
    assert counts["downloaded"] == 1 and (lib / "Magazines/M/m.pdf").is_file() and not (lib / "Books").exists()


# --- built comic archives ------------------------------------------------------------------------------------------

def _cbz_item(tmp_path: Path, colours=("red", "green", "blue")) -> tuple[dict, list[bytes]]:
    pages = [_jpeg(colour) for colour in colours]
    sources = [_source(tmp_path, f"scan {number} of the page.jpg", data) for number, data in enumerate(pages)]
    expected = tmp_path / "expected.cbz"
    fd.build_cbz([(f"{number:03d}.jpg", Path(tmp_path / "server" / f"scan {number - 1} of the page.jpg"))
                  for number in range(1, len(pages) + 1)], expected)
    item = _item(kind="comic", dest="Comics/A Strip/A Strip 001 (1896).cbz", recipe="cbz", built_from=sources,
                 sha256=fd.sha256_file(expected), size=expected.stat().st_size)
    del item["source_url"]
    return item, pages


def test_a_comic_archive_is_built_from_page_scans_in_order(tmp_path):
    item, pages = _cbz_item(tmp_path)
    lib = tmp_path / "lib"
    counts = fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)
    assert counts == {"kept": 0, "downloaded": 0, "built": 1}
    with zipfile.ZipFile(lib / item["dest"]) as archive:
        assert archive.namelist() == ["001.jpg", "002.jpg", "003.jpg"]
        assert [archive.read(name) for name in archive.namelist()] == pages
        assert Image.open(io.BytesIO(archive.read("002.jpg"))).size == (40, 60)
        assert all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist())
    assert not (tmp_path / "lib.fetch-cache").exists()  # the sources go away after a complete run


def test_the_same_pages_give_the_same_archive_bytes(tmp_path):
    first, second = tmp_path / "one.cbz", tmp_path / "two.cbz"
    pages = []
    for number, colour in enumerate(("red", "green"), 1):
        path = tmp_path / f"p{number}.jpg"
        path.write_bytes(_jpeg(colour))
        pages.append((f"{number:03d}.jpg", path))
    fd.build_cbz(pages, first)
    pages[0][1].touch()  # another modification time must not change the archive
    fd.build_cbz(pages, second)
    assert first.read_bytes() == second.read_bytes()


def test_a_built_archive_is_kept_on_the_next_run_without_its_sources(tmp_path, monkeypatch):
    item, _pages = _cbz_item(tmp_path)
    lib = tmp_path / "lib"
    fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)
    monkeypatch.setattr(fd, "download", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no download expected")))
    assert fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)["kept"] == 1


def test_a_changed_page_scan_stops_the_build(tmp_path):
    item, _pages = _cbz_item(tmp_path)
    item["built_from"][1]["sha256"] = "3" * 64
    lib = tmp_path / "lib"
    with pytest.raises(fd.FetchError) as error:
        fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)
    assert "wrong SHA-256" in str(error.value)
    assert not (lib / item["dest"]).exists()
    # the page that was right stays in the cache for the next try; no half file anywhere
    cache = tmp_path / "lib.fetch-cache"
    assert len(list(cache.iterdir())) == 1 and not list(cache.glob("*.part"))


def test_a_built_archive_with_another_hash_than_the_manifest_is_not_kept(tmp_path):
    item, _pages = _cbz_item(tmp_path)
    item["sha256"] = "4" * 64
    lib = tmp_path / "lib"
    with pytest.raises(fd.FetchError) as error:
        fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)
    assert "built archive" in str(error.value) and not (lib / item["dest"]).exists()


def test_page_names_follow_the_order_and_keep_the_type():
    sources = [{"url": "https://example.org/a/First%20page.JPG?x=1"}, {"url": "https://example.org/b.png"},
               {"url": "https://example.org/c", "name": "cover.jpg"}]
    assert fd.page_names(sources) == ["001.jpg", "002.png", "cover.jpg"]


# --- ffmpeg recipe -------------------------------------------------------------------------------------------------

def test_ffmpeg_command_drops_sound_and_copies_the_picture_without_a_cut():
    command = fd.ffmpeg_command(Path("in.mp4"), Path("out.mp4.part"), {})
    assert command[0] == "ffmpeg" and "-an" in command and command[command.index("-c:v") + 1] == "copy"
    assert "-ss" not in command and command[-1] == "out.mp4.part" and command[command.index("-f") + 1] == "mp4"


def test_ffmpeg_command_with_a_cut_encodes_again():
    command = fd.ffmpeg_command(Path("in.mp4"), Path("out.part"), {"start": 7, "end": 472.5, "crop": "960:720"})
    assert command[command.index("-ss") + 1] == "7" and command[command.index("-to") + 1] == "472.5"
    assert command.index("-ss") < command.index("-i")
    assert command[command.index("-vf") + 1] == "crop=960:720" and command[command.index("-c:v") + 1] == "libx264"


def test_missing_ffmpeg_is_said_before_anything_is_downloaded(tmp_path, monkeypatch):
    source = _source(tmp_path, "film.mp4", b"not really a film")
    item = _item(kind="video", dest="Videos/A/Course/01 - Film.mp4", recipe="ffmpeg", built_from=[source])
    del item["source_url"]
    monkeypatch.setattr(fd.shutil, "which", lambda _name: None)
    monkeypatch.setattr(fd, "download", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no download expected")))
    with pytest.raises(fd.FetchError) as error:
        fd.fetch_all({"items": [_plain(tmp_path, "Books/A/a.epub", b"first"), item]}, tmp_path / "lib", sleep=_no_sleep,
                     log=lambda _line: None)
    assert "ffmpeg was not found" in str(error.value)


def test_a_failed_ffmpeg_leaves_no_file(tmp_path):
    class Result:
        returncode = 1
        stderr = "moov atom not found"

    def run(command, **_kwargs):
        Path(command[-1]).write_bytes(b"half")
        return Result()

    dest = tmp_path / "lib" / "film.mp4"
    with pytest.raises(fd.FetchError) as error:
        fd.build_ffmpeg(tmp_path / "in.mp4", dest, {}, run=run)
    assert "moov atom not found" in str(error.value) and not list(dest.parent.glob("*"))


def test_a_built_film_is_kept_on_the_next_run(tmp_path, monkeypatch):
    source = _source(tmp_path, "film.mp4", b"source bytes")
    item = _item(kind="video", dest="Videos/A/Course/01 - Film.mp4", recipe="ffmpeg", built_from=[source])
    del item["source_url"]
    calls = []

    def fake_build(src, dest, options, **_kwargs):
        calls.append(options)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(Path(src).read_bytes()[::-1])

    monkeypatch.setattr(fd, "build_ffmpeg", fake_build)
    monkeypatch.setattr(fd.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    lib = tmp_path / "lib"
    assert fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)["built"] == 1
    assert fd.fetch_all({"items": [item]}, lib, sleep=_no_sleep, log=lambda _line: None)["kept"] == 1
    assert len(calls) == 1


# --- manifest validation -------------------------------------------------------------------------------------------

def test_a_good_manifest_has_no_problems():
    assert fd.validate_manifest({"items": [_item()]}) == []


@pytest.mark.parametrize("change, text", [
    ({"kind": "podcast"}, "kind must be"),
    ({"title": " "}, "title is missing"),
    ({"published": "1890"}, "published must be a year"),
    ({"page_url": "example.org/a"}, "page_url"),
    ({"source_url": "ftp://example.org/a"}, "source_url"),
    ({"sha256": "ABC"}, "sha256"),
    ({"sha256": "A" * 64}, "sha256"),
    ({"size": 0}, "size"),
    ({"dest": "../outside.epub"}, "dest"),
    ({"dest": "/etc/passwd"}, "dest"),
    ({"dest": "Books\\a.epub"}, "dest"),
    ({"dest": "Books/./a.epub"}, "dest"),
    ({"status": "public domain"}, "status"),
    ({"status": {"us": "Published before 1931."}}, "status"),
    ({"creators": []}, "creators"),
    ({"creators": [{"died": 1900}]}, "creator needs a name"),
    ({"creators": [{"name": "An Author", "died": "1900"}]}, "died must be a year"),
    ({"built_from": [{"url": "https://example.org/p.jpg", "sha256": "b" * 64}]}, "built_from needs a recipe"),
    ({"recipe": "pdf"}, "recipe must be"),
    ({"recipe": "cbz"}, "built_from"),
    ({"recipe": "cbz", "built_from": [{"url": "https://example.org/p.jpg"}]}, "url and a sha256"),
    ({"recipe": "ffmpeg", "built_from": [{"url": "https://example.org/a.mp4", "sha256": "b" * 64}] * 2}, "exactly one source"),
    ({"recipe": "ffmpeg", "built_from": [{"url": "https://example.org/a.mp4", "sha256": "b" * 64}],
      "ffmpeg": {"start": "0:07"}}, "must be numbers"),
    ({"recipe": "ffmpeg", "built_from": [{"url": "https://example.org/a.mp4", "sha256": "b" * 64}],
      "ffmpeg": {"extra": "-i other"}}, "ffmpeg options"),
    ({"recipe": "ffmpeg", "built_from": [{"url": "https://example.org/a.mp4", "sha256": "b" * 64}],
      "ffmpeg": {"crop": "960:720,drawtext=x"}}, "crop"),
])
def test_manifest_problems_are_named(change, text):
    problems = fd.validate_manifest({"items": [_item(**change)]})
    assert problems and any(text in problem for problem in problems), problems


def test_the_same_destination_twice_is_a_problem():
    problems = fd.validate_manifest({"items": [_item(), _item(dest="books/an author/A.EPUB")]})
    assert any("used twice" in problem for problem in problems)


def test_cc0_is_a_status_and_an_empty_manifest_is_not_a_manifest():
    assert fd.validate_manifest({"items": [_item(status="CC0")]}) == []
    assert fd.validate_manifest({"items": []}) and fd.validate_manifest([]) and fd.validate_manifest({})


def test_load_manifest_says_what_is_wrong(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(fd.FetchError, match="not valid JSON"):
        fd.load_manifest(path)
    path.write_text(json.dumps({"items": [_item(dest="../x")]}), encoding="utf-8")
    with pytest.raises(fd.FetchError, match="dest must be a relative path"):
        fd.load_manifest(path)
    with pytest.raises(fd.FetchError, match="cannot read"):
        fd.load_manifest(tmp_path / "none.json")


def test_rule_problems_name_late_deaths_late_publications_and_unknown_years():
    late = _item(dest="a", creators=[{"name": "A Translator", "died": 1960}])
    recent = _item(dest="b", published=1931)
    unknown = _item(dest="c", creators=[{"name": "Somebody", "died": None}])
    reader = _item(dest="d", creators=[{"name": "An Author", "died": 1900},
                                       {"name": "A Reader", "died": None, "dedication": "public domain dedication"}])
    dedicated = _item(dest="e", status="CC0", published=2020, creators=[{"name": "Someone Living", "died": None}])
    unsigned = _item(dest="g", creators=[{"name": "Unsigned contributors of 1857", "died": None, "died_before": 1956}])
    too_wide = _item(dest="h", creators=[{"name": "Unsigned contributors of 1920", "died": None, "died_before": 2000}])
    problems = fd.rule_problems({"items": [late, recent, unknown, reader, dedicated, _item(dest="f"), unsigned, too_wide]})
    assert problems == ["a: A Translator died 1960", "b: published in 1931", "c: Somebody died unknown",
                        "h: Unsigned contributors of 1920 died unknown"]


# --- check and command line ----------------------------------------------------------------------------------------

def test_check_reports_missing_and_changed_files(tmp_path):
    manifest = _use_file_urls({"items": [_plain(tmp_path, "Books/A/a.epub", b"first"), _plain(tmp_path, "Books/B/b.epub", b"second")]})
    lib = tmp_path / "lib"
    fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None)
    assert fd.check_all(manifest, lib, log=lambda _line: None) == []
    (lib / "Books/A/a.epub").write_bytes(b"other")
    (lib / "Books/B/b.epub").unlink()
    assert fd.check_all(manifest, lib, log=lambda _line: None) == ["wrong SHA-256: Books/A/a.epub", "missing: Books/B/b.epub"]


def test_command_line_exit_codes_and_help(tmp_path, capsys):
    manifest = _use_file_urls({"items": [_plain(tmp_path, "Books/A/a.epub", b"first")]})
    path = tmp_path / "manifest.json"
    # a file:// address is fine for the functions, the manifest check wants http(s): patch it in after validation
    stored = copy.deepcopy(manifest)
    stored["items"][0]["source_url"] = "https://example.org/a.epub"
    path.write_text(json.dumps(stored), encoding="utf-8")
    lib = tmp_path / "lib"
    assert fd.main(["--manifest", str(path), "--dest", str(lib), "--check"]) == 1
    assert "missing: Books/A/a.epub" in capsys.readouterr().out
    fd.fetch_all(manifest, lib, sleep=_no_sleep, log=lambda _line: None)
    assert fd.main(["--manifest", str(path), "--dest", str(lib), "--check"]) == 0
    assert fd.main(["--manifest", str(path), "--dest", str(lib), "--delay", "0"]) == 0  # all there: no network
    assert "1 already there" in capsys.readouterr().out
    assert fd.main(["--manifest", str(tmp_path / "none.json")]) == 1
    assert "cannot read the manifest" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        fd.main(["--help"])
    assert stop.value.code == 0 and "--dest" in capsys.readouterr().out


def test_the_script_uses_the_standard_library_only():
    import ast
    tree = ast.parse((DEMO / "fetch_demo.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add(node.module.split(".")[0])
    assert names - {"__future__"} <= set(sys.stdlib_module_names)


# --- the committed manifest ----------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def manifest():
    return fd.load_manifest(DEMO / "manifest.json")


def test_the_committed_manifest_is_valid_and_meets_the_rule(manifest):
    assert fd.rule_problems(manifest) == []
    assert manifest["checked"] and manifest["rule"]


def test_the_committed_manifest_has_every_kind_and_stays_small(manifest):
    kinds = {item["kind"] for item in manifest["items"]}
    assert kinds == set(fd.KINDS)
    download = sum(source.get("size", 0) for item in manifest["items"] for source in item.get("built_from", [])) + sum(
        item["size"] for item in manifest["items"] if not item.get("recipe"))
    assert download < 1_200_000_000


def test_every_address_in_the_manifest_is_https_and_names_a_reason(manifest):
    for item in manifest["items"]:
        addresses = [item["page_url"], item.get("source_url"), *(source["url"] for source in item.get("built_from", []))]
        assert all(address.startswith("https://") for address in addresses if address), item["dest"]
        if item["status"] != "CC0":
            assert len(item["status"]["us"]) > 20 and len(item["status"]["eu"]) > 20, item["dest"]


def test_the_readme_table_is_the_one_made_from_the_manifest(manifest):
    readme = (DEMO / "README.md").read_text(encoding="utf-8")
    assert fd.manifest_table(manifest).strip() in readme
    assert manifest["checked"] in readme and "no legal advice" in readme
