import configparser
import io
import csv
import os
import sqlite3
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]

import check_map                    # noqa: E402
import campus_collector as collector                    # noqa: E402
import extract                      # noqa: E402
import janitza_map as jm            # noqa: E402
from fake_meter import FakeMeter, write_map   # noqa: E402


@pytest.fixture
def setup(tmp_path):
    meter = FakeMeter()
    (tmp_path / "meters.csv").write_text(
        "id,janitza_name,host,port,unit_id,enabled\nR3105,UMG 3.105,127.0.0.1,%d,1,1\n" % meter.port)
    write_map(tmp_path / "map.csv")
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(os.path.join(ROOT, "collector.ini"), encoding="utf-8")
    cfg["collector"]["map_file"] = str(tmp_path / "map.csv")
    cfg["collector"]["equivalents_file"] = str(tmp_path / "maps" / "core_equivalents.csv")
    cfg["collector"]["min_free_gb"] = "0"
    cfg["core"]["file"] = os.path.join(ROOT, "core_signals.csv")
    cfg["harmonics"]["interval_s"] = "2"
    with open(tmp_path / "c.ini", "w") as f:
        cfg.write(f)
    yield tmp_path, meter
    meter.stop()


def run(tmp_path, seconds=4.5, extra=()):
    return collector.main(["--config", str(tmp_path / "c.ini"), "--meters", str(tmp_path / "meters.csv"),
                           "--data", str(tmp_path / "data"), "--test", str(seconds), "--no-upload"] + list(extra))


def test_unreleased_meter_is_refused(tmp_path):
    (tmp_path / "m.csv").write_text("id,janitza_name,host,port,unit_id,enabled\nR2215,UMG 2.215,139.6.51.141,502,1,1\n")
    with pytest.raises(ValueError):
        collector.load_meters(str(tmp_path / "m.csv"))


def test_shipped_meter_list_is_the_five_released():
    ms = collector.load_meters(os.path.join(ROOT, "meters.csv"))
    assert {m["host"] for m in ms} == {"139.6.51.92", "139.6.51.142", "139.6.51.143", "139.6.51.144", "139.6.51.140"}


def test_map_reading_arrays_and_names(tmp_path):
    write_map(tmp_path / "map.csv")
    e = jm.load_map(str(tmp_path / "map.csv"))
    paths = [x["path"] for x in e]
    assert "Device/VirtualMeter/Group1/I1/IHarmonics[39]" in paths
    h = [x for x in e if x["path"].endswith("IHarmonics[1]")][0]
    assert h["addr"] == 19502
    assert jm.short_name("Device/VirtualMeter/Group1/I1/IHarmonics[3]")[0] == "i_l1_h07_a"   # odd orders
    assert jm.short_name("Device/Measurements/UG/U2/ULNHarmonics[4]")[0] == "u_l2n_h05_v"
    assert jm.canonical("h_i_l1_1_avg") == "i_l1_h03_a_avg" and jm.canonical("h_u_l3_0") == "u_l3n_h01_v"
    assert jm.short_name("Device/Measurements/UG/U2/ULNRms")[0] == "u_l2n_v"


def test_core_only_without_list(setup):
    tmp, meter = setup
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(tmp / "c.ini")
    cfg["collector"]["map_file"] = str(tmp / "missing.csv")
    with open(tmp / "c.ini", "w") as f:
        cfg.write(f)
    assert run(tmp, 2.5) == 0
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    assert {r[0] for r in c.execute("select plan from layouts")} == {"fast"}
    assert c.execute("select count(*) from samples").fetchone()[0] >= 2


