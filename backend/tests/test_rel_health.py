"""``/api/health`` answered a constant. It now reads the database (one tiny read) and checks
that no started job lane thread died: 503 then, so Docker marks the container unhealthy. Slow, stalled or paused jobs
stay healthy (a false "unhealthy" would make the container flap); no sign-in, no details beyond ok / not ok."""

import threading

from fastapi.testclient import TestClient

from app import jobs, main


def _lanes(alive=True, started=True, stalled=False):
    return [{"lane": name, "started": started, "alive": alive if name == "fast" else True, "last_at": None,
             "job_id": 7 if stalled else None, "job_type": None, "moved_at": None, "stalled": stalled}
            for name in ("main", "fast", "ai")]


def test_health_ok(monkeypatch):
    client = TestClient(main.app)
    r = client.get("/api/health")  # no sign-in
    assert r.status_code == 200 and r.json()["status"] == "ok"
    monkeypatch.setattr(jobs, "lane_status", lambda: _lanes(stalled=True))  # a job not moving for 30 min: slow
    assert client.get("/api/health").status_code == 200
    monkeypatch.setattr(jobs, "lane_status", lambda: _lanes(alive=False, started=False))  # not started (yet)
    assert client.get("/api/health").status_code == 200
    monkeypatch.setattr(jobs, "background_paused", lambda: True)  # a manual pause: healthy
    assert client.get("/api/health").status_code == 200


def test_health_503_when_a_lane_died(monkeypatch):
    monkeypatch.setattr(jobs, "lane_status", lambda: _lanes(alive=False))
    r = TestClient(main.app).get("/api/health")
    assert r.status_code == 503 and r.json() == {"status": "unhealthy"}  # nothing more


def test_health_503_when_the_database_cannot_be_read(monkeypatch):
    from app import db

    class Broken:
        def connect(self):
            raise OSError("disk I/O error")

    monkeypatch.setattr(db, "get_engine", lambda: Broken())
    r = TestClient(main.app).get("/api/health")
    assert r.status_code == 503 and r.json() == {"status": "unhealthy"}


def test_lane_status_sees_a_dead_thread(monkeypatch):
    dead = threading.Thread(target=lambda: None, name="fast_worker")
    dead.start()
    dead.join()
    monkeypatch.setattr(jobs, "_threads", [dead])
    lanes = {x["lane"]: x for x in jobs.lane_status()}
    assert lanes["fast"]["started"] and not lanes["fast"]["alive"] and not lanes["main"]["started"]
    assert not main._healthy()
