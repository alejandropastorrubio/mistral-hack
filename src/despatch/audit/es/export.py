"""Static microsite export for the Revisión de la Ley de España (§5.4, §6, §8; gates G1, G2, G4, G5, G9, G10).

The SQLite database of §3.1 is the only input. The run's ``snapshot`` row, its ``stage_event`` ledger and the
``finding.finding_json`` records (``models.FindingRecord``) are authoritative: every number on the site comes
from ``ledger.funnel`` and nothing is typed by hand. The export never calls BOE, AEAT or a model, never writes
the database (it is opened read-only) and never deploys anything.

Entry points
------------
CLI integration (``__main__.py``)::

    from despatch.audit.es import export
    sub = subparsers.add_parser("export", help=export.HELP)
    export.add_arguments(sub)
    ...
    return export.run_from_args(args)

``python -m despatch.audit.es.export --help`` runs the same parser standalone.

Programmatic::

    export_site(db, out_dir, *, run_id=None, mode="live", release=False, now=None, budget_override=False)
        -> ExportResult                 # raises ExportError and leaves out_dir untouched on any failure
    export_for_pipeline(conn, cfg)      # pipeline.Backend helper for the "export" stage (RunConfig)
    write_review_csv(db, run_id, path)  # §3.8: the lawyer's CSV, via ledger.review_rows (import is ledger's)

Modes (data provenance; never mixed, mirroring ``pipeline.RunConfig``)
---------------------------------------------------------------------
- ``fixture``: a demonstration over recorded or simulated data. Every page carries a banner and a watermark,
  every card a "Ficticio" tag, every JSON file ``"fixture": true``, robots are told not to index. It needs
  fixture evidence (run ID ``fixture-…``, ``pipeline_meta.mode = 'fixture'``, a simulated model or reviewer,
  or a fixture database path) and refuses a database without any.
- ``live``: real data. It refuses *any* fixture evidence, so recorded or simulated evidence can never produce
  a live export. Without ``release=True`` it is a draft (banner, ``noindex``). ``release=True`` additionally
  requires the legal placeholders of ``copy.es.json`` to be filled (§6.4, G8 is still a human sign-off).

What is published (G4)
----------------------
Only items whose effective stage 7 outcome is ``confirmed`` (``ledger.item_states``), and for each one only the
run's own stage 7 ``finding_record`` written by ``ledger.import_review_csv`` for that item and attempt, while it
still hashes to the ``finding_digest`` the lawyer signed (title, severity, explanation, quotes, receipts and
annotations: nothing edited after review is published). The §3.1 ``finding`` row, keyed by the stable
finding_id and overwritten by later runs, is never read for publication. All of this only when
``ledger.check_invariants(complete=True, full_review=True)`` is empty (G1), ``ledger.precision_gate`` passes
(≥ 95 %, every S1 confirmed, every review bound) and the run really finished (``completion_problems``: the
pipeline's recorded stages are all done; a release requires that record; a snapshot-only database is refused),
so an empty site always means "checked, nothing survived".

Receipts (G2, G10), checked for every published quote
----------------------------------------------------
- the quote text is verbatim-safe: no ``[...]``, at least ``MIN_QUOTE_CHARS``, at most ``MAX_QUOTE_CHARS``;
- a ``QuoteReceipt`` with the same ``url`` and ``quote_sha256 == sha256(quote.text)`` exists, so the receipt
  is bound to the current quote text; it names the same block and ``seq`` and the same ``deep_link``;
- ``deep_link_ok`` is true (anchor plus normalised quote inside the anchor's ``<div>``, §3.6.4) and the
  receipt was fetched within 24 h before the export clock;
- ``verification.receipt_digest`` recomputes from the current quotes and receipts (``models.receipt_digest``);
- links are guarded: https, allowlisted host only (``config.check_url_allowed``), the BOE deep link has the
  exact ``act.php?id=…&p=AAAAMMDD&tn=1#id_bloque`` shape for the quote's own norm and block, and the block
  exists in ``bloque`` and has not expired on the export date (R7);
- at least one receipt is ``defective`` (a quote from the text the finding says is defective).

Output (atomic and clean)
-------------------------
The site is built in a temporary sibling directory, validated (attribution on every page and card, every
relative link resolves, every external link allowlisted, §5.4.2 size budgets), and only then swapped into
place. A failed export leaves the previous output byte-for-byte intact. The output directory must be new or
a previous export (it holds ``MANIFEST``); anything else is refused rather than deleted. The default output is
``site/es-ley/data/`` (git-ignored, §6.1); deploy that directory as the static site root.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import string
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote as urlquote
from urllib.parse import urlsplit

from . import config, ledger, models, reverify
from .models import CATEGORIES, SEVERITY_RANK, FindingRecord, Quote, quote_sha256, receipt_digest

ROOT = Path(__file__).resolve().parents[4]
SITE_SRC = ROOT / "site" / "es-ley"
DEFAULT_OUT = SITE_SRC / "data"
WEB_DIR = ROOT / "web"

HELP = "build the static microsite (site/es-ley/data/) from the audit database"

# §2.5: exact wordings. copy.es.json must carry them verbatim; the export refuses anything else.
ATTR_QUOTE = "Fuente de los datos: Agencia Estatal Boletín Oficial del Estado"
ATTR_DERIVED = "Basado en datos de la Agencia Estatal Boletín Oficial del Estado"
BOE_HOME = "https://www.boe.es"

# §5.4.2 (G9).
BUDGETS = {
    "data/findings.json": 1_500_000,
    "data/funnel.json": 20_000,
    "data/negativos.json": 200_000,
}
FINDING_JSON_BUDGET = 50_000
SITE_BUDGET = 20_000_000

FRESH_WINDOW = timedelta(hours=24)        # G2: text fetched in the 24 h before export
CLOCK_SKEW = timedelta(minutes=5)
MIN_PRECISION = 0.95                      # G4
BUDGET_HARD_FACTOR = 1.5                  # §5.2 / §9.3: never above 1.5× AUDIT_BUDGET_USD
MODES = ("fixture", "live")
MANIFEST = "MANIFEST.json"

BRAND = {"id": "arco", "name": "Arco", "logo": "brand/arco-logo.svg", "icon": "brand/arco-icon.svg"}
BRAND_ASSETS = ("brand/arco-logo.svg", "brand/arco-icon.svg")

FIXTURE_RUN_PREFIX = "fixture-"
SIMULATED_MODEL_PREFIX = "fixture-sim/"
SIMULATED_REVIEWER = "SIMULADO"

FINDING_ID_RE = re.compile(r"^ES-[A-Z]+-\d{4}$")
BOE_ID_RE = re.compile(r"^BOE-[A-Z]-\d{4}-\d{1,6}$")
BOE_DEEP_LINK_RE = re.compile(
    r"^https://www\.boe\.es/buscar/act\.php\?id=(?P<id>BOE-[A-Z]-\d{4}-\d{1,6})&p=(?P<p>\d{8})&tn=1#(?P<bloque>[A-Za-z0-9_-]+)$")
PENDING_RE = re.compile(r"\[PENDIENTE[^\]]*\]")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
ELLIPSIS = "[...]"   # guard_verdict's only ellipsis rule; other spellings verbatim in the source are text
REASON_CODE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
LANE_ORDER = ("statute", "detector", "bill")
STAGE_COUNT_KEYS = ("in", "survived", "possibly_fixed", "discarded", "confirmed", "rejected")

# §4.5 publication bars, evaluated on confirmed findings only.
DEEP_DIVES = (
    ("remisiones", ("REF-NULL", "REF-DER", "REF-STALE"), 8, 3),
    ("mandatos", ("MAND-OVERDUE",), 10, 0),
    ("hacienda", ("GUIA-",), 3, 0),
)
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic")

try:
    from zoneinfo import ZoneInfo
    MADRID = ZoneInfo("Europe/Madrid")
except Exception:  # pragma: no cover - tzdata missing; Spain is UTC+1 in winter
    MADRID = timezone(timedelta(hours=1))


class ExportError(RuntimeError):
    """The site cannot be exported. ``problems`` lists every reason; the previous output is untouched."""

    def __init__(self, message: str, problems: list[str] | None = None):
        self.problems = list(problems or [])
        detail = "".join(f"\n  - {p}" for p in self.problems[:50])
        more = f"\n  … and {len(self.problems) - 50} more" if len(self.problems) > 50 else ""
        super().__init__(message + detail + more)


@dataclass
class ExportResult:
    out_dir: Path
    run_id: str
    mode: str
    release: bool
    published: list[str]
    files: int
    bytes: int
    funnel: dict = field(repr=False)


# ---------------------------------------------------------------------------------------------------- helpers


class Markup(str):
    """Already-escaped HTML."""


def esc(value) -> str:
    if isinstance(value, Markup):
        return value
    return html.escape("" if value is None else str(value), quote=True)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else None


def fmt_day(ts: datetime) -> str:
    local = ts.astimezone(MADRID)
    return f"{local.day} {MONTHS[local.month - 1]} {local.year}"


def fmt_ymd(value: str | None) -> str:
    if value and len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return value or ""


def _pct(value: float) -> str:
    return f"{value * 100:.1f} %".replace(".", ",")


def _dump(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------------------------------------- copy


def load_copy(path: Path | None = None) -> dict:
    path = Path(path) if path else SITE_SRC / "copy.es.json"
    copy = json.loads(path.read_text(encoding="utf-8"))
    attr = copy.get("atribucion", {})
    problems = []
    if attr.get("cita_literal") != ATTR_QUOTE:
        problems.append(f"copy.atribucion.cita_literal must be exactly {ATTR_QUOTE!r}")
    if attr.get("datos_derivados") != ATTR_DERIVED:
        problems.append(f"copy.atribucion.datos_derivados must be exactly {ATTR_DERIVED!r}")
    if attr.get("enlace") != BOE_HOME:
        problems.append(f"copy.atribucion.enlace must be {BOE_HOME!r}")
    missing = [c for c in CATEGORIES if c not in copy.get("categorias", {})]
    if missing:
        problems.append(f"copy.categorias lacks {missing}")
    if problems:
        raise ExportError("copy.es.json is not publishable", problems)
    return copy


def legal_placeholders(copy: dict) -> list[str]:
    """Every [PENDIENTE: …] left in the legal fields (§6.4 / §9.2.9). A release export refuses any."""
    out = []
    for key, value in sorted((copy.get("legal") or {}).items()):
        if isinstance(value, str) and PENDING_RE.search(value):
            out.append(f"legal.{key}: {value}")
    endpoint = (copy.get("legal") or {}).get("endpoint_formularios", "")
    if endpoint:
        try:
            config.check_url_allowed(endpoint, frozenset({(urlsplit(endpoint).hostname or "").lower()}))
        except config.HostNotAllowedError as exc:
            out.append(f"legal.endpoint_formularios: {exc}")
    return out


# ---------------------------------------------------------------------------------------------------- brand


def check_brand(web_dir: Path = WEB_DIR) -> None:
    """The static markup pre-renders Arco; web/brand.js must default to the same brand or the two disagree."""
    js = (web_dir / "brand.js").read_text(encoding="utf-8")
    lever = re.search(r"const\s+BRAND_LEVER\s*=\s*(\d+)\s*;", js)
    ids = re.findall(r'\{\s*id:\s*"([a-z]+)"', js)
    if not lever or int(lever.group(1)) >= len(ids) or ids[int(lever.group(1))] != BRAND["id"]:
        raise ExportError("web/brand.js does not default to Arco (BRAND_LEVER); the microsite pre-renders Arco")
    for asset in BRAND_ASSETS:
        if not (web_dir / asset).is_file():
            raise ExportError(f"brand asset missing: web/{asset}")


# ---------------------------------------------------------------------------------------------------- loading


def _open_ro(db: Path) -> sqlite3.Connection:
    path = Path(db)
    if not path.is_file():
        raise ExportError(f"audit database not found: {path}")
    conn = sqlite3.connect(f"file:{urlquote(str(path.resolve()))}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = 1")
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?", (name,)).fetchone() is not None


def resolve_run(conn: sqlite3.Connection, run_id: str | None) -> tuple[str, dict]:
    if run_id is None:
        row = conn.execute("SELECT run_id FROM snapshot ORDER BY started_at DESC, run_id DESC LIMIT 1").fetchone()
        if row is None:
            raise ExportError("no run in the snapshot table; nothing to export")
        run_id = row[0]
    row = conn.execute("SELECT run_id, started_at, corpus_count, list_sha256, flagship_blocks, flagship_expired_blocks "
                       "FROM snapshot WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise ExportError(f"run {run_id!r} has no snapshot row (§3.1)")
    keys = ("run_id", "started_at", "corpus_count", "list_sha256", "flagship_blocks", "flagship_expired_blocks")
    return run_id, dict(zip(keys, row))


def fixture_evidence(conn: sqlite3.Connection, run_id: str, db_path: Path | None) -> list[str]:
    """Every sign that this run holds recorded or simulated data (pipeline.py labels them all)."""
    out = []
    if run_id.startswith(FIXTURE_RUN_PREFIX) or run_id.startswith("fixture"):
        out.append(f"run ID {run_id!r}")
    if _table_exists(conn, "pipeline_meta"):
        row = conn.execute("SELECT value FROM pipeline_meta WHERE key = 'mode'").fetchone()
        if row and row[0] != "live":
            out.append(f"pipeline_meta.mode = {row[0]!r}")
    if _table_exists(conn, "pipeline_stage"):
        row = conn.execute("SELECT mode FROM pipeline_stage WHERE run_id = ? AND mode != 'live' LIMIT 1", (run_id,)).fetchone()
        if row:
            out.append(f"pipeline_stage.mode = {row[0]!r}")
    row = conn.execute("SELECT model FROM stage_event WHERE run_id = ? AND model LIKE ? LIMIT 1",
                       (run_id, SIMULATED_MODEL_PREFIX + "%")).fetchone()
    if row:
        out.append(f"simulated model {row[0]!r}")
    row = conn.execute("SELECT 1 FROM stage_event WHERE run_id = ? AND reviewer = ? LIMIT 1",
                       (run_id, SIMULATED_REVIEWER)).fetchone()
    if row:
        out.append(f"simulated reviewer {SIMULATED_REVIEWER!r}")
    if db_path is not None:
        parts = {p.lower() for p in Path(db_path).resolve().parts}
        if parts & {"fixture", "fixtures"}:
            out.append(f"database under a fixture directory: {db_path}")
    return out


@dataclass
class Published:
    record: FindingRecord
    lane: str
    status: str
    norma: dict | None
    bloque: dict | None
    verification: object = None          # effective Verification: the signed one, or its fresh re-verification
    reverified: bool = False


def _norm_info(conn: sqlite3.Connection, identificador: str) -> dict | None:
    row = conn.execute("SELECT identificador, titulo, rango_texto, ambito_texto, departamento_texto "
                       "FROM norma WHERE identificador = ?", (identificador,)).fetchone()
    if row is None:
        return None
    return dict(zip(("identificador", "titulo", "rango", "ambito", "departamento"), row))


def _block_info(conn: sqlite3.Connection, identificador: str, id_bloque: str) -> dict | None:
    row = conn.execute("SELECT id_bloque, titulo, fecha_caducidad FROM bloque WHERE identificador = ? AND id_bloque = ?",
                       (identificador, id_bloque)).fetchone()
    if row is None:
        return None
    return {"id_bloque": row[0], "titulo": (row[1] or "").strip(), "fecha_caducidad": row[2]}


def _within(ts: datetime | None, now: datetime) -> bool:
    return ts is not None and now - FRESH_WINDOW <= ts <= now + CLOCK_SKEW


# Registry evidence (packages.py ``kind="boe_registry"``): what the BOE registry says of a norm (its /metadatos or
# /analisis record), not the norm's wording. The quote's url is the internal locator (the record plus, for
# /analisis, an entry or section fragment); the public link is the fragment-free record URL (a JSON resource).
# Loose detection (so a malformed registry locator is refused as registry evidence, never checked as a block).
REGISTRY_LOCATOR_RE = re.compile(r"/legislacion-consolidada/id/[^/#]+/(?:metadatos|analisis)(?:#|$)")
REGISTRY_URL_RE = re.compile(
    r"^https://www\.boe\.es/datosabiertos/api/legislacion-consolidada/id/(?P<id>BOE-[A-Z]-\d{4}-\d{1,6})"
    r"/(?P<endpoint>metadatos|analisis)(?:#(?P<selector>[^#\s]+))?$")
REGISTRY_SELECTOR_RE = re.compile(r"^(?:anteriores|posteriores|(?:anterior|posterior):BOE-[A-Z]-\d{4}-\d{1,6}:\w{1,8}:\d{1,4})$")
REGISTRY_LABEL = "Dato del registro oficial del BOE (metadatos o análisis), no es una cita del texto de la norma"
REGISTRY_LINK = "Registro oficial del BOE ↗"
# A quoted text superseded after the audit date (Stage 5 ``superseded_since_audit``); copy.es.json may override
# these under ``tarjeta.verificado_historico`` / ``sustituido_desde`` / ``sin_texto_vigente``.
VERIFIED_HISTORIC = "Verificado el {fecha} contra el texto en vigor en la fecha de la auditoría ({fecha_auditoria})"
SUPERSEDED_NOTE = "Este texto ya no es el vigente: una nueva redacción está en vigor desde el {fecha}."
SUPERSEDED_EXPIRED_NOTE = "Este texto ya no es el vigente: el precepto ha perdido su vigencia."


def registry_parts(url: str) -> dict | None:
    """``{record_url, identificador, endpoint, selector}`` for a registry locator, or None. Strict: the official
    consolidated-legislation API on www.boe.es, a valid BOE ID, /metadatos without a fragment, /analisis with
    no fragment or a well-formed entry/section selector. When ``models.registry_url_parts`` exists, it must agree."""
    m = REGISTRY_URL_RE.match(url or "")
    if not m:
        return None
    selector = m.group("selector")
    if selector and (m.group("endpoint") == "metadatos" or not REGISTRY_SELECTOR_RE.match(selector)):
        return None
    parts = {"record_url": url.split("#", 1)[0], "identificador": m.group("id"), "endpoint": m.group("endpoint"),
             "selector": selector}
    helper = getattr(models, "registry_url_parts", None)
    if helper is not None:
        try:
            theirs = helper(url)
        except (ValueError, TypeError, KeyError):
            return None
        if isinstance(theirs, dict):
            record_url = theirs.get("record_url")
        elif isinstance(theirs, (tuple, list)):
            record_url = theirs[0] if theirs else None
        else:
            record_url = getattr(theirs, "record_url", None)
        if record_url != parts["record_url"]:
            return None
    return parts


def _entry_value(entry, *keys):
    for key in keys:
        value = entry.get(key) if isinstance(entry, dict) else getattr(entry, key, None)
        if value is not None:
            return value
    return None


def check_registry_quote(quote: Quote, r, registry_checks, now: datetime, where: str) -> list[str]:
    """G2/G10 for registry evidence: the receipt is a live registry receipt for this exact locator, both links are
    the fragment-free record URL, the norm is the one the locator names, and the record was re-checked live (its
    claims held) within 24 h. No block, no act.php: a registry record has neither."""
    problems = []
    parts = registry_parts(quote.url)
    if parts is None:
        return [f"{where}: registry evidence with a malformed locator {quote.url!r}"]
    record_url = parts["record_url"]
    if quote.deep_link != record_url:
        problems.append(f"{where}: registry deep link must be the record URL {record_url}, not {quote.deep_link!r}")
    if r.deep_link != record_url:
        problems.append(f"{where}: the registry receipt links {r.deep_link!r}, not the record URL")
    if r.source_kind != "boe_registry" or r.deep_link_rule != "registry":
        problems.append(f"{where}: registry evidence verified as {r.source_kind}/{r.deep_link_rule}, "
                        "not boe_registry/registry")
    if r.deep_link_ok is False:
        problems.append(f"{where}: registry record link failed verification")
    ids = {parts["identificador"], quote.identificador, r.identificador}
    if None in ids or len(ids) != 1 or not BOE_ID_RE.match(parts["identificador"]):
        problems.append(f"{where}: registry evidence names {sorted(i or '?' for i in ids)}, not one valid BOE ID")
    if quote.id_bloque or r.id_bloque:
        problems.append(f"{where}: registry evidence carries a block ID; a registry record has none")
    checks = [c for c in (registry_checks or []) if _entry_value(c, "record_url", "url") == record_url]
    if not checks:
        problems.append(f"{where}: no live re-check of {record_url} recorded (registry claims not re-verified)")
    for c in checks:
        failed = _entry_value(c, "failed", "failed_claims", "problems")
        if _entry_value(c, "ok") is False or failed:
            problems.append(f"{where}: live re-check of {record_url} failed: {failed or 'not ok'}")
        stamp = _entry_value(c, "fetched_at", "checked_at")
        if stamp is not None and not _within(_parse_ts(stamp), now):
            problems.append(f"{where}: registry record re-checked at {stamp}, not within 24 h before export (G2)")
        sha = _entry_value(c, "source_sha256", "live_sha256")
        if sha and r.source_sha256 and sha != r.source_sha256:
            problems.append(f"{where}: the receipt and the live re-check saw different registry records")
    return problems


def quote_kind(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host == "www.boe.es":
        return "boe"
    if host == "sede.agenciatributaria.gob.es":
        return "aeat"
    return "other"


def check_quote(quote: Quote, receipts: list, now: datetime, conn: sqlite3.Connection, where: str,
                registry_checks=None) -> tuple[list[str], object]:
    """G2 + G10 for one published quote. Returns (problems, matching receipt or None). Registry evidence (a
    ``boe_registry`` receipt or a registry locator) is checked by ``check_registry_quote`` instead of the
    act.php/block rules."""
    from despatch.factcheck.worker import MAX_QUOTE_CHARS, _quote_long_enough

    problems = []
    text = quote.text or ""
    if ELLIPSIS in text:
        problems.append(f"{where}: quote contains an ellipsis ([...])")
    if not _quote_long_enough(text):
        problems.append(f"{where}: quote is too short")
    if len(text) > MAX_QUOTE_CHARS:
        problems.append(f"{where}: quote is longer than {MAX_QUOTE_CHARS} characters")
    for label, url in (("url", quote.url), ("deep_link", quote.deep_link)):
        try:
            config.check_url_allowed(url, config.MVP_ALLOWED_HOSTS)
        except config.HostNotAllowedError as exc:
            problems.append(f"{where}: {label} not allowed: {exc}")
    digest = quote_sha256(text)
    matches = [r for r in receipts if r.url == quote.url and r.quote_sha256 == digest]
    if REGISTRY_LOCATOR_RE.search(quote.url or "") or any(r.source_kind == "boe_registry" for r in matches):
        if not matches:
            problems.append(f"{where}: no Stage 5 receipt for this exact quote text and URL")
            return problems, None
        r = matches[0]
        problems.extend(check_registry_quote(quote, r, registry_checks, now, where))
        if not _within(_parse_ts(r.fetched_at), now):
            problems.append(f"{where}: quote fetched at {r.fetched_at or 'unknown'}, not within 24 h before export (G2)")
        return problems, r
    kind = quote_kind(quote.deep_link)
    if kind == "boe":
        m = BOE_DEEP_LINK_RE.match(quote.deep_link)
        if not m:
            problems.append(f"{where}: BOE deep link is not act.php?id=…&p=AAAAMMDD&tn=1#bloque: {quote.deep_link}")
        elif m.group("id") != quote.identificador or m.group("bloque") != quote.id_bloque:
            problems.append(f"{where}: deep link points at {m.group('id')}#{m.group('bloque')}, "
                            f"not the quoted {quote.identificador}#{quote.id_bloque}")
        if quote.seq is None or not quote.fecha_vigencia:
            problems.append(f"{where}: BOE quote lacks seq or fecha_vigencia (never quote a never-in-force version)")
        if quote.identificador and quote.id_bloque:
            block = _block_info(conn, quote.identificador, quote.id_bloque)
            today = now.astimezone(MADRID).strftime("%Y%m%d")
            if block is None:
                problems.append(f"{where}: block {quote.identificador}#{quote.id_bloque} is not in /texto/indice (bloque)")
            elif block["fecha_caducidad"] and block["fecha_caducidad"] <= today:
                problems.append(f"{where}: block {quote.id_bloque} expired on {block['fecha_caducidad']} (R7); never linked")
    elif kind == "aeat":
        parts, base = urlsplit(quote.deep_link), urlsplit(quote.url)
        if not parts.fragment or (parts.netloc, parts.path) != (base.netloc, base.path):
            problems.append(f"{where}: AEAT deep link must be the ingested manual page plus its section anchor")
    else:
        problems.append(f"{where}: no published source for host {urlsplit(quote.deep_link).hostname!r}")

    if not matches:
        problems.append(f"{where}: no Stage 5 receipt for this exact quote text and URL")
        return problems, None
    r = matches[0]
    if r.deep_link != quote.deep_link:
        problems.append(f"{where}: the receipt verified {r.deep_link!r}, not the published link")
    if r.deep_link_ok is not True or r.deep_link_rule == "none":
        problems.append(f"{where}: deep link not verified live (anchor and quote inside its <div>, G10)")
    if not _within(_parse_ts(r.fetched_at), now):
        problems.append(f"{where}: quote fetched at {r.fetched_at or 'unknown'}, not within 24 h before export (G2)")
    if kind == "boe":
        if r.source_kind != "boe_block":
            problems.append(f"{where}: BOE quote verified against {r.source_kind}, not the block XML")
        if (r.identificador, r.id_bloque, r.seq) != (quote.identificador, quote.id_bloque, quote.seq):
            problems.append(f"{where}: receipt names another block or version than the quote")
    return problems, r


# Negative Findings wording for a detector and norm whose flags did not all proceed (copy.es.json may override it
# under ``negativos.cobertura_no_examinada_*``). Never phrased as "no defects".
NOT_EXAMINED_TITLE = "Comprobado, pero con señales que no llegaron a examinarse"
NOT_EXAMINED_NOTE = ("El detector se ejecutó y emitió señales que no se examinaron a fondo (límite de triaje, sin cita "
                     "verificable, duplicado, ya corregido o pendiente). No afirmamos que estas normas estén libres de "
                     "defectos.")
NOT_EXAMINED_ITEM = ("El detector {detector} emitió señales en {norma} (comprobado el {fecha}) que no llegaron a "
                     "examinarse: {motivos}.")

# What has to be done before anything (even an empty site) is exported: pipeline.STAGES up to the review.
PIPELINE_STAGES_BEFORE_EXPORT = ("ingest", "detect", "read", "sceptic", "verify", "final", "review")


def completion_problems(conn: sqlite3.Connection, run_id: str, *, release: bool) -> list[str]:
    """An empty site must mean "checked, nothing survived", never "never ran". So:

    - where ``pipeline.py`` recorded its stages for this run, every stage up to the review must be ``done``
      (``running``, ``incomplete``, ``waiting`` or ``failed`` refuses the export);
    - a release needs that recorded completion (a database built by other means can only make a draft);
    - without it, the ledger must show that detection ran for this run: Stage 2 triage rows, or ``coverage`` rows
      (what the detectors checked). A snapshot-only database is refused.
    Stage 3–7 closure itself is G1 (``ledger.check_invariants(complete=True, full_review=True)``)."""
    problems: list[str] = []
    state: dict[str, str] = {}
    if _table_exists(conn, "pipeline_stage"):
        state = {stage: status for stage, status in
                 conn.execute("SELECT stage, status FROM pipeline_stage WHERE run_id = ?", (run_id,)).fetchall()}
    if state:
        for stage in PIPELINE_STAGES_BEFORE_EXPORT:
            status = state.get(stage)
            if status != "done":
                problems.append(f"completion: pipeline stage {stage!r} is {status or 'not started'} for run "
                                f"{run_id!r}; finish the run before exporting")
    elif release:
        problems.append(f"completion: run {run_id!r} has no recorded pipeline stages; a release needs the "
                        "pipeline's own record that every stage up to the review is done")
    triaged = conn.execute("SELECT 1 FROM stage_event WHERE run_id = ? AND stage = 2 LIMIT 1", (run_id,)).fetchone()
    covered = _table_exists(conn, "coverage") and conn.execute(
        "SELECT 1 FROM coverage WHERE run_id = ? LIMIT 1", (run_id,)).fetchone() is not None
    if not (triaged or covered or state.get("detect") == "done"):
        problems.append(f"completion: run {run_id!r} has a snapshot but no detection (no Stage 2 triage, no coverage); "
                        "an empty site would claim checks that never ran")
    return problems


def _main_db_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def request_log_problems(conn: sqlite3.Connection, run_id: str, db_path: Path | None, *, release: bool) -> list[str]:
    """G7 for a live export, before anything is swapped in: the run's own request log
    (``live_source.run_log_path`` beside its database) must show only https requests to allowlisted hosts, all of
    this run. A broken log refuses any live export; a release also needs the log to exist and record requests (a
    live run always fetches), while a draft of a database built without the pipeline may have none."""
    from .live_source import G7Violation, check_request_log, run_log_path
    path = Path(db_path) if db_path is not None else _main_db_path(conn)
    if path is None:
        return ["G7: the run's database file is unknown, so its request log cannot be checked"] if release else []
    log = run_log_path(path, run_id)
    if not log.exists():
        return [f"G7: no request log {log} for run {run_id!r}; a release needs the run's own request evidence"] \
            if release else []
    try:
        summary = check_request_log(log, run_id=run_id, hosts=config.allowed_hosts("mvp"))
    except G7Violation as exc:
        return [f"G7: {exc}"]
    if release and not summary["requests"]:
        return [f"G7: request log {log} records no request for run {run_id!r}"]
    return []


def load_published(conn: sqlite3.Connection, run_id: str, now: datetime, *, min_precision: float) -> tuple[list[Published], list[str]]:
    problems = [f"G1 {p}" for p in ledger.check_invariants(conn, run_id, complete=True, full_review=True)]
    if problems:
        return [], problems
    gate = ledger.precision_gate(conn, run_id, threshold=min_precision)
    if gate["reviewed"] and not gate["passed"]:
        problems.append(f"G4 precision {gate['precision']} below {min_precision}, S1 not confirmed "
                        f"{gate['s1_not_confirmed']} or review not bound to the signed records {gate['unbound'][:3]}")
    states = ledger.item_states(conn, run_id)
    out: list[Published] = []
    for (lane, item_id), state in sorted(states.items()):
        st7 = state.stages.get(7)
        if st7 is None or st7.status != "confirmed":
            continue
        # Only the record the lawyer signed for this run, item and attempt is published, never the latest
        # ``finding`` row (keyed by the stable finding_id, which a later run overwrites).
        stored = ledger.reviewed_record(conn, run_id, lane, item_id, st7.attempt)
        where = f"{item_id}"
        if stored is None:
            problems.append(f"{where}: confirmed at stage 7 but no signed stage 7 record for attempt {st7.attempt} "
                            "(not the stage 7 confirmed record)")
            continue
        binding = ledger.review_binding_problems(conn, run_id, lane, item_id, st7.attempt, "confirmed")
        if binding:
            problems.extend(f"G4 {p}" for p in binding)
        record = stored.record
        f = record.finding
        where = f"{f.finding_id} ({item_id})"
        if not FINDING_ID_RE.match(f.finding_id):
            problems.append(f"{where}: finding_id is not ES-<FAMILY>-<NNNN>")
            continue
        if f.lane != lane:
            problems.append(f"{where}: finding lane {f.lane} differs from ledger lane {lane}")
        if not f.is_defect or record.duplicate_of:
            problems.append(f"{where}: not a defect or collapsed into {record.duplicate_of}")
        v = record.verification
        if v is None:
            problems.append(f"{where}: no Stage 5 verification")
            continue
        # G2 freshness: the signed verification, or the latest re-verification attestation bound to this signed row
        # (reverify.py). Content (quotes, links, receipts, digests) is always the signed record's.
        eff = reverify.effective_verification(conn, stored, now)
        problems.extend(eff.problems)
        fv = eff.verification
        if not _within(_parse_ts(fv.verified_at), now):
            problems.append(f"{where}: verified at {fv.verified_at}, not within 24 h before export (G2); "
                            "run `python -m despatch.audit.es reverify` for unchanged signed evidence")
        if receipt_digest(f.finding_id, f.quotes, v.receipts) != v.receipt_digest:
            problems.append(f"{where}: receipt digest does not match the current quotes and receipts")
        defective = False
        for n, q in enumerate(f.quotes, start=1):
            q_problems, receipt = check_quote(q, fv.receipts, now, conn, f"{where} quote {n}",
                                              registry_checks=getattr(fv, "registry_checks", None))
            problems.extend(q_problems)
            defective = defective or bool(receipt is not None and receipt.defective)
        if not defective:
            problems.append(f"{where}: no verified quote from the defective text")
        boe = next((q for q in f.quotes if q.identificador), None)
        norma = bloque = None
        if boe is not None:
            norma = _norm_info(conn, boe.identificador)
            if norma is None:
                problems.append(f"{where}: norm {boe.identificador} is not in the inventory (norma)")
            bloque = _block_info(conn, boe.identificador, boe.id_bloque) if boe.id_bloque else None
        fixed = record.possibly_fixed or any(s.status == "possibly_fixed" for k, s in state.stages.items() if k in (5, 6))
        status = "en_tramitacion" if record.pending_bill else "posiblemente_corregido" if fixed else "abierto"
        out.append(Published(record=record, lane=lane, status=status, norma=norma, bloque=bloque, verification=fv,
                             reverified=eff.attestation is not None))
    out.sort(key=lambda p: (SEVERITY_RANK[p.record.finding.severity], p.record.finding.finding_id))
    return out, problems


# ---------------------------------------------------------------------------------------------------- data


def superseded_since_audit(record: FindingRecord) -> list[dict]:
    """The quoted BOE texts that were in force on the audit date but are no longer the text in force (Stage 5
    ``corrections`` of kind ``superseded_since_audit``): the card must not present them as current law."""
    v = record.verification
    out = []
    for c in (v.corrections if v else []):
        if c.get("kind") == "superseded_since_audit":
            out.append({k: c.get(k) for k in ("identificador", "id_bloque", "audit_date", "checked_on",
                                              "fecha_vigencia_at_audit", "fecha_vigencia_now", "fecha_caducidad")})
    return out


def public_entry(p: Published, copy: dict, run_id: str, fixture: bool) -> dict:
    f, v = p.record.finding, (p.verification or p.record.verification)
    receipts = {(r.url, r.quote_sha256): r for r in v.receipts}
    quotes = []
    for q in f.quotes:
        r = receipts.get((q.url, quote_sha256(q.text)))
        registry = bool(r and r.source_kind == "boe_registry")
        parts = registry_parts(q.url) if registry else None
        quotes.append({
            # A registry locator's fragment names an entry of the record; it is no public address. The public url
            # is the real, fragment-free record (the same as deep_link), the entry selector is kept apart.
            "text": q.text, "lang": q.lang, "source": "registry" if registry else quote_kind(q.deep_link),
            "evidence": "registry_metadata" if registry else "quotation",
            "url": parts["record_url"] if parts else q.url, "deep_link": q.deep_link,
            "registry_entry": parts["selector"] if parts else None,
            "identificador": q.identificador, "id_bloque": q.id_bloque, "seq": q.seq,
            "fecha_vigencia": q.fecha_vigencia, "fecha_publicacion": q.fecha_publicacion,
            "defective": bool(r and r.defective), "fetched_at": r.fetched_at if r else None,
            "deep_link_rule": r.deep_link_rule if r else None,
        })
    norma = dict(p.norma) if p.norma else None
    if norma is not None and p.bloque:
        norma["bloque"] = {"id_bloque": p.bloque["id_bloque"], "titulo": p.bloque["titulo"]}
    attribution = {"cita_literal": ATTR_QUOTE, "datos_derivados": ATTR_DERIVED, "enlace": BOE_HOME}
    if any(q["source"] == "aeat" for q in quotes):
        attribution["aeat"] = copy["atribucion"]["aeat"]
    return {
        "finding_id": f.finding_id, "run_id": run_id, "fixture": fixture,
        "lane": p.lane, "lane_label": copy["carriles"].get(p.lane, p.lane),
        "detector": f.detector, "category": f.category, "category_label": copy["categorias"][f.category],
        "severity": f.severity, "confidence": f.confidence,
        "title_es": f.title_es, "explanation_es": f.explanation_es,
        "norma": norma, "quotes": quotes, "traps_checked": sorted(set(f.traps_checked)),
        "origin": copy["tarjeta"]["origen_cadena"].format(detector=f.detector),
        "status": p.status, "status_label": copy["estados"][p.status],
        "pending_bill": bool(p.record.pending_bill),
        "verified_at": v.verified_at, "verified_date": v.verified_date, "verified_version": v.verified_version,
        "reverified": p.reverified, "audit_date": p.record.audit_date,
        "superseded_since_audit": superseded_since_audit(p.record),
        "receipt_digest": v.receipt_digest, "attribution": attribution,
    }


def summary_entry(entry: dict) -> dict:
    norma = entry["norma"] or {}
    return {k: entry[k] for k in ("finding_id", "lane", "detector", "category", "category_label", "severity",
                                   "title_es", "status", "verified_at")} | {
        "norma": {"identificador": norma.get("identificador"), "titulo": norma.get("titulo"), "ambito": norma.get("ambito")},
        "deep_link": entry["quotes"][0]["deep_link"], "url": f"hallazgos/{entry['finding_id']}/",
    }


def build_funnel(conn: sqlite3.Connection, run_id: str, snapshot: dict, published: int, copy: dict, *, fixture: bool,
                 generated_at: str, spent_total: float, budget: float, override: bool) -> dict:
    data = ledger.funnel(conn, run_id)
    titles = {str(s["n"]): s["titulo"] for s in copy["etapas"]}
    stages = []
    for stage in ledger.STAGES:
        key = str(stage)
        lanes = {lane: {k: int(c.get(k, 0)) for k in STAGE_COUNT_KEYS}
                 for lane, by in data["lanes"].items() for s, c in by.items() if s == key}
        totals = {k: int(data["totals"].get(key, {}).get(k, 0)) for k in STAGE_COUNT_KEYS}
        stages.append({"stage": stage, "titulo": titles.get(key, key), "totals": totals,
                       "lanes": {lane: lanes[lane] for lane in LANE_ORDER if lane in lanes}})
    review = data["review"]
    if published != review["confirmed"]:
        raise ExportError("G1: published findings differ from stage 7 confirmed",
                          [f"published {published} != confirmed {review['confirmed']}"])
    return {
        "run_id": run_id, "fixture": fixture, "generated_at": generated_at,
        "snapshot": {k: snapshot[k] for k in ("started_at", "corpus_count", "flagship_blocks", "flagship_expired_blocks")},
        "stages": stages, "review": review, "published": published,
        "cost_usd": round(data["cost_usd_total"], 2), "cost_usd_cumulative": round(spent_total, 2),
        "budget_usd": budget, "budget_override": override,
        "models": data["models"], "invariants": "ok", "attribution": ATTR_DERIVED, "attribution_link": BOE_HOME,
    }


def _reason_label(reason: str | None, copy: dict) -> tuple[str, str]:
    key = ledger.reason_key(reason)
    trap = re.match(r"^(T\d{2})\b", key)
    if trap and trap.group(1) in copy["trampas"]:
        return trap.group(1), f"{trap.group(1)} · {copy['trampas'][trap.group(1)]}"
    base = key.split(":", 1)[0]
    if base == "duplicate_of":
        base = "duplicate"
    if base in copy["motivos"]:
        return base, copy["motivos"][base]
    return (base if REASON_CODE_RE.match(base) else "otro"), copy["motivos"]["otro"]


def build_negatives(conn: sqlite3.Connection, run_id: str, published: list[Published], copy: dict, *, fixture: bool) -> dict:
    counts: Counter = Counter()
    labels: dict[str, str] = {}
    rejected = []
    for (lane, item_id), state in sorted(ledger.item_states(conn, run_id).items()):
        for stage, st in state.stages.items():
            if st.status == "discarded" and st.row is not None:
                code, label = _reason_label(st.row.reason, copy)
                counts[(stage, lane, code)] += 1
                labels[code] = label
            elif st.status == "rejected" and st.row is not None:
                stored = ledger.reviewed_record(conn, run_id, lane, item_id, st.attempt)
                record = stored.record if stored else ledger.finding_for_item(conn, run_id, item_id)
                f = record.finding if record else None
                rejected.append({
                    "finding_id": f.finding_id if f else None, "lane": lane,
                    "category": f.category if f else None,
                    "category_label": copy["categorias"].get(f.category) if f else None,
                    "detector": f.detector if f else None,
                    "reason": (st.row.reason or "")[:300], "reviewed_at": st.row.at,
                })
    discards = [{"stage": s, "lane": lane, "reason": code, "reason_label": labels[code], "count": n}
                for (s, lane, code), n in sorted(counts.items(), key=lambda kv: (kv[0][0], LANE_ORDER.index(kv[0][1]), kv[0][2]))]
    coverage = not_examined = None
    if _table_exists(conn, "coverage"):
        rows = [{"detector": d, "identificador": i, "checked_at": c} for d, i, c in conn.execute(
            "SELECT detector, identificador, checked_at FROM coverage WHERE run_id = ? ORDER BY identificador, detector",
            (run_id,)).fetchall()]
        # §3.7.5, conservatively: "nothing found" only where every flag of this run on that detector and norm was
        # refuted on the merits; a pair with flags that did not proceed is listed apart, with its reasons.
        claims = ledger.coverage_claims(conn, run_id, rows, published_stage=7)
        published_pairs = {(p.record.finding.detector, q.identificador) for p in published for q in p.record.finding.quotes}
        coverage, not_examined = [], []
        for row in claims["clean"]:
            if (row["detector"], row["identificador"]) in published_pairs:
                continue
            coverage.append({**row, "titulo": (_norm_info(conn, row["identificador"]) or {}).get("titulo")})
        for row in claims["not_examined"]:
            reasons = [{"reason": code, "reason_label": _reason_label(code, copy)[1], "count": n}
                       for code, n in sorted(row["reasons"].items())]
            not_examined.append({"detector": row["detector"], "identificador": row["identificador"],
                                 "titulo": (_norm_info(conn, row["identificador"]) or {}).get("titulo"),
                                 "checked_at": row["checked_at"], "reasons": reasons})
    return {"run_id": run_id, "fixture": fixture, "discards": discards, "rejected": rejected, "coverage": coverage,
            "coverage_not_examined": not_examined, "attribution": ATTR_DERIVED, "attribution_link": BOE_HOME}


# ---------------------------------------------------------------------------------------------------- rendering


class Renderer:
    def __init__(self, copy: dict, *, mode: str, release: bool, run_id: str, now: datetime, templates: Path):
        self.copy = copy
        self.mode = mode
        self.release = release
        self.run_id = run_id
        self.now = now
        self.fixture = mode == "fixture"
        self.layout = string.Template((templates / "layout.html").read_text(encoding="utf-8"))
        self.card_tpl = string.Template((templates / "card.html").read_text(encoding="utf-8"))
        self.legal = copy.get("legal") or {}
        endpoint = self.legal.get("endpoint_formularios") or ""
        self.form_endpoint = endpoint if endpoint and not PENDING_RE.search(endpoint) else ""

    # -- text

    def brand_span(self) -> Markup:
        return Markup(f'<span data-brand-name>{esc(BRAND["name"])}</span>')

    def rich(self, text: str, **values) -> Markup:
        """Escapes ``text`` and fills ``{name}`` slots; ``{marca}`` becomes the brand element; pending legal
        values are highlighted so a draft shows what is missing."""
        def fill(m: re.Match) -> str:
            key = m.group(1)
            if key == "marca":
                return self.brand_span()
            if key in values:
                return self._value(values[key])
            if key in self.legal:
                return self._value(self.legal[key])
            return m.group(0)
        return Markup(re.sub(r"\{(\w+)\}", fill, esc(text)))

    @staticmethod
    def _value(value) -> str:
        if isinstance(value, Markup):
            return value
        text = "" if value is None else str(value)
        if PENDING_RE.search(text):
            return f'<span class="pending">{esc(text)}</span>'
        return esc(text)

    def email(self, key: str) -> str | None:
        value = self.legal.get(key, "")
        return value if isinstance(value, str) and EMAIL_RE.match(value) else None

    # -- layout

    def page(self, rel: str, title: str, main: str, *, description: str | None = None) -> str:
        depth = rel.count("/")
        base = "/" if rel == "404.html" else ("../" * depth or "./")
        self_href = "./" if rel == "index.html" else rel[: -len("index.html")] if rel.endswith("index.html") else rel
        current = "" if rel == "index.html" else rel.split("/", 1)[0] + "/"
        nav = "\n".join(
            f'    <a href="{esc(item["ruta"] or "./")}"' + (' aria-current="page"' if item["ruta"] == current else "")
            + f'>{esc(item["texto"])}</a>' for item in self.copy["nav"])
        banners = []
        if self.fixture:
            banners.append(f'<div class="banner banner-fixture" role="note" data-fixture-banner>{esc(self.copy["banners"]["fixture"])}</div>')
        elif not self.release:
            banners.append(f'<div class="banner banner-draft" role="note" data-draft-banner>{esc(self.copy["banners"]["borrador"])}</div>')
        watermark = (f'<div class="watermark" aria-hidden="true" data-fixture-watermark>{esc(self.copy["banners"]["fixture_marca_agua"])}</div>'
                     if self.fixture else "")
        form_src = f" {_origin(self.form_endpoint)}" if self.form_endpoint else ""
        csp = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'none'; "
               f"base-uri 'self'; form-action 'self'{form_src} mailto:")
        stamp = self.rich(self.copy["metodo"]["edicion"], run=self.run_id, fecha=fmt_day(self.now))
        site = self.copy["sitio"]
        return self.layout.substitute(
            brand_id=esc(BRAND["id"]), mode=esc(self.mode if not self.release else "release"), base=esc(base),
            title=esc(f"{BRAND['name']} · {title}"),
            description=esc(description or site["descripcion"]),
            robots="index, follow" if self.release and not self.fixture else "noindex, nofollow",
            csp=esc(csp), run_id=esc(self.run_id), brand_icon=esc(BRAND["icon"]), brand_logo=esc(BRAND["logo"]),
            body_class="mode-fixture" if self.fixture else ("mode-release" if self.release else "mode-draft"),
            self_href=esc(self_href), banner="\n".join(banners), site_name=esc(site["nombre"]), nav=nav, main=main,
            attr_quote=esc(ATTR_QUOTE), attr_derived=esc(ATTR_DERIVED), boe_home=esc(BOE_HOME),
            boe_home_text=esc(self.copy["atribucion"]["enlace_texto"]), attr_aeat=esc(self.copy["atribucion"]["aeat"]),
            disclaimer=esc(self.copy["aviso_breve"]), no_affiliation=esc(self.copy["sin_afiliacion"]),
            link_legal=esc(self.copy["pie"]["aviso_legal"]), link_privacy=esc(self.copy["pie"]["privacidad"]),
            link_method=esc(self.copy["pie"]["metodo"]), product=self.rich(self.copy["pie"]["producto"]),
            stamp=stamp, watermark=watermark)

    # -- cards

    def card(self, entry: dict, *, heading: str = "h3", detail: bool = False) -> str:
        c = self.copy["tarjeta"]
        norma = entry["norma"]
        if norma:
            parts = [norma.get("titulo") or norma["identificador"]]
            if norma.get("bloque") and norma["bloque"].get("titulo"):
                parts.append(norma["bloque"]["titulo"])
            norm_line = esc(" — ".join(parts))
            scope = norma.get("ambito") or ""
        else:
            norm_line, scope = esc(urlsplit(entry["quotes"][0]["url"]).hostname or ""), ""
        quotes = []
        for q in entry["quotes"]:
            if q["source"] == "registry":
                # Registry metadata is evidence about the norm, never presented as a quotation of its text.
                quotes.append(
                    f'  <figure class="quote quote-registry" data-evidence="registry-metadata">'
                    f'<p class="evidence-label">{esc(c.get("dato_registro", REGISTRY_LABEL))}</p>'
                    f'<pre class="registry-record">{esc(q["text"])}</pre><figcaption><a class="deep-link" '
                    f'href="{esc(q["deep_link"])}" rel="external noopener noreferrer">'
                    f'{esc(c.get("fuente_registro", REGISTRY_LINK))}</a></figcaption></figure>')
                continue
            link_text = c["fuente_oficial"] if q["source"] == "boe" else c["fuente_aeat"]
            lang = ""
            if q["lang"] != "es":
                lang = f'<span class="lang">{self.rich(c["texto_en"], idioma=self.copy["idiomas"].get(q["lang"], q["lang"]))}</span>'
            quotes.append(
                f'  <figure class="quote quote-{esc(q["source"])}"><blockquote lang="{esc(q["lang"])}" cite="{esc(q["deep_link"])}">'
                f'{esc(q["text"])}</blockquote><figcaption>{lang}<a class="deep-link" href="{esc(q["deep_link"])}" '
                f'rel="external noopener noreferrer">{esc(link_text)}</a></figcaption></figure>')
        traps = ", ".join(entry["traps_checked"])
        traps_html = self.rich(c["comprobadas"], trampas=traps) if traps else esc(c["sin_trampas"])
        vv = entry.get("verified_version") or {}
        superseded = entry.get("superseded_since_audit") or []
        if superseded:
            # The quoted text was the law on the audit date, not today: never "verificado contra el texto vigente".
            verified = self.rich(c.get("verificado_historico", VERIFIED_HISTORIC),
                                 fecha_auditoria=fmt_ymd(entry.get("audit_date")),
                                 fecha=fmt_day(_parse_ts(entry["verified_at"])))
        else:
            verified = self.rich(c["verificado"], fecha=fmt_day(_parse_ts(entry["verified_at"])))
        if vv.get("fecha_vigencia"):
            verified = Markup(f'{verified} ({self.rich(c["en_vigor_desde"], fecha=fmt_ymd(vv["fecha_vigencia"]))})')
        notes = [f'  <p class="card-note">{esc(c["en_tramitacion"])}</p>'] if entry["pending_bill"] else []
        for s in superseded:
            note = (self.rich(c.get("sustituido_desde", SUPERSEDED_NOTE), fecha=fmt_ymd(s["fecha_vigencia_now"]))
                    if s.get("fecha_vigencia_now") else esc(c.get("sin_texto_vigente", SUPERSEDED_EXPIRED_NOTE)))
            notes.append(f'  <p class="card-note card-superseded">{note}</p>')
        extra = "\n".join(notes)
        attribution = [f'    <p class="attribution attribution-quote">{esc(ATTR_QUOTE)} · '
                       f'<a href="{esc(BOE_HOME)}" rel="external noopener noreferrer">{esc(self.copy["atribucion"]["enlace_texto"])}</a></p>',
                       f'    <p class="attribution attribution-derived">{esc(ATTR_DERIVED)}</p>']
        if "aeat" in entry["attribution"]:
            attribution.append(f'    <p class="attribution attribution-aeat">{esc(entry["attribution"]["aeat"])}</p>')
        fid = entry["finding_id"]
        actions = []
        fp = self.email("email_falsos_positivos")
        actions.append(self._mailto(fp, f"[FP] {fid}", c["falso_positivo"]))
        rep = self.email("email_replica")
        actions.append(self._mailto(rep, f"[Réplica] {fid}", c["replica"]))
        if norma and BOE_ID_RE.match(norma["identificador"]):
            actions.append(f'<a class="btn" href="./?norma={esc(urlquote(norma["identificador"]))}#seguir">{esc(c["seguir"])}</a>')
        if not detail:
            actions.append(f'<a class="btn" href="hallazgos/{esc(fid)}/">{esc(c["ficha"])}</a>')
        severity = self.copy["gravedad"][entry["severity"]]
        return self.card_tpl.substitute(
            severity_class=esc(entry["severity"].lower()), finding_id=esc(fid), category=esc(entry["category"]),
            severity=esc(entry["severity"]), norma_id=esc(norma["identificador"] if norma else ""), lane=esc(entry["lane"]),
            fixture_tag=f'<span class="tag-fixture">{esc(self.copy["banners"]["fixture_tarjeta"])}</span>' if self.fixture else "",
            detail_href=esc(f"hallazgos/{fid}/"), category_label=esc(entry["category_label"]),
            severity_label=esc(severity["etiqueta"]), scope=esc(scope), norm_line=norm_line, heading=heading,
            title=esc(entry["title_es"]), quotes="\n".join(quotes), label_matters=esc(c["por_que_importa"]),
            explanation=esc(entry["explanation_es"]), label_traps=esc(c["no_falsa_alarma"]), traps=traps_html,
            label_origin=esc(c["origen"]), origin=esc(entry["origin"]), label_status=esc(c["estado"]),
            status=esc(entry["status_label"]), verified=verified, extra=extra, attribution="\n".join(attribution),
            actions=" ".join(actions))

    def _mailto(self, email: str | None, subject: str, label: str) -> str:
        if not email:
            return f'<span class="btn is-pending" title="{esc(self.copy["tarjeta"]["pendiente"])}">{esc(label)}</span>'
        return f'<a class="btn" href="mailto:{esc(email)}?subject={esc(urlquote(subject))}">{esc(label)}</a>'

    # -- pages

    def home(self, entries: list[dict], funnel: dict, negatives: dict) -> str:
        c = self.copy["inicio"]
        stages = {s["stage"]: s["totals"] for s in funnel["stages"]}
        stats = [
            (stages[2]["in"], c["cifra_senales"]), (stages[6]["survived"], c["cifra_supervivientes"]),
            (funnel["published"], c["cifra_publicados"]),
        ]
        if funnel["snapshot"].get("corpus_count"):
            stats.append((funnel["snapshot"]["corpus_count"], c["cifra_corpus"]))
        stat_html = "\n".join(f'<div class="stat"><span class="stat-n" data-stat>{_int(n)}</span>'
                              f'<span class="stat-label">{esc(label)}</span></div>' for n, label in stats)
        snapshot = _parse_ts(funnel["snapshot"].get("started_at"))
        snap = self.rich(c["instantanea"], fecha=fmt_day(snapshot) if snapshot else funnel["snapshot"].get("started_at") or "",
                         run=self.run_id)
        themes = []
        for key, detectors, minimum, min_s12 in DEEP_DIVES:
            hits = [e for e in entries if any(e["detector"] == d or (d.endswith("-") and e["detector"].startswith(d)) for d in detectors)]
            if len(hits) >= minimum and sum(1 for e in hits if e["severity"] in ("S1", "S2")) >= min_s12:
                t = self.copy["temas"][key]
                themes.append(f'<article class="theme"><h3>{esc(t["titulo"])}</h3><p>{esc(t["texto"])}</p>'
                              f'<p><a href="hallazgos/">{_int(len(hits))} →</a></p></article>')
        themes_html = (f'<div class="themes">{"".join(themes)}</div>' if themes else f'<p class="note">{esc(c["temas_vacio"])}</p>')
        recent = entries[:6]
        cards = ("\n".join(self.card(e) for e in recent) if recent else f'<p>{esc(c["sin_hallazgos"])}</p>')
        main = f"""<h1>{esc(c["titulo"])}</h1>
