#!/usr/bin/env python3
"""End-to-end smoke test of the HTTP API against a running development server.

Walks through the whole product once — sign-up, scan, reading, editing, Dump, trash,
duplicates, upload, OPDS, admin, a second non-admin user — and prints one line per step.
Run it against a throwaway instance with the sample library:

    python scripts/make_sample_library.py /tmp/rc/library
    cd backend && RC_DATA_DIR=/tmp/rc/data RC_LIBRARY_DIR=/tmp/rc/library .venv/bin/uvicorn app.main:app --port 8765
    backend/.venv/bin/python scripts/smoke_api.py --i-know-this-writes

Environment: RC_URL (default http://localhost:8765), RC_USER / RC_PASS (default admin / adminpass123).
The first account is created when the instance has no users. Exits with status 1 when a check fails.
Never point it at a real library: it uploads, edits, trashes and restores files, and it ends by clearing the AI
providers. So it runs only with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1), and after signing in it stops
(status 2) when the instance looks in use: AI providers are set up, or a library holds items while its folder is not
a sample library (make_sample_library.py marks the one it creates). --even-if-in-use skips that second check.
"""

import base64
import json
import os
import sys
import time
import zipfile
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

_ap = write_guard.parser(__doc__.split("\n\n")[0])
_ap.add_argument("--even-if-in-use", action="store_true",
                 help="run although the instance has AI providers or a library that is not the sample library "
                      "(they will be changed: the AI providers are cleared at the end)")
ARGS = _ap.parse_args()
write_guard.require(ARGS, "smoke_api.py")

B = os.environ.get("RC_URL", "http://localhost:8765")
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
c = httpx.Client(base_url=B, headers={"X-Requested-With": "RealLibrary"}, timeout=120)
issues: list[str] = []


def show(label, r, keys=None, maxlen=160):
    body = r.text
    try:
        data = r.json()
        if keys and isinstance(data, dict):
            data = {k: data.get(k) for k in keys}
        body = json.dumps(data, ensure_ascii=False)
    except Exception:
        body = f"<{r.headers.get('content-type')} {len(r.content)} bytes>"
    print(f"{label:36} {r.status_code} {body[:maxlen]}")
    return r


def check(cond, message):
    if not cond:
        issues.append(message)
        print("  !! " + message)


