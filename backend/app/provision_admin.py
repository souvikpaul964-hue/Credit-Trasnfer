"""Explicit administrator provisioning (Phase 2).

There is NO fixed default admin password anywhere in the application. A
fresh installation provisions its administrator explicitly:

    ACADEMIC_ADMIN_PASSWORD='...' python -m app.provision_admin

or interactively (password prompt is hidden):

    python -m app.provision_admin --username admin

Options:
    --username NAME   account name (default: admin)
    --role ROLE       student | faculty | admin (default: admin)
    --full-name NAME  display name
    --force           reset the password of an EXISTING account instead of
                      failing when the username is already taken.
    --no-approver     do NOT grant the Phase 3 publication permission
                      (granted by default for admin accounts only).
"""
from __future__ import annotations

import argparse
import os
import sys

from app import auth as auth_lib
from app.database import SessionLocal, init_db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.provision_admin",
        description="Explicitly provision (or re-provision) an account.",
    )
    parser.add_argument("--username", default="admin")
    parser.add_argument(
        "--role", default="admin", choices=["student", "faculty", "admin"]
    )
    parser.add_argument("--full-name", default="")
    parser.add_argument(
        "--force",
        action="store_true",
        help="reset the password when the username already exists",
    )
    parser.add_argument(
        "--no-approver",
        action="store_true",
        help="skip the Phase 3 approver permission (admin default is granted)",
    )
    args = parser.parse_args(argv)

    password = os.environ.get("ACADEMIC_ADMIN_PASSWORD")
    if password and len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 2
    if not password:
        import getpass

        password = getpass.getpass(f"Password for '{args.username}': ")
        if not password:
            print("No password supplied — nothing provisioned.", file=sys.stderr)
            return 2
        confirm = getpass.getpass("Repeat password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 2
        if len(password) < 8:
            print("Password must be at least 8 characters.", file=sys.stderr)
            return 2

    init_db()
    db = SessionLocal()
    try:
        existing = (
            db.query(auth_lib.User)
            .filter(auth_lib.User.username == args.username)
            .first()
        )
        # Phase 3: admin accounts provisioned here are the authorised
        # approvers unless explicitly opted out (role alone is never enough,
        # but this CLI IS the explicit provisioning step).
        grant_approver = args.role == "admin" and not args.no_approver
        if existing is not None:
            if not args.force:
                print(
                    f"User '{args.username}' already exists. "
                    "Use --force to reset its password.",
                    file=sys.stderr,
                )
                return 1
            existing.password_hash = auth_lib.hash_password(password)
            if grant_approver:
                existing.can_approve = True
            db.commit()
            print(f"Password reset for existing user '{args.username}'.")
            return 0
        user = auth_lib.create_user(
            db,
            args.username,
            password,
            args.role,
            full_name=args.full_name or args.username,
        )
        if grant_approver:
            user.can_approve = True
            db.commit()
        print(f"Provisioned {args.role} account '{args.username}'.")
        if grant_approver:
            print("Granted the approver (publication) permission.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