<p class="lede">{esc(c["entradilla"])}</p>
<h2>{esc(c["cifras_titulo"])}</h2>
<div class="stats">
{stat_html}
</div>
{self.funnel_bars(funnel)}
<p class="note">{snap}</p>
<h2>{esc(c["temas_titulo"])}</h2>
{themes_html}
<h2>{esc(c["recientes_titulo"])}</h2>
<div class="cards">
{cards}
</div>
<p><a href="hallazgos/">{esc(c["recientes_todos"])}</a> · <a href="negativos/">{esc(c["negativos_enlace"])}</a></p>
{self.leads()}"""
        return self.page("index.html", self.copy["sitio"]["nombre"], main)

    def funnel_bars(self, funnel: dict) -> str:
        top = max((s["totals"]["in"] for s in funnel["stages"]), default=0) or 1
        rows = []
        for s in funnel["stages"]:
            n = s["totals"]["confirmed"] if s["stage"] == 7 else s["totals"]["survived"]
            width = 0 if n == 0 else max(2, int(round(n / top * 50)) * 2)
            rows.append(f'<li><span>{esc(s["stage"])} · {esc(s["titulo"])}</span><span class="track"><span class="fill w{width}">'
                        f'</span></span><span class="num">{_int(n)}</span></li>')
        note = self.rich(self.copy["inicio"]["embudo_nota"], n=_int(funnel["stages"][0]["totals"]["in"]))
        return (f'<p class="note">{note}</p>\n<ol class="funnel" aria-label="{esc(self.copy["inicio"]["cifras_titulo"])}">\n'
                + "\n".join(rows) + "\n</ol>")

    def leads(self) -> str:
        c = self.copy["leads"]
        if self.form_endpoint:
            body = f"""<form class="lead-form" method="post" action="{esc(self.form_endpoint)}">