def wait_idle(timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not c.get("/api/jobs/active").json():
            return
        time.sleep(0.5)
    issues.append("background jobs did not finish in time")


print("### auth")
status = c.get("/api/auth/status").json()
if not status["has_users"]:
    show("register first admin", c.post("/api/auth/register", json={"username": USER, "password": PASS}))
else:
    show("login", c.post("/api/auth/login", json={"username": USER, "password": PASS}))
check(c.get("/api/auth/me").json().get("is_admin"), "the account is not an administrator")


def in_use() -> list[str]:
    """Why the instance looks like a library in use (empty = a throw-away instance)."""
    reasons = []
    providers = c.get("/api/admin/settings").json().get("ai_providers") or []
    if providers:
        reasons.append(f"{len(providers)} AI provider(s) set up")
    for lib in c.get("/api/libraries").json():
        if not (lib.get("comic_count") or lib.get("series_count")):
            continue
        path = Path(lib.get("path") or "")
        if not (lib.get("path") and (path.parent / write_guard.SAMPLE_MARKER).is_file()):
            reasons.append(f"library {lib['name']!r} holds items and is not a sample library")
    return reasons


if not ARGS.even_if_in_use and (reasons := in_use()):
    print("smoke_api.py: refusing to run, the instance looks in use: " + "; ".join(reasons)
          + ". Pass --even-if-in-use to run anyway.", file=sys.stderr)
    sys.exit(2)
check(httpx.post(B + "/api/auth/logout").status_code == 403, "CSRF header guard is off")
wait_idle()

print("### libraries")
libs = c.get("/api/libraries").json()
by_name = {lib["name"]: lib for lib in libs}
check({"Comics", "Manga", "Dump"} <= set(by_name), "default libraries are missing")
comics_lib, manga_lib = by_name["Comics"], by_name["Manga"]
dump_path = Path(c.get("/api/dump").json()["path"])
series = c.get("/api/series", params={"library_id": comics_lib["id"]}).json()
print("  series:", [(s["name"], s["count"]) for s in series])
check(len(series) >= 1, "no series found in Comics (run make_sample_library.py first?)")
allc = c.get("/api/comics", params={"limit": 200}).json()["items"]
check(allc, "no comics found")
show("home", c.get("/api/home"), keys=["continue", "next_up"])
show("tags", c.get("/api/tags"))

print("### reading")
in_comics = [x for x in allc if x["library_id"] == comics_lib["id"]]  # the move test goes Comics -> Manga -> Comics
comic = next((x for x in in_comics if x["file_name"].endswith(".cbz") and x["page_count"] > 5), in_comics[0])
cid = comic["id"]
detail = show("detail", c.get(f"/api/comics/{cid}"), keys=["series_name", "number", "page_count"]).json()
show("cover", c.get(f"/api/comics/{cid}/cover"))
show("prepare", c.get(f"/api/comics/{cid}/prepare"))
time.sleep(1.5)
show("page 0", c.get(f"/api/comics/{cid}/pages/0"))
check(c.get(f"/api/comics/{cid}/pages/9999").status_code == 404, "page index is not validated")
show("thumb 1", c.get(f"/api/comics/{cid}/thumbs/1"))
show("progress p=3", c.post(f"/api/comics/{cid}/progress", json={"page": 3}))
check(c.get("/api/home").json()["continue"], "'continue reading' shelf is empty after saving progress")
show("progress last", c.post(f"/api/comics/{cid}/progress", json={"page": detail["page_count"] - 1}), keys=["completed"])
show("mark unread", c.post(f"/api/comics/{cid}/read", json={"completed": False}))
pdf = next((x for x in allc if x["file_name"].endswith(".pdf")), None)
if pdf:
    show("pdf page 0", c.get(f"/api/comics/{pdf['id']}/pages/0"))

print("### editing")
show("edit", c.patch(f"/api/comics/{cid}", json={"title": "Smoke Title", "tags": ["smoke"]}), keys=["title", "locked_fields"])
check(c.patch(f"/api/comics/{cid}", json={"series_name": " "}).status_code == 400, "empty series accepted")
show("cover page 1", c.put(f"/api/comics/{cid}/cover", json={"page": 1}))
sidecar = Path(detail["path"] + ".comicvine.json")
check(sidecar.exists(), "sidecar missing next to the comic")
moved = show("move to Manga", c.patch(f"/api/comics/{cid}", json={"library_id": manga_lib["id"]}), keys=["library_name", "path"]).json()
check(Path(moved["path"]).exists() and moved["path"].startswith(manga_lib["path"]), "library move did not move the file")
check(Path(moved["path"] + ".comicvine.json").exists(), "sidecar did not follow the moved file")
c.post("/api/jobs", json={"type": "scan"})
wait_idle()
check(not any(m["id"] == cid for m in c.get("/api/admin/missing").json()["items"]), "moved comic reported missing after a scan")
back = c.patch(f"/api/comics/{cid}", json={"library_id": comics_lib["id"]}).json()
check(back["path"] == detail["path"], f"move back landed at {back['path']}")

print("### dump")
dump = c.get("/api/dump").json()
for it in dump["items"]:
    print(f"  {it['status']:8} {it['series']!r:28} #{it['number']} {it['format']:8} identical={bool(it.get('identical_to'))}")
cbz_items = [i for i in dump["items"] if i["comic"]["file_name"].endswith(".cbz") and not i.get("identical_to") and i["dest_path"]]
if cbz_items:
    item = cbz_items[0]
    show("edit proposal", c.patch(f"/api/dump/items/{item['id']}", json={"publisher": "Smoke Comics"}), keys=["dest_path", "edited"])
    show("apply", c.post("/api/dump/apply", json={"item_ids": [item["id"]], "write_comicinfo_items": [item["id"]]}))
    wait_idle()
    moved_comic = c.get(f"/api/comics/{item['comic']['id']}").json()
    check(not moved_comic.get("is_dump") and Path(moved_comic["path"]).exists(), "Dump apply did not move the file")
    check(Path(moved_comic["path"] + ".comicvine.json").exists(), "sidecar did not travel with the Dump file")
    with zipfile.ZipFile(moved_comic["path"]) as z:
        check("ComicInfo.xml" in z.namelist(), "ComicInfo.xml was not written on request")
identical = next((i for i in dump["items"] if i.get("identical_to")), None)
if identical:
    c.post("/api/dump/apply", json={"item_ids": [identical["id"]]})
    wait_idle()
    job = c.get("/api/jobs?limit=1").json()[0]
    check(job["failed_items"] == 1, "identical file was imported without 'Import anyway'")
    show("trash dump item", c.post(f"/api/dump/items/{identical['comic']['id']}/trash"))

print("### upload / duplicates")
source = next(x for x in allc if x["file_name"].endswith(".cbz"))
src_path = Path(c.get(f"/api/comics/{source['id']}").json()["path"])
show("upload", c.put("/api/upload", params={"name": "Smoke Upload 001 (2020).cbz"}, content=src_path.read_bytes()))
check(c.put("/api/upload", params={"name": "evil.exe"}, content=b"x").status_code == 400, "non-comic upload accepted")
r = c.put("/api/upload", params={"name": "../../escape.cbz"}, content=src_path.read_bytes()).json()
check(Path(r["path"]).parent == dump_path, "upload file name escaped the Dump folder")
wait_idle()
show("duplicates", c.get("/api/duplicates"), maxlen=100)

print("### trash")
before = c.get(f"/api/comics/{cid}").json()
c.post(f"/api/comics/{cid}/progress", json={"page": 2})
trash_id = c.post(f"/api/comics/{cid}/trash").json()["trash_id"]
check(c.get(f"/api/comics/{cid}").status_code == 404, "trashed comic is still reachable")
listing = c.get("/api/trash").json()
check(any(t["id"] == trash_id for t in listing["items"]), "trash listing does not show the item")
restored = c.post(f"/api/trash/{trash_id}/restore").json()
check(restored["comic_id"] == cid, "restore changed the comic id")
after = c.get(f"/api/comics/{cid}").json()
check(after["title"] == before["title"] and after["progress"]["page"] == 2, "restore lost metadata or progress")
check(Path(after["path"]) == Path(before["path"]), "restore put the file somewhere else")

print("### OPDS")
key = c.post("/api/keys", json={"name": "smoke"}).json()["key"]
auth = {"Authorization": "Basic " + base64.b64encode(f"{USER}:{key}".encode()).decode()}
check(httpx.get(B + "/opds/").status_code == 401, "OPDS is open without a key")
show("opds root", httpx.get(B + "/opds/", headers=auth), maxlen=60)
r = httpx.get(B + f"/opds/series/{series[0]['id']}", headers=auth)
check("vaemendis.net/opds-pse/stream" in r.text and "{pageNumber}" in r.text, "PSE links missing in the series feed")
r = httpx.get(B + f"/opds/comics/{cid}/page/0", params={"width": 800}, headers=auth)
check(r.status_code == 200 and r.headers["content-type"] == "image/jpeg", "PSE page failed")
show("opds search", httpx.get(B + "/opds/search", params={"q": series[0]["name"][:4]}, headers=auth), maxlen=60)

print("### new features")
io = show("io-stats", c.get("/api/admin/io-stats"), keys=["totals"]).json()
check(io["totals"].get("archive_open", 0) > 0 and any(r["source"] in ("scan", "scan_paths") for r in io["rows"]),
      "disk-access counter did not record the scan")  # a warm library is stat-only: the upload's scan_paths counts too
q = c.get(f"/api/comics/{cid}").json()["quality"]
check(q["width"] and q["height"] and q["bytes_per_page"], "file quality is not recorded")
r = c.get(f"/api/comics/{cid}/file")
check(r.status_code == 200 and "attachment" in r.headers.get("content-disposition", ""), "download endpoint failed")
targets = [x["id"] for x in in_comics[:2]]
show("bulk edit", c.post("/api/comics/bulk", json={"comic_ids": targets, "publisher_name": "Smoke Bulk", "add_tags": ["smoke-bulk"]}))
check(c.get(f"/api/comics/{targets[0]}").json()["publisher"] == "Smoke Bulk", "bulk edit did not apply")
check(c.post("/api/comics/bulk", json={"comic_ids": targets, "format": "nope"}).status_code == 400, "bulk edit accepts a bad format")
# renames are never for good: organize an upload with the file template on, then give the name back
c.put("/api/admin/settings", json={"rename_files": True})
# a fresh name per run: an earlier run's file would hold the original name and the restore is refused (409)
up = c.put("/api/upload", params={"name": f"Smoke Rename {int(time.time()) % 100000} (2021).cbz"},
           content=src_path.read_bytes()).json()
wait_idle()
# A completed upload may still be waiting for the scanner's quiet period and next scheduler tick.
deadline = time.monotonic() + 180
while True:
    ren_item = next((i for i in c.get("/api/dump").json()["items"]
                     if i["comic"]["file_name"] == Path(up["path"]).name), None)
    if ren_item or time.monotonic() >= deadline:
        break
    time.sleep(2)
if ren_item:
    c.patch(f"/api/dump/items/{ren_item['id']}", json={"publisher": "Smoke Comics", "series": "Smoke Rename"})
    show("apply (rename)", c.post("/api/dump/apply", json={"item_ids": [ren_item["id"]], "allow_duplicates": [ren_item["id"]]}))  # a copy of a library file
    wait_idle()
    ren = c.get(f"/api/comics/{ren_item['comic']['id']}").json()
    check(ren["original_name"] == Path(up["path"]).name and ren["file_name"] != ren["original_name"],
          f"renamed file did not remember its original name: {ren['file_name']!r} / {ren['original_name']!r}")
    back = show("restore name", c.post(f"/api/comics/{ren['id']}/restore-name"), keys=["file_name", "original_name"]).json()
    check(back.get("file_name") == Path(up["path"]).name and Path(back.get("path", "")).exists() and not back.get("original_name"),
          "original name was not restored")
    check(Path(back.get("path", "") + ".comicvine.json").exists(), "sidecar did not follow the restored name")
    check(c.post(f"/api/comics/{ren['id']}/restore-name").status_code == 400, "restore-name on an unrenamed file is not a 400")
else:
    check(False, "the upload for the rename check did not show up in the Dump")
c.put("/api/admin/settings", json={"rename_files": False})
show("arcs", c.get("/api/arcs"), maxlen=80)
check(c.get("/api/arcs/999999").status_code == 404, "unknown arc is not a 404")
home = c.get("/api/home").json()
check("finish" in home and "because_you_read" in home, "home shelves missing")
print("  finish shelf:", [(s["name"], s["status"]) for s in home["finish"]], "| because:", (home["because_you_read"]["comic"] or {}).get("series_name"))
sid = series[0]["id"]
r = show("series edit", c.patch(f"/api/series/{sid}", json={"name": series[0]["name"] + " (pinned)", "publisher": "Smoke Pub"}), keys=["name", "publisher"])
check(r.json()["publisher"] == "Smoke Pub", "series publisher not applied")
c.patch(f"/api/series/{sid}", json={"name": series[0]["name"]})
dups = c.get("/api/duplicates").json()
check(all("best_id" in g and all("quality" in m for m in g["members"]) for g in dups), "duplicates lack quality data")

print("### admin")
show("settings", c.get("/api/admin/settings"), keys=["ai_providers", "folder_template", "watch_enabled"])
# several AI providers: keys never come back, a PUT without a key keeps it, an explicit unknown provider must never fall back
r = c.put("/api/admin/settings", json={"ai_providers": [
    {"id": "smoke-a", "kind": "openai", "label": "Smoke A", "api_key": "sk-smoke-secret-1234", "base_url": "http://127.0.0.1:9/v1"},
    {"id": "smoke-b", "kind": "local", "label": "Smoke B", "base_url": "http://127.0.0.1:9/v1"}]})
check(r.status_code == 200 and "sk-smoke-secret" not in r.text, "AI provider key returned by the settings API")
check([p["has_key"] for p in r.json()["ai_providers"]] == [True, False], "has_key wrong")
r = c.put("/api/admin/settings", json={"ai_providers": [{k: v for k, v in p.items() if k not in ("has_key", "key_hint")}
                                                         for p in r.json()["ai_providers"]]})
check(r.json()["ai_providers"][0]["has_key"], "AI provider key lost on save")
check([p["id"] for p in c.get("/api/auth/status").json()["ai_providers"]] == ["smoke-a", "smoke-b"], "auth status providers")
r = c.post(f"/api/comics/{cid}/ai-suggest", params={"provider": "unconfigured"})
check(r.status_code == 400 and r.json()["detail"] == "Unknown AI provider", "AI with an unknown provider")
check(c.put("/api/admin/settings", json={"ai_providers": [{"kind": "chatgpt"}, {"kind": "chatgpt"}]}).status_code == 400,
      "two ChatGPT providers accepted")
c.put("/api/admin/settings", json={"ai_providers": []})
d = show("descriptions", c.get("/api/admin/descriptions?min_words=7"))
check({"empty", "short", "locked", "dump_skipped", "total_candidates"} <= set(d.json()), "descriptions report keys")
check(c.post("/api/admin/descriptions/fill", json={"source": "ai"}).status_code == 400, "AI fill without a provider")
show("proposals", c.get("/api/admin/proposals"))
check(c.post("/api/admin/proposals/apply", json={"ids": []}).json() == {"applied": 0, "skipped": 0}, "empty apply")
check(c.put("/api/admin/settings", json={"trash_retention_days": "abc"}).status_code == 400, "non-numeric setting accepted")
show("system", c.get("/api/admin/system"), keys=["version", "comics", "missing"])
print("  health:", [(h["key"], h["status"]) for h in c.get("/api/admin/health").json()])
check(c.post("/api/admin/libraries", json={"name": "X", "path": comics_lib["path"] + "/Example Press"}).status_code == 400,
      "overlapping library path accepted")
show("backup", c.post("/api/admin/backups"))
wait_idle()
check(c.get("/api/admin/backups").json(), "backup was not created")

print("### non-admin user")
u2 = httpx.Client(base_url=B, headers={"X-Requested-With": "RealLibrary"})
sign_up = c.get("/api/admin/settings").json()["allow_registration"]  # closed after the setup wizard
c.put("/api/admin/settings", json={"allow_registration": True})
reg = u2.post("/api/auth/register", json={"username": "smoke-reader", "password": "readerpass1"})
if reg.status_code == 409:
    u2.post("/api/auth/login", json={"username": "smoke-reader", "password": "readerpass1"})
c.put("/api/admin/settings", json={"allow_registration": sign_up})
check(u2.get("/api/dump").status_code == 403, "non-admin can see the Dump")
check(u2.patch(f"/api/comics/{cid}", json={"title": "x"}).status_code == 403, "non-admin can edit comics")
check(u2.post(f"/api/comics/{cid}/progress", json={"page": 1}).status_code == 200, "non-admin cannot read")
check(u2.get("/api/libraries").json()[0]["path"] is None, "library paths leak to non-admins")

print()
if issues:
    print(f"FAILED: {len(issues)} check(s)")
    for i in issues:
        print(" -", i)
    sys.exit(1)
print("OK: all checks passed")
