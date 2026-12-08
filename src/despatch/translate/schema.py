"""Event schema, hashing, revision tracking, and exact-match translation helpers.

Kept dependency-light (stdlib only) so both `live/server.py` and `factcheck/worker.py`
can import it without pulling in FastAPI or Mistral clients.
"""

from __future__ import annotations

import hashlib
import json

from despatch.text import strip_urls

CONTENT_TYPES = frozenset({"claim", "check", "topic", "points", "point", "insight", "briefing"})
# Card types are translated eagerly for viewers; transcript turns only on demand (side-by-side or export).
TRANSLATABLE_TYPES = CONTENT_TYPES | {"turn"}
INSIGHT_TEXT_KEYS = ("headline", "now", "answer_note", "position_reason", "position_quote")


def normalize_lang(lang: str | None, default: str = "en") -> str:
    """Normalize a BCP-47/short language code (e.g. 'zh-CN' -> 'zh', 'EN' -> 'en')."""
    if not lang:
        return default
    code = str(lang).strip().lower()
    if not code:
        return default
    return code.split("-", 1)[0].split("_", 1)[0]


def content_id(event: dict) -> str | None:
    """Canonical identifier for a content event type."""
    kind = event.get("type")
    if kind == "check":
        return event.get("claim_id") or event.get("id")
    if kind == "points":
        return event.get("turn_id") or event.get("id")
    if kind == "briefing":
        return event.get("id") or "briefing"
    return event.get("id")


def translatable_fields(event: dict) -> dict:
    """Extract only the translatable source fields of a content event in a stable shape."""
    kind = event.get("type")
    if kind == "claim":
        out: dict = {
            "argument": str(event.get("argument") or ""),
            "topic": str(event.get("topic") or ""),
            "quote": str(event.get("quote") or ""),
        }
        ctx = [
            {"term": str(c.get("term") or ""), "explanation": str(c.get("explanation") or "")}
            for c in (event.get("context") or [])
            if isinstance(c, dict)
        ]
        if ctx:
            out["context"] = ctx
        return out

    if kind == "check":
        out = {
            "summary": str(event.get("summary") or ""),
            "conclusion": str(event.get("conclusion") or ""),
        }
        src_quotes = [
            {"url": str(s.get("url") or ""), "quote": str(s.get("quote") or "")}
            for s in (event.get("sources") or [])
            if isinstance(s, dict) and s.get("quote")
        ]
        if src_quotes:
            out["sources"] = src_quotes
        return out

    if kind == "topic":
        out = {
            "label": str(event.get("label") or ""),
            "title": str(event.get("title") or ""),
            "what_it_is": str(event.get("what_it_is") or ""),
            "the_argument": str(event.get("the_argument") or ""),
            "where_it_stands": str(event.get("where_it_stands") or ""),
        }
        sides = [
            {"speaker": str(s.get("speaker") or ""), "says": str(s.get("says") or "")}
            for s in (event.get("sides") or [])
            if isinstance(s, dict)
        ]
        if sides:
            out["sides"] = sides
        return out

    if kind == "points":
        pts = event.get("points") or {}
        return {
            "points": {
                str(cid): str(entry.get("point") or "")
                for cid, entry in sorted(pts.items())
                if isinstance(entry, dict) and entry.get("point")
            }
        }

    if kind == "point":
        return {"point": str(event.get("point") or "")}

    if kind == "turn":
        return {"text": str(event.get("text") or "")}

    if kind == "insight":
        return {k: str(event.get(k) or "") for k in INSIGHT_TEXT_KEYS if event.get(k)}

    if kind == "briefing":
        return {
            "headline": str(event.get("headline") or ""),
            "summary": str(event.get("summary") or ""),
            "key_moments": [
                {
                    "time": str(m.get("time") or ""),
                    "speaker": str(m.get("speaker") or ""),
                    "what": str(m.get("what") or ""),
                }
                for m in (event.get("key_moments") or [])
                if isinstance(m, dict)
            ],
            "sides": [
                {k: str(s.get(k) or "") for k in ("side", "case", "strongest", "weakest")}
                for s in (event.get("sides") or [])
                if isinstance(s, dict)
            ],
            "unanswered": [
                {
                    "asked_by": str(u.get("asked_by") or ""),
                    "asked_to": str(u.get("asked_to") or ""),
                    "question": str(u.get("question") or ""),
                }
                for u in (event.get("unanswered") or [])
                if isinstance(u, dict)
            ],
            "flagged": [
                {
                    "speaker": str(f.get("speaker") or ""),
                    "verdict": str(f.get("verdict") or ""),
                    "claim": str(f.get("claim") or ""),
                    "why": str(f.get("why") or ""),
                }
                for f in (event.get("flagged") or [])
                if isinstance(f, dict)
            ],
            "commitments": [
                {"speaker": str(c.get("speaker") or ""), "commitment": str(c.get("commitment") or "")}
                for c in (event.get("commitments") or [])
                if isinstance(c, dict)
            ],
            "quotes": [
                {"speaker": str(q.get("speaker") or ""), "quote": str(q.get("quote") or "")}
                for q in (event.get("quotes") or [])
                if isinstance(q, dict)
            ],
            "watch_next": [str(w) for w in (event.get("watch_next") or [])],
        }

    return {}