def test_full_recording_check_and_extract(setup, capsys):
    tmp, meter = setup
    # 1. check_map pairs core addresses with the Janitza list
    assert check_map.main(["--meter", "R3105", "--config", str(tmp / "c.ini"), "--meters", str(tmp / "meters.csv")]) == 0
    with open(tmp / "maps" / "core_equivalents.csv") as f:
        pairs = {r["path"]: int(r["core_address"]) for r in csv.DictReader(l for l in f if not l.startswith("#"))}
    assert pairs["Device/Measurements/UG/U1/ULNRms"] == 1000
    assert pairs["Device/VirtualMeter/Group1/I1/P"] == 1024
    assert "Device/VirtualMeter/Group1/Q1" not in pairs          # 250 var is not any core value
    # 2. record
    assert run(tmp) == 0
    assert meter.codes == {3}                                      # nothing but read requests
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    plans = {r[0] for r in c.execute("select plan from layouts")}
    assert plans == {"fast", "iharm", "harmonics"}            # v1.3.0: slow merged into fast
    fast = [r[0] for r in c.execute("select name from layouts where plan='fast'")]
    assert "u_l1n_v" in fast and "u_l1n_v_map" not in fast      # duplicates of core read only once
    assert "q1_total_var" in fast and "i_n_a_map" in fast         # values only the Janitza list has
    assert len(fast) == len(set(fast))
    assert c.execute("select count(*) from samples where layout like 'fast%'").fetchone()[0] >= 4
    ev = [r[0] for r in c.execute("select event from status")]
    assert "online" in ev and "values_refused" in ev               # D does not exist on the meter
    assert c.execute("select value from info where path='Device/Info/Name'").fetchone()[0] == "UMG 3.105"
    assert c.execute("select count(*) from agg_1min").fetchone()[0] > 30
    wp = c.execute("select value from latest where name='energy_wh'").fetchone()[0]
    assert abs(wp - 123456789.5) / wp < 1e-6                       # double read, float32 storage
    c.close()
    # 3. extract
    out = tmp / "export"
    assert extract.main([str(tmp / "data"), "--meters", "R3105", "--signals", "p_l1_w,thd_i_*", "--rate", "raw", "--out", str(out)]) == 0
    with open(out / "R3105_fast_raw.csv") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 4 and abs(float(rows[0]["p_l1_w"]) - 4537.0) < 0.01 and "thd_i_l1_pct" in rows[0]
    assert extract.main([str(tmp / "data"), "--signals", "u_l1n_v,i_l1_h*", "--rate", "1min", "--stats", "avg,max", "--out", str(out)]) == 0
    with open(out / "R3105_1min.csv") as f:
        row = next(csv.DictReader(f))
    assert abs(float(row["u_l1n_v_avg"]) - 230.1) < 0.01
    assert extract.main([str(tmp / "data"), "--signals", "i_l1_h*", "--rate", "10min", "--out", str(out)]) == 0
    with open(out / "R3105_10min.csv") as f:
        row = next(csv.DictReader(f))
    assert abs(float(row["i_l1_h01_a"]) - 20.0) < 0.01
    assert extract.main([str(tmp / "data"), "--list"]) == 0


def test_second_copy_refused(setup):
    import socket
    tmp, _ = setup
    s = socket.socket()
    s.bind(("127.0.0.1", collector.LOCK_PORT))
    try:
        assert run(tmp, 1) == 3
    finally:
        s.close()


def test_offline_meter_is_logged_and_recovers(setup):
    import socket
    tmp, meter = setup
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                  # nothing listens on this port
    (tmp / "meters.csv").write_text("id,janitza_name,host,port,unit_id,enabled\nR3105,UMG 3.105,127.0.0.1,%d,1,1\n" % port)
    assert run(tmp, 2) == 0
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    assert "offline" in [r[0] for r in c.execute("select event from status")]


def test_slow_harmonics_do_not_delay_fast_values(setup):
    tmp, meter = setup
    meter.slow_from = 19700                    # voltage harmonic block takes 2.5 s per request
    assert run(tmp, 6.5) == 0
    c = sqlite3.connect(list((tmp / "data").glob("common_*.db"))[0])
    ts = [r[0] / 1000 for r in c.execute("select ts_ms from samples where layout like 'fast%' order by ts_ms")]
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    assert len(ts) >= 6 and max(gaps) < 1.6
    assert c.execute("select count(*) from samples where layout like 'harmonics%'").fetchone()[0] >= 1
    its = [r[0] / 1000 for r in c.execute("select ts_ms from samples where layout like 'iharm%' order by ts_ms")]
    assert len(its) >= 6 and max(b - a for a, b in zip(its, its[1:])) < 1.6   # 1-s current harmonics keep pace


