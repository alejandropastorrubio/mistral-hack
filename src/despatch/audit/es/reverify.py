"""Re-verification of signed findings whose evidence is older than the 24 h publication window (G2, blocker B1).

The lawyer signs a review CSV bound to ``ledger.finding_digest`` of the exact Stage 6 record, and that record
includes each Stage 5 receipt's ``fetched_at``. Re-running Stage 5 would therefore invalidate the signature. This
module never touches the signed record. It re-fetches every piece of evidence the signed record relies on and,
only when all of it is content-identical, appends a separate **attestation** bound to that record:

* scope: ``(run_id, lane, item_id, attempt)`` of the stage 7 decision, the ``finding_record`` row id that was
  signed, its ``finding_digest`` (re-computed and compared with the signed review) and its ``receipt_digest``;
* evidence, re-fetched live (one run cache, nothing read from disk caches):
  - BOE block quotes: ``/texto/indice`` ``fecha_actualizacion`` still equals the snapshot's, the block XML is
    byte-identical to the receipt's ``source_sha256``, the quoted ``seq`` still passes the quote guard, the
    ``act.php`` anchor the card links to renders exactly the text it rendered (``deep_link_sha256``), still holds
    the quote and, for an in-force quote, no ``[No vigente aún]``. A version that entered into force (or an
    expiry) since the signed check, and that the signed record does not already disclose
    (``superseded_since_audit``), fails;
  - AEAT quotes: the cited CMS section renders the same text (``deep_link_sha256``) and still holds the quote;
  - registry evidence (quoted or only relied on): the live ``data[0]`` record has the same canonical sha256
    (``packages.record_sha256``) and every detector claim still holds;
  - corrections: ``/analisis`` posteriores of every defective norm (both official shapes, ``verify``) and the S9
    corrigenda sweep from the snapshot day to yesterday: any correction or modification the signed record does
    not already carry, or an ``already_corrected`` match, fails;
* no model is called (there is no caller argument), nothing is substituted: a different link, source, version,
  anchor or meaning is a failure, and a failure (including any transport error or bad payload) is recorded as a
  ``failed`` attestation. The exporter then uses the **latest** attestation only: a failed one refuses the
  finding (fail closed) and the operator goes back to a normal rerun and a new review.

Attestations live in ``reverification`` (created here; append-only, enforced by triggers) and are written in one
transaction per batch: an unexpected error leaves the table as it was. ``effective_verification`` is the small
helper the exporter calls: it validates the attestation against the signed record and returns a copy of the
signed ``Verification`` whose freshness fields (``verified_at``, each receipt's and registry check's
``fetched_at``) come from the attestation. Everything else (quotes, links, receipts, digests) is the signed
content, which the exporter still checks as before.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urldefrag

from . import ledger, packages
from .models import FindingRecord, QuoteReceipt, Verification, quote_sha256
from .packages import REGISTRY_KIND, select_in_force
from .verify import (CORRECTION_OR_CHANGE_CODES, NOT_YET_IN_FORCE, SUPERSESSION_KINDS, BadPayloadError, LiveSource,
                     LiveSourceError, _live_registry, _quote_matches, _registry_spec, _RunCache, _stored_bloque_date,
                     _stored_posteriores, anchor_text, guard_quote, madrid_now, manual_section, utc_iso,
                     verify_receipts)

FRESH_WINDOW = timedelta(hours=24)
CLOCK_SKEW = timedelta(minutes=5)
ACT_LINK_RE = re.compile(
    r"^https://www\.boe\.es/buscar/act\.php\?id=(?P<id>BOE-[A-Z]-\d{4}-\d{1,6})&p=(?P<p>\d{8})&tn=1#(?P<bloque>[A-Za-z0-9_-]+)$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reverification (
  attestation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL, lane TEXT NOT NULL, item_id TEXT NOT NULL, attempt INT NOT NULL,
  signed_record_id INT NOT NULL, finding_id TEXT NOT NULL,
  finding_digest TEXT NOT NULL, receipt_digest TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('fresh','failed')), reason TEXT,
  attested_at TEXT NOT NULL, attestation_json TEXT NOT NULL, attestation_sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS reverification_by_item ON reverification(run_id, lane, item_id, attempt, attestation_id);
CREATE TRIGGER IF NOT EXISTS reverification_no_update BEFORE UPDATE ON reverification
  BEGIN SELECT RAISE(ABORT, 'reverification is append-only'); END;
CREATE TRIGGER IF NOT EXISTS reverification_no_delete BEFORE DELETE ON reverification
  BEGIN SELECT RAISE(ABORT, 'reverification is append-only'); END;
"""


