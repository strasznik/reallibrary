"""0.46 (i, lane B): what users who are not admins may see. The Dump's comics, absolute paths, job messages
and failed files, the full job list and the API description are the admin's."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Job, Library
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_46_validation import _client


def _comics(libs):  # noqa: F811
    with session_scope() as db:
        lib = import_file(db, make_cbz(libs / "Comics" / "Exposed" / "Exposed 001.cbz"))
        dump = import_file(db, make_cbz(libs / "Dump" / "Secret Pile 001.cbz"))
        dump_lib = db.scalar(select(Library.id).where(Library.is_dump.is_(True)))
        return lib.id, dump.id, dump_lib


def test_dump_comics_are_hidden_from_other_users(libs):  # noqa: F811
    lib_id, dump_id, dump_lib = _comics(libs)
    with _client("expo46-reader", admin=False) as reader, _client("expo46-admin", admin=True) as admin:
        # by its name (the shared test database may hold more Dump files than one page)
        listed = reader.get(f"/api/comics?library_id={dump_lib}&q=Secret%20Pile&limit=500").json()
        assert dump_id not in [c["id"] for c in listed["items"]]
        assert dump_id in [c["id"] for c in admin.get(f"/api/comics?library_id={dump_lib}&q=Secret%20Pile&limit=500").json()["items"]]
        for url in (f"/api/comics/{dump_id}", f"/api/comics/{dump_id}/file", f"/api/comics/{dump_id}/cover",
                    f"/api/comics/{dump_id}/pages/0"):
            assert reader.get(url).status_code == 404, url
        assert reader.post(f"/api/comics/{dump_id}/progress", json={"page": 1}).status_code == 404
        assert admin.get(f"/api/comics/{dump_id}").status_code == 200
        assert reader.get(f"/api/comics/{lib_id}").status_code == 200


def test_the_absolute_path_is_the_admins(libs):  # noqa: F811
    lib_id, _dump_id, _ = _comics(libs)
    with _client("expo46-reader", admin=False) as reader, _client("expo46-admin", admin=True) as admin:
        theirs = reader.get(f"/api/comics/{lib_id}").json()
        assert theirs["path"] is None and theirs["file_name"] == "Exposed 001.cbz"
        assert str(libs) not in json.dumps(theirs)
        assert admin.get(f"/api/comics/{lib_id}").json()["path"].endswith("Exposed 001.cbz")
        assert all(lib["path"] is None for lib in reader.get("/api/libraries").json())


def test_jobs_show_other_users_progress_only(libs):  # noqa: F811
    with session_scope() as db:
        job = Job(type="scan", status="running", progress=3, total=10, message="Reading /collection/Secret/x.cbz",
                  result_json=json.dumps({"failed": [{"id": 1, "error": "/collection/Secret/y.cbz: broken"}]}))
        db.add(job)
        db.flush()
        job_id = job.id
    try:
        with _client("expo46-reader", admin=False) as reader, _client("expo46-admin", admin=True) as admin:
            assert reader.get("/api/jobs").status_code == 403
            assert admin.get("/api/jobs").status_code == 200
            mine = next(j for j in reader.get("/api/jobs/active").json() if j["id"] == job_id)
            assert mine["progress"] == 3 and mine["total"] == 10 and mine["label"]
            assert mine["message"] is None and mine["failed_examples"] == [] and mine["retryable"] is False
            one = reader.get(f"/api/jobs/{job_id}").json()
            assert "Secret" not in json.dumps(one) and "Secret" not in json.dumps(mine)
            full = admin.get(f"/api/jobs/{job_id}").json()
            assert "Secret" in full["message"] and full["failed_examples"]
    finally:
        with session_scope() as db:
            db.delete(db.get(Job, job_id))


def test_api_description_is_the_admins():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as anonymous:
        assert anonymous.get("/api/openapi.json").status_code == 401
        assert anonymous.get("/api/docs").status_code == 401
    with _client("expo46-reader", admin=False) as reader, _client("expo46-admin", admin=True) as admin:
        assert reader.get("/api/openapi.json").status_code == 403
        assert reader.get("/api/docs").status_code == 403
        schema = admin.get("/api/openapi.json")
        assert schema.status_code == 200 and "/api/comics/{comic_id}" in schema.json()["paths"]
        docs = admin.get("/api/docs")
        assert docs.status_code == 200 and "/api/openapi.json" in docs.text


def test_the_api_description_runs_only_the_scripts_it_names():
    """Swagger UI comes from a CDN: a named version whose files must have the known hash, and a policy for the page."""
    import base64
    import hashlib
    import re

    with _client("expo46-admin", admin=True) as admin:
        docs = admin.get("/api/docs")
    outside = re.findall(r'<(?:script|link)[^>]*(?:src|href)="(https?://[^"]+)"([^>]*)>', docs.text)
    assert len(outside) == 2
    for address, rest in outside:
        assert re.search(r"@\d+\.\d+\.\d+/", address), address
        assert re.search(r'integrity="sha384-[A-Za-z0-9+/]{64}"', rest) and 'crossorigin="anonymous"' in rest
    policies = docs.headers.get_list("content-security-policy")
    assert len(policies) == 1
    rules = dict(rule.split(" ", 1) for rule in policies[0].split("; "))
    inline = re.search(r"<script>(.*?)</script>", docs.text, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(inline.encode()).digest()).decode()
    script = next(address for address, _ in outside if address.endswith(".js"))
    assert rules["default-src"] == "'none'" and rules["script-src"] == f"{script} 'sha256-{digest}'"
