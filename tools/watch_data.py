"""Alarm when the lab PC stops delivering data. Runs on your laptop, reads only the synced sciebo folder.

  python tools/watch_data.py --src "<synced sciebo folder>"                    (message on screen only)
  python tools/watch_data.py --src "<folder>" --telegram                       (also a Telegram message)

Every --every seconds (default 300) it looks at the newest file time of campus_live.db (or, without campus_live.db,
the newest common_*.db). If that is older than --max-age minutes (default: 15 with campus_live.db, 90 without),
it reports "NO NEW DATA" once, and "data back" once when it recovers.
Telegram: set the environment variables TELEGRAM_TOKEN and TELEGRAM_CHAT_ID (never put them in git).
Limit: it only works while this laptop is on and the sciebo client is syncing.
"""
import argparse
import datetime as dt
import glob
import json
import os
import time
import urllib.parse
import urllib.request


def newest(src):
    live = os.path.join(src, "campus_live.db")
    if os.path.exists(live):
        return "campus_live.db", os.path.getmtime(live)
    days = sorted(glob.glob(os.path.join(src, "common_*.db")), key=os.path.getmtime)
    if not days:
        return None, None
    return os.path.basename(days[-1]), os.path.getmtime(days[-1])


def check(src, max_age_min=None, now=None):
    """-> (ok, text)"""
    now = now or time.time()
    name, mtime = newest(src)
    if name is None:
        return False, "no data files in %s" % src
    limit = max_age_min if max_age_min else (15 if name == "campus_live.db" else 90)
    age = (now - mtime) / 60
    when = dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
    if age > limit:
        return False, "NO NEW DATA: %s last changed %s (%.0f min ago, limit %d min). Lab PC off, restarted or offline?" % (name, when, age, limit)
    return True, "data ok: %s changed %s (%.0f min ago)" % (name, when, age)


def telegram(text):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("  (Telegram not set up: TELEGRAM_TOKEN / TELEGRAM_CHAT_ID missing)")
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": "ITS collector: " + text}).encode()
    try:
        with urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % token, data, timeout=20) as r:
            json.load(r)
    except Exception as exc:                     # an alarm problem must never stop the watcher
        print("  Telegram failed: %s" % exc)


def main(argv=None):
    ap = argparse.ArgumentParser(description="alarm when no new data reaches sciebo")
    ap.add_argument("--src", required=True)
    ap.add_argument("--every", type=int, default=300)
    ap.add_argument("--max-age", type=int, help="minutes (default 15 with campus_live.db, 90 without)")
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--once", action="store_true", help="check once and stop (exit code 1 = no new data)")
    a = ap.parse_args(argv)
    src = os.path.expanduser(a.src)
    last_ok = None
    while True:
        ok, text = check(src, a.max_age)
        stamp = dt.datetime.now().strftime("%H:%M")
        if a.once:
            print(text)
            return 0 if ok else 1
        if ok != last_ok:                        # report only changes, not every round
            print("%s  %s" % (stamp, text))
            if a.telegram and (last_ok is not None or not ok):
                telegram(text if not ok else "data back. " + text)
            last_ok = ok
        time.sleep(a.every)


if __name__ == "__main__":
    raise SystemExit(main())