<label>{esc(c["email"])} <input type="email" name="email" required autocomplete="email"></label>
<label>{esc(c["organizacion"])} <input type="text" name="organizacion" autocomplete="organization"></label>
<label>{esc(c["norma"])} <input type="text" name="norma" pattern="BOE-[A-Z]-[0-9]{{4}}-[0-9]{{1,6}}"></label>
<label>{esc(c["interes"])} <select name="interes"><option value="seguir">{esc(c["interes_seguir"])}</option>
<option value="auditoria">{esc(c["interes_auditoria"])}</option><option value="directo">{self.rich(c["interes_directo"])}</option></select></label>
<label class="consent"><input type="checkbox" name="consentimiento" value="si" required> <span>{esc(c["consentimiento"])} <a href="privacidad/">{esc(self.copy["pie"]["privacidad"])}</a></span></label>
<button type="submit">{esc(c["enviar"])}</button>
</form>"""
        else:
            email = self.email("email_contacto")
            if email:
                body = (f'<p>{self.rich(c["mailto"], email=Markup(f"<a href=\"mailto:{esc(email)}\">{esc(email)}</a>"))} '
                        f'<a href="privacidad/">{esc(self.copy["pie"]["privacidad"])}</a></p>')
            else:
                body = f'<p class="note">{esc(c["pendiente"])} <a href="privacidad/">{esc(self.copy["pie"]["privacidad"])}</a></p>'
        return f'<section class="leads" id="seguir"><h2>{esc(c["titulo"])}</h2><p>{self.rich(c["texto"])}</p>{body}</section>'

    def findings_index(self, entries: list[dict]) -> str:
        c = self.copy["hallazgos"]
        def options(values: list[tuple[str, str]]) -> str:
            return "".join(f'<option value="{esc(v)}">{esc(label)}</option>' for v, label in values)
        cats = sorted({(e["category"], e["category_label"]) for e in entries}, key=lambda x: CATEGORIES.index(x[0]))
        sevs = sorted({(e["severity"], self.copy["gravedad"][e["severity"]]["etiqueta"]) for e in entries})
        norms = sorted({(e["norma"]["identificador"], e["norma"].get("titulo") or e["norma"]["identificador"])
                        for e in entries if e["norma"]}, key=lambda x: x[1])
        lanes = sorted({(e["lane"], e["lane_label"]) for e in entries}, key=lambda x: LANE_ORDER.index(x[0]))
        all_ = esc(c["filtro_todas"])
        count = self.rich(c["contador"], n=str(len(entries)))
        filters = f"""<form class="filters" role="search" aria-label="Filtrar hallazgos">
