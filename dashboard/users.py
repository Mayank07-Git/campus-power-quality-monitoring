"""Manage dashboard accounts (users.json). Passwords are typed, never shown, and stored only as hashes.

  python dashboard/users.py add mayank --role admin --name "Mayank"
  python dashboard/users.py add thomas.richter --role staff --name "Thomas Richter" --generate
  python dashboard/users.py passwd mayank
  python dashboard/users.py passwd anwar --generate
  python dashboard/users.py expire anwar kareem        (or: expire --all)
  python dashboard/users.py remove thomas.richter
  python dashboard/users.py list

A generated password is temporary: after signing in with it, the person must choose their own
password before seeing anything else. `expire` asks existing accounts for a new password at their
next sign-in. A running dashboard picks up every change here at once.

Roles: admin, team, professor, staff (IT / electricians), guest (other groups). See auth.py.
"""
import argparse
import getpass
import os
import secrets
import string
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auth import ROLES, Users  # noqa: E402

DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "users.json")


def ask_password(generate: bool) -> str:
    if generate:
        pw = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))
        print("Temporary password (give it to the person once, privately; they must change it at first sign-in):", pw)
        return pw
    a = getpass.getpass("Password (min. 10 characters): ")
    if a != getpass.getpass("Repeat: "):
        sys.exit("Passwords differ.")
    return a


def main(argv=None):
    ap = argparse.ArgumentParser(description="manage dashboard accounts")
    ap.add_argument("--file", default=DEFAULT, help="users file (default dashboard/users.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_add = sub.add_parser("add")
    a_add.add_argument("user")
    a_add.add_argument("--role", required=True, choices=list(ROLES))
    a_add.add_argument("--name", default="")
    a_add.add_argument("--generate", action="store_true", help="random temporary password (must be changed at first sign-in)")
    a_pw = sub.add_parser("passwd")
    a_pw.add_argument("user")
    a_pw.add_argument("--generate", action="store_true", help="random temporary password (must be changed at next sign-in)")
    a_ex = sub.add_parser("expire", help="ask for a new password at the next sign-in")
    a_ex.add_argument("users", nargs="*")
    a_ex.add_argument("--all", action="store_true", help="every account")
    a_rm = sub.add_parser("remove")
    a_rm.add_argument("user")
    sub.add_parser("list")
    a = ap.parse_args(argv)

    u = Users(a.file)
    if a.cmd == "list":
        if not u.data["users"]:
            print("No users yet.")
        for name, d in sorted(u.data["users"].items()):
            flag = "must change password" if d.get("must_change") else ""
            print(f"{name:24} {d['role']:10} {d.get('name', ''):40} {flag}")
        return 0
    if a.cmd == "add":
        if a.user in u.data["users"]:
            sys.exit(f"{a.user} exists; use passwd or remove first.")
        u.add(a.user, ask_password(a.generate), a.role, a.name, must_change=a.generate)
    elif a.cmd == "passwd":
        if a.user not in u.data["users"]:
            sys.exit(f"{a.user} not found")
        d = u.data["users"][a.user]
        u.add(a.user, ask_password(a.generate), d["role"], d.get("name", ""), must_change=a.generate)
    elif a.cmd == "expire":
        names = sorted(u.data["users"]) if a.all else a.users
        if not names:
            sys.exit("name the accounts, or use --all")
        missing = [n for n in names if n not in u.data["users"]]
        if missing:
            sys.exit("not found: " + ", ".join(missing))
        for n in names:
            u.expire(n)
        print("Must choose a new password at the next sign-in:", ", ".join(names))
    elif a.cmd == "remove":
        u.remove(a.user)
    u.save()
    print("Saved", u.path, "- a running dashboard applies this at once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
