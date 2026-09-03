"""Provision a login account without exposing public registration."""
import argparse
import getpass
import os
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (HERE, ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

import auth  # noqa: E402
import storage  # noqa: E402
import userdb  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser(description="Create a pre-approved Encar catalog user")
    parser.add_argument("--email", required=True, help="Login email")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one password line from stdin instead of an interactive prompt",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    email = args.email.strip().lower()
    password = (
        sys.stdin.readline().rstrip("\r\n")
        if args.password_stdin
        else getpass.getpass("Password: ")
    )

    if "@" not in email or len(email) > 320:
        raise SystemExit("Invalid email")
    if not 6 <= len(password) <= 256:
        raise SystemExit("Password must contain from 6 to 256 characters")

    storage.init()
    userdb.init()
    uid = userdb.create_user(email, auth.hash_password(password))
    if uid is None:
        raise SystemExit("User already exists")
    print(f"Created user {email} (id={uid})")


if __name__ == "__main__":
    main()
