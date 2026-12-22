"""Stage 1 platform: login, roles, downloads, report, status page, EN 50160 U 100 % cell.

Runs the real Dash app against a small DuckDB with the analysis package's tables and a stand-in analysis package.
"""
import re
import datetime as dt
import json
import os
import sys
import textwrap

import duckdb
import pandas as pd
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "dashboard"))

import app as dash_app  # noqa: E402
import auth  # noqa: E402
from data import METERS, DataSource  # noqa: E402

PW = "correct-horse-1"


@pytest.fixture()
def env(tmp_path):
    now = pd.Timestamp.now("UTC").tz_localize(None).floor("min")
    week = (now - pd.Timedelta(days=now.weekday())).normalize()
    db = str(tmp_path / "its.duckdb")
    c = duckdb.connect(db)
    c.execute("CREATE TABLE readings (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP)")
    c.execute("CREATE TABLE raw (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, value DOUBLE)")
    c.execute("CREATE TABLE agg (meter_id VARCHAR, rate VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, avg DOUBLE, min DOUBLE, max DOUBLE)")
    c.execute("CREATE TABLE status (ts_utc TIMESTAMP, meter_id VARCHAR, event VARCHAR, detail VARCHAR)")
    c.execute("CREATE TABLE meter_info (meter_id VARCHAR, path VARCHAR, value VARCHAR, ts_utc TIMESTAMP)")
    rows_r, rows_a = [], []
    for m in METERS:
        c.execute("INSERT INTO meter_info VALUES (?, 'Device/VirtualMeter/Group1/Name', 'Einspeisung', ?)", [m, now])
        for i in range(30):
            t = now - pd.Timedelta(minutes=30 - i)
            rows_r.append((m, "fast", t))
            for sig, v in (("p_total_w", 5000.0), ("u_l1n_v", 231.0), ("f_hz", 50.0)):
                rows_a.append((m, "1min", t, sig, v, v, v))
        t = week
        while t < now:
            for k, sig in enumerate(("u_l1n_v", "u_l2n_v", "u_l3n_v")):
                v = 226.0 + k + (t.hour % 10)
                rows_a.append((m, "10min", t, sig, v, v, v))
            t += pd.Timedelta(minutes=10)
    c.executemany("INSERT INTO readings VALUES (?,?,?)", rows_r)
    c.executemany("INSERT INTO agg VALUES (?,?,?,?,?,?,?)", rows_a)
    c.close()

    ana = tmp_path / "analysis"
    (ana / "en50160").mkdir(parents=True)
    (ana / "ingest").mkdir()
    (ana / "en50160" / "en50160_weekly.py").write_text(textwrap.dedent(f"""
        import pandas as pd
        PARAMS = {{"voltage_95": 253, "voltage_100": 253, "frequency_995": 50.5, "unbalance": 2, "thd_u_meter": 8,
                   "thd_u_h2_40": 8, "harmonic_h05": 6, "harmonic_h15": 0.5}}
        def weekly_table(c):
            return pd.DataFrame([{{"param": k, "hi": v}} for k, v in PARAMS.items()])
        def meter_summary(weekly):
            rows = []
            for m in {METERS!r}:
                for k in PARAMS:
                    rows.append({{"meter_id": m, "week_start": pd.Timestamp("{week.date()}"), "param": k,
                                  "p95_max": 0.67 if k == "harmonic_h15" else 1.0, "verdict": "NO_DATA", "min_coverage": 0.5}})
            return pd.DataFrame(rows)
        def event_list(c):
            return pd.DataFrame()
        """))
    (ana / "ingest" / "health_report.py").write_text("def health_tables(c, days):\n    raise RuntimeError('not used')\n")

    files = tmp_path / "sciebo"
    files.mkdir()
    for n in ("campus_day_2026-12-08.zip", "common_2026-12-08.db", "READ_ME_FIRST_data_reference_2026-12-07.pdf",
              "campus_live_1min.csv", "sciebo.ini", "campus_live.db"):
        (files / n).write_bytes(b"x" * 10)

    users = auth.Users(tmp_path / "users.json")
    for name, role in (("mayank", "admin"), ("gast", "guest"), ("elektro", "staff")):
        users.add(name, PW, role)
    users.save()
    ds = DataSource(db, str(ana), None)
    app = dash_app.build_app(ds, users=auth.Users(tmp_path / "users.json"), files_dir=str(files))
    return app, ds, tmp_path


def login(client, user, pw=PW):
    client.get("/login")
    with client.session_transaction() as s:
        csrf = s["csrf"]
    return client.post("/login", data={"user": user, "password": pw, "csrf": csrf, "next": "/"})


def page(client, path):
    body = {"output": "page.children", "outputs": {"id": "page", "property": "children"},
            "inputs": [{"id": "url", "property": "pathname", "value": path},
                       {"id": "lang", "property": "data", "value": "en"},
                       {"id": "tick", "property": "n_intervals", "value": 0},
                       {"id": "theme", "property": "data", "value": "light"}],
            "changedPropIds": ["url.pathname"], "state": []}
    r = client.post("/_dash-update-component", json=body)
    assert r.status_code == 200, r.data[:300]
    return json.dumps(r.get_json(), ensure_ascii=False)


