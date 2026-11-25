"""Verification signals added to a verdict: quote found in the source, confidence, and a correction history.

Pure functions only (no network, no model calls), so they are cheap to test and to reuse offline.
"""

import re
import time
from datetime import datetime, timezone

DECISIVE = {"supported", "contradicted", "misleading"}
# Ordered from most to least cautious; used when the judge is unavailable.
CAUTION = ("unverified", "context", "misleading", "contradicted", "supported")

_PUNCT = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"',
                        "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " ", "\u2026": "..."})


def normalise(text: str) -> str:
    """Lower case, straight quotes and dashes, single spaces: tolerant of PDF and HTML extraction quirks."""
    return " ".join(str(text or "").translate(_PUNCT).lower().split())


def quote_in(quote: str, *texts: str) -> bool:
    quote = normalise(quote)
    if len(quote) < 20 or "[...]" in quote:
        return False
    return any(quote in normalise(text) for text in texts if text)


def claim_figures(claim: dict | None) -> list[str]:
    """Digit groups from the claim's numbers, e.g. '£180 billion/year' -> '180'; years and tiny counts are skipped."""
    found = []
    for item in (claim or {}).get("numbers") or []:
        item = re.sub(r"\b(19|20)\d\d\s*[-/\u2013]\s*\d{2,4}\b", " ", str(item))  # financial years such as 2027-28
        for token in re.findall(r"\d[\d,]*(?:\.\d+)?", item):
            token = token.replace(",", "").rstrip(".")
            if len(token) >= 2 and not re.fullmatch(r"(19|20)\d\d", token) and token not in found:
                found.append(token)
    return found


def figure_in(figures: list[str], text: str) -> bool:
    digits = set(re.findall(r"\d+(?:\.\d+)?", str(text or "").replace(",", "")))
    return any(figure in digits for figure in figures)


def confidence(status: str, *, panel: str, sources: list, claim: dict | None = None) -> float:
    """How much to trust this verdict, 0..1.

    panel: "agree" (two independent checkers gave the same verdict), "judge" (they disagreed and a judge decided),
    "reviewed" (a reviewer changed the editor's verdict), "single" (one checker) or "quick" (the provisional pass).
    The weights were set by hand and checked on the labelled 2019 set (see offline_verify_2019.py).
    """
    score = {"supported": 0.7, "contradicted": 0.7, "misleading": 0.6, "context": 0.65, "unverified": 0.6}.get(status, 0.5)
    score += {"agree": 0.2, "judge": -0.2, "reviewed": -0.1, "single": -0.05, "quick": -0.15}.get(panel, 0)
    found = [getattr(source, "quote_found", None) for source in sources]
    if any(value is False for value in found):
        score -= 0.15
    if status in DECISIVE and not any(found):
        score -= 0.3
    if status == "context" and not sources:
        score -= 0.1
    figures = claim_figures(claim)
    if figures and status in DECISIVE and not any(getattr(source, "figure_found", None) for source in sources):
        score -= 0.1
    return round(min(0.95, max(0.05, score)), 2)


def most_cautious(*statuses: str) -> str:
    return min(statuses, key=lambda status: CAUTION.index(status) if status in CAUTION else 0)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Corrections:
    """The last final verdict per claim, and every earlier final verdict it replaced (in memory)."""

    def __init__(self, limit: int = 5000):
        self.finals: dict[tuple, dict] = {}
        self.limit = limit

    def history(self, key: tuple) -> list[dict]:
        return list((self.finals.get(key) or {}).get("history", []))

    def record(self, key: tuple, check: dict, claim: dict, reason: str | None = None) -> list[dict]:
        """Register a final check; return the history to publish with it (oldest first)."""
        previous = self.finals.get(key)
        history = list(previous["history"]) if previous else []
        if previous and previous["status"] != check.get("status"):
            if reason is None:
                changed = previous["claim"] != _claim_text(claim)
                reason = ("The claim was transcribed again, so it was checked again." if changed
                          else "Checked again with the sources available now.")
            history.append({"status": previous["status"], "conclusion": previous["conclusion"], "at": previous["at"], "reason": reason})
        self.finals.pop(key, None)
        self.finals[key] = {"status": check.get("status"), "conclusion": check.get("conclusion") or check.get("summary") or "",
                            "at": now_iso(), "claim": _claim_text(claim), "history": history, "stamp": time.monotonic()}
        while len(self.finals) > self.limit:
            self.finals.pop(next(iter(self.finals)))
        return history


def _claim_text(claim: dict) -> str:
    return normalise(" ".join(str(claim.get(key) or "") for key in ("argument", "quote")))
