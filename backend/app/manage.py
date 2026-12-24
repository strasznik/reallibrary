"""Command-line maintenance for the server admin (over SSH, inside the container):

    docker exec reallibrary python -m app.manage users
    docker exec -it reallibrary python -m app.manage set-password <username>
    echo 'new password' | docker exec -i reallibrary python -m app.manage set-password <username> --stdin
    docker exec reallibrary python -m app.manage make-admin <username>
    docker exec reallibrary python -m app.manage https status|off   (then: docker restart reallibrary)

Only the account is touched: library files, metadata and reading progress stay as they are.
A new password signs the account out everywhere. Works while the app is running.
"""

import argparse
import getpass
import sys

from sqlalchemy import select

from .db import create_schema, session_scope
from .models import AuthSession, User
from .security import PASSWORD_MAX, PASSWORD_MIN, hash_password


def _user(db, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        names = ", ".join(db.scalars(select(User.username).order_by(User.username))) or "none yet"
        sys.exit(f"No user '{username}'. Existing users: {names}")
    return user


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            sys.exit("No terminal: run with 'docker exec -it' or pass the password with --stdin")
        password = getpass.getpass("New password: ")
        if getpass.getpass("Repeat: ") != password:
            sys.exit("The passwords do not match. Nothing changed.")
    if len(password) < PASSWORD_MIN:
        sys.exit(f"The password must be at least {PASSWORD_MIN} characters long. Nothing changed.")
    if len(password) > PASSWORD_MAX:
        sys.exit(f"The password must be at most {PASSWORD_MAX} characters long. Nothing changed.")
    return password


def cmd_users(_args) -> None:
    with session_scope() as db:
        users = list(db.scalars(select(User).order_by(User.id)))
        if not users:
            print("No users yet: the first account registered in the browser becomes the admin.")
        for u in users:
            print(f"{u.username}{'  (admin)' if u.is_admin else ''}")


def cmd_set_password(args) -> None:
    password = _read_password(args.stdin)
    with session_scope() as db:
        user = _user(db, args.username)
        user.password_hash = hash_password(password)
        signed_out = db.query(AuthSession).filter(AuthSession.user_id == user.id).delete()
    print(f"Password changed for '{args.username}' (signed out of {signed_out} session(s)).")


def cmd_make_admin(args) -> None:
    with session_scope() as db:
        user = _user(db, args.username)
        user.is_admin = True
    print(f"'{args.username}' is now an administrator.")


def cmd_https(args) -> None:
    from . import tls

    if args.action == "off":
        tls.set_enabled(False)
        print("HTTPS switched off. Restart the container to apply: docker restart reallibrary")
        return
    if args.action == "on":
        if not tls.has_certificate():
            sys.exit("No certificate stored: add one in Admin -> System -> HTTPS first.")
        tls.set_enabled(True)
        print("HTTPS switched on. Restart the container to apply: docker restart reallibrary")
        return
    cert = tls.info()
    print(f"HTTPS: {'on' if tls.enabled() else 'off'}")
    if cert:
        print(f"Certificate: {', '.join(cert['names']) or cert['subject']}, valid until {cert['not_after'][:10]} "
              f"({cert['days_left']} days){', self-signed' if cert['self_signed'] else ''}")
    else:
        print("Certificate: none")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.manage", description="RealLibrary account maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("users", help="list accounts").set_defaults(fn=cmd_users)
    p = sub.add_parser("set-password", help="set a new password (asks twice, hidden)")
    p.add_argument("username")
    p.add_argument("--stdin", action="store_true", help="read the password from standard input (one line)")
    p.set_defaults(fn=cmd_set_password)
    p = sub.add_parser("make-admin", help="give an account administrator rights")
    p.add_argument("username")
    p.set_defaults(fn=cmd_make_admin)
    p = sub.add_parser("https", help="HTTPS status, or switch it off/on (restart the container afterwards)")
    p.add_argument("action", choices=["status", "off", "on"], nargs="?", default="status")
    p.set_defaults(fn=cmd_https)
    args = parser.parse_args(argv)
    create_schema()  # same database as the app; safe while it runs (WAL)
    args.fn(args)


if __name__ == "__main__":
    main()
