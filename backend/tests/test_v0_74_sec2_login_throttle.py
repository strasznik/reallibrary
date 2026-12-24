"""0.74, security hardening: POST /api/auth/login has a brake: backoff per address + user name, a limit per address, and a per-user-name limit that never refuses the
addresses that signed in as that user before (no hard account lock an attacker could trigger)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.api.auth import TOO_MANY_SIGN_INS
from app.services import client_ip
from tests.test_regressions_0_04 import H, _user

LT = client_ip.LoginThrottle


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password}, headers=H)


def test_wrong_passwords_then_the_right_one_is_refused_until_the_wait_is_over(monkeypatch):
    from app.main import app

    _user("sec2-owner", "sec2-owner-pass-1")
    clock = [1000.0]
    monkeypatch.setattr(client_ip.time, "monotonic", lambda: clock[0])
    with TestClient(app, client=("203.0.113.7", 1)) as client:
        for _ in range(LT.FREE):
            assert _login(client, "sec2-owner", "wrong-pass-1").status_code == 401
        res = _login(client, "sec2-owner", "sec2-owner-pass-1")  # the right password is not even checked now
        assert res.status_code == 429 and res.json()["detail"] == TOO_MANY_SIGN_INS
        assert int(res.headers["retry-after"]) == int(LT.BASE) + 1
        # 25 tries in a row: still refused, nothing reaches the password check
        assert all(_login(client, "sec2-owner", "wrong-pass-1").status_code == 429 for _ in range(20))
        clock[0] += LT.BASE + 1
        assert _login(client, "sec2-owner", "wrong-pass-1").status_code == 401  # one more try, then a longer wait
        res = _login(client, "sec2-owner", "sec2-owner-pass-1")
        assert res.status_code == 429 and int(res.headers["retry-after"]) == int(LT.BASE * 2) + 1
        clock[0] += LT.BASE * 2 + 1
        assert _login(client, "sec2-owner", "sec2-owner-pass-1").status_code == 200
        assert _login(client, "sec2-owner", "wrong-pass-1").status_code == 401  # a success started a clean count
    # the attacker's address never blocked the owner at home
    with TestClient(app, client=("192.168.1.140", 1)) as home:
        assert _login(home, "sec2-owner", "sec2-owner-pass-1").status_code == 200


def test_one_address_trying_many_user_names_is_refused():
    from app.main import app

    _user("sec2-spray", "sec2-spray-pass-1")
    with TestClient(app, client=("203.0.113.8", 1)) as client:
        for i in range(LT.ADDRESS_LIMIT):
            assert _login(client, f"guess-{i}", "wrong-pass-1").status_code == 401
        res = _login(client, "sec2-spray", "sec2-spray-pass-1")
        assert res.status_code == 429 and 0 < int(res.headers["retry-after"]) <= LT.WINDOW + 1


def test_a_guesser_on_many_addresses_never_locks_out_the_owners_device():
    from app.main import app

    _user("sec2-target", "sec2-target-pass-1")
    with TestClient(app, client=("192.168.1.62", 1)) as owner:
        assert _login(owner, "sec2-target", "sec2-target-pass-1").status_code == 200
    for i in range(LT.USER_LIMIT):
        with TestClient(app, client=(f"198.51.100.{i + 1}", 1)) as bot:
            assert _login(bot, "sec2-target", "wrong-pass-1").status_code == 401
    with TestClient(app, client=("198.51.100.200", 1)) as bot:
        res = _login(bot, "sec2-target", "sec2-target-pass-1")
        assert res.status_code == 429 and "retry-after" in res.headers
    with TestClient(app, client=("192.168.1.62", 1)) as owner:
        assert _login(owner, "sec2-target", "sec2-target-pass-1").status_code == 200
    with TestClient(app, client=("198.51.100.201", 1)) as other:  # another user name is not affected
        _user("sec2-other", "sec2-other-pass-1")
        assert _login(other, "sec2-other", "sec2-other-pass-1").status_code == 200


def test_sign_ins_sent_at_once_are_checked_two_at_a_time_and_stopped_by_the_brake(monkeypatch):
    """A password check takes 64 MiB: the brake counts the ones that came at the same moment too."""
    from app.api import auth
    from app.main import app

    _user("sec2-burst", "sec2-burst-pass-1")
    lock, running, most, checked = threading.Lock(), [0], [0], [0]

    def slow_check(password_hash, password):
        with lock:
            running[0] += 1
            checked[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.1)
        with lock:
            running[0] -= 1
        return False

    monkeypatch.setattr(auth, "verify_password", slow_check)
    with TestClient(app, client=("203.0.113.21", 1)) as client, ThreadPoolExecutor(24) as pool:
        codes = list(pool.map(lambda _: _login(client, "sec2-burst", "wrong-pass-1").status_code, range(24)))
    assert most[0] <= 2 and checked[0] <= LT.FREE + 1
    assert codes.count(401) == checked[0] and codes.count(429) == 24 - checked[0]


def test_an_unknown_name_is_checked_like_a_known_one(monkeypatch):
    from app.api import auth
    from app.main import app

    checked = []
    monkeypatch.setattr(auth, "verify_password", lambda password_hash, _: checked.append(password_hash))
    with TestClient(app, client=("203.0.113.22", 1)) as client:
        assert _login(client, "sec2-nobody-of-that-name", "wrong-pass-1").status_code == 401
    assert len(checked) == 1 and checked[0].startswith("$argon2")


def test_when_many_wait_the_next_one_is_asked_to_come_back(monkeypatch):
    from app import security
    from app.main import app

    _user("sec2-queue", "sec2-queue-pass-1")
    with TestClient(app, client=("192.168.1.63", 1)) as client:
        monkeypatch.setattr(security, "_waiting", threading.BoundedSemaphore(1))
        security._waiting.acquire()
        with security.password_turn():
            assert _login(client, "sec2-queue", "sec2-queue-pass-1").status_code == 200  # one turn is free
            security._turns.acquire()
            try:
                res = _login(client, "sec2-queue", "sec2-queue-pass-1")
            finally:
                security._turns.release()
        assert res.status_code == 429 and res.json()["detail"] == security.SIGN_INS_BUSY
        assert res.headers["retry-after"] == "5"
        assert _login(client, "sec2-queue", "sec2-queue-pass-1").status_code == 200
