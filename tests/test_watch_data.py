import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import watch_data  # noqa: E402


def test_stale_and_fresh(tmp_path):
    f = tmp_path / "common_2026-12-04.db"
    f.write_bytes(b"x")
    now = time.time()
    os.utime(f, (now - 200 * 60, now - 200 * 60))
    ok, text = watch_data.check(str(tmp_path), now=now)
    assert not ok and "NO NEW DATA" in text            # day file older than 90 min
    live = tmp_path / "campus_live.db"
    live.write_bytes(b"x")
    os.utime(live, (now - 5 * 60, now - 5 * 60))
    assert watch_data.check(str(tmp_path), now=now)[0]  # campus_live.db 5 min old: fine
    os.utime(live, (now - 20 * 60, now - 20 * 60))
    assert not watch_data.check(str(tmp_path), now=now)[0]


def test_empty_folder(tmp_path):
    assert watch_data.check(str(tmp_path))[0] is False
