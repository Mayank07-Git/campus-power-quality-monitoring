"""
sciebo_sync.py - OPTIONAL: download the day files straight from sciebo over WebDAV, without the
sciebo desktop client. The desktop client stays the recommended way (README section 1).

ITS Case Study 1, version 0.1 (28 Nov 2026). Plain Python, no extra packages.

What it does
  * Lists the sciebo folder (WebDAV PROPFIND) and downloads every common_YYYY-MM-DD.db that is
    new or changed (different size or ETag) into a local folder. Then run ingest.py on that folder.
  * Only READS from sciebo (PROPFIND and GET). It never uploads, moves or deletes anything there.
  * A download goes to a .part file first and replaces the local file only when it is complete,
    so ingest.py never sees a half-downloaded file.

Your own sciebo app password (never anyone else's, never in the zip, never in git)
  sciebo -> Settings -> Security -> "Create new app password". Then EITHER
    * put it in sciebo_sync.ini (copy sciebo_sync.ini.example; the file stays on your laptop), OR
    * leave app_password empty: the script asks for it (not shown while typing), OR
    * set the environment variable SCIEBO_APP_PASSWORD.
  If the password ever leaks: revoke it in sciebo (Settings -> Security) and create a new one.

Usage (Windows: py)
  py ingest\\sciebo_sync.py --ini sciebo_sync.ini --dest data
  py ingest\\sciebo_sync.py --ini sciebo_sync.ini --dest data --list      (only show what is there)
"""
from __future__ import annotations

import argparse
import base64
import configparser
import getpass
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

