"""Manage API keys: `python -m despatch.api keys create|list|revoke`.

The full key is printed once at creation and never stored (only its SHA-256)."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from .keys import DEFAULT_RATE, SCOPES, KeyStore


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m despatch.api")
    sub = p.add_subparsers(dest="what", required=True)
    keys = sub.add_parser("keys").add_subparsers(dest="action", required=True)
    c = keys.add_parser("create", help="create a key (printed once)")
    c.add_argument("--name", required=True)
    c.add_argument("--scopes", default="read", help=f"comma-separated: {', '.join(SCOPES)}")
    c.add_argument("--rate", type=int, default=DEFAULT_RATE, help="requests per minute")
    keys.add_parser("list")
    r = keys.add_parser("revoke")
    r.add_argument("kid")
    args = p.parse_args()

    store = KeyStore()
    if args.action == "create":
        key, who = store.create(args.name, args.scopes.split(","), args.rate)
        print(json.dumps({"key": key, "kid": who.kid, "name": who.name, "scopes": sorted(who.scopes),
                          "rate_per_min": who.rate_per_min,
                          "note": "store it now: it is not kept and cannot be shown again"}, indent=1))
    elif args.action == "list":
        for k in store.list():
            when = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M") if t else "-"
            print(f"{k['kid']}  {k['name']:<24} {k['scopes']:<14} {k['rate_per_min']:>4}/min  "
                  f"created {when(k['created_at'])}  last used {when(k['last_used_at'])}"
                  f"{'  REVOKED' if k['revoked_at'] else ''}")
    elif args.action == "revoke":
        print("revoked" if store.revoke(args.kid) else "no active key with that id")


if __name__ == "__main__":
    main()
