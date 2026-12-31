"""Provision dashboard users offline. Keep each organization's file private."""
import argparse
import getpass
import hashlib
import json
from pathlib import Path
import re
import secrets

DEFAULT_FILE = Path(__file__).with_name(".env.accounts")


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("organization")
    parser.add_argument("email")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    org = args.organization.lower()
    email = args.email.strip().lower()
    if not re.fullmatch("[a-z][a-z0-9-]{0,47}", org) or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        parser.error("Use a lowercase organization slug and a valid work email.")
    path = args.file
    data = json.loads(path.read_text()) if path.exists() else {"organization": org, "users": {}}
    if data["organization"] != org:
        parser.error("Choose a different account file for this organization.")
    if args.remove:
        if email not in data["users"]:
            parser.error("Unknown account.")
        del data["users"][email]
    else:
        password = getpass.getpass("New password (12-256 characters): ")
        if not 12 <= len(password) <= 256 or password != getpass.getpass("Confirm password: "):
            parser.error("Check password length and confirmation.")
        salt = secrets.token_hex(16)
        data["users"][email] = [salt, password_hash(password, salt)]
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("x") as output:
        tmp.chmod(0o600)
        json.dump(data, output)
    tmp.replace(path)
    print(f"Updated {path}. This seed is only used for the historical workspace migration.")


if __name__ == "__main__":
    main()
