"""Login and roles for the Campus Power Monitor (stage 1 of the platform plan).

Users live in a small JSON file (default: dashboard/users.json, never in git). Passwords are stored only as
salted hashes (werkzeug: scrypt). Manage users with users.py:

  python dashboard/users.py add mayank --role admin --name "Mayank"
  python dashboard/users.py list

Without a users file the dashboard runs as before, for this laptop only (127.0.0.1, no login).

Temporary passwords: an account created or reset with a generated password is marked "must change".
After signing in with it, the person sees only /password until they have chosen their own password.
Everyone can change their password at /password (link in the header).

Roles and what they see
  admin      everything, incl. Admin page and full day files (.db)
  team       everything (group 3)
  professor  all analysis pages incl. NILM lab and Forecast, reports and files
  staff      IT and electricians: status (phone), overview, meter detail, power quality, reports;
             may acknowledge and shelve smart alerts (as admin)
  guest      other groups: overview, status, meter detail, power quality, reports (no NILM / Forecast / Admin)
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

PAGES_ALL = ["/", "/status", "/meter", "/plan", "/pq", "/nilm", "/forecast", "/files", "/admin"]
ROLES = {
    "admin": {"pages": PAGES_ALL, "db_files": True},
    "team": {"pages": PAGES_ALL, "db_files": True},
    "professor": {"pages": ["/", "/status", "/meter", "/plan", "/pq", "/nilm", "/forecast", "/files"], "db_files": True},
    "staff": {"pages": ["/status", "/", "/meter", "/plan", "/pq", "/files"], "db_files": False},
    "guest": {"pages": ["/", "/status", "/meter", "/plan", "/pq", "/files"], "db_files": False},
}
ACK_ROLES = {"admin", "staff"}     # who may acknowledge or shelve smart alerts: admin, electricians / facility staff
LOCAL = {"user": "local", "name": "this laptop", "role": "admin"}     # no users file: old behaviour
NAME_RE = re.compile(r"^[a-z0-9._-]{2,32}$")


class Users:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self.data = {"secret": secrets.token_hex(32), "users": {}}
        self._mtime = None
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            self.data.setdefault("users", {})
            self.data.setdefault("secret", secrets.token_hex(32))
            self._mtime = self.path.stat().st_mtime

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime

    def reload(self):
        """Read the file again (users.py may have changed it while the dashboard runs)."""
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data.setdefault("users", {})
            data.setdefault("secret", self.data["secret"])
            self.data = data
            self._mtime = self.path.stat().st_mtime

    def refresh(self):
        """Reload when users.py changed the file: new accounts, resets and role changes apply at once."""
        try:
            m = self.path.stat().st_mtime
        except OSError:
            return
        if m != self._mtime:
            with self._lock:
                try:
                    self.reload()
                except (OSError, ValueError):         # half-written file: keep the current data
                    pass

    @property
    def secret(self) -> str:
        return self.data["secret"]

    @staticmethod
    def check_new_password(password: str):
        if len(password) < 10:
            raise ValueError("password: at least 10 characters")

    def add(self, user: str, password: str, role: str, name: str = "", must_change: bool = False):
        if not NAME_RE.match(user):
            raise ValueError("user name: 2-32 characters, lower-case letters, digits, . _ -")
        if role not in ROLES:
            raise ValueError("role must be one of: " + ", ".join(ROLES))
        self.check_new_password(password)
        self.data["users"][user] = {"hash": generate_password_hash(password), "role": role, "name": name or user}
        if must_change:
            self.data["users"][user]["must_change"] = True

    def set_password(self, user: str, password: str):
        """The person's own new password: stored and saved at once, the 'must change' mark removed."""
        self.check_new_password(password)
        with self._lock:
            self.reload()
            u = self.data["users"].get(user)
            if not u:
                raise KeyError(user)
            u["hash"] = generate_password_hash(password)
            u.pop("must_change", None)
            self.save()

    def expire(self, user: str):
        """Ask for a new password at the next sign-in."""
        self.data["users"][user]["must_change"] = True

    def must_change(self, user: str) -> bool:
        return bool(self.data["users"].get(user, {}).get("must_change"))

    def remove(self, user: str):
        self.data["users"].pop(user, None)

    def check(self, user: str, password: str) -> dict | None:
        u = self.data["users"].get((user or "").strip().lower())
        if not u:
            check_password_hash(generate_password_hash("x"), password or "")   # same time as a real check
            return None
        if not check_password_hash(u["hash"], password or ""):
            return None
        return {"user": user.strip().lower(), "name": u.get("name", user), "role": u["role"]}

    def role_of(self, user: str) -> str | None:
        u = self.data["users"].get(user)
        return u["role"] if u else None


