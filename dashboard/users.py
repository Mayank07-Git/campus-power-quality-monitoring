"""Manage dashboard accounts (users.json). Passwords are typed, never shown, and stored only as hashes.

  python dashboard/users.py add mayank --role admin --name "Mayank"
  python dashboard/users.py add thomas.richter --role staff --name "Thomas Richter"
  python dashboard/users.py passwd mayank
  python dashboard/users.py remove thomas.richter
  python dashboard/users.py list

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
        print("Generated password (give it to the person once, by a private channel):", pw)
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
    a_add.add_argument("--generate", action="store_true", help="make a random password instead of typing one")
    a_pw = sub.add_parser("passwd")
    a_pw.add_argument("user")
    a_pw.add_argument("--generate", action="store_true")
    a_rm = sub.add_parser("remove")
    a_rm.add_argument("user")
    sub.add_parser("list")
    a = ap.parse_args(argv)

    u = Users(a.file)
    if a.cmd == "list":
        if not u.data["users"]:
            print("No users yet.")
        for name, d in sorted(u.data["users"].items()):
            print(f"{name:24} {d['role']:10} {d.get('name', '')}")
        return 0
    if a.cmd == "add":
        if a.user in u.data["users"]:
            sys.exit(f"{a.user} exists; use passwd or remove first.")
        u.add(a.user, ask_password(a.generate), a.role, a.name)
    elif a.cmd == "passwd":
        if a.user not in u.data["users"]:
            sys.exit(f"{a.user} not found")
        d = u.data["users"][a.user]
        u.add(a.user, ask_password(a.generate), d["role"], d.get("name", ""))
    elif a.cmd == "remove":
        u.remove(a.user)
    u.save()
    print("Saved", u.path, "- restart the dashboard to apply role changes for signed-in users at once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