def test_live_file_written_and_uploaded(setup, monkeypatch):
    import sciebo_upload
    tmp, _ = setup
    puts = []

    class FakeDav:
        def __init__(self, *a, **k):
            pass

        def put(self, path, name):
            puts.append((name, os.path.getsize(path)))
            return os.path.getsize(path)

        def ensure_folder(self):
            pass

        def size(self, name):
            return None

    monkeypatch.setattr(sciebo_upload, "WebDav", FakeDav)
    (tmp / "sciebo.ini").write_text("[sciebo]\nurl = http://localhost/x\nuser = u\napp_password = p\nlive_minutes = 15\n")
    assert collector.main(["--config", str(tmp / "c.ini"), "--meters", str(tmp / "meters.csv"), "--data", str(tmp / "data"),
                           "--test", "5", "--sciebo", str(tmp / "sciebo.ini"), "--live-every", "2"]) == 0
    live = tmp / "data" / "live" / "campus_live.db"
    assert live.exists()
    c = sqlite3.connect(live)
    meta = dict(c.execute("select key, value from meta"))
    assert meta["live_minutes"] == "15" and int(meta["live_samples"]) > 0
    assert c.execute("select count(*) from samples where layout like 'fast%'").fetchone()[0] >= 1
    assert c.execute("select count(*) from layouts").fetchone()[0] > 30
    assert puts and {n for n, _ in puts} == {"campus_live.db", "campus_live_1min.csv"}


def test_live_window_only_recent(tmp_path):
    import time as _t
    from store import DayStore, Plan
    import livefile
    p = Plan("fast", 1, [{"name": "p_l1_w", "path": "x", "addr": 1, "fmt": "f", "regs": 2, "type": "float"}])
    st = DayStore(str(tmp_path), [p], {"version": "t"}, min_free_gb=0)
    st.start()
    now = _t.time()
    for age in (3600, 1200, 600, 60, 1):                       # seconds ago
        st.put("R3105", "fast", now - age, 1.0, [100.0])
    st.close()
    out, n = livefile.build_live(str(tmp_path), str(tmp_path / "campus_live.db"), minutes=15, clock=lambda: now)
    assert n == 3                                              # only 600, 60 and 1 s ago


def test_find_groups_shows_pe_group(setup, capsys):
    import find_groups
    tmp, meter = setup
    assert find_groups.main(["--meter", "R3105", "--config", str(tmp / "c.ini"), "--meters", str(tmp / "meters.csv"),
                             "--groups", "3", "--out", str(tmp / "maps")]) == 0
    out = capsys.readouterr().out
    assert "Sondermessung PE" in out and "0.0420" in out
    assert meter.codes == {3}


def test_extra_plan_only_on_chosen_meter(setup):
    tmp, meter = setup
    other = FakeMeter()
    try:
        (tmp / "meters.csv").write_text("id,janitza_name,host,port,unit_id,enabled\n"
                                        "R3105,UMG 3.105,127.0.0.1,%d,1,1\nR3236,UMG 3.236,127.0.0.1,%d,1,1\n"
                                        % (meter.port, other.port))
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(tmp / "c.ini")
        cfg["extra"] = {"interval_s": "1", "meters": "R3236",
                        "patterns": "\nDevice/VirtualMeter/Group2/I1/IRms -> i_pe_a A"}
        with open(tmp / "c.ini", "w") as f:
            cfg.write(f)
        assert run(tmp, 3.5) == 0
        db = list((tmp / "data").glob("common_*.db"))[0]
        c = sqlite3.connect(db)
        assert c.execute("select name, unit from layouts where plan='extra'").fetchall() == [("i_pe_a", "A")]
        meters = {r[0] for r in c.execute("select distinct meter from samples where layout like 'extra%'")}
        assert meters == {"R3236"}
        v = c.execute("select value from latest where meter='R3236' and name='i_pe_a'").fetchone()[0]
        assert abs(v - 0.042) < 1e-6
        assert c.execute("select count(*) from latest where meter='R3105' and name='i_pe_a'").fetchone()[0] == 0
        assert meter.codes == {3} and other.codes == {3}
    finally:
        other.stop()