def _has_non_empty_text(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_non_empty_text(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_non_empty_text(v) for v in value)
    return False


def has_translatable_content(event: dict) -> bool:
    """True if `event` is a content event carrying at least one non-empty translatable text field."""
    if event.get("type") not in TRANSLATABLE_TYPES:
        return False
    return _has_non_empty_text(translatable_fields(event))


def compute_source_hash(event: dict) -> str:
    """Stable 16-hex-char SHA-256 hash over the translatable source fields of `event`."""
    fields = translatable_fields(event)
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def turn_stamp(event: dict, source_lang: str) -> tuple[int, str, str]:
    """Canonical `(revision, source_hash, source_lang)` of a transcript turn, without mutating it.

    Stamped turns keep their own values; legacy unstamped turns (older hub logs) count as
    revision 1 with a hash of their current text, so cached translations still match exactly.
    """
    rev = event.get("revision")
    shash = event.get("source_hash")
    return (
        rev if isinstance(rev, int) else 1,
        shash if isinstance(shash, str) and shash else compute_source_hash({**event, "type": "turn"}),
        normalize_lang(event.get("source_lang") or source_lang),
    )


def stamped_turn(event: dict, source_lang: str) -> dict:
    """A copy of a turn carrying its canonical stamp (for matching translations of legacy turns)."""
    rev, shash, src = turn_stamp(event, source_lang)
    return {**event, "revision": rev, "source_hash": shash, "source_lang": src}


def translation_matches(item: dict | None, tx: dict | None, lang: str | None = None) -> bool:
    """True iff `tx` matches `item`'s exact `(revision, source_hash)` (and `lang` if given)."""
    if not item or not tx:
        return False
    item_rev = item.get("revision")
    item_hash = item.get("source_hash")
    if item_rev is None or not item_hash:
        return False
    if lang is not None and normalize_lang(tx.get("lang"), "") != normalize_lang(lang, ""):
        return False
    return tx.get("revision") == item_rev and tx.get("source_hash") == item_hash


def apply_translation_companion(
    item: dict,
    tx: dict | None,
    *,
    lang: str,
    source_lang: str = "en",
) -> dict:
    """Return a copy of `item` with companion `translation` and `translation_pending` fields.

    Native fields on `item` are never overwritten.
    """
    target = normalize_lang(lang)
    src = normalize_lang(item.get("source_lang") or source_lang)
    if translation_matches(item, tx, target):
        if tx.get("status") == "failed":
            return {**item, "translation": None, "translation_pending": False, "translation_failed": True}
        return {
            **item,
            "translation": {
                "lang": tx["lang"],
                "revision": tx["revision"],
                "source_hash": tx["source_hash"],
                "model": tx.get("model"),
                "fields": tx.get("fields", {}),
            },
            "translation_pending": False,
            "translation_failed": False,
        }
    needs_tx = target != src and has_translatable_content(item)
    return {
        **item,
        "translation": None,
        "translation_pending": needs_tx,
        "translation_failed": False,
    }


def translated_text_pairs(event: dict, translated_fields: dict, lang: str = "en") -> list[tuple[str, str, str]]:
    """Pair translatable text with its companion. Structural keys are used only for alignment."""
    kind = event.get("type")
    q_key = f"quote_{normalize_lang(lang)}"
    pq_key = f"position_quote_{normalize_lang(lang)}"
    pairs: list[tuple[str, str, str]] = []

    if kind == "claim":
        for k in ("argument", "topic"):
            if event.get(k):
                pairs.append((k, str(event[k]), str(translated_fields.get(k) or "")))
        if event.get("quote"):
            pairs.append((q_key, str(event["quote"]), str(translated_fields.get(q_key) or "")))
        src_ctx = [c for c in (event.get("context") or []) if isinstance(c, dict)]
        tx_ctx = [c for c in (translated_fields.get("context") or []) if isinstance(c, dict)]
        tx_by_term = {c.get("term"): c.get("explanation", "") for c in tx_ctx}
        for i, c in enumerate(src_ctx):
            if c.get("explanation"):
                tx_expl = tx_by_term.get(c.get("term"))
                if tx_expl is None and i < len(tx_ctx):
                    tx_expl = tx_ctx[i].get("explanation", "")
                pairs.append((f"context[{i}].explanation", str(c["explanation"]), str(tx_expl or "")))

    elif kind == "check":
        for k in ("summary", "conclusion"):
            if event.get(k):
                pairs.append((k, str(event[k]), str(translated_fields.get(k) or "")))
        src_sources = [s for s in (event.get("sources") or []) if isinstance(s, dict) and s.get("quote")]
        tx_sources = [s for s in (translated_fields.get("sources") or []) if isinstance(s, dict)]
        tx_by_url = {s.get("url"): s.get(q_key, "") for s in tx_sources}
        for i, s in enumerate(src_sources):
            tx_q = tx_by_url.get(s.get("url") or "", "")
            pairs.append((f"sources[{i}].{q_key}", str(s["quote"]), str(tx_q)))

    elif kind == "topic":
        for k in ("label", "title", "what_it_is", "the_argument", "where_it_stands"):
            if event.get(k):
                pairs.append((k, str(event[k]), str(translated_fields.get(k) or "")))
        src_sides = [s for s in (event.get("sides") or []) if isinstance(s, dict)]
        tx_sides = [s for s in (translated_fields.get("sides") or []) if isinstance(s, dict)]
        tx_by_sp = {s.get("speaker"): s.get("says", "") for s in tx_sides}
        for i, s in enumerate(src_sides):
            if s.get("says"):
                tx_says = tx_by_sp.get(s.get("speaker"))
                if tx_says is None and i < len(tx_sides):
                    tx_says = tx_sides[i].get("says", "")
                pairs.append((f"sides[{i}].says", str(s["says"]), str(tx_says or "")))

    elif kind == "points":
        src_pts = event.get("points") or {}
        tx_pts = translated_fields.get("points") or {}
        for cid, entry in sorted(src_pts.items()):
            if isinstance(entry, dict) and entry.get("point"):
                tx_entry = tx_pts.get(cid)
                tx_text = tx_entry.get("point", "") if isinstance(tx_entry, dict) else str(tx_entry or "")
                pairs.append((f"points.{cid}", str(entry["point"]), str(tx_text)))

    elif kind == "point":
        if event.get("point"):
            pairs.append(("point", str(event["point"]), str(translated_fields.get("point") or "")))

    elif kind == "turn":
        if event.get("text"):
            pairs.append(("text", str(event["text"]), str(translated_fields.get("text") or "")))

    elif kind == "insight":
        for k in ("headline", "now", "answer_note", "position_reason"):
            if event.get(k):
                pairs.append((k, str(event[k]), str(translated_fields.get(k) or "")))
        if event.get("position_quote"):
            pairs.append((pq_key, str(event["position_quote"]), str(translated_fields.get(pq_key) or "")))

    elif kind == "briefing":
        for k in ("headline", "summary"):
            if event.get(k):
                pairs.append((k, str(event[k]), str(translated_fields.get(k) or "")))
        for i, m in enumerate(event.get("key_moments") or []):
            tx_list = translated_fields.get("key_moments") or []
            tx_m = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(m, dict) and m.get("what"):
                pairs.append((f"key_moments[{i}].what", str(m["what"]), str(tx_m.get("what") or "")))
        for i, s in enumerate(event.get("sides") or []):
            tx_list = translated_fields.get("sides") or []
            tx_s = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(s, dict):
                for k in ("side", "case", "strongest", "weakest"):
                    if s.get(k):
                        pairs.append((f"sides[{i}].{k}", str(s[k]), str(tx_s.get(k) or "")))
        for i, u in enumerate(event.get("unanswered") or []):
            tx_list = translated_fields.get("unanswered") or []
            tx_u = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(u, dict) and u.get("question"):
                pairs.append((f"unanswered[{i}].question", str(u["question"]), str(tx_u.get("question") or "")))
        for i, f in enumerate(event.get("flagged") or []):
            tx_list = translated_fields.get("flagged") or []
            tx_f = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(f, dict):
                for k in ("claim", "why"):
                    if f.get(k):
                        pairs.append((f"flagged[{i}].{k}", str(f[k]), str(tx_f.get(k) or "")))
        for i, c in enumerate(event.get("commitments") or []):
            tx_list = translated_fields.get("commitments") or []
            tx_c = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(c, dict) and c.get("commitment"):
                pairs.append((f"commitments[{i}].commitment", str(c["commitment"]), str(tx_c.get("commitment") or "")))
        for i, q in enumerate(event.get("quotes") or []):
            tx_list = translated_fields.get("quotes") or []
            tx_q = tx_list[i] if i < len(tx_list) and isinstance(tx_list[i], dict) else {}
            if isinstance(q, dict) and q.get("quote"):
                pairs.append((f"quotes[{i}].{q_key}", str(q["quote"]), str(tx_q.get(q_key) or "")))
        tx_watch = translated_fields.get("watch_next") or []
        for i, w in enumerate(event.get("watch_next") or []):
            if w:
                tx_w = tx_watch[i] if i < len(tx_watch) else ""
                pairs.append((f"watch_next[{i}]", str(w), str(tx_w or "")))

    return pairs


def numeric_field_pairs(event: dict, translated_fields: dict, lang: str = "en") -> list[tuple[str, str, str]]:
    """Return text pairs for numeric verification, excluding citation metadata and URLs."""
    pairs = []
    for path, source, translation in translated_text_pairs(event, translated_fields, lang):
        source = strip_urls(source)
        if source.strip():
            pairs.append((path, source, strip_urls(translation)))
    return pairs


class RevisionTracker:
    """Monotonic per-(session, type, id) revision counter and event stamper."""

    def __init__(self):
        self._revs: dict[tuple[str, str, str], int] = {}

    def clear_session(self, session: str) -> None:
        for k in [k for k in self._revs if k[0] == session]:
            self._revs.pop(k, None)

    def seed_from_events(self, events: list[dict], session: str | None = None) -> None:
        """Recover the highest seen revision per (session, type, id) after a restart."""
        for ev in events:
            sess = ev.get("session")
            if not sess or (session is not None and sess != session):
                continue
            kind = ev.get("type")
            if kind == "session.reset":
                self.clear_session(sess)
                continue
            if kind == "claim.retract":
                cid = ev.get("id")
                rev = ev.get("revision")
                if cid and isinstance(rev, int):
                    key = (sess, "claim", cid)
                    self._revs[key] = max(self._revs.get(key, 0), rev)
                continue
            if kind not in TRANSLATABLE_TYPES:
                continue
            eid = content_id(ev)
            if not eid:
                continue
            rev = ev.get("revision")
            if isinstance(rev, int):
                key = (sess, kind, eid)
                self._revs[key] = max(self._revs.get(key, 0), rev)
            elif kind != "insight" or has_translatable_content(ev):
                # Legacy unstamped event counts as at least rev 1 so subsequent publishes bump above it.
                key = (sess, kind, eid)
                self._revs[key] = max(self._revs.get(key, 0), 1)

    def seed_revision(self, session: str, kind: str, item_id: str, revision: int) -> None:
        key = (session, kind, item_id)
        if revision > self._revs.get(key, 0):
            self._revs[key] = revision

    def next_revision(self, session: str, kind: str, item_id: str) -> int:
        key = (session, kind, item_id)
        rev = self._revs.get(key, 0) + 1
        self._revs[key] = rev
        return rev

    def stamp(self, event: dict, source_lang: str) -> dict:
        """Stamp `revision`, `source_hash`, and `source_lang` on a content event (or `revision` on `claim.retract`).

        Mutates and returns `event`. Metadata-only `insight` events (e.g. `analysis: "done"`)
        get `source_lang` without bumping `revision` or clobbering `source_hash`.
        """
        kind = event.get("type")
        sess = event.get("session")
        if kind == "claim.retract" and sess and event.get("id"):
            rev = self.next_revision(sess, "claim", event["id"])
            if isinstance(event.get("revision"), int) and event["revision"] > rev:
                rev = event["revision"]
                self.seed_revision(sess, "claim", event["id"], rev)
            event["revision"] = rev
            return event

        if kind not in TRANSLATABLE_TYPES:
            return event

        event["source_lang"] = normalize_lang(event.get("source_lang") or source_lang)
        eid = content_id(event)
        if not sess or not eid:
            return event

        # Partial insight updates with no translatable fields (analysis: "done" / "failed")
        # must not bump revision or overwrite source_hash of a reading insight.
        if kind == "insight" and not has_translatable_content(event):
            return event

        rev = self.next_revision(sess, kind, eid)
        if isinstance(event.get("revision"), int) and event["revision"] > rev:
            rev = event["revision"]
            self.seed_revision(sess, kind, eid, rev)
        event["revision"] = rev
        event["source_hash"] = compute_source_hash(event)
        return event
