"""Manage accounts from the command line (e.g. inside the container):

    docker compose exec app python -m app.users_cli create alice --role administrator
    docker compose exec app python -m app.users_cli passwd alice
    docker compose exec app python -m app.users_cli list
"""
import argparse
import getpass
import sys

from sqlalchemy import select

from . import accounts, db as dbmod
from .db import User


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="users")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create"); c.add_argument("username"); c.add_argument("--role", default="moderator", choices=accounts.ROLES)
    sub.add_parser("list")
    pw = sub.add_parser("passwd"); pw.add_argument("username")
    a = ap.parse_args(argv)
    dbmod.init_db()
    db = dbmod.SessionLocal()
    try:
        if a.cmd == "list":
            for u in db.scalars(select(User).order_by(User.id)):
                print(f"{u.username:20} {u.role:14} {'active' if u.active else 'disabled'}")
            return 0
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Again: "):
            print("Passwords do not match"); return 1
        if a.cmd == "create":
            accounts.create_user(db, a.username, password, a.role)
            print("created")
        else:
            u = db.scalars(select(User).where(User.username == accounts.normalize(a.username))).first()
            if not u:
                print("no such user"); return 1
            u.password_hash = accounts.hash_password(accounts.check_password(password))
            db.commit(); print("password changed")
        return 0
    except ValueError as e:
        print(e); return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