VERSION = "0.1"
FILE_RE = re.compile(r"^common_\d{4}-\d{2}-\d{2}\.db$")
STATE = ".sciebo_sync_state.json"
PROPFIND_BODY = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/><d:getetag/><d:getlastmodified/>
<d:resourcetype/></d:prop></d:propfind>"""


def load_config(ini: str | None) -> dict:
    cfg = {"url": "", "user": "", "app_password": "", "dest": ""}
    if ini:
        if not os.path.exists(ini):
            sys.exit(f"{ini} not found. Copy sciebo_sync.ini.example to {ini} and fill it in.")
        cp = configparser.ConfigParser(interpolation=None)   # %20 / %40 in the url are not variables
        cp.read(ini, encoding="utf-8")
        s = cp["sciebo"]
        cfg.update({k: s.get(k, "").strip() for k in cfg})
    cfg["app_password"] = cfg["app_password"] or os.environ.get("SCIEBO_APP_PASSWORD", "")
    if not cfg["url"] or not cfg["user"]:
        sys.exit("url and user must be set in the ini file")
    u = urllib.parse.urlparse(cfg["url"])
    if u.scheme != "https" and u.hostname not in ("127.0.0.1", "localhost"):
        sys.exit("the sciebo url must start with https://")
    if not cfg["url"].endswith("/"):
        cfg["url"] += "/"
    return cfg


def ask_password(cfg):
    if cfg["app_password"]:
        return
    if not sys.stdin.isatty():
        sys.exit("No app password: set app_password in the ini file or SCIEBO_APP_PASSWORD "
                 "(needed for scheduled runs, which cannot ask).")
    cfg["app_password"] = getpass.getpass(f"sciebo app password for {cfg['user']}: ").strip()


class Dav:
    def __init__(self, cfg, timeout=120):
        tok = base64.b64encode(f"{cfg['user']}:{cfg['app_password']}".encode()).decode()
        self.auth = {"Authorization": "Basic " + tok}
        self.url, self.timeout = cfg["url"], timeout

    def _open(self, req):
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            hint = {401: "user or app password wrong (use an APP password, not your login password)",
                    404: "folder not found: check the url (spaces as %20, @ as %40)",
                    405: "the url is not a WebDAV folder address"}.get(e.code, "")
            sys.exit(f"sciebo answered {e.code} {e.reason}. {hint}")
        except urllib.error.URLError as e:
            sys.exit(f"cannot reach sciebo: {e.reason}")

    def list(self) -> list[dict]:
        req = urllib.request.Request(self.url, data=PROPFIND_BODY, method="PROPFIND",
                                     headers={**self.auth, "Depth": "1",
                                              "Content-Type": "application/xml; charset=utf-8"})
        with self._open(req) as r:
            root = ET.fromstring(r.read())
        ns = {"d": "DAV:"}
        out = []
        for resp in root.findall("d:response", ns):
            href = resp.findtext("d:href", default="", namespaces=ns)
            name = urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
            if not FILE_RE.match(name):
                continue
            prop = resp.find("d:propstat/d:prop", ns)
            size = int(prop.findtext("d:getcontentlength", default="-1", namespaces=ns) or -1)
            etag = (prop.findtext("d:getetag", default="", namespaces=ns) or "").strip('"')
            lm = prop.findtext("d:getlastmodified", default="", namespaces=ns)
            mtime = parsedate_to_datetime(lm).timestamp() if lm else None
            out.append({"name": name, "size": size, "etag": etag, "mtime": mtime})
        return sorted(out, key=lambda x: x["name"])

    def get(self, name: str, target: Path):
        req = urllib.request.Request(self.url + urllib.parse.quote(name), headers=self.auth)
        part = target.with_name(target.name + ".part")
        n = 0
        with self._open(req) as r, open(part, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                n += len(b)
        return part, n


def sync(cfg, dest: str, only_list=False, verbose=True) -> list[str]:
    """Download new or changed day files. Returns the names downloaded."""
    d = Path(dest)
    d.mkdir(parents=True, exist_ok=True)
    state_p = d / STATE
    try:
        state = json.loads(state_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    dav = Dav(cfg)
    files = dav.list()
    if verbose:
        print(f"sciebo_sync.py {VERSION}: {len(files)} day file(s) on sciebo")
    got = []
    for f in files:
        local = d / f["name"]
        known = state.get(f["name"], {})
        same = (local.exists() and local.stat().st_size == f["size"]
                and (not f["etag"] or known.get("etag") == f["etag"]))
        if only_list:
            print(f"  {f['name']}  {f['size'] / 1e6:7.1f} MB  {'up to date' if same else 'new/changed'}")
            continue
        if same:
            continue
        t0 = time.time()
        part, n = dav.get(f["name"], local)
        if f["size"] >= 0 and n != f["size"]:
            # today's file was replaced while we downloaded: keep the old copy, try next run
            part.unlink(missing_ok=True)
            print(f"  {f['name']}: size changed during download, skipped (next run gets it)",
                  file=sys.stderr)
            continue
        os.replace(part, local)
        if f["mtime"]:
            os.utime(local, (f["mtime"], f["mtime"]))
        state[f["name"]] = {"etag": f["etag"], "size": f["size"]}
        state_p.write_text(json.dumps(state, indent=1), encoding="utf-8")
        got.append(f["name"])
        if verbose:
            print(f"  {f['name']}: downloaded {n / 1e6:.1f} MB in {time.time() - t0:.0f} s")
    if verbose and not only_list and not got:
        print("  nothing new")
    return got


def main(argv=None):
    ap = argparse.ArgumentParser(description="Download new/changed day files from sciebo (WebDAV, read-only).")
    ap.add_argument("--ini", default="sciebo_sync.ini", help="settings file (default sciebo_sync.ini)")
    ap.add_argument("--dest", help="local folder for the day files (default: dest in the ini)")
    ap.add_argument("--list", action="store_true", help="only show the files on sciebo")
    a = ap.parse_args(argv)
    cfg = load_config(a.ini)
    dest = a.dest or cfg["dest"]
    if not dest:
        sys.exit("no local folder: pass --dest or set dest in the ini file")
    ask_password(cfg)
    sync(cfg, dest, a.list)


if __name__ == "__main__":
    main()
