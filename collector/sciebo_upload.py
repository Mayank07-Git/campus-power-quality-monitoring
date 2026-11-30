"""Automatic upload of the day databases to sciebo (the university cloud). Plain Python, no packages.

Runs inside collector.py when a file sciebo.ini exists next to it (see sciebo.ini.example):

  - every hour: a clean copy of today's database is uploaded (it replaces the previous copy)
  - after midnight: the finished day file is uploaded once more, complete
  - local day files older than keep_days are deleted, but only after sciebo confirmed the
    same size. If sciebo cannot be reached, the files wait and the upload is tried again.

It uses sciebo's WebDAV address and an app password (sciebo > Settings > Security > app password).
The password stays in sciebo.ini on the lab PC. Never put sciebo.ini into the project or a zip.
"""
import base64
import configparser
import datetime as dt
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UTC = dt.timezone.utc


def load_config(path):
    if not os.path.exists(path):
        return None
    cp = configparser.ConfigParser(interpolation=None)   # %20 and %40 in the url are not variables
    cp.read(path, encoding="utf-8")
    s = cp["sciebo"]
    cfg = {"url": s["url"].rstrip("/") + "/", "user": s["user"], "password": s["app_password"],
           "every_min": float(s.get("upload_every_min", "60")), "keep_days": int(s.get("keep_days", "7")),
           "enabled": s.get("enabled", "yes").strip().lower() in ("yes", "1", "true")}
    if not cfg["url"].startswith("https://") and "127.0.0.1" not in cfg["url"] and "localhost" not in cfg["url"]:
        raise ValueError("sciebo url must start with https://")
    return cfg


def snapshot(src, dst):
    """Clean copy of a database that is being written (SQLite backup API)."""
    tmp = dst + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    import pathlib
    s = sqlite3.connect(pathlib.Path(src).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(tmp)
    with d:
        s.backup(d)
    s.close()
    d.close()
    os.replace(tmp, dst)
    return dst


class WebDav:
    def __init__(self, url, user, password, timeout=120):
        self.url, self.timeout = url, timeout
        token = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
        self.headers = {"Authorization": "Basic " + token}

    def _req(self, method, name="", data=None, extra=None):
        url = self.url + urllib.parse.quote(name)
        req = urllib.request.Request(url, data=data, method=method, headers=dict(self.headers, **(extra or {})))
        return urllib.request.urlopen(req, timeout=self.timeout)

    def ensure_folder(self):
        try:
            self._req("MKCOL").close()
        except urllib.error.HTTPError as e:
            if e.code not in (405, 301):          # 405 = the folder exists already
                raise

    def put(self, path, name):
        with open(path, "rb") as f:
            data = f.read()
        self._req("PUT", name, data, {"Content-Type": "application/octet-stream"}).close()
        return len(data)

    def size(self, name):
        try:
            r = self._req("PROPFIND", name, b"", {"Depth": "0"})
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        body = r.read().decode("utf-8", "replace")
        r.close()
        start = body.find("getcontentlength>")
        if start < 0:
            return None
        start += len("getcontentlength>")
        return int(body[start:body.find("<", start)])


class Uploader(threading.Thread):
    def __init__(self, db_folder, cfg, status, stop, clock=time.time, prefix="common_"):
        threading.Thread.__init__(self, name="sciebo", daemon=True)
        self.folder, self.cfg, self.status, self.stop, self.clock = db_folder, cfg, status, stop, clock
        self.prefix = prefix
        self.dav = WebDav(cfg["url"], cfg["user"], cfg["password"])
        self.state_path = os.path.join(db_folder, "uploads.json")
        self.tmp = os.path.join(db_folder, "upload_tmp")
        os.makedirs(self.tmp, exist_ok=True)
        try:
            with open(self.state_path, encoding="utf-8") as f:
                self.state = json.load(f)
        except (OSError, ValueError):
            self.state = {}                         # file name -> {"size", "mtime", "done"}
        self.failures = 0

    def _save(self):
        with open(self.state_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1)
        os.replace(self.state_path + ".tmp", self.state_path)

    def run_once(self):
        """One round: upload what is new, clean up what is safe. Returns number of files uploaded."""
        today = dt.datetime.fromtimestamp(self.clock(), UTC).strftime("%Y-%m-%d")
        self.dav.ensure_folder()
        uploaded = 0
        for name in sorted(os.listdir(self.folder)):
            if not (name.startswith(self.prefix) and name.endswith(".db")):
                continue
            path = os.path.join(self.folder, name)
            day = name[len(self.prefix):-3]
            mtime = os.path.getmtime(path)
            st = self.state.get(name, {})
            finished = day < today
            if finished and st.get("done") and st.get("mtime") == mtime:
                continue
            copy = snapshot(path, os.path.join(self.tmp, name))
            size = self.dav.put(copy, name)
            remote = self.dav.size(name)
            os.remove(copy)
            if remote is not None and remote != size:
                raise IOError("sciebo has %s bytes of %s, expected %d" % (remote, name, size))
            self.state[name] = {"size": size, "mtime": mtime, "done": finished,
                                "uploaded": dt.datetime.fromtimestamp(self.clock(), UTC).isoformat(timespec="seconds")}
            self._save()
            uploaded += 1
            self.status("sciebo", "uploaded", "%s %.1f MB%s" % (name, size / 1e6, "" if finished else " (today, partial)"))
        self._cleanup(today)
        return uploaded

    def _cleanup(self, today):
        limit = (dt.date.fromisoformat(today) - dt.timedelta(days=self.cfg["keep_days"])).isoformat()
        for name, st in list(self.state.items()):
            path = os.path.join(self.folder, name)
            day = name[len(self.prefix):-3]
            if day >= limit or not st.get("done") or not os.path.exists(path):
                continue
            if os.path.getmtime(path) != st.get("mtime"):
                continue                          # changed after the upload: upload again first
            if self.dav.size(name) == st["size"]:
                os.remove(path)
                self.status("sciebo", "deleted_local", "%s (safe in sciebo)" % name)

    def run(self):
        wait = 60.0                                # first round one minute after the start
        while not self.stop.wait(wait):
            try:
                self.run_once()
                self.failures = 0
                wait = self.cfg["every_min"] * 60
            except (OSError, urllib.error.URLError, sqlite3.Error, ValueError) as exc:
                self.failures += 1
                self.status("sciebo", "upload_failed", "%s: %s" % (type(exc).__name__, exc))
                wait = min(60 * 2 ** min(self.failures, 5), self.cfg["every_min"] * 60)
