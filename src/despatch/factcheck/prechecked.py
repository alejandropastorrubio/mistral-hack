"""Optional, explicitly reviewed demo checks keyed by the complete claim."""

import hashlib
import ipaddress
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger("despatch.factcheck")
STATUSES = {"supported", "contradicted", "misleading", "context", "unverified"}
_METADATA = frozenset({"revision", "source_hash", "source_lang"})
_FINGERPRINT_EXCLUDE = _METADATA | {"point"}


def _digest(claim: dict, exclude: frozenset[str]) -> str:
    cleaned = {k: v for k, v in claim.items() if k not in exclude}
    encoded = json.dumps(cleaned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def fingerprint(claim: dict) -> str:
    """The claim as checked, independent of the reader's later display text."""
    return _digest(claim, _FINGERPRINT_EXCLUDE)


def matches_fingerprint(claim: dict, claim_fp: str | None) -> bool:
    """Older dossiers may contain a point and a check hashed with that exact point."""
    return claim_fp == fingerprint(claim)[:16] or (
        "point" in claim and claim_fp == _digest(claim, _METADATA)[:16]
    )


def valid_source(source) -> bool:
    if not isinstance(source, dict) or not isinstance(source.get("label"), str) or not source["label"].strip():
        return False
    try:
        parsed = urlparse(source.get("url", ""))
        host = (parsed.hostname or "").lower().rstrip(".")
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        reserved = (".invalid", ".test", ".example", ".localhost", ".example.com", ".example.org", ".example.net")
        return parsed.scheme in {"http", "https"} and "." in host and not parsed.username and not parsed.password and not host.endswith(reserved) and host not in {"example.com", "example.org", "example.net"}
    except (TypeError, ValueError):
        return False


def load_prechecked(path: str) -> dict:
    checks = {}
    duplicates = set()
    if not path:
        return checks
    with Path(path).open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                claim, check = record["claim"], record["check"]
                sources = check.get("sources", [])
                valid = (record.get("reviewed") is True and claim.get("type") == "claim" and claim.get("checkable") is True
                         and check.get("type") == "check" and check.get("claim_id") == claim.get("id")
                         and check.get("session") == claim.get("session") and check.get("status") in STATUSES
                         and isinstance(check.get("summary"), str) and check["summary"].strip()
                         and isinstance(sources, list) and all(valid_source(source) for source in sources)
                         and (check["status"] not in {"supported", "contradicted", "misleading"} or bool(sources)))
                if not valid:
                    raise ValueError("invalid or unreviewed record")
                key = fingerprint(claim)
                if key in checks or key in duplicates:
                    checks.pop(key, None)
                    duplicates.add(key)
                    raise ValueError("duplicate claim; neither record used")
                checks[key] = {"status": check["status"], "summary": "Precomputed, marked as human-reviewed: " + check["summary"], "sources": sources}
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                logger.warning("Ignoring prechecked record %d: %s", line_number, error)
    return checks