<label>{esc(c["filtro_categoria"])} <select name="categoria"><option value="">{all_}</option>{options(cats)}</select></label>
<label>{esc(c["filtro_gravedad"])} <select name="gravedad"><option value="">{all_}</option>{options(sevs)}</select></label>
<label>{esc(c["filtro_norma"])} <select name="norma"><option value="">{all_}</option>{options(norms)}</select></label>
<label>{esc(c["filtro_carril"])} <select name="carril"><option value="">{all_}</option>{options(lanes)}</select></label>
<button type="reset">{esc(c["filtro_limpiar"])}</button>
<output class="filter-count" data-filter-count data-template="{esc(c["contador"])}">{count}</output>
</form>"""
        cards = "\n".join(self.card(e) for e in entries)
        main = f"""<h1>{esc(c["titulo"])}</h1>
<p class="lede">{esc(c["entradilla"])}</p>
{filters}
<p class="note" data-filter-empty hidden>{esc(c["sin_resultados"])}</p>
<div class="cards" data-findings-list>
{cards}
</div>"""
        return self.page("hallazgos/index.html", c["titulo"], main)

    def finding_page(self, entry: dict) -> str:
        c = self.copy["hallazgos"]
        fid = entry["finding_id"]
        main = f"""<p><a href="hallazgos/">{esc(c["volver"])}</a></p>
