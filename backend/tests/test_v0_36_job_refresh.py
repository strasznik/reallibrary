"""0.36 (A4): a finished job refreshes only the queries its type can change (frontend/src/jobRefresh.ts). Every
job type has to be listed there, or be one that deliberately refreshes everything: a new job type gets a decision
instead of silently refreshing all (or nothing). The roots listed must be query keys the frontend uses."""

import re
from pathlib import Path

from app import jobs

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
REFRESH_ALL = {"restore", "db_cleanup"}  # they change anything: everything on the screen is refreshed


def _job_queries() -> dict[str, str]:
    src = (FRONTEND / "jobRefresh.ts").read_text()
    body = src[src.index("export const JOB_QUERIES"):]
    body = body[:body.index("\n};")]
    return dict(re.findall(r"^\s+([a-z_]+): (.+),$", body, re.M))


def test_every_job_type_has_a_refresh_decision():
    listed = set(_job_queries())
    assert listed | REFRESH_ALL >= set(jobs.JOB_LABELS), set(jobs.JOB_LABELS) - listed - REFRESH_ALL
    assert not listed & REFRESH_ALL
    assert listed <= set(jobs.JOB_LABELS), listed - set(jobs.JOB_LABELS)


def test_listed_roots_are_real_query_keys():
    src = (FRONTEND / "jobRefresh.ts").read_text()
    roots = set(re.findall(r'"([a-z][a-z0-9-]*)"', src[:src.index("export function queriesFor")]))
    used = set()
    for f in FRONTEND.rglob("*.ts*"):
        if f.name != "jobRefresh.ts":
            used |= set(re.findall(r'queryKey: \[\s*"([a-z0-9-]+)"', f.read_text()))
    assert roots - used == set(), roots - used