def test_extract_reads_extra_plan(setup):
    tmp, meter = setup
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(tmp / "c.ini")
    cfg["extra"] = {"interval_s": "1", "meters": "R3105", "patterns": "\nDevice/VirtualMeter/Group2/I1/IRms -> i_pe_a A"}
    with open(tmp / "c.ini", "w") as f:
        cfg.write(f)
    assert run(tmp, 3.5) == 0
    out = tmp / "export"
    assert extract.main([str(tmp / "data"), "--signals", "i_pe_a", "--rate", "raw", "--out", str(out)]) == 0
    with open(out / "R3105_extra_raw.csv") as f:
        rows = list(csv.DictReader(f))
    assert rows and abs(float(rows[0]["i_pe_a"]) - 0.042) < 1e-6


def dav_mock():
    """A tiny local WebDAV server (PUT, MOVE, PROPFIND, MKCOL), like sciebo. -> (server, files, log)."""
    import http.server
    import threading
    import urllib.parse
    files, log = {}, []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _name(self, url):
            return urllib.parse.unquote(urllib.parse.urlparse(url).path).rstrip("/").rsplit("/", 1)[-1]

        def do_MKCOL(self):
            self.send_response(405); self.end_headers()

        def do_PUT(self):
            n = self._name(self.path)
            files[n] = self.rfile.read(int(self.headers["Content-Length"]))
            log.append(("PUT", n))
            self.send_response(201); self.end_headers()

        def do_MOVE(self):
            src, dst = self._name(self.path), self._name(self.headers["Destination"])
            assert self.headers["Overwrite"] == "T"
            files[dst] = files.pop(src)
            log.append(("MOVE", src, dst))
            self.send_response(204); self.end_headers()

        def do_PROPFIND(self):
            n = self._name(self.path)
            if n not in files:
                self.send_response(404); self.end_headers(); return
            body = ("<d:multistatus><d:getcontentlength>%d</d:getcontentlength></d:multistatus>" % len(files[n])).encode()
            self.send_response(207); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, files, log


def test_upload_uses_temp_name_then_move(tmp_path):
    """A broken upload must never replace a good file: PUT name.uploading, then MOVE to name."""
    import sciebo_upload
    srv, files, log = dav_mock()
    try:
        f = tmp_path / "common_2026-12-05.db"
        f.write_bytes(b"x" * 1000)
        dav = sciebo_upload.WebDav("http://127.0.0.1:%d/dav/folder/" % srv.server_port, "u", "p")
        assert dav.put(str(f), "common_2026-12-05.db") == 1000
        assert log == [("PUT", "common_2026-12-05.db.uploading"), ("MOVE", "common_2026-12-05.db.uploading", "common_2026-12-05.db")]
        assert set(files) == {"common_2026-12-05.db"} and dav.size("common_2026-12-05.db") == 1000
    finally:
        srv.shutdown()


def test_live_has_meters_now_and_no_1s_current_harmonics(setup):
    import time as _t
    import livefile
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    out, n = livefile.build_live(str(tmp / "data"), str(tmp / "campus_live.db"), minutes=15)
    c = sqlite3.connect(out)
    plans = {r[0] for r in c.execute("select distinct l.plan from samples s join layouts l on l.layout = s.layout")}
    assert "fast" in plans and "iharm" not in plans
    meter_, newest, age, online = c.execute("select * from meters_now").fetchone()
    assert meter_ == "R3105" and 0 <= age < 30 and online == 1


def test_history_file_without_duckdb(setup):
    import gzip as _gz
    import json as _json
    import livefile
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    out, n = livefile.build_history(str(tmp / "data"), str(tmp / "campus_history.db.gz"), days=7)
    raw = tmp / "history.db"
    raw.write_bytes(_gz.decompress(open(out, "rb").read()))
    c = sqlite3.connect(raw)
    names = {r[0] for r in c.execute("select distinct name from agg_10min")}
    assert "u_l1n_v" in names and not any("_h0" in x for x in names)
    spec, vals = c.execute("select spectrum, avg from harm_10min where spectrum = 'i_l1'").fetchone()
    vals = _json.loads(vals)
    assert abs(vals[0] - 20.0) < 0.01 and abs(vals[2] - 10.0) < 0.01 and vals[1] is None   # odd orders only
    u = _json.loads(c.execute("select avg from harm_10min where spectrum = 'u_l1n'").fetchone()[0])
    assert abs(u[0] - 230.0) < 0.01


