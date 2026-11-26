"""Where alert rules, the alerts they raised, digests and deliveries are kept.

A small SQLite file under _local/alerts/ (its own store: the sitting's event log may move to
Postgres, alerts do not depend on it). Everything is JSON in a `body` column with a few indexed
fields, so the shape can grow without migrations.

Channel secrets (webhook URLs, signing secrets) live here and nowhere else: `public_rule` masks them
for the API, and nothing in this package logs them.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .rules import Match, Rule

SECRET_FIELDS = ("url", "secret")


def mask(value: str | None) -> str | None:
    """'https://hooks.slack.com/services/T0/B0/abcd1234' -> 'https://hooks.slack.com/…1234'."""
    if not value:
        return value
    if value.startswith(("http://", "https://")):
        scheme, rest = value.split("://", 1)
        host = rest.split("/", 1)[0]
        return f"{scheme}://{host}/…{value[-4:]}"
    return "…" + value[-2:] if len(value) > 6 else "…"


def is_masked(value: str | None) -> bool:
    return bool(value) and "…" in value


def public_channel(ch: dict) -> dict:
    out = dict(ch)
    for f in SECRET_FIELDS:
        if out.get(f):
            out[f] = mask(out[f])
    return out


def public_rule(rule: Rule) -> dict:
    data = rule.to_dict()
    data["channels"] = [public_channel(c) for c in rule.channels]
    return data


def keep_secrets(new: list[dict], old: list[dict]) -> list[dict]:
    """The editor sends masked secrets back unchanged: keep the stored value for those."""
    out = []
    for i, ch in enumerate(new):
        ch = dict(ch)
        prev = next((o for o in old if o.get("id") and o.get("id") == ch.get("id")), None)
        if prev is None and i < len(old) and old[i].get("kind") == ch.get("kind"):
            prev = old[i]
        for f in SECRET_FIELDS:
            if is_masked(ch.get(f)):
                ch[f] = (prev or {}).get(f)
        out.append(ch)
    return out


class AlertStore:
    def __init__(self, path: Path | str | None):
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path) if self.path else ":memory:", isolation_level=None,
                                  check_same_thread=False)
        self.lock = threading.Lock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS rules (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS matches (id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, session TEXT NOT NULL,
                kind TEXT NOT NULL, at REAL NOT NULL, body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS matches_rule ON matches(rule_id, session, at);
            CREATE INDEX IF NOT EXISTS matches_at ON matches(at);
            CREATE TABLE IF NOT EXISTS digests (id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, session TEXT NOT NULL,
                version INTEGER NOT NULL, updated REAL NOT NULL, closed INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                rule_id TEXT, session TEXT, channel TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, at REAL NOT NULL);
        """)

    def _q(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # -- rules ---------------------------------------------------------------------------------
    def rules(self) -> list[Rule]:
        return [Rule.from_dict(json.loads(b)) for (b,) in self._q("SELECT body FROM rules ORDER BY rowid")]

    def rule(self, rule_id: str) -> Rule | None:
        rows = self._q("SELECT body FROM rules WHERE id=?", (rule_id,))
        return Rule.from_dict(json.loads(rows[0][0])) if rows else None

    def save_rule(self, rule: Rule) -> Rule:
        rule.normalise()
        rule.updated_at = time.time()
        self._q("INSERT INTO rules(id, body, updated) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body, "
                "updated=excluded.updated", (rule.id, json.dumps(rule.to_dict(), ensure_ascii=False), rule.updated_at))
        return rule

    def delete_rule(self, rule_id: str) -> bool:
        with self.lock:
            cur = self.db.execute("DELETE FROM rules WHERE id=?", (rule_id,))
        return cur.rowcount > 0

    # -- matches (the alerts raised) -------------------------------------------------------------
    def add_match(self, match: Match, at: float | None = None) -> bool:
        """False when this moment already raised an alert for this rule."""
        with self.lock:
            cur = self.db.execute("INSERT OR IGNORE INTO matches(id, rule_id, session, kind, at, body) VALUES (?,?,?,?,?,?)",
                                  (match.id, match.rule_id, match.session, match.kind, at or time.time(),
                                   json.dumps(match.to_dict(), ensure_ascii=False)))
        return cur.rowcount > 0

    def matches(self, rule_id: str | None = None, session: str | None = None, limit: int = 200) -> list[dict]:
        sql, args = "SELECT body, at FROM matches WHERE 1=1", []
        if rule_id:
            sql += " AND rule_id=?"
            args.append(rule_id)
        if session:
            sql += " AND session=?"
            args.append(session)
        sql += " ORDER BY at DESC LIMIT ?"
        args.append(limit)
        return [{**json.loads(b), "at": at} for b, at in self._q(sql, tuple(args))]

    # -- digests: one record per rule and sitting, edited in place (F5) ----------------------------
    def digest(self, digest_id: str) -> dict | None:
        rows = self._q("SELECT body FROM digests WHERE id=?", (digest_id,))
        return json.loads(rows[0][0]) if rows else None

    def save_digest(self, digest: dict) -> dict:
        self._q("INSERT INTO digests(id, rule_id, session, version, updated, closed, body) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET version=excluded.version, updated=excluded.updated, "
                "closed=excluded.closed, body=excluded.body",
                (digest["id"], digest["rule_id"], digest["session"], digest["version"], digest["updated"],
                 int(bool(digest.get("closed"))), json.dumps(digest, ensure_ascii=False)))
        return digest

    def digests(self, open_only: bool = False, limit: int = 100) -> list[dict]:
        sql = "SELECT body FROM digests" + (" WHERE closed=0" if open_only else "") + " ORDER BY updated DESC LIMIT ?"
        return [json.loads(b) for (b,) in self._q(sql, (limit,))]

    def digest_count(self) -> int:
        return self._q("SELECT COUNT(*) FROM digests")[0][0]

    # -- deliveries ------------------------------------------------------------------------------
    def log_delivery(self, rule_id: str | None, session: str | None, channel: str, status: str, **info) -> dict:
        at = time.time()
        body = {"at": at, "rule_id": rule_id, "session": session, "channel": channel, "status": status, **info}
        with self.lock:
            cur = self.db.execute("INSERT INTO deliveries(at, rule_id, session, channel, status, body) VALUES (?,?,?,?,?,?)",
                                  (at, rule_id, session, channel, status, json.dumps(body, ensure_ascii=False)))
        body["id"] = cur.lastrowid
        return body

    def deliveries(self, limit: int = 100, rule_id: str | None = None) -> list[dict]:
        sql, args = "SELECT id, body FROM deliveries", ()
        if rule_id:
            sql, args = sql + " WHERE rule_id=?", (rule_id,)
        rows = self._q(sql + " ORDER BY id DESC LIMIT ?", args + (limit,))
        return [{**json.loads(b), "id": i} for i, b in rows]

    # -- one-off keys (call-list stages already announced) ------------------------------------------
    def first_time(self, key: str) -> bool:
        with self.lock:
            cur = self.db.execute("INSERT OR IGNORE INTO seen(key, at) VALUES (?,?)", (key, time.time()))
        return cur.rowcount > 0

    def close(self) -> None:
        self.db.close()