<h1>{self.rich(c["ficha_titulo"], id=fid)}</h1>
<div class="cards">
{self.card(entry, heading="h2", detail=True)}
</div>
<p class="note"><a href="data/findings/{esc(fid)}.json">JSON</a></p>"""
        return self.page(f"hallazgos/{fid}/index.html", f"{fid} · {entry['title_es']}", main, description=entry["title_es"])

    def method(self, funnel: dict) -> str:
        c = self.copy["metodo"]
        stages = "\n".join(f'<li><strong>{esc(s["n"])}. {esc(s["titulo"])}.</strong> {esc(s["texto"])}</li>' for s in self.copy["etapas"])
        rows = []
        for s in funnel["stages"]:
            for lane, cell in list(s["lanes"].items()) + [("total", s["totals"])]:
                label = self.copy["carriles"].get(lane, "Total")
                if s["stage"] == 7:
                    nums = (cell["in"], cell["confirmed"], "—", cell["rejected"])
                else:
                    nums = (cell["in"], cell["survived"], cell["possibly_fixed"], cell["discarded"])
                rows.append(f'<tr class="lane-{esc(lane)}"><td>{esc(s["stage"])} · {esc(s["titulo"])}</td><td>{esc(label)}</td>'
                            + "".join(f'<td class="n">{_int(n)}</td>' for n in nums) + "</tr>")
        table = f"""<div class="table-scroll"><table class="ledger">