def test_late_read_is_logged_as_missed(setup):
    tmp, meter = setup
    meter.slow_from = 19500                       # current harmonics (main connection) now take 2.5 s
    assert run(tmp, 6) == 0
    c = sqlite3.connect(list((tmp / "data").glob("common_*.db"))[0])
    assert c.execute("select count(*) from status where event = 'missed'").fetchone()[0] >= 1


def test_live_csv_one_row_per_meter_and_minute(setup):
    import livefile
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    day = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(day)
    t = int(c.execute("select max(ts_ms) from samples").fetchone()[0] // 1000 // 60 * 60)
    c.executemany("insert or replace into agg_1min values (?,?,?,?,?,?,?)",
                  [("R3105", "u_l1n_v", t - 60, 230.5, 230.0, 231.0, 60), ("R3105", "p_total_w", t - 60, 9000.0, 8000.0, 10000.0, 60),
                   ("R3105", "u_l1n_v", t - 120, 230.2, 230.0, 231.0, 60)])
    c.commit()
    c.close()
    out, n = livefile.build_live_csv(str(tmp / "data"), str(tmp / "campus_live_1min.csv"), minutes=60, clock=lambda: t + 5)
    rows = {int(r["ts_utc"]): r for r in csv.DictReader(open(out))}
    assert n == len(rows) >= 2 and all(r["meter"] == "R3105" for r in rows.values())
    assert rows[t - 60]["u_l1n_v"] == "230.5" and rows[t - 60]["p_total_w"] == "9000"
    assert rows[t - 120]["u_l1n_v"] == "230.2"


def test_snapshot_once_as_own_program(setup):
    """campus_snapshot.py --once makes campus_live.db, campus_live_1min.csv and campus_history.db.gz from the day files alone."""
    import campus_snapshot as snapshot
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    live = tmp / "data" / "live"
    for f in ("campus_live.db", "campus_live_1min.csv", "campus_history.db.gz"):
        if (live / f).exists():
            (live / f).unlink()
    assert snapshot.main(["--config", str(tmp / "c.ini"), "--meters", str(tmp / "meters.csv"),
                          "--sciebo", str(tmp / "none.ini"), "--data", str(tmp / "data"), "--once", "--no-upload"]) == 0
    assert (live / "campus_live.db").exists() and (live / "campus_live_1min.csv").exists() and (live / "campus_history.db.gz").exists()
    assert meter.codes == {3}


def test_collector_without_snapshots(setup):
    tmp, meter = setup
    assert run(tmp, 2.5, ["--live-every", "1", "--no-snapshots"]) == 0
    assert not (tmp / "data" / "live" / "campus_live.db").exists()


def test_disabled_unreleased_meter_is_listed_but_never_read():
    """meters.csv keeps UMG 2.215 for later, switched off; switching it on is still refused."""
    meters = collector.load_meters(os.path.join(ROOT, "meters.csv"))
    assert [m["id"] for m in meters] == ["R2115", "R2239", "R3105", "R3214", "R3236"]
    rows = open(os.path.join(ROOT, "meters.csv")).read()
    assert "R2215,UMG 2.215,139.6.51.141,502,1,0" in rows


def test_day_zip_csv_per_meter(setup):
    import zipfile
    import day_zip
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    day = list((tmp / "data").glob("common_*.db"))[0]
    d = day.stem[len("common_"):]
    out, counts = day_zip.make(str(day), str(tmp / "z"))
    assert os.path.basename(out) == "campus_day_%s.zip" % d
    z = zipfile.ZipFile(out)
    top = "campus_day_%s/" % d
    names = {n[len(top):] for n in z.namelist()}
    assert {"R3105_1s.csv", "R3105_iharm_1s.csv", "R3105_uharm_60s.csv", "status.csv", "values.csv", "README.txt"} <= names
    rows = list(csv.DictReader(io.StringIO(z.read(top + "R3105_1s.csv").decode())))
    assert len(rows) >= 3 and abs(float(rows[0]["u_l1n_v"]) - 230.1) < 0.01 and abs(float(rows[0]["p_l1_w"]) - 4537.0) < 0.1
    assert len({r["time_utc"] for r in rows}) == len(rows)
    hi = list(csv.DictReader(io.StringIO(z.read(top + "R3105_iharm_1s.csv").decode())))
    assert abs(float(hi[0]["i_l1_h01_a"]) - 20.0) < 0.01 and abs(float(hi[0]["i_l1_h03_a"]) - 10.0) < 0.01
    assert "NaN" in z.read(top + "R3105_1s.csv").decode()      # the refused value: NaN, never 0
    assert "Completeness" in z.read(top + "README.txt").decode()


def test_upload_day_file_and_zip_hourly_and_final(setup):
    """Our folder only: the day file + campus_day zip every hour (today so far), and complete after the day."""
    import datetime as _dt
    import threading as _th
    import time as _t
    import sciebo_upload
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    d = list((tmp / "data").glob("common_*.db"))[0].stem[len("common_"):]
    srv, files, log = dav_mock()
    try:
        cfg = {"url": "http://127.0.0.1:%d/dav/ours/" % srv.server_port, "user": "u", "password": "p",
               "every_min": 60, "keep_days": 7, "day_zip": True, "day_zip_hourly": True}
        up = sciebo_upload.Uploader(str(tmp / "data"), cfg, lambda *a: None, _th.Event(), clock=_t.time)
        assert up.run_once() == 2                              # today: day file + zip so far
        assert {"common_%s.db" % d, "campus_day_%s.zip" % d} <= set(files)
        assert not any("pq_seconds" in f or f.endswith(".gz") for f in files)
        later = (_dt.datetime.fromisoformat(d) + _dt.timedelta(days=1, hours=2)).replace(tzinfo=_dt.timezone.utc).timestamp()
        up.clock = lambda: later
        assert up.run_once() == 2                              # the finished day: final day file + final zip
        assert up.state["common_%s.db" % d]["zip"] == "campus_day_%s.zip" % d
        assert up.run_once() == 0                              # nothing twice
    finally:
        srv.shutdown()


def test_berlin_time_without_tz_table(monkeypatch):
    """Windows without tzdata: the EU rule must give the same local time as the tz table, all year."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    import berlin_time
    ref = ZoneInfo("Europe/Berlin")
    monkeypatch.setattr(berlin_time, "_TZ", None)
    t = _dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc)
    while t < _dt.datetime(2028, 1, 1, tzinfo=_dt.timezone.utc):
        assert berlin_time.to_berlin(t).strftime("%Y-%m-%d %H:%M") == t.astimezone(ref).strftime("%Y-%m-%d %H:%M"), t
        t += _dt.timedelta(minutes=30)


def test_live_csv_and_day_zip_without_tz_table(setup, monkeypatch):
    import berlin_time
    import day_zip
    import livefile
    monkeypatch.setattr(berlin_time, "_TZ", None)
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    out, n = livefile.build_live_csv(str(tmp / "data"), str(tmp / "c.csv"), minutes=60)
    assert os.path.exists(out)
    day = list((tmp / "data").glob("common_*.db"))[0]
    z, counts = day_zip.make(str(day), str(tmp / "z"))
    assert counts


def ping_mock(fail=False):
    """A tiny stand-in for hc-ping.com: records (path, text) of every signal."""
    import http.server
    import threading
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got.append((self.path, self.rfile.read(int(self.headers["Content-Length"])).decode()))
            self.send_response(500 if fail else 200); self.send_header("Content-Length", "2"); self.end_headers()
            self.wfile.write(b"OK")

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, got


def test_heartbeat_after_live_upload(setup):
    """v1.5.2: after campus_live.db + csv are on sciebo, signal 'alive'; 'meters' only when all meters deliver."""
    import campus_snapshot as snapshot
    tmp, meter = setup
    assert run(tmp, 3.5) == 0
    dav, files, log = dav_mock()
    ping, got = ping_mock()
    try:
        base = "http://127.0.0.1:%d" % ping.server_port
        (tmp / "s.ini").write_text("[sciebo]\nurl = http://127.0.0.1:%d/dav/f/\nuser = u\napp_password = p\n"
                                   "[healthcheck]\nalive_url = %s/alive-uuid\nmeters_url = %s/meters-uuid\n"
                                   % (dav.server_port, base, base))
        args = ["--config", str(tmp / "c.ini"), "--sciebo", str(tmp / "s.ini"), "--data", str(tmp / "data"), "--once"]
        # all meters (just R3105) deliver -> plain meters signal
        (tmp / "m1.csv").write_text(open(tmp / "meters.csv").read())
        assert snapshot.main(args + ["--meters", str(tmp / "m1.csv")]) == 0
        assert "campus_live.db" in files and "campus_live_1min.csv" in files
        assert ("/alive-uuid", "live files uploaded") in got
        assert ("/meters-uuid", "1/1 meters online") in got
        # one expected meter never delivered -> only a /log line, no success signal
        got.clear()
        (tmp / "m2.csv").write_text(open(tmp / "meters.csv").read() + "R3214,UMG 3.214,127.0.0.1,1,1,1\n")
        assert snapshot.main(args + ["--meters", str(tmp / "m2.csv")]) == 0
        assert ("/alive-uuid", "live files uploaded") in got
        assert ("/meters-uuid/log", "1/2 meters online; offline: R3214") in got
        assert not any(p == "/meters-uuid" for p, _ in got)
        assert meter.codes == {3}
    finally:
        dav.shutdown(); ping.shutdown()


def test_heartbeat_failure_never_stops_and_logs_once(tmp_path):
    import heartbeat
    ping, got = ping_mock(fail=True)
    lines = []
    try:
        hb = heartbeat.Heartbeat({"alive_url": "http://127.0.0.1:%d/a" % ping.server_port, "meters_url": ""}, [],
                                 lambda *a: lines.append(a))
        for _ in range(3):
            hb.after_upload(str(tmp_path / "none.db"))
        assert len(got) == 3 and [l[1] for l in lines] == ["ping_failed"]
    finally:
        ping.shutdown()


def test_heartbeat_config_optional_and_https_only(tmp_path):
    import heartbeat
    (tmp_path / "a.ini").write_text("[sciebo]\nurl = https://x/\n")
    assert heartbeat.load(str(tmp_path / "a.ini")) is None
    (tmp_path / "b.ini").write_text("[healthcheck]\nalive_url = http://hc-ping.com/x\n")
    with pytest.raises(ValueError):
        heartbeat.load(str(tmp_path / "b.ini"))
    (tmp_path / "c.ini").write_text("[healthcheck]\nalive_url = https://hc-ping.com/x/\nmeters_url =\n")
    assert heartbeat.load(str(tmp_path / "c.ini")) == {"alive_url": "https://hc-ping.com/x", "meters_url": ""}


def test_uploaded_copy_creates_no_wal_files(tmp_path):
    """v1.5.3: the copy uploaded to sciebo is in rollback mode, so readers create no -wal/-shm files."""
    import sqlite3
    import sciebo_upload
    src = tmp_path / "src.db"
    c = sqlite3.connect(src)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (x)")
    c.execute("INSERT INTO t VALUES (1)")
    c.commit()
    out = tmp_path / "up"
    out.mkdir()
    sciebo_upload.snapshot(str(src), str(out / "copy.db"))
    r = sqlite3.connect("file:%s?mode=ro" % (out / "copy.db"), uri=True)
    assert r.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert r.execute("SELECT x FROM t").fetchone() == (1,)
    r.close()
    r = sqlite3.connect(out / "copy.db")              # also a normal (read-write) reader
    r.execute("SELECT x FROM t").fetchone()
    assert sorted(os.listdir(out)) == ["copy.db"]
    r.close()
    c.close()


def test_import_group2_package(tmp_path):
    """import_group2: group 2's CSV package -> our day file, matched by register, values and averages exact."""
    import csv as _csv
    import io as _io
    import zipfile as _zip
    import import_group2
    import store
    plans = [store.Plan("fast", 1, [dict(name="p_total_w", path="P", addr=1000, type="float", fmt="f", unit="W"),
                                    dict(name="u_l1n_v", path="U", addr=1002, type="float", fmt="f", unit="V")]),
             store.Plan("iharm", 1, [dict(name="i_l1_h01_a", path="I1", addr=1684, type="float", fmt="f", unit="A")],
                        agg=("10min",)),
             store.Plan("harmonics", 60, [dict(name="u_l1n_h01_v", path="H1", addr=2000, type="float", fmt="f", unit="V")],
                        agg=("10min",))]
    tpl = store.DayStore(str(tmp_path / "tpl"), plans, meta={"version": "1.5.3"}, min_free_gb=0, echo=lambda *a: None)
    c = tpl.conn("2026-12-08")
    c.commit()
    c.close()
    day0 = 1796342400                                   # 2026-12-04 00:00 UTC
    pkg = tmp_path / "pq_seconds_2026-12-04.zip"
    with _zip.ZipFile(pkg, "w") as z:
        def w(name, header, rows):
            s = _io.StringIO()
            wr = _csv.writer(s)
            wr.writerow(header)
            wr.writerows(rows)
            z.writestr("pq/" + name, s.getvalue())
        w("meta.csv", ["key", "value"], [["day_utc", "2026-12-04"], ["version", "1s-1.8"]])
        w("signals.csv", ["table", "layout", "position", "csv_column", "column", "format", "janitza_path", "register", "type"],
          [["main_1s", 1, 0, "U_L1N_V", "x", "f", "U", 1002, "float"], ["main_1s", 1, 1, "P_total_W", "x", "f", "P", 1000, "float"],
           ["harmonics_i", 1, 0, "I_L1_harm_0_A", "x", "f", "I1", 1684, "float"],
           ["harmonics_u", 1, 0, "U_L1N_harm_0_V", "x", "f", "H1", 2000, "float"]])
        w("main_1s.csv", ["meter", "ts", "time_utc", "time_berlin", "lag_ms", "U_L1N_V", "P_total_W"],
          [["UMG 3.105", day0 + i, "", "", 50, 230 + i % 2, 1000 + i] for i in range(120)] +
          [["UMG 2.215", day0, "", "", 50, 1, 1]] +                              # not released: dropped
          [["UMG 3.105", day0 - 1, "", "", 50, 1, 1]])                           # other day: dropped
        w("harmonics_i.csv", ["meter", "ts", "time_utc", "time_berlin", "lag_ms", "I_L1_harm_0_A"],
          [["UMG 3.105", day0 + i, "", "", 50, "" if i == 3 else 5.0] for i in range(10)])
        w("harmonics_u.csv", ["meter", "ts", "time_utc", "time_berlin", "lag_ms", "U_L1N_harm_0_V"],
          [["UMG 3.105", day0, "", "", 3000, 229.5]])
        w("status.csv", ["ts", "time_utc", "time_berlin", "meter", "connection", "event", "detail"],
          [[day0 + 5, "", "", "UMG 3.105", "main", "online", "ok"], [day0 + 6, "", "", "UMG 2.215", "main", "offline", "x"]])
    db, zp, counts = import_group2.convert(str(pkg), str(tmp_path / "tpl" / "common_2026-12-08.db"), str(tmp_path / "out"),
                                           echo=lambda *a: None)
    assert counts == {"R3105/fast": 120, "R3105/iharm": 10, "R3105/harmonics": 1}
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    lay = [r[0] for r in con.execute("SELECT name FROM layouts WHERE plan='fast' ORDER BY idx")]
    blob = con.execute("SELECT data FROM samples WHERE meter='R3105' AND layout LIKE 'fast%' AND ts_ms=?",
                       ((day0 + 7) * 1000,)).fetchone()[0]
    assert dict(zip(lay, store.unpack(blob))) == {"p_total_w": 1007.0, "u_l1n_v": 231.0}   # matched by register
    assert con.execute("SELECT avg, n FROM agg_1min WHERE name='p_total_w' AND ts=?", (day0,)).fetchone() == (1029.5, 60)
    assert con.execute("SELECT n FROM agg_10min WHERE name='i_l1_h01_a'").fetchone() == (9,)  # empty value skipped
    assert "group 2" in dict(con.execute("SELECT key, value FROM meta"))["source"]
    ev = [r[0] for r in con.execute("SELECT event FROM status ORDER BY ts")]
    assert ev == ["imported", "online"]
    con.close()
    assert os.path.exists(zp) and sorted(os.listdir(tmp_path / "out")) == ["campus_day_2026-12-04.zip", "common_2026-12-04.db"]
