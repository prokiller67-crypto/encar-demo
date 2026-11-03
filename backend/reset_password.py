"""Reset an existing account only after the operator verifies ownership."""
import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

import auth  # noqa: E402
import userdb  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True, help="Existing account email")
    parser.add_argument("--identity-verified", action="store_true", required=True,
                        help="Confirm ownership was verified independently of the claimed email")
    parser.add_argument("--password-stdin", action="store_true",
                        help="Read the new password from stdin, never from command arguments")
    args = parser.parse_args()
    user = userdb.get_user_by_email(args.email)
    if not user:
        raise SystemExit("User not found; no account was created or changed")
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Repeat new password: "):
            raise SystemExit("Passwords do not match; nothing changed")
    if not 8 <= len(password) <= 256 or not password.strip():
        raise SystemExit("Password must contain 8-256 characters and cannot be all whitespace")
    if auth.verify_password(password, user["password_hash"]):
        raise SystemExit("Choose a different password; nothing changed")
    if not userdb.reset_password(user, auth.hash_password(password)):
        raise SystemExit("Account changed concurrently; recheck before retrying")
    print(f"Password reset for user id={user['id']}; all previous sessions revoked; passkeys and Google link removed")


if __name__ == "__main__":
    main()
