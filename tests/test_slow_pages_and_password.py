"""Slow results never pile up, and temporary passwords must be changed before anything else."""
import os
import sys
import threading
import time
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from auth import Users, install  # noqa: E402
from data import PENDING, DataSource  # noqa: E402


# ---- slow results ------------------------------------------------------------------------------
@pytest.fixture
def ds(tmp_path):
    db = tmp_path / "its.duckdb"
    duckdb.connect(str(db)).close()
    return DataSource(str(db))


def test_slow_result_runs_once_in_the_background(ds):
    calls, gate = [], threading.Event()

    def slow():
        calls.append(1)
        gate.wait(5)
        return {"ok": True}

    # ten page requests while it is still computing: one computation, every request answers at once
    t0 = time.time()
    answers = [ds.heavy("en50160", slow) for _ in range(10)]
    assert time.time() - t0 < 1
    assert all(a is PENDING for a in answers)
    assert ds.pending("en50160")
    gate.set()
    for _ in range(50):
        if not ds.pending("en50160"):
            break
        time.sleep(0.05)
    assert ds.heavy("en50160", slow) == {"ok": True}
    assert len(calls) == 1
    assert ds.heavy_age("en50160") < 5


def test_stale_slow_result_is_shown_while_refreshing(ds):
    ds.heavy("k", lambda: 1, ttl=0)
    for _ in range(50):
        if not ds.pending("k"):
            break
        time.sleep(0.05)
    gate = threading.Event()
    assert ds.heavy("k", lambda: (gate.wait(5), 2)[1], ttl=0) == 1   # old value while the new one computes
    gate.set()


def test_failing_slow_result_does_not_restart_every_request(ds):
    calls = []

    def bad():
        calls.append(1)
        raise RuntimeError("boom")

    ds.heavy("bad", bad)
    for _ in range(50):
        if not ds.pending("bad"):
            break
        time.sleep(0.05)
    for _ in range(5):
        assert ds.heavy("bad", bad) is PENDING
    time.sleep(0.2)
    assert len(calls) == 1


def test_cached_computes_once_for_concurrent_requests(ds):
    calls = []

    def f():
        calls.append(1)
        time.sleep(0.3)
        return 42

    out = []
    threads = [threading.Thread(target=lambda: out.append(ds.cached("x", f))) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert out == [42] * 8 and len(calls) == 1


def test_pending_is_falsy_and_clear_keeps_slow_results(ds):
    assert not PENDING
    ds.heavy("k2", lambda: 5)
    for _ in range(50):
        if not ds.pending("k2"):
            break
        time.sleep(0.05)
    ds.clear()
    assert ds.heavy("k2", lambda: 6) == 5


# ---- temporary passwords --------------------------------------------------------------------------
@pytest.fixture
def site(tmp_path):
    from flask import Flask
    users = Users(tmp_path / "users.json")
    users.add("anwar", "temporary-123", "team", "Anwar", must_change=True)
    users.add("mayank", "my-own-password", "admin", "Mayank")
    users.save()
    app = Flask(__name__)
    install(app, users)

    @app.route("/")
    def home():
        return "dashboard"

    app.config["TESTING"] = True
    return app, users


def login(c, user, pw):
    c.get("/login")
    with c.session_transaction() as s:
        csrf = s["csrf"]
    return c.post("/login", data={"user": user, "password": pw, "csrf": csrf, "next": "/"})


def change(c, cur, new, rep=None):
    c.get("/password")
    with c.session_transaction() as s:
        csrf = s["csrf"]
    return c.post("/password", data={"current": cur, "new": new, "repeat": rep or new, "csrf": csrf, "next": "/"})


def test_temporary_password_must_be_changed_first(site, monkeypatch):
    app, users = site
    monkeypatch.setattr("auth.time.sleep", lambda s: None)
    c = app.test_client()
    r = login(c, "anwar", "temporary-123")
    assert r.status_code == 302 and r.headers["Location"].startswith("/password")
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"].startswith("/password")
    assert c.post("/_dash-update-component").status_code == 403
    assert b"Choose your own password" in c.get("/password").data

    assert change(c, "wrong-one-xx", "new-password-1").status_code == 401
    assert change(c, "temporary-123", "new-password-1", "other-password").status_code == 400
    assert change(c, "temporary-123", "temporary-123").status_code == 400
    assert change(c, "temporary-123", "short").status_code == 400
    r = change(c, "temporary-123", "new-password-1")
    assert r.status_code == 302 and r.headers["Location"] == "/"
    assert c.get("/").data == b"dashboard"

    saved = Users(users.path)                      # stored on disk, mark removed, old password gone
    assert not saved.must_change("anwar")
    assert saved.check("anwar", "new-password-1")
    assert not saved.check("anwar", "temporary-123")


def test_normal_account_is_not_forced(site):
    app, _ = site
    c = app.test_client()
    r = login(c, "mayank", "my-own-password")
    assert r.headers["Location"] == "/"
    assert c.get("/").data == b"dashboard"
    assert b"Change password" in c.get("/password").data


def test_users_cli_marks_generated_passwords_and_expire(tmp_path, capsys):
    import users as cli
    f = str(tmp_path / "u.json")
    cli.main(["--file", f, "add", "freiburg", "--role", "professor", "--name", "Prof. Michael Freiburg", "--generate"])
    assert Users(f).must_change("freiburg")
    Users(f).set_password("freiburg", "his-own-password")
    assert not Users(f).must_change("freiburg")
    cli.main(["--file", f, "expire", "freiburg"])
    assert Users(f).must_change("freiburg")
    with pytest.raises(SystemExit):
        cli.main(["--file", f, "expire", "nobody"])


def test_running_dashboard_sees_cli_changes(site, monkeypatch):
    app, users = site
    monkeypatch.setattr("auth.time.sleep", lambda s: None)
    other = Users(users.path)                        # what users.py does while the dashboard runs
    other.add("kareem", "temporary-456", "team", "Kareem", must_change=True)
    time.sleep(0.01)
    other.save()
    os.utime(users.path, None)
    c = app.test_client()
    r = login(c, "kareem", "temporary-456")
    assert r.headers["Location"].startswith("/password")


def test_short_wait_returns_a_quick_result(ds):
    assert ds.heavy("quick", lambda: 7, wait=2) == 7


def test_short_wait_gives_up_on_a_slow_result(ds):
    gate = threading.Event()
    t0 = time.time()
    assert ds.heavy("slow2", lambda: (gate.wait(5), 1)[1], wait=0.3) is PENDING
    assert time.time() - t0 < 1
    gate.set()
