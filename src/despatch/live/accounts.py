"""Local operator CLI for the single-tenant pilot. Only generated, high-entropy keys are accepted."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
ROLES = ("viewer", "editor")


@dataclass(frozen=True)
class Account:
    name: str
    role: str
    digest: str = field(repr=False)


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Accounts:
    """Keep credentials and audit history outside content backups and restores."""

    def __init__(self, data: Path, client: str):
        marker = (data / ".arco-pilot-data").read_text().splitlines()
        if not client or [line for line in marker if line.startswith("client=")] != [f"client={client}"]:
            raise ValueError("ARCO_CLIENT must match the pilot disk")
        self.client = client
        self.users = data / ".arco-users"
        self.log = data / ".arco-access.jsonl"

    def record(self, action: str, actor: str, **fields) -> None:
        event = {"at": datetime.now(timezone.utc).isoformat(), "client": self.client,
                 "actor": actor, "action": action, **fields}
        fd = os.open(self.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as out:
            out.write(json.dumps(event, separators=(",", ":")) + "\n")

    def get(self, name: str) -> Account | None:
        if not NAME.fullmatch(name):
            return None
        try:
            data = json.loads((self.users / name).read_text())
            if (isinstance(data, dict) and data.get("client") == self.client and data.get("name") == name
                    and data.get("role") in ROLES and isinstance(data.get("digest"), str)
                    and re.fullmatch("[0-9a-f]{64}", data["digest"])):
                return Account(name, data["role"], data["digest"])
        except (OSError, ValueError):
            pass
        return None

    def issue(self, name: str, role: str) -> str:
        if not NAME.fullmatch(name) or role not in ROLES:
            raise ValueError("Expected a lowercase account ID and viewer or editor")
        self.users.mkdir(mode=0o700, exist_ok=True)
        key = secrets.token_urlsafe(32)
        # Publish a complete record without replacing an existing person's key.
        with tempfile.NamedTemporaryFile(dir=self.users, mode="w") as tmp:
            json.dump({"client": self.client, "name": name, "role": role, "digest": digest(key)}, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, self.users / name)
        self.record("issue", "operator", account=name, role=role)
        return key

    def revoke(self, name: str) -> None:
        if not NAME.fullmatch(name):
            raise ValueError("Invalid account ID")
        (self.users / name).unlink()
        self.record("revoke", "operator", account=name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    issue = commands.add_parser("issue")
    issue.add_argument("account")
    issue.add_argument("role", choices=ROLES)
    commands.add_parser("revoke").add_argument("account")
    commands.add_parser("list")
    args = parser.parse_args()
    try:
        accounts = Accounts(Path(os.environ.get("ARCO_DATA_DIR", "/app/_local")), os.getenv("ARCO_CLIENT", ""))
        if args.action == "issue":
            print(accounts.issue(args.account, args.role))
        elif args.action == "revoke":
            accounts.revoke(args.account)
        elif accounts.users.exists():
            for path in sorted(accounts.users.iterdir()):
                if account := accounts.get(path.name):
                    print(account.name, account.role)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