<thead><tr><th>{esc(c["col_etapa"])}</th><th>{esc(c["col_carril"])}</th><th class="n">{esc(c["col_entran"])}</th>
<th class="n">{esc(c["col_siguen"])} / {esc(c["col_confirmados"])}</th><th class="n">{esc(c["col_posible"])}</th>
<th class="n">{esc(c["col_descartados"])} / {esc(c["col_rechazados"])}</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody></table></div>"""
        review = funnel["review"]
        precision = (self.rich(c["precision"], confirmados=_int(review["confirmed"]), revisados=_int(review["reviewed"]),
                               pct=_pct(review["precision"])) if review["reviewed"] else "")
        traps = "\n".join(f'<tr><td>{esc(k)}</td><td>{esc(v)}</td></tr>' for k, v in self.copy["trampas"].items())
        models = "\n".join(f'<li>{esc(stage)} · {esc(", ".join(names))}</li>' for stage, names in funnel["models"].items() if names)
        models_html = f"<ul>{models}</ul>" if models else f'<p class="note">{esc(c["modelos_vacio"])}</p>'
        snap = funnel["snapshot"]
        started = _parse_ts(snap.get("started_at"))
        snapshot = self.rich(c["instantanea"], fecha=fmt_day(started) if started else snap.get("started_at") or "",
                             corpus=_int(snap.get("corpus_count")), bloques=_int(snap.get("flagship_blocks")),
                             caducados=_int(snap.get("flagship_expired_blocks")))
        severities = "\n".join(f'<li><strong>{esc(k)}</strong>: {esc(v["descripcion"])}</li>' for k, v in self.copy["gravedad"].items())
        limits = "\n".join(f"<li>{esc(t)}</li>" for t in c["limites"])
        main = f"""<h1>{esc(c["titulo"])}</h1>