class Throttle:
    """At most 5 failed logins per address in 10 minutes."""

    def __init__(self, limit=5, window=600):
        self.limit, self.window, self.fails = limit, window, {}

    def blocked(self, addr: str) -> bool:
        now = time.time()
        self.fails[addr] = [t for t in self.fails.get(addr, []) if now - t < self.window]
        return len(self.fails[addr]) >= self.limit

    def fail(self, addr: str):
        self.fails.setdefault(addr, []).append(time.time())


def allowed(role: str, path: str) -> bool:
    return (path or "/") in ROLES.get(role, ROLES["guest"])["pages"]


LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Campus Power Monitor – sign in</title>
<link rel="stylesheet" href="/assets/style.css"></head><body>
<header class="top"><div class="top-in"><div class="brand"><img src="/assets/bolt.svg" width="26" height="26" alt="">
<div><b>Campus Power Monitor</b><small>TH Köln · Campus Gummersbach</small></div></div></div></header>
<main class="main login"><section class="card login-card"><h1>Sign in</h1>
<p class="muted">Access for invited people only. Ask group 3 for an account.</p>
{error}<form method="post" action="/login">
<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="next" value="{next}">
<label>User name<input name="user" autocomplete="username" autocapitalize="none" required></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<button type="submit" class="btn">Sign in</button></form></section></main></body></html>"""

PASSWORD_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Campus Power Monitor – password</title>
<link rel="stylesheet" href="/assets/style.css"></head><body>
<header class="top"><div class="top-in"><div class="brand"><img src="/assets/bolt.svg" width="26" height="26" alt="">
<div><b>Campus Power Monitor</b><small>TH Köln · Campus Gummersbach</small></div></div></div></header>
<main class="main login"><section class="card login-card"><h1>{title}</h1>
<p class="muted">{intro}</p>
{error}<form method="post" action="/password">
<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="next" value="{next}">
<label>Current password<input name="current" type="password" autocomplete="current-password" required></label>
<label>New password (at least 10 characters)<input name="new" type="password" autocomplete="new-password" minlength="10" required></label>
<label>Repeat new password<input name="repeat" type="password" autocomplete="new-password" minlength="10" required></label>
<button type="submit" class="btn">Save password</button></form>
<p class="small">{cancel}<a href="/logout">Sign out</a></p></section></main></body></html>"""


