"""
Test for ingest/sciebo_sync.py against a LOCAL WebDAV mock (no real sciebo is contacted).

The mock answers PROPFIND (Depth 1) and GET like sciebo/ownCloud, checks Basic auth and records
every request, so the test can prove that the script only reads.
Run:  py tests\\test_sciebo_sync.py
"""
import base64
import http.server
import os
import sys
import tempfile
import threading
import time
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote, unquote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ingest"))
import sciebo_sync  # noqa: E402

USER, PW = "tester@th-koeln.de", "app-pass-123"
FOLDER = "/remote.php/dav/files/tester%40th-koeln.de/Group%203/Lab%20Data%20for%20power%20quality/"
FILES = {}            # name -> bytes   (what is "on sciebo")
REQUESTS = []         # (method, path)


class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _auth_ok(self):
        want = "Basic " + base64.b64encode(f"{USER}:{PW}".encode()).decode()
        if self.headers.get("Authorization") != want:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="sciebo"')
            self.end_headers()
            return False
        return True

    def do_PROPFIND(self):
        REQUESTS.append(("PROPFIND", self.path))
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not self._auth_ok():
            return
        if self.path != FOLDER:
            self.send_response(404)
            self.end_headers()
            return
        items = [f"<d:response><d:href>{FOLDER}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>"
                 f"</d:resourcetype></d:prop></d:propstat></d:response>"]
        for name, data in FILES.items():
            items.append(f"<d:response><d:href>{FOLDER}{quote(name)}</d:href><d:propstat><d:prop>"
                         f"<d:getcontentlength>{len(data)}</d:getcontentlength>"
                         f"<d:getetag>&quot;{abs(hash(data))}&quot;</d:getetag>"
                         f"<d:getlastmodified>{formatdate(time.time(), usegmt=True)}</d:getlastmodified>"
                         f"<d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
        items.append(f"<d:response><d:href>{FOLDER}notes.txt</d:href><d:propstat><d:prop>"
                     f"<d:getcontentlength>3</d:getcontentlength><d:resourcetype/></d:prop></d:propstat></d:response>")
        body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">' + "".join(items) + "</d:multistatus>").encode()
        self.send_response(207)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        REQUESTS.append(("GET", self.path))
        if not self._auth_ok():
            return
        name = unquote(self.path[len(FOLDER):]) if self.path.startswith(FOLDER) else ""
        if name not in FILES:
            self.send_response(404)
            self.end_headers()
            return
        data = FILES[name]
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


def main():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}{FOLDER}"
    work = Path(tempfile.mkdtemp(prefix="its_dav_test_"))
    ini = work / "sciebo_sync.ini"
    ini.write_text(f"[sciebo]\nurl = {url}\nuser = {USER}\napp_password = {PW}\ndest = {work / 'data'}\n")
    FILES["common_2026-11-27.db"] = os.urandom(300_000)
    FILES["common_2026-11-28.db"] = os.urandom(2_500_000)
    cfg = sciebo_sync.load_config(str(ini))

    print("1) first sync")
    got = sciebo_sync.sync(cfg, str(work / "data"))
    check(got == ["common_2026-11-27.db", "common_2026-11-28.db"], "both day files downloaded, notes.txt ignored")
    check(all((work / "data" / n).read_bytes() == FILES[n] for n in got), "content identical")
    check(not list((work / "data").glob("*.part")), "no .part files left")

    print("2) nothing changed")
    check(sciebo_sync.sync(cfg, str(work / "data")) == [], "nothing downloaded twice")

    print("3) today's file grows on sciebo, a new day appears")
    FILES["common_2026-11-28.db"] += os.urandom(500_000)
    FILES["common_2026-11-29.db"] = os.urandom(100_000)
    got = sciebo_sync.sync(cfg, str(work / "data"))
    check(got == ["common_2026-11-28.db", "common_2026-11-29.db"], "only the changed and the new file")
    check((work / "data" / "common_2026-11-28.db").read_bytes() == FILES["common_2026-11-28.db"], "grown file complete")

    print("4) only reads")
    check({m for m, _ in REQUESTS} <= {"PROPFIND", "GET"}, "only PROPFIND and GET sent")

    print("5) wrong password")
    bad = dict(cfg, app_password="BADPW-xyz")
    try:
        sciebo_sync.sync(bad, str(work / "data"), verbose=False)
        check(False, "wrong password must stop")
    except SystemExit as e:
        check("401" in str(e), f"stops with: {e}")
        check("BADPW-xyz" not in str(e) and PW not in str(e), "password not printed")

    print("6) plain http to a real host is refused")
    ini2 = work / "x.ini"
    ini2.write_text("[sciebo]\nurl = http://th-koeln.sciebo.de/x\nuser = a\n")
    try:
        sciebo_sync.load_config(str(ini2))
        check(False, "http must be refused")
    except SystemExit as e:
        check("https" in str(e), "refused: only https")

    print("7) then ingest.py takes the folder (format check only: random bytes are not day files)")
    import ingest
    loaded = ingest.ingest(str(work / "data"), str(work / "its.duckdb"), verbose=False)
    check(loaded == [], "random files rejected cleanly, no crash")

    srv.shutdown()
    print("\nRESULT:", "FAILED" if check.failed else "all checks passed")
    sys.exit(1 if check.failed else 0)


if __name__ == "__main__":
    main()