<p class="lede">{esc(c["entradilla"])}</p>
<ol class="stages">
{stages}
</ol>
<h2>{esc(c["tabla_titulo"])}</h2>
{table}
<p class="note" data-invariants>{esc(c["invariantes"])}</p>
<p>{precision}</p>
<p>{snapshot}</p>
<p>{self.rich(c["coste"], coste=f'{funnel["cost_usd"]:.2f}'.replace(".", ","))}</p>
<h2>{esc(c["gravedad_titulo"])}</h2>
<ul>{severities}</ul>
<h2>{esc(c["trampas_titulo"])}</h2>
<div class="table-scroll"><table class="traps"><tbody>
{traps}
</tbody></table></div>
<h2>{esc(c["modelos_titulo"])}</h2>
{models_html}
<h2>{esc(c["limites_titulo"])}</h2>
<ul>{limits}</ul>"""
        return self.page("metodo/index.html", c["titulo"], main)

    def negatives(self, data: dict) -> str:
        c = self.copy["negativos"]
        rows = "\n".join(
            f'<tr><td>{esc(d["stage"])}</td><td>{esc(self.copy["carriles"].get(d["lane"], d["lane"]))}</td>'
            f'<td>{esc(d["reason_label"])}</td><td class="n">{_int(d["count"])}</td></tr>' for d in data["discards"])
        discards = f"""<div class="table-scroll"><table class="discards"><thead><tr><th>{esc(c["col_etapa"])}</th><th>{esc(c["col_carril"])}</th>
<th>{esc(c["col_motivo"])}</th><th class="n">{esc(c["col_n"])}</th></tr></thead><tbody>
{rows}
</tbody></table></div>"""
        if data["rejected"]:
            rejected = "<ul>" + "".join(
                f'<li><strong>{esc(r["finding_id"] or "—")}</strong> · {esc(r["category_label"] or "")} · {esc(r["reason"])}</li>'
                for r in data["rejected"]) + "</ul>"
        else:
            rejected = f'<p class="note">{esc(c["rechazados_vacio"])}</p>'
        if data["coverage"] is None:
            coverage = f'<p class="note">{esc(c["cobertura_vacio"])}</p>'
        else:
            items = []
            for item in data["coverage"]:
                checked = _parse_ts(item["checked_at"])
                items.append("<li>" + self.rich(c["cobertura_item"], detector=item["detector"],
                                                norma=f'{item["titulo"] or item["identificador"]} ({item["identificador"]})',
                                                fecha=fmt_day(checked) if checked else item["checked_at"] or "") + "</li>")
            coverage = "<ul>" + "".join(items) + "</ul>" if items else f'<p class="note">{esc(c["cobertura_vacio"])}</p>'
        if data.get("coverage_not_examined"):
            items = []
            for item in data["coverage_not_examined"]:
                checked = _parse_ts(item["checked_at"])
                motivos = "; ".join(f'{r["reason_label"]} ({r["count"]})' for r in item["reasons"])
                items.append("<li>" + self.rich(c.get("cobertura_no_examinada_item", NOT_EXAMINED_ITEM),
                                                detector=item["detector"],
                                                norma=f'{item["titulo"] or item["identificador"]} ({item["identificador"]})',
                                                fecha=fmt_day(checked) if checked else item["checked_at"] or "",
                                                motivos=motivos) + "</li>")
            coverage += (f'<h3>{esc(c.get("cobertura_no_examinada_titulo", NOT_EXAMINED_TITLE))}</h3>'
                         f'<p class="note">{esc(c.get("cobertura_no_examinada_nota", NOT_EXAMINED_NOTE))}</p>'
                         "<ul data-not-examined>" + "".join(items) + "</ul>")
        main = f"""<h1>{esc(c["titulo"])}</h1>
