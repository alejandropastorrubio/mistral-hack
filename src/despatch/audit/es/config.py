"""Configuration for the Spain law audit: host allowlist (§2.4), Accept table (R4), politeness (R12),
size caps, paths, model routing (§3.4) and the AUDIT_BUDGET_USD guard (§5.2).

Pure standard library, so every test can import it without the optional ``audit`` dependency group.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[4]

# --------------------------------------------------------------------------------------------------------------
# Paths (§3.1). The database and caches never ship to Render (§5.4).
# --------------------------------------------------------------------------------------------------------------
DATA_DIR = Path(os.getenv("DESPATCH_AUDIT_ES_DIR", str(ROOT / "_local" / "audit_es")))
DB_PATH = DATA_DIR / "audit_es.sqlite3"
HTTP_CACHE_DIR = DATA_DIR / "http_cache"
HTTP_LOG_PATH = DATA_DIR / "http_log.jsonl"
FIXTURE_CORPUS_DIR = ROOT / "tests" / "audit_es" / "fixtures" / "corpus"

# --------------------------------------------------------------------------------------------------------------
# Host allowlist (§2.4). Any request to another host raises HostNotAllowedError, including redirect targets.
# --------------------------------------------------------------------------------------------------------------
MVP_ALLOWED_HOSTS: frozenset[str] = frozenset({"www.boe.es", "sede.agenciatributaria.gob.es"})
WEEK2_ALLOWED_HOSTS: frozenset[str] = frozenset({
    "analisi.transparenciacatalunya.cat",
    "portaljuridic.gencat.cat",
    "portaldogc.gencat.cat",          # redirect target only (§2.3)
    "www.euskadi.eus",
    "legegunea.euskadi.eus",
    "www.xunta.gal",
})
PHASE_HOSTS: dict[str, frozenset[str]] = {
    "mvp": MVP_ALLOWED_HOSTS,
    "week2": MVP_ALLOWED_HOSTS | WEEK2_ALLOWED_HOSTS,
}
# Never reachable, whatever the phase: Akamai-blocked portals (§2.4) and the JS-only DOGC viewer (§2.3).
BLOCKED_HOST_SUFFIXES: tuple[str, ...] = ("congreso.es", "senado.es", "seg-social.es", "dogc.gencat.cat")
# robots.txt rules we honour (AEAT disallows only /NoIx/, §2.3).
DISALLOWED_PATH_PREFIXES: dict[str, tuple[str, ...]] = {"sede.agenciatributaria.gob.es": ("/NoIx/",)}

BOE_BASE = "https://www.boe.es"
BOE_API = BOE_BASE + "/datosabiertos/api"
BOE_CONSOLIDADA = BOE_API + "/legislacion-consolidada"
AEAT_BASE = "https://sede.agenciatributaria.gob.es"
AEAT_RENTA_2025_URL = AEAT_BASE + "/Sede/Ayuda/25Manual/100.html"
AEAT_IVA_2026_URL = AEAT_BASE + "/Sede/ayuda/26manual/IVA.html"


class HostNotAllowedError(RuntimeError):
    """A URL outside the allowlist (or on a blocked host, or a robots-disallowed path) was requested."""


def allowed_hosts(phase: str = "mvp") -> frozenset[str]:
    try:
        return PHASE_HOSTS[phase]
    except KeyError as exc:
        raise ValueError(f"unknown phase {phase!r}; expected one of {sorted(PHASE_HOSTS)}") from exc


def is_blocked_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in BLOCKED_HOST_SUFFIXES)


def check_url_allowed(url: str, hosts: frozenset[str] | None = None) -> str:
    """Return the normalised host of ``url`` or raise HostNotAllowedError.

    Rules: https only, no userinfo, default port only, exact host match against the allowlist (no suffix
    matching, so ``www.boe.es.example.com`` fails), never a blocked host, never a robots-disallowed path.
    """
    hosts = MVP_ALLOWED_HOSTS if hosts is None else hosts
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise HostNotAllowedError(f"only https is allowed: {url!r}")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise HostNotAllowedError(f"userinfo is not allowed in URLs: {url!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise HostNotAllowedError(f"invalid port in {url!r}") from exc
    if port not in (None, 443):
        raise HostNotAllowedError(f"non-default port is not allowed: {url!r}")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise HostNotAllowedError(f"URL has no host: {url!r}")
    if is_blocked_host(host):
        raise HostNotAllowedError(f"blocked host (§2.4, never bypassed): {host}")
    if host not in hosts:
        raise HostNotAllowedError(f"host not on the audit allowlist: {host}")
    for prefix in DISALLOWED_PATH_PREFIXES.get(host, ()):
        if (parts.path or "/").startswith(prefix):
            raise HostNotAllowedError(f"path disallowed by robots.txt on {host}: {parts.path}")
    return host


# --------------------------------------------------------------------------------------------------------------
# Accept table (R4). Set per endpoint from this single table; never a global default.
# --------------------------------------------------------------------------------------------------------------
JSON = "application/json"
XML = "application/xml"
HTML = "text/html"

ACCEPT_BY_ENDPOINT: dict[str, str] = {
    "list": JSON,           # S1
    "metadatos": JSON,      # S2
    "analisis": JSON,       # S3
    "indice": JSON,         # S4
    "texto": XML,           # S5 (JSON -> 400)
    "bloque": XML,          # S6 (JSON -> 400)
    "norma": XML,           # S7 (JSON -> 400)
    "metadata_eli": XML,    # S7 (JSON -> 400)
    "relaciones": JSON,     # S8
    "sumario": JSON,        # S9
    "diario_xml": XML,      # S10 xml.php
    "act_html": HTML,       # S11 (never fetched in bulk, §7.5)
    "boe_pdf": "application/pdf",   # R11 co-official PDFs (Week 2)
    "aeat_html": HTML,      # S17, S18
}
XML_ONLY_ENDPOINTS: frozenset[str] = frozenset({"texto", "bloque", "norma", "metadata_eli"})
MIME_400_MESSAGE = "No soportado ningún mime type"


def accept_for(endpoint: str) -> str:
    try:
        return ACCEPT_BY_ENDPOINT[endpoint]
    except KeyError as exc:
        raise KeyError(f"no Accept entry for endpoint {endpoint!r}; add it to ACCEPT_BY_ENDPOINT") from exc


# --------------------------------------------------------------------------------------------------------------
# Politeness (R12) and response size caps (streamed; the cap aborts the download).
# --------------------------------------------------------------------------------------------------------------
USER_AGENT = "ArcoLawReview/0.1"     # generic, no personal contact details (R12)
MAX_REQUESTS_PER_SECOND = 5.0
MAX_RETRIES = 4                      # on 5xx / 429 / transport errors, exponential backoff
BACKOFF_BASE_SECONDS = 1.0
MAX_REDIRECTS = 5
REQUEST_TIMEOUT_SECONDS = 60.0
LIST_PAGE_SIZE = 10_000              # R1: limit=-1 is silently capped at 10,000

MB = 1024 * 1024
DEFAULT_MAX_BYTES = 16 * MB
MAX_BYTES_BY_ENDPOINT: dict[str, int] = {
    "list": 48 * MB,        # 10,000 rows measured at 13.0 MB
    "texto": 96 * MB,       # every <version> of a large code in one call
    "act_html": 8 * MB,     # §3.6: CC page is 3,883,532 bytes; a 2 MB cap would fail valid anchors
    "aeat_html": 8 * MB,    # Renta manual page measured at 773 KB
    "boe_pdf": 64 * MB,
}


def max_bytes_for(endpoint: str) -> int:
    return MAX_BYTES_BY_ENDPOINT.get(endpoint, DEFAULT_MAX_BYTES)


# --------------------------------------------------------------------------------------------------------------
# Corpus constants (§4.1) and reference counts (§3.2). Drift from references is logged, never an error.
# --------------------------------------------------------------------------------------------------------------
FLAGSHIP_NORMS: tuple[tuple[str, str], ...] = (
    ("BOE-A-1978-31229", "Constitución Española"),
    ("BOE-A-1889-4763", "Código Civil"),
    ("BOE-A-1995-25444", "Código Penal (LO 10/1995)"),
    ("BOE-A-2006-20764", "LIRPF (Ley 35/2006)"),
    ("BOE-A-1992-28740", "LIVA (Ley 37/1992)"),
    ("BOE-A-2014-12328", "LIS (Ley 27/2014)"),
    ("BOE-A-2003-23186", "LGT (Ley 58/2003)"),
    ("BOE-A-2015-11430", "Estatuto de los Trabajadores (RDLeg 2/2015)"),
    ("BOE-A-2015-11724", "LGSS (RDLeg 8/2015)"),
    ("BOE-A-2015-10565", "LPAC (Ley 39/2015)"),
    ("BOE-A-2015-10566", "LRJSP (Ley 40/2015)"),
    ("BOE-A-2017-12902", "LCSP (Ley 9/2017)"),
    ("BOE-A-2023-12203", "Ley de Vivienda (Ley 12/2023)"),
    ("BOE-A-2018-16673", "LOPDGDD (LO 3/2018)"),
    ("BOE-A-2000-323", "LEC (Ley 1/2000)"),
    ("BOE-A-1882-6036", "LECrim"),
    ("BOE-A-2000-544", "Ley de Extranjería (LO 4/2000)"),
    ("BOE-A-2015-11722", "Ley de Tráfico (RDLeg 6/2015)"),
    ("BOE-A-1994-26003", "LAU (Ley 29/1994)"),
    ("BOE-A-2010-10544", "LSC (RDLeg 1/2010)"),
)
FLAGSHIP_IDS: tuple[str, ...] = tuple(i for i, _ in FLAGSHIP_NORMS)

REFERENCE_CORPUS_COUNT = 12_506
REFERENCE_ESTADO_CONSOLIDACION = {"Finalizado": 12_427, "Desactualizado": 79}
REFERENCE_VIGENCIA_AGOTADA = {"N": 10_045, "S": 2_461}
REFERENCE_FLAGSHIP_BLOCKS = 10_578
REFERENCE_FLAGSHIP_EXPIRED_BLOCKS = 167

# --------------------------------------------------------------------------------------------------------------
# Model routing (§3.4). Defaults mirror worker.py without importing it (it pulls in the Mistral SDK).
# --------------------------------------------------------------------------------------------------------------
_EDITOR_DEFAULT = "mistral-medium-latest"
_REVIEW_DEFAULT = "mistral-large-4"
STAGE_MODEL_ENV: dict[int, tuple[str, str, str]] = {
    3: ("DESPATCH_AUDIT_READER_MODEL", "DESPATCH_EDITOR_MODEL", _EDITOR_DEFAULT),
    4: ("DESPATCH_AUDIT_SCEPTIC_MODEL", "DESPATCH_REVIEW_MODEL", _REVIEW_DEFAULT),
    5: ("DESPATCH_AUDIT_VERIFY_MODEL", "DESPATCH_EDITOR_MODEL", _EDITOR_DEFAULT),
    6: ("DESPATCH_AUDIT_FINAL_MODEL", "DESPATCH_REVIEW_MODEL", _REVIEW_DEFAULT),
}
AUDIT_TEMPERATURE = 0.0


def model_for_stage(stage: int, env: dict[str, str] | None = None) -> str:
    """Model for an LLM stage (3–6): the audit env var, else the fact-checker's env var, else its default."""
    env = os.environ if env is None else env
    try:
        own, inherited, default = STAGE_MODEL_ENV[stage]
    except KeyError as exc:
        raise ValueError(f"stage {stage} does not call a model (only 3–6 do)") from exc
    return env.get(own) or env.get(inherited) or default


# --------------------------------------------------------------------------------------------------------------
# Budget guard (§5.2): AUDIT_BUDGET_USD, overridable only with an explicit --budget-override.
# --------------------------------------------------------------------------------------------------------------
DEFAULT_AUDIT_BUDGET_USD = 200.0


def audit_budget_usd(env: dict[str, str] | None = None) -> float:
    env = os.environ if env is None else env
    raw = env.get("AUDIT_BUDGET_USD", "").strip()
    if not raw:
        return DEFAULT_AUDIT_BUDGET_USD
    value = float(raw)
    if not math.isfinite(value) or not 0 <= value <= DEFAULT_AUDIT_BUDGET_USD:
        raise ValueError("AUDIT_BUDGET_USD must be between 0 and 200; use the signed override for a higher cap")
    return value