def install(server, users: Users, secure_cookie: bool = False):
    """Add /login, /logout and the guard to the Flask server under Dash."""
    from flask import abort, redirect, request, session
    from markupsafe import escape

    server.secret_key = users.secret
    server.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                         SESSION_COOKIE_SECURE=secure_cookie, PERMANENT_SESSION_LIFETIME=12 * 3600)
    throttle = Throttle()
    open_paths = ("/login", "/assets/style.css", "/assets/bolt.svg", "/_favicon.ico")

    def page(error="", nxt="/"):
        session.setdefault("csrf", secrets.token_hex(16))
        err = f'<div class="empty bad-box">{escape(error)}</div>' if error else ""
        return LOGIN_HTML.format(error=err, csrf=session["csrf"], next=escape(nxt))

    def pw_page(user, error="", nxt="/"):
        session.setdefault("csrf", secrets.token_hex(16))
        forced = users.must_change(user)
        err = f'<div class="empty bad-box">{escape(error)}</div>' if error else ""
        return PASSWORD_HTML.format(
            title="Choose your own password" if forced else "Change password",
            intro=("You signed in with a temporary password. Choose your own password to continue."
                   if forced else "Enter your current password and a new one."),
            error=err, csrf=session["csrf"], next=escape(nxt),
            cancel="" if forced else f'<a href="{escape(nxt)}">Back</a> · ')

    def safe_next(nxt):
        return nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"

    def client():
        return request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip()

    def audit(event, user="", role="", detail=""):
        import eventlog
        eventlog.append("audit", user=user, role=role, event=event, detail=detail, ip=client())

    @server.route("/login", methods=["GET", "POST"])
    def login():
        nxt = safe_next(request.values.get("next", "/"))
        if request.method == "GET":
            return page(nxt=nxt)
        addr = client()
        if throttle.blocked(addr):
            return page("Too many failed attempts. Try again in 10 minutes.", nxt), 429
        if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
            return page("Session expired. Please try again.", nxt), 400
        who = users.check(request.form.get("user", ""), request.form.get("password", ""))
        if not who:
            throttle.fail(addr)
            audit("login_failed", request.form.get("user", "")[:40])
            time.sleep(1)
            return page("Wrong user name or password.", nxt), 401
        session.clear()
        session.permanent = True
        session.update(who)
        audit("login", who["user"], who["role"])
        if users.must_change(who["user"]):
            return redirect("/password?next=" + nxt)
        return redirect(nxt)

    @server.route("/password", methods=["GET", "POST"])
    def password():
        user = session.get("user")
        if not user or users.role_of(user) != session.get("role"):
            return redirect("/login?next=/password")
        nxt = safe_next(request.values.get("next", "/"))
        if nxt == "/password":
            nxt = "/"
        if request.method == "GET":
            return pw_page(user, nxt=nxt)
        addr = client()
        if throttle.blocked(addr):
            return pw_page(user, "Too many failed attempts. Try again in 10 minutes.", nxt), 429
        if not hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", "")):
            return pw_page(user, "Session expired. Please try again.", nxt), 400
        cur, new, rep = (request.form.get(k, "") for k in ("current", "new", "repeat"))
        if not users.check(user, cur):
            throttle.fail(addr)
            time.sleep(1)
            return pw_page(user, "The current password is wrong.", nxt), 401
        if new != rep:
            return pw_page(user, "The two new passwords differ.", nxt), 400
        if new == cur:
            return pw_page(user, "Choose a password different from the current one.", nxt), 400
        try:
            users.set_password(user, new)
        except ValueError as exc:
            return pw_page(user, str(exc).capitalize() + ".", nxt), 400
        audit("password_changed", user, session.get("role", ""))
        return redirect(nxt)

    @server.route("/logout")
    def logout():
        if session.get("user"):
            audit("logout", session.get("user"), session.get("role", ""))
        session.clear()
        return redirect("/login")

    @server.before_request
    def guard():
        users.refresh()
        p = request.path
        if p in open_paths:
            return None
        user = session.get("user")
        if user and users.role_of(user) != session.get("role"):   # removed or role changed: sign in again
            session.clear()
            user = None
        if user and users.must_change(user) and p not in ("/password", "/logout"):
            if request.method == "GET" and not p.startswith(("/_dash", "/_reload")):
                return redirect("/password?next=" + p)
            abort(403)                                            # temporary password: nothing else until changed
        if user:
            return None
        if request.method == "GET" and not p.startswith(("/_dash", "/_reload", "/assets", "/download", "/report")):
            return redirect("/login?next=" + p)
        abort(401)


def current() -> dict:
    """The signed-in user (or LOCAL when the dashboard runs without a users file)."""
    try:
        from flask import current_app, session
        if not current_app.config.get("ITS_AUTH"):
            return LOCAL
        if session.get("user"):
            return {"user": session["user"], "name": session.get("name", ""), "role": session.get("role", "guest")}
    except RuntimeError:
        pass
    return {"user": "", "name": "", "role": "guest"}