<p class="lede">{esc(c["entradilla"])}</p>
<h2>{esc(c["descartes_titulo"])}</h2>
{discards}
<h2>{esc(c["rechazados_titulo"])}</h2>
{rejected}
<h2>{esc(c["cobertura_titulo"])}</h2>
{coverage}"""
        return self.page("negativos/index.html", c["titulo"], main)

    def simple(self, rel: str, key: str) -> str:
        c = self.copy[key]
        if "secciones" in c:
            body = "\n".join(f'<h2>{esc(s["titulo"])}</h2>\n' + "\n".join(f"<p>{self.rich(p)}</p>" for p in s["parrafos"])
                             for s in c["secciones"])
            main = f'<article class="legal"><h1>{esc(c["titulo"])}</h1>\n{body}\n<p>{esc(ATTR_QUOTE)}. {esc(ATTR_DERIVED)}. ' \
                   f'<a href="{esc(BOE_HOME)}" rel="external noopener noreferrer">{esc(BOE_HOME)}</a></p></article>'
        elif "items" in c:
            body = "\n".join(f'<h2>{esc(i["p"])}</h2>\n<p>{self.rich(i["r"])}</p>' for i in c["items"])
            main = f'<h1>{esc(c["titulo"])}</h1>\n{body}'
        else:
            main = f'<h1>{esc(c["titulo"])}</h1>\n<p>{self.rich(c["texto"])}</p>'
        return self.page(rel, c["titulo"], main)


def _int(n) -> str:
    if n is None:
        return "—"
    if isinstance(n, str) and not n.isdigit():
        return esc(n)
    return f"{int(n):,}".replace(",", ".")


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


# ---------------------------------------------------------------------------------------------------- validation


_ATTR_RE = re.compile(r'\b(href|src|action|cite)="([^"]*)"')
_CARD_RE = re.compile(r'<article class="card\b.*?</article>', re.S)


def validate_tree(files: dict[str, bytes], *, extra_hosts: frozenset[str] = frozenset()) -> list[str]:
    """G5, guarded links and G9 over the built files (path -> bytes)."""
    problems = []
    allowed_hosts = config.MVP_ALLOWED_HOSTS | extra_hosts
    for rel, data in sorted(files.items()):
        if not rel.endswith(".html"):
            continue
        text = data.decode("utf-8")
        for needle, what in ((ATTR_QUOTE, "BOE quote attribution"), (ATTR_DERIVED, "BOE derived-data attribution"),
                             (f'href="{BOE_HOME}"', "link to https://www.boe.es"), ('href="aviso-legal/"', "aviso legal link")):
            if needle not in text:
                problems.append(f"G5 {rel}: missing {what}")
        base_m = re.search(r'<base href="([^"]*)">', text)
        base = base_m.group(1) if base_m else "./"
        text = text.replace(base_m.group(0), "") if base_m else text
        for card in _CARD_RE.findall(text):
            fid = re.search(r'data-finding="([^"]+)"', card)
            label = fid.group(1) if fid else "?"
            if ATTR_QUOTE not in card or ATTR_DERIVED not in card or f'href="{BOE_HOME}"' not in card:
                problems.append(f"G5 {rel}: card {label} lacks the exact BOE attributions or the boe.es link")
            if not re.search(r'class="deep-link" href="https://(www\.boe\.es|sede\.agenciatributaria\.gob\.es)/', card):
                problems.append(f"G5 {rel}: card {label} has no official deep link")
        for attr, raw in _ATTR_RE.findall(text):
            url = html.unescape(raw)
            scheme = urlsplit(url).scheme.lower()
            if scheme in ("javascript", "data", "http", "file", "vbscript"):
                problems.append(f"link {rel}: {attr}={url!r} uses a forbidden scheme")
            elif scheme == "https":
                host = (urlsplit(url).hostname or "").lower()
                if config.is_blocked_host(host) or host not in allowed_hosts:
                    problems.append(f"link {rel}: {attr}={url!r} points outside the allowlist")
            elif scheme == "mailto":
                continue
            elif scheme == "" and attr != "cite":
                target = _resolve(rel, base, url)
                if target is not None and target not in files:
                    problems.append(f"link {rel}: {attr}={url!r} resolves to missing {target}")
    total = sum(len(d) for d in files.values())
    for rel, budget in BUDGETS.items():
        if rel in files and len(files[rel]) > budget:
            problems.append(f"G9 {rel} is {len(files[rel])} bytes (budget {budget})")
    for rel, data in files.items():
        if rel.startswith("data/findings/") and len(data) > FINDING_JSON_BUDGET:
            problems.append(f"G9 {rel} is {len(data)} bytes (budget {FINDING_JSON_BUDGET})")
    if total > SITE_BUDGET:
        problems.append(f"G9 whole site is {total} bytes (budget {SITE_BUDGET})")
    return problems


def _resolve(rel: str, base: str, url: str) -> str | None:
    path = urlsplit(url).path
    if not path:
        return None
    if path.startswith("/"):
        joined = PurePosixPath(path.lstrip("/"))
    else:
        page_dir = PurePosixPath(rel).parent
        start = PurePosixPath("") if base.startswith("/") else page_dir / base
        joined = start / path
    parts: list[str] = []
    for part in joined.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return f"<outside>/{url}"
            parts.pop()
        else:
            parts.append(part)
    target = "/".join(parts)
    if not target or path.endswith("/"):
        target = f"{target}/index.html" if target else "index.html"
    return target


# ---------------------------------------------------------------------------------------------------- writing


def _check_out_dir(out: Path) -> None:
    out = out.resolve()
    protected = {ROOT.resolve(), SITE_SRC.resolve(), WEB_DIR.resolve(), Path.home().resolve(), Path("/").resolve()}
    if out in protected or any(p == out or out in p.parents for p in (SITE_SRC.resolve() / "templates", SITE_SRC.resolve() / "static")):
        raise ExportError(f"refusing to write the export into {out}")
    for p in protected - {Path("/").resolve(), Path.home().resolve()}:
        if out in p.parents:
            raise ExportError(f"refusing to replace {out}: it contains {p}")
    if out.exists():
        if not out.is_dir():
            raise ExportError(f"{out} exists and is not a directory")
        if any(out.iterdir()):
            try:
                manifest = json.loads((out / MANIFEST).read_bytes())
            except (OSError, ValueError):
                manifest = None
            if not isinstance(manifest, dict) or manifest.get("generator") != "despatch.audit.es.export":
                raise ExportError(f"{out} is not a previous export; refusing to replace it")



def _swap_in(files: dict[str, bytes], out: Path) -> None:
    out = out.resolve()
    parent = out.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{out.name}.build-", dir=parent))
    old: Path | None = None
    try:
        for rel, data in files.items():
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for d in [tmp, *(p for p in tmp.rglob("*") if p.is_dir())]:
            d.chmod(0o755)
        if out.exists():
            old = parent / f".{out.name}.old-{os.getpid()}-{tmp.name.rsplit('-', 1)[-1]}"
            os.rename(out, old)
        os.rename(tmp, out)
    except BaseException:
        if old is not None and old.exists() and not out.exists():
            os.rename(old, out)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------- export


def export_site(db: Path | str | sqlite3.Connection, out_dir: Path | str | None = None, *, run_id: str | None = None,
                mode: str = "live", release: bool = False, now: datetime | None = None, budget_override: bool = False,
                copy_path: Path | None = None, min_precision: float = MIN_PRECISION, db_path: Path | None = None,
                web_dir: Path = WEB_DIR, site_src: Path = SITE_SRC) -> ExportResult:
    """Builds the microsite for one run and swaps it into ``out_dir`` atomically. See the module docstring."""
    if mode not in MODES:
        raise ExportError(f"unknown mode {mode!r}; use one of {MODES}")
    if release and mode != "live":
        raise ExportError("a release export needs live data (mode='live'); fixture data is never released")
    out = Path(out_dir) if out_dir is not None else DEFAULT_OUT
    _check_out_dir(out)
    check_brand(web_dir)
    copy = load_copy(copy_path or site_src / "copy.es.json")
    if release:
        pending = legal_placeholders(copy)
        if pending:
            raise ExportError("release export blocked by legal placeholders (§6.4, G8)", pending)

    own = not isinstance(db, sqlite3.Connection)
    if own:
        db_path = Path(db)
        conn = _open_ro(db_path)
    else:
        conn = db
    started_transaction = not conn.in_transaction
    try:
        if started_transaction:
            conn.execute("BEGIN")
        run_id, snapshot = resolve_run(conn, run_id)
        evidence = fixture_evidence(conn, run_id, db_path)
        if mode == "live" and evidence:
            raise ExportError("fixture evidence cannot make a live export", evidence)
        if mode == "fixture" and not evidence:
            raise ExportError(f"run {run_id!r} has no fixture evidence; export it with mode='live'")
        if mode == "live" and (now is not None or min_precision < MIN_PRECISION):
            raise ExportError("live exports require the current clock and at least 95% review precision")
        if now is None:
            if mode == "fixture":
                now = _fixture_clock(conn, run_id)
            else:
                now = datetime.now(timezone.utc)
        elif now.tzinfo is None:
            raise ExportError("now must be timezone-aware")

        published, problems = load_published(conn, run_id, now, min_precision=min_precision)
        problems = completion_problems(conn, run_id, release=release) + problems
        if mode == "live":
            problems = request_log_problems(conn, run_id, db_path, release=release) + problems
        budget = config.audit_budget_usd()
        spent = ledger.spent_usd(conn)
        if spent > budget * BUDGET_HARD_FACTOR + 1e-9:
            problems.append(f"budget: cumulative spend ${spent:.2f} exceeds 1.5× AUDIT_BUDGET_USD (${budget:.2f}); no-go (§9.3)")
        elif spent > budget + 1e-9 and not budget_override:
            problems.append(f"budget: cumulative spend ${spent:.2f} exceeds AUDIT_BUDGET_USD ${budget:.2f} "
                            "(needs --budget-override and a recorded sign-off)")
        if problems:
            raise ExportError(f"export of run {run_id!r} refused", problems)

        fixture = mode == "fixture"
        generated_at = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entries = [public_entry(p, copy, run_id, fixture) for p in published]
        funnel = build_funnel(conn, run_id, snapshot, len(entries), copy, fixture=fixture, generated_at=generated_at,
                              spent_total=spent, budget=budget, override=budget_override)
        negatives = build_negatives(conn, run_id, published, copy, fixture=fixture)
    finally:
        if started_transaction:
            conn.rollback()
        if own:
            conn.close()

    r = Renderer(copy, mode=mode, release=release, run_id=run_id, now=now, templates=site_src / "templates")
    files: dict[str, bytes] = {}
    pages = {
        "index.html": r.home(entries, funnel, negatives),
        "hallazgos/index.html": r.findings_index(entries),
        "metodo/index.html": r.method(funnel),
        "negativos/index.html": r.negatives(negatives),
        "proyectos/index.html": r.simple("proyectos/index.html", "proyectos"),
        "preguntas/index.html": r.simple("preguntas/index.html", "preguntas"),
        "aviso-legal/index.html": r.simple("aviso-legal/index.html", "aviso_legal"),
        "privacidad/index.html": r.simple("privacidad/index.html", "privacidad"),
        "404.html": r.simple("404.html", "error404"),
    }
    for e in entries:
        pages[f"hallazgos/{e['finding_id']}/index.html"] = r.finding_page(e)
    for rel, text in pages.items():
        files[rel] = text.encode("utf-8")
    files["data/findings.json"] = _dump({"run_id": run_id, "fixture": fixture, "generated_at": generated_at,
                                         "count": len(entries), "attribution": ATTR_DERIVED, "attribution_link": BOE_HOME,
                                         "findings": [summary_entry(e) for e in entries]})
    for e in entries:
        files[f"data/findings/{e['finding_id']}.json"] = _dump(e)
    files["data/funnel.json"] = _dump(funnel)
    files["data/negativos.json"] = _dump(negatives)
    files["assets/site.css"] = (site_src / "static" / "site.css").read_bytes()
    files["assets/site.js"] = (site_src / "static" / "site.js").read_bytes()
    files["brand.js"] = (web_dir / "brand.js").read_bytes()
    for asset in BRAND_ASSETS:
        files[asset] = (web_dir / asset).read_bytes()
    indexable = release and not fixture
    files["robots.txt"] = b"User-agent: *\nAllow: /\n" if indexable else b"User-agent: *\nDisallow: /\n"

    extra = frozenset({(urlsplit(r.form_endpoint).hostname or "").lower()}) if r.form_endpoint else frozenset()
    files[MANIFEST] = _dump({
        "generator": "despatch.audit.es.export", "run_id": run_id, "mode": mode, "release": release,
        "fixture": fixture, "generated_at": generated_at, "published": [e["finding_id"] for e in entries],
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(files.items())},
    })
    problems = validate_tree(files, extra_hosts=extra)
    if problems:
        raise ExportError("built site failed validation", problems)
    _swap_in(files, out)
    return ExportResult(out_dir=out.resolve(), run_id=run_id, mode=mode, release=release,
                        published=[e["finding_id"] for e in entries], files=len(files),
                        bytes=sum(len(d) for d in files.values()), funnel=funnel)


def _fixture_clock(conn: sqlite3.Connection, run_id: str) -> datetime:
    """A fixture run is checked against its own recorded verification clock, never against today."""
    latest = None
    rows = conn.execute("SELECT finding_json FROM finding_record WHERE run_id = ?", (run_id,)).fetchall() \
        if _table_exists(conn, "finding_record") else []
    for (raw,) in rows or conn.execute("SELECT finding_json FROM finding").fetchall():
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if data.get("run_id") != run_id:
            continue
        ts = _parse_ts(((data.get("verification") or {}).get("verified_at")))
        if ts and (latest is None or ts > latest):
            latest = ts
    return latest or datetime.now(timezone.utc)


def output_dir_for(site_dir: Path) -> Path:
    """``pipeline.RunConfig.site_dir`` for live runs is ``site/es-ley`` (the template source): the export then
    goes to its git-ignored ``data/`` directory. Any other directory is used as the output root itself."""
    site_dir = Path(site_dir)
    return site_dir / "data" if site_dir.resolve() == SITE_SRC.resolve() else site_dir


def export_for_pipeline(conn: sqlite3.Connection, cfg) -> dict:
    """The ``export`` stage for ``pipeline.Backend.run_stage``: fixture runs export in fixture mode, live runs
    as a draft (``release`` is a separate, human step: ``python -m despatch.audit.es export --release``)."""
    result = export_site(conn, output_dir_for(cfg.site_dir), run_id=cfg.run_id, mode=cfg.mode,
                         budget_override=cfg.budget_override, db_path=Path(cfg.db_path))
    return {"out_dir": str(result.out_dir), "published": len(result.published), "files": result.files, "bytes": result.bytes}


def write_review_csv(db: Path | str | sqlite3.Connection, run_id: str, path: Path | str) -> int:
    """§3.8: the CSV the reviewing lawyer fills (one row per Stage 6 survivor, with its receipt digest).
    Signing and importing it are ``ledger.sign_review_csv`` / ``ledger.import_review_csv``."""
    conn = _open_ro(Path(db)) if not isinstance(db, sqlite3.Connection) else db
    try:
        rows = ledger.review_rows(conn, run_id)
    finally:
        if conn is not db:
            conn.close()
    target = Path(path)
    if target.exists():
        raise ExportError(f"{target} already exists; the review CSV is never overwritten")
    target.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_review_csv(target, rows)
    return len(rows)


# ---------------------------------------------------------------------------------------------------- CLI


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--db", type=Path, default=config.DB_PATH, help="audit SQLite database (default: %(default)s)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory, the static site root (default: %(default)s)")
    parser.add_argument("--run-id", help="run to export (default: the latest snapshot)")
    parser.add_argument("--mode", choices=MODES, default="live",
                        help="live: real data only; fixture: demonstration data, watermarked (default: live)")
    parser.add_argument("--release", action="store_true",
                        help="public build: requires live data and no [PENDIENTE] legal placeholders")
    parser.add_argument("--budget-override", action="store_true",
                        help="allow cumulative spend up to 1.5× AUDIT_BUDGET_USD (needs a recorded sign-off)")
    parser.add_argument("--now", help="ISO-8601 clock for a fixture export (fixture mode only)")
    parser.add_argument("--review-csv", type=Path, help="instead of the site, write the lawyer's review CSV for --run-id")
    return parser


def run_from_args(args: argparse.Namespace) -> int:
    try:
        if args.review_csv:
            if not args.run_id:
                raise ExportError("--review-csv needs --run-id")
            n = write_review_csv(args.db, args.run_id, args.review_csv)
            print(f"review CSV: {n} finding(s) -> {args.review_csv}")
            return 0
        now = None
        if args.now:
            if args.mode != "fixture":
                raise ExportError("--now is only accepted for fixture exports; live exports use the real clock (G2)")
            now = _parse_ts(args.now)
            if now is None:
                raise ExportError(f"--now must be ISO-8601 with a timezone, got {args.now!r}")
        result = export_site(args.db, args.out, run_id=args.run_id, mode=args.mode, release=args.release, now=now,
                             budget_override=args.budget_override)
    except (ExportError, ledger.LedgerError, ValueError) as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 2
    print(f"exported run {result.run_id} ({result.mode}{', release' if result.release else ''}): "
          f"{len(result.published)} finding(s), {result.files} files, {result.bytes} bytes -> {result.out_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m despatch.audit.es.export", description=HELP)
    add_arguments(parser)
    return run_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
