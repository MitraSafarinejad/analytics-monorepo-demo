"""Configure a local Gateway user without storing a plaintext password in .env."""

import argparse
from getpass import getpass
import json
from pathlib import Path
import secrets

from dotenv import dotenv_values, set_key

from app.security import hash_password, normalize_workspace_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default="analyst")
    parser.add_argument("--workspace", action="append")
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parent.parent / ".env")
    args = parser.parse_args()
    workspaces = list(dict.fromkeys(normalize_workspace_id(ws) for ws in args.workspace or ["default"]))
    if not args.username.strip():
        parser.error("Username must not be empty.")
    existing = dotenv_values(args.env_file)
    for key in ("GATEWAY_USERS", "WORKSPACE_API_KEYS"):
        if existing.get(key) and json.loads(existing[key]):
            parser.error("Authentication is already configured. Edit the existing server-side settings to change it.")
    password = getpass("Password (at least 12 characters): ")
    if len(password) < 12 or password != getpass("Confirm password: "):
        parser.error("Password is too short or confirmation did not match.")
    credentials = {ws: secrets.token_urlsafe(32) for ws in workspaces}
    users = {args.username: {"password_hash": hash_password(password), "workspaces": workspaces}}
    set_key(str(args.env_file), "WORKSPACE_API_KEYS", json.dumps(credentials))
    set_key(str(args.env_file), "GATEWAY_USERS", json.dumps(users))
    set_key(str(args.env_file), "AUTH_REQUIRED", "true")
    print(f"Configured {args.username} for {', '.join(workspaces)}. Restart both services to enable sign-in.")


if __name__ == "__main__":
    main()
