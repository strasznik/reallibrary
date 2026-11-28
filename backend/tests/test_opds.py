import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient

from app.main import app

H = {"X-Requested-With": "RealLibrary"}


def test_opds_requires_key_and_serves_feeds():
    with TestClient(app) as client:
        from tests.test_regressions_0_04 import _user

        _user("opds-user", "secret123")  # 0.74: registration is closed once an account exists
        client.post("/api/auth/login", json={"username": "opds-user", "password": "secret123"}, headers=H)
        key = client.post("/api/keys", json={"name": "test device"}, headers=H).json()["key"]
        client.cookies.clear()

        assert client.get("/opds/").status_code == 401
        assert client.get("/opds/", auth=("opds-user", "wrong")).status_code == 401
        root = client.get("/opds/", auth=("opds-user", key))
        assert root.status_code == 200 and "kind=navigation" in root.headers["content-type"]
        ET.fromstring(root.text)
        assert client.get(f"/opds/key/{key}/recent").status_code == 200
        ET.fromstring(client.get("/opds/opensearch.xml", auth=("opds-user", key)).text)