class ReverifyError(RuntimeError):
    """The batch cannot run at all (wrong run, nothing signed). Per-item problems are failed attestations."""


class _Changed(Exception):
    """The evidence differs from what was signed: the item fails closed with this reason."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def _has_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reverification'").fetchone() \
        is not None


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_utc(value: str | None) -> datetime | None:
    try:
        return datetime.strptime(value or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------- one item


@dataclass
class _Item:
    lane: str
    item_id: str
    attempt: int
    stored: ledger.StoredRecord
    receipts: list[dict] = field(default_factory=list)
    registry_checks: list[dict] = field(default_factory=list)
    corrections_checked: list[str] = field(default_factory=list)


class _Pages:
    """``act.php`` pages fetched at most once per ``(BOE_ID, p)`` per batch; only the anchor text is kept."""

    def __init__(self, live: LiveSource):
        self.live = live
        self.pages: dict[tuple[str, str], tuple[str, object] | Exception] = {}

    def anchor(self, ident: str, p: str, bloque: str) -> tuple[str | None, object]:
        key = (ident, p)
        if key not in self.pages:
            try:
                doc = self.live.act_page(ident, p)
                if doc.status == 429 or doc.status >= 500:
                    raise LiveSourceError(f"act.php {ident} p={p}: HTTP {doc.status}")
                if doc.status != 200:
                    raise _Changed(f"deep_link_http_{doc.status}:{ident}#{bloque}")
                self.pages[key] = (doc.text(), doc)
            except (LiveSourceError, _Changed) as exc:
                self.pages[key] = exc
        value = self.pages[key]
        if isinstance(value, Exception):
            raise value
        page, doc = value
        text = anchor_text(page, bloque)
        if text is None and getattr(doc, "truncated", False):
            raise LiveSourceError(f"act.php {ident} p={p}: page capped before anchor {bloque!r}")
        return text, doc


def _fresh_doc(doc, started: datetime, what: str) -> None:
    """A response used for an attestation must have been fetched during this batch (never a stale cache entry)."""
    at = _parse_utc(getattr(doc, "fetched_at", None))
    if at is None or at < started - CLOCK_SKEW or at > started + timedelta(hours=1):
        raise _Changed(f"stale_fetch:{what}:{getattr(doc, 'fetched_at', None)}")


def _check_boe(item: _Item, q, r: QuoteReceipt, meta: dict, v: Verification, cache: _RunCache, pages: _Pages,
               conn: sqlite3.Connection, today: str, started: datetime) -> dict:
    ident, bloque = r.identificador, r.id_bloque
    if not ident or not bloque or (meta.get("identificador"), meta.get("id_bloque")) != (ident, bloque):
        raise _Changed(f"receipt_without_block:{q.url}")
    live_date = cache.indice(ident).get(bloque, "absent")
    if live_date == "absent":
        raise _Changed(f"block_left_index:{ident}#{bloque}")
    if live_date != _stored_bloque_date(conn, ident, bloque):
        raise _Changed(f"fecha_actualizacion:{ident}#{bloque}")
    parsed, doc = cache.block(ident, bloque)
    if parsed.get("missing"):
        raise _Changed(f"block_404:{ident}#{bloque}")
    _fresh_doc(doc, started, f"{ident}#{bloque}")
    if doc.sha256 != r.source_sha256 or doc.url != r.fetched_url:
        raise _Changed(f"block_changed:{ident}#{bloque}")
    version = next((x for x in parsed["versions"] if x["seq"] == r.seq), None)
    if version is None or (version["fecha_vigencia"], version["fecha_publicacion"]) != (r.fecha_vigencia,
                                                                                      r.fecha_publicacion):
        raise _Changed(f"version_moved:{ident}#{bloque}")
    reason, text = guard_quote(q.url, q.text, {q.url: version["text"]})
    if reason or text != q.text:
        raise _Changed(f"quote_{reason or 'changed'}:{ident}#{bloque}")
    if v.live_texts.get(q.url) not in (None, version["text"]):
        raise _Changed(f"text_changed:{ident}#{bloque}")
    if r.as_of:
        disclosed = any(c.get("kind") in SUPERSESSION_KINDS and (c.get("identificador"), c.get("id_bloque")) ==
                        (ident, bloque) for c in v.corrections)
        now_v = select_in_force(parsed["versions"], today, parsed["fecha_caducidad"])
        if (now_v is None or now_v["seq"] != version["seq"]) and not disclosed:
            raise _Changed(f"superseded_since_signing:{ident}#{bloque}")
    m = ACT_LINK_RE.match(r.deep_link or "")
    if not m or (m.group("id"), m.group("bloque")) != (ident, bloque) or q.deep_link != r.deep_link \
            or r.deep_link_ok is not True:
        raise _Changed(f"deep_link_not_verified:{q.deep_link}")
    anchor, page = pages.anchor(ident, m.group("p"), bloque)
    if anchor is None:
        raise _Changed(f"anchor_missing:{r.deep_link}")
    _fresh_doc(page, started, r.deep_link)
    if _sha(anchor) != r.deep_link_sha256:
        raise _Changed(f"anchor_changed:{r.deep_link}")
    if not _quote_matches(q.text, anchor) or (r.as_of and NOT_YET_IN_FORCE in anchor):
        raise _Changed(f"anchor_no_longer_holds_quote:{r.deep_link}")
    return {"url": r.url, "quote_sha256": r.quote_sha256, "source_kind": r.source_kind, "fetched_url": doc.url,
            "fetched_at": doc.fetched_at, "source_sha256": doc.sha256, "deep_link": r.deep_link,
            "deep_link_sha256": _sha(anchor), "deep_link_fetched_at": page.fetched_at}


def _check_external(q, r: QuoteReceipt, v: Verification, cache: _RunCache, started: datetime) -> dict:
    doc = cache.external_page(q.url)
    _fresh_doc(doc, started, q.url)
    if urldefrag(doc.url)[0] != urldefrag(r.fetched_url)[0] or q.deep_link != r.deep_link or r.deep_link != q.url:
        raise _Changed(f"external_link_changed:{q.url}")
    section = manual_section(doc, q.url)
    if section is None:
        raise _Changed(f"anchor_missing:{q.url}")
    if _sha(section.text) != r.deep_link_sha256 or v.live_texts.get(q.url) not in (None, section.text):
        raise _Changed(f"section_changed:{q.url}")
    reason, text = guard_quote(q.url, q.text, {q.url: section.text})
    if reason or text != q.text:
        raise _Changed(f"quote_{reason or 'changed'}:{q.url}")
    return {"url": r.url, "quote_sha256": r.quote_sha256, "source_kind": r.source_kind, "fetched_url": doc.url,
            "fetched_at": doc.fetched_at, "source_sha256": doc.sha256, "deep_link": r.deep_link,
            "deep_link_sha256": _sha(section.text)}


def _live_record(url: str, meta: dict, expected_sha: str | None, cache: _RunCache, started: datetime):
    spec = _registry_spec(url, meta)
    record, doc = _live_registry(cache, url, spec)
    if record is None:
        raise _Changed(f"registry_gone:{url}")
    _fresh_doc(doc, started, url)
    live_sha = packages.record_sha256(record)
    if not expected_sha or live_sha != expected_sha:
        raise _Changed(f"registry_changed:{url}")
    failed = packages.check_claims(record, spec.get("claims") or [])
    if failed:
        raise _Changed(f"registry_claim_failed:{url}:{failed[0]}")
    return spec, record, doc, live_sha


def _check_registry(q, r: QuoteReceipt, meta: dict, cache: _RunCache, started: datetime) -> dict:
    expected = (r.registry or {}).get("live_sha256")
    spec, record, doc, live_sha = _live_record(q.url, meta, expected, cache, started)
    if q.deep_link != spec["record_url"] or r.deep_link != spec["record_url"] or r.deep_link_rule != "registry":
        raise _Changed(f"registry_link_changed:{q.url}")
    text = packages.live_registry_text(spec, record)
    if text is None or _sha(text) != r.deep_link_sha256:
        raise _Changed(f"registry_text_changed:{q.url}")
    reason, published = guard_quote(q.url, q.text, {q.url: text})
    if reason or published != q.text:
        raise _Changed(f"quote_{reason or 'changed'}:{q.url}")
    return {"url": r.url, "quote_sha256": r.quote_sha256, "source_kind": r.source_kind, "fetched_url": doc.url,
            "fetched_at": doc.fetched_at, "source_sha256": doc.sha256, "deep_link": r.deep_link,
            "deep_link_sha256": _sha(text), "live_sha256": live_sha}


def _check_registry_records(item: _Item, record: FindingRecord, cache: _RunCache, started: datetime) -> None:
    v = record.verification
    relied = {u for u, m in record.source_meta.items() if m.get("kind") == REGISTRY_KIND}
    checked = {c.get("url") for c in v.registry_checks}
    if relied != checked:
        raise _Changed(f"registry_checks_incomplete:{sorted(relied ^ checked)[:1]}")
    for c in sorted(v.registry_checks, key=lambda c: c.get("url") or ""):
        _spec, _record, doc, live_sha = _live_record(c["url"], record.source_meta[c["url"]], c.get("live_sha256"),
                                                     cache, started)
        item.registry_checks.append({"url": c["url"], "fetched_url": doc.url, "fetched_at": doc.fetched_at,
                                     "source_sha256": doc.sha256, "live_sha256": live_sha})


def _check_corrections(item: _Item, record: FindingRecord, cache: _RunCache, conn: sqlite3.Connection) -> None:
    """New ``/analisis`` posteriores of a defective norm that change or correct it, not already disclosed."""
    disclosed = {(c.get("identificador"), c.get("id_norma"), str(c.get("relacion_codigo") or ""))
                 for c in record.verification.corrections + record.possibly_fixed}
    for ident in sorted({m["identificador"] for m in record.source_meta.values()
                         if m.get("defective") and m.get("identificador")}):
        known = _stored_posteriores(conn, ident)
        for rel in cache.posteriores(ident):
            key = (rel["id_norma"], rel["relacion_codigo"])
            if rel["relacion_codigo"] in CORRECTION_OR_CHANGE_CODES and key not in known \
                    and (ident, *key) not in disclosed:
                raise _Changed(f"newly_corrected:{ident}:{rel['id_norma']}:{rel['relacion_codigo']}")
        item.corrections_checked.append(ident)


def _check_corrigenda(record: FindingRecord, hits: dict, conn: sqlite3.Connection) -> None:
    from . import novelty
    reason, flagged = novelty.corrigenda_outcome(conn, record, hits)
    if reason:
        raise _Changed(f"{reason}:{flagged[0].get('boe_item') if flagged else ''}")
    disclosed = {(c.get("identificador"), c.get("boe_item"), c.get("kind")) for c in record.possibly_fixed}
    for c in flagged:
        if (c.get("identificador"), c.get("boe_item"), c.get("kind")) not in disclosed:
            raise _Changed(f"new_corrigendum:{c.get('identificador')}:{c.get('boe_item')}:{c.get('kind')}")


def _check_item(item: _Item, cache: _RunCache, pages: _Pages, conn: sqlite3.Connection, hits: dict | None,
                today: str, started: datetime) -> None:
    record = item.stored.record
    v = record.verification
    if v is None or not verify_receipts(record):
        raise _Changed("receipts_do_not_match_signed_quotes")
    receipts = {(r.url, r.quote_sha256): r for r in v.receipts}
    for q in record.finding.quotes:
        r = receipts.get((q.url, quote_sha256(q.text)))
        meta = record.source_meta.get(q.url)
        if r is None or meta is None:
            raise _Changed(f"quote_without_receipt:{q.url}")
        if r.source_kind == "boe_block":
            item.receipts.append(_check_boe(item, q, r, meta, v, cache, pages, conn, today, started))
        elif r.source_kind == "external_doc":
            item.receipts.append(_check_external(q, r, v, cache, started))
        elif r.source_kind == REGISTRY_KIND:
            item.receipts.append(_check_registry(q, r, meta, cache, started))
        else:
            raise _Changed(f"unknown_source_kind:{r.source_kind}")
    _check_registry_records(item, record, cache, started)
    _check_corrections(item, record, cache, conn)
    if hits is not None:
        _check_corrigenda(record, hits, conn)


# ---------------------------------------------------------------- the batch


@dataclass(frozen=True)
class ItemResult:
    lane: str
    item_id: str
    attempt: int
    finding_id: str
    status: str            # fresh | failed
    reason: str | None


@dataclass
class ReverifyReport:
    run_id: str
    attested_at: str
    results: list[ItemResult] = field(default_factory=list)

    @property
    def fresh(self) -> int:
        return sum(r.status == "fresh" for r in self.results)

    @property
    def failed(self) -> int:
        return sum(r.status == "failed" for r in self.results)

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "attested_at": self.attested_at, "fresh": self.fresh, "failed": self.failed,
                "items": [r.__dict__ for r in self.results]}


def signed_items(conn: sqlite3.Connection, run_id: str, *, lane: str | None = None) -> list[_Item]:
    """Every item confirmed at stage 7 of this run, with the exact record the lawyer signed for its attempt."""
    out = []
    for (item_lane, item_id), state in sorted(ledger.item_states(conn, run_id).items()):
        st7 = state.stages.get(7)
        if (lane and item_lane != lane) or st7 is None or st7.status != "confirmed":
            continue
        stored = ledger.reviewed_record(conn, run_id, item_lane, item_id, st7.attempt)
        if stored is None:
            raise ReverifyError(f"{item_id}: confirmed without a signed stage 7 record (attempt {st7.attempt})")
        out.append(_Item(item_lane, item_id, st7.attempt, stored))
    return out


def reverify_run(conn: sqlite3.Connection, run_id: str, *, live: LiveSource, now: datetime | None = None,
                 lane: str | None = None, corrigenda: bool = True, since: str | None = None) -> ReverifyReport:
    """Attests every confirmed finding of ``run_id`` whose signed evidence is still identical (see module doc).
    Never calls a model. ``corrigenda=False`` skips the S9 sweep, which makes every attestation fail closed: a
    publication-time attestation must include it."""
    ensure_schema(conn)
    started = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = madrid_now(started)
    today = stamp.strftime("%Y%m%d")
    attested_at = utc_iso(started)
    items = signed_items(conn, run_id, lane=lane)
    if not items:
        raise ReverifyError(f"run {run_id!r} has no finding confirmed by a signed review")
    cache, pages = _RunCache(live), _Pages(live)
    report = ReverifyReport(run_id, attested_at)

    hits: dict | None = None
    sweep_error: str | None = None
    if corrigenda:
        from . import novelty
        norms = {}
        for item in items:
            for meta in item.stored.record.source_meta.values():
                if meta.get("defective") and meta.get("identificador"):
                    row = conn.execute("SELECT numero_oficial, titulo FROM norma WHERE identificador = ?",
                                       (meta["identificador"],)).fetchone()
                    norms[meta["identificador"]] = {"numero_oficial": row[0] if row else None,
                                                    "titulo": row[1] if row else None}
        start = since or novelty._snapshot_day(conn, run_id)
        until = (stamp - timedelta(days=1)).strftime("%Y%m%d")
        try:
            if not start:
                raise LiveSourceError("no snapshot day for the corrigenda sweep (pass since=)")
            hits = novelty.corrigenda_sweep(live, since=start, until=until, norms=norms,
                                            cache=novelty.DbSweepCache(conn)) if start <= until else {}
        except LiveSourceError as exc:
            sweep_error = f"infra:corrigenda:{exc}"
    else:
        sweep_error = "corrigenda_not_checked"

    rows = []
    for item in items:
        record = item.stored.record
        digest = ledger.finding_digest(record)
        reason = None
        problems = ledger.review_binding_problems(conn, run_id, item.lane, item.item_id, item.attempt, "confirmed")
        if problems:
            reason = "signed_record_unbound"
        elif sweep_error:
            reason = sweep_error
        else:
            try:
                _check_item(item, cache, pages, conn, hits, today, started)
            except _Changed as exc:
                reason = str(exc)
            except (LiveSourceError, BadPayloadError) as exc:
                reason = f"infra:{type(exc).__name__}:{exc}"
        status = "failed" if reason else "fresh"
        body = {
            "run_id": run_id, "lane": item.lane, "item_id": item.item_id, "attempt": item.attempt,
            "signed_record_id": item.stored.record_id, "finding_id": record.finding.finding_id,
            "finding_digest": digest, "receipt_digest": record.verification.receipt_digest if record.verification else "",
            "status": status, "reason": reason, "attested_at": attested_at, "checked_date": today,
            "receipts": item.receipts if not reason else [], "registry_checks": item.registry_checks if not reason else [],
            "corrections_checked": item.corrections_checked if not reason else [],
            "corrigenda_through": (stamp - timedelta(days=1)).strftime("%Y%m%d") if hits is not None else None,
        }
        raw = _canonical(body)
        rows.append((run_id, item.lane, item.item_id, item.attempt, item.stored.record_id, record.finding.finding_id,
                     digest, body["receipt_digest"], status, reason, attested_at, raw, _sha(raw)))
        report.results.append(ItemResult(item.lane, item.item_id, item.attempt, record.finding.finding_id, status,
                                         reason))
    try:
        conn.executemany(
            "INSERT INTO reverification (run_id, lane, item_id, attempt, signed_record_id, finding_id, finding_digest, "
            "receipt_digest, status, reason, attested_at, attestation_json, attestation_sha256) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return report


# ---------------------------------------------------------------- what the exporter consumes


@dataclass(frozen=True)
class Effective:
    verification: Verification          # the signed Verification with attested freshness fields
    attestation: dict | None            # the attestation used (None: the signed record's own timestamps)
    problems: list[str]


def latest_attestation(conn: sqlite3.Connection, run_id: str, lane: str, item_id: str, attempt: int) -> dict | None:
    if not _has_table(conn):
        return None
    row = conn.execute("SELECT attestation_id, signed_record_id, status, attestation_json, attestation_sha256 "
                       "FROM reverification WHERE run_id = ? AND lane = ? AND item_id = ? AND attempt = ? "
                       "ORDER BY attestation_id DESC LIMIT 1", (run_id, lane, item_id, attempt)).fetchone()
    if row is None:
        return None
    attestation_id, signed_record_id, status, raw, sha = row
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    return {"attestation_id": attestation_id, "signed_record_id": signed_record_id, "status": status,
            "intact": _sha(raw) == sha, "body": body}


def effective_verification(conn: sqlite3.Connection, stored: ledger.StoredRecord, now: datetime) -> Effective:
    """The verification to judge G2 freshness with, for one signed stage 7 record. Without an attestation it is the
    signed one. With one, the latest attestation must be ``fresh``, intact, bound to this very signed row (id,
    finding digest, receipt digest, run/lane/item/attempt) and cover exactly the signed receipts and registry
    checks; then the returned copy carries its timestamps. Any mismatch is a problem (the export refuses)."""
    record = stored.record
    v = record.verification
    where = f"{record.finding.finding_id} ({stored.item_id})"
    att = latest_attestation(conn, stored.run_id, stored.lane, stored.item_id, stored.attempt)
    if att is None or v is None:
        return Effective(v, None, [])
    body = att["body"]
    if att["status"] != "fresh":
        return Effective(v, att, [f"{where}: latest re-verification failed ({body.get('reason')}); the signed "
                                  "evidence changed or could not be checked: rerun the pipeline and review again"])
    problems = []
    expected = {"run_id": stored.run_id, "lane": stored.lane, "item_id": stored.item_id, "attempt": stored.attempt,
                "signed_record_id": stored.record_id, "finding_id": record.finding.finding_id,
                "finding_digest": ledger.finding_digest(record), "receipt_digest": v.receipt_digest}
    if not att["intact"] or att["signed_record_id"] != stored.record_id:
        problems.append(f"{where}: re-verification attestation is altered or bound to another record")
    for key, value in expected.items():
        if body.get(key) != value:
            problems.append(f"{where}: re-verification {key} {body.get(key)!r} is not the signed {value!r}")
    if (stored.review or {}).get("finding_digest") != expected["finding_digest"]:
        problems.append(f"{where}: the signed review does not cover this record")
    by_key = {(r.get("url"), r.get("quote_sha256")): r for r in body.get("receipts") or []}
    if set(by_key) != {(r.url, r.quote_sha256) for r in v.receipts}:
        problems.append(f"{where}: re-verification does not cover exactly the signed quotes")
    checks = {c.get("url"): c for c in body.get("registry_checks") or []}
    if set(checks) != {c.get("url") for c in v.registry_checks}:
        problems.append(f"{where}: re-verification does not cover every registry record the finding relies on")
    if body.get("corrigenda_through") is None:
        problems.append(f"{where}: re-verification did not sweep corrigenda")
    attested = _parse_utc(body.get("attested_at"))
    if attested is None or not (now - FRESH_WINDOW <= attested <= now + CLOCK_SKEW):
        problems.append(f"{where}: re-verified at {body.get('attested_at')}, not within 24 h before export (G2)")
    if problems:
        return Effective(v, att, problems)
    receipts = [r.model_copy(update={"fetched_at": by_key[(r.url, r.quote_sha256)]["fetched_at"]}) for r in v.receipts]
    registry_checks = [{**c, "fetched_at": checks[c.get("url")]["fetched_at"]} for c in v.registry_checks]
    stamp = madrid_now(attested)
    effective = v.model_copy(update={"verified_at": stamp.isoformat(timespec="seconds"),
                                     "verified_date": stamp.strftime("%Y%m%d"), "receipts": receipts,
                                     "registry_checks": registry_checks})
    return Effective(effective, att, [])


__all__ = ["Effective", "ItemResult", "ReverifyError", "ReverifyReport", "SCHEMA_SQL", "effective_verification",
           "ensure_schema", "latest_attestation", "reverify_run", "signed_items"]