def test_users_file_stores_hashes_only(env):
    _app, _ds, tmp = env
    text = (tmp / "users.json").read_text()
    assert PW not in text and "scrypt" in text or "pbkdf2" in text
    with pytest.raises(ValueError):
        auth.Users(tmp / "x.json").add("bob", "short", "guest")
    with pytest.raises(ValueError):
        auth.Users(tmp / "x.json").add("bob", PW, "superuser")


def test_login_required_and_throttled(env):
    app, _ds, _tmp = env
    c = app.server.test_client()
    assert c.get("/").status_code == 302 and "/login" in c.get("/").headers["Location"]
    assert c.post("/_dash-update-component", json={}).status_code == 401
    assert c.get("/download/campus_day_2026-12-08.zip").status_code == 401
    assert login(c, "mayank", "wrong-password").status_code == 401
    r = login(c, "mayank")
    assert r.status_code == 302
    assert c.get("/").status_code == 200
    c2 = app.server.test_client()
    for _ in range(5):
        login(c2, "gast", "nope-nope-nope")
    assert login(c2, "gast").status_code == 429                     # blocked even with the right password


def test_roles_pages_and_downloads(env):
    app, _ds, _tmp = env
    g = app.server.test_client()
    login(g, "gast")
    assert "not part of your access" in page(g, "/nilm")
    assert "not part of your access" in page(g, "/admin")
    assert "Reports and files" in page(g, "/files")
    assert g.get("/download/campus_day_2026-12-08.zip").status_code == 200
    assert g.get("/download/common_2026-12-08.db").status_code == 404      # full .db files: not for guests
    assert g.get("/download/sciebo.ini").status_code == 404                 # never offered
    assert g.get("/download/campus_live.db").status_code == 404
    assert g.get("/download/..%2Fusers.json").status_code == 404
    a = app.server.test_client()
    login(a, "mayank")
    assert a.get("/download/common_2026-12-08.db").status_code == 200
    files = page(a, "/files")
    assert "common_2026-12-08.db" in files and "sciebo.ini" not in files


def test_status_page_and_en50160_report(env):
    app, _ds, _tmp = env
    e = app.server.test_client()
    login(e, "elektro")
    st = page(e, "/status")
    assert "5/5 meters online" in st
    assert "Check needed" in st and "No live file" in st             # no live file in this test: never shown as OK
    rep = e.get("/report/en50160.html")
    assert rep.status_code == 200
    html = rep.get_data(as_text=True)
    assert "195.5–253" in html and "207–253" in html and "226.0–" in html       # U 100 %: min–max of 10-min means
    csv = e.get("/report/en50160.csv").get_data(as_text=True)
    assert csv.splitlines()[0] == "week,meter,parameter,value,limit,verdict,coverage_pct"
    pq = page(e, "/pq")
    assert "195.5–253" in pq and "0.67" in pq


def test_analysis_loaded_from_its_own_folder(env, monkeypatch):
    """A module with the same name loaded earlier (e.g. by the analysis package's own tests) must not be used."""
    import types
    _app, ds, _tmp = env
    wrong = types.ModuleType("en50160_weekly")
    wrong.weekly_table = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("wrong module"))
    monkeypatch.setitem(sys.modules, "en50160_weekly", wrong)
    en = ds._import("en50160", "en50160_weekly")
    assert en is not None and en is not wrong
    assert str(ds.analysis_dir) in en.__file__


def test_local_mode_and_guard(env, tmp_path):
    _app, ds, _tmp = env
    local = dash_app.build_app(ds, users=None, files_dir=None)
    c = local.server.test_client()
    assert c.get("/").status_code == 200                                    # this laptop only: no login, as before
    with pytest.raises(SystemExit):
        dash_app.open_users(None, "0.0.0.0")                                # other devices never without login
    with pytest.raises(SystemExit):
        dash_app.open_users(str(tmp_path / "missing.json"), "127.0.0.1")


def test_en50160_report_of_a_chosen_week(env):
    """Reports and files lists every week; ?week= gives exactly that week, unknown weeks and bad dates are refused."""
    app, ds, _tmp = env
    e = app.server.test_client()
    login(e, "elektro")
    files = page(e, "/files")
    weeks = sorted(set(re.findall(r"/report/en50160\.csv\?week=(\d{4}-\d{2}-\d{2})", files)))
    assert weeks
    for w in weeks:
        rows = e.get(f"/report/en50160.csv?week={w}").get_data(as_text=True).splitlines()[1:]
        assert rows and all(r.startswith(w) for r in rows)
    assert e.get("/report/en50160.csv?week=2020-01-06").status_code == 404
    assert e.get("/report/en50160.csv?week=2026-99-99").status_code == 400
    assert e.get("/report/en50160.csv?week=../x").status_code == 400


def test_meter_detail_opens_with_the_first_meter_and_a_filled_page(env):
    """The start values must be real values: with no_update the browser never asks for the page body (blank page)."""
    app, _ds, _tmp = env
    key = next(k for k in app.callback_map if "md-meter.value" in k)
    fn = app.callback_map[key]["callback"].__wrapped__
    assert fn("md-meter", "") == ("R2115", "p", "1h")
    assert fn("md-meter", "?m=R3236&sig=i") == ("R3236", "i", "6h")
