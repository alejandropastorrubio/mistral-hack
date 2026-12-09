"""Bring-Your-Own Ground Truth: per-session reference documents for corpus-first claim verification.

Customers upload bills, amendments, regulatory consultations, prior transcripts, or briefing books
(.pdf, .txt, .md, .html, or pasted text) for a sitting. The fact-check worker checks spoken claims
against these reference documents FIRST before spending money on external web searches.

Storage layout under `_local/docs/<safe_session_slug>/`:
  - `index.json`     list of document metadata records
  - `<doc_id>.txt`   extracted UTF-8 text (capped at MAX_DOC_CHARS)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

from pypdf import PdfReader

from despatch.factcheck.asof import AsOf, iso_date
from despatch.factcheck.retrieval import relevant_excerpt
from despatch.live.sessions import ROOT
from despatch.live.storage import safe_session_slug
from despatch.text import tokens

try:
    from charset_normalizer import from_bytes as _detect_charset
except ImportError:  # pragma: no cover - optional fallback
    _detect_charset = None

log = logging.getLogger("despatch.factcheck.grounding")

DOCS_DIR = ROOT / "_local/docs"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_DOC_CHARS = 1_000_000
MAX_DOCS_PER_SESSION = 25
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md", ".markdown", ".html", ".htm"}


class _HTMLStripper(HTMLParser):
    def __init__(self):
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip += 1

    def handle_endtag(self, tag: str):
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def _decode_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if _detect_charset is not None:
            best = _detect_charset(raw).best()
            if best is not None:
                return str(best)
        return raw.decode("latin-1", errors="replace")


def extract_text(raw: bytes, filename: str = "", content_type: str = "") -> str:
    """Extract clean plain text from PDF, HTML, Markdown, or plain text bytes."""
    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").lower()
    if ext == ".pdf" or "pdf" in ctype:
        reader = PdfReader(BytesIO(raw))
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n\n".join(p.strip() for p in pages if p.strip())
    elif ext in {".html", ".htm"} or "text/html" in ctype:
        stripper = _HTMLStripper()
        stripper.feed(_decode_bytes(raw))
        text = "\n".join(stripper.parts)
    else:
        text = _decode_bytes(raw)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_DOC_CHARS]


def _valid_http_url(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        return url.strip()
    return None


def _session_dir(session_id: str, docs_dir: Path | None = None) -> Path:
    base = Path(docs_dir) if docs_dir is not None else DOCS_DIR
    return base / safe_session_slug(session_id)


# Every read-modify-write of a sitting's `index.json` holds this lock: a Bill print and a generic document uploaded
# at the same moment never lose each other's record.
_index_lock = threading.RLock()


def _read_index(folder: Path) -> list[dict]:
    index_path = folder / "index.json"
    if not index_path.is_file():
        return []
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_index(folder: Path, items: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "index.json.tmp"
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(folder / "index.json")


def list_documents(session_id: str, *, docs_dir: Path | None = None) -> list[dict]:
    """Return metadata records for all uploaded reference documents in `session_id`."""
    return _read_index(_session_dir(session_id, docs_dir))


def add_document(
    session_id: str,
    *,
    label: str,
    text: str,
    filename: str = "",
    publisher: str = "Reference document",
    date: str | None = None,
    url: str | None = None,
    docs_dir: Path | None = None,
    extra: dict | None = None,
    replace_ids=(),
) -> dict:
    """Persist an extracted reference document for `session_id` and return its metadata record.

    `extra` adds fields to the record: a Bill print carries `kind: "bill"` and its `bill` metadata. Its text is kept
    for the Desk, but general retrieval never reads it: its clauses are served, structured, from the statute index.
    `replace_ids` leave in the same index write that adds this record, so a replacement never needs a free slot and a
    failed upload never loses the record it was replacing.
    """
    clean_text = re.sub(r"\n{3,}", "\n\n", str(text or "")).strip()[:MAX_DOC_CHARS]
    if len(clean_text) < 20:
        raise ValueError("Reference document text is too short (minimum 20 characters).")
    clean_label = re.sub(r"\s+", " ", str(label or filename or "Reference document")).strip()[:160]
    folder = _session_dir(session_id, docs_dir)
    replacing = set(replace_ids or ())
    with _index_lock:
        existing = _read_index(folder)
        digest = hashlib.sha1(f"{clean_label}\0{clean_text[:2000]}".encode("utf-8")).hexdigest()[:12]
        doc_id = f"doc_{digest}"
        kept = [item for item in existing if item.get("id") != doc_id and item.get("id") not in replacing]
        if len(kept) >= MAX_DOCS_PER_SESSION:
            raise ValueError(cap_message())
        slug = safe_session_slug(session_id)
        resolved_url = _valid_http_url(url) or f"https://docs.arco.local/{slug}/{doc_id}"
        record = {
            "id": doc_id,
            "label": clean_label,
            "filename": Path(filename).name if filename else "",
            "publisher": re.sub(r"\s+", " ", str(publisher or "Reference document")).strip()[:100] or "Reference document",
            "date": str(date).strip()[:32] if date else None,
            "url": resolved_url,
            "source_type": "reference",
            "chars": len(clean_text),
            "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **{key: value for key, value in (extra or {}).items() if key not in {"id", "url", "chars", "uploaded_at"}},
        }
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{doc_id}.txt").write_text(clean_text, encoding="utf-8")
        _write_index(folder, kept + [record])   # the new record and the ones it replaces swap in one write
    for old in replacing - {doc_id}:
        (folder / f"{old}.txt").unlink(missing_ok=True)
    return record


def cap_message() -> str:
    return f"Maximum of {MAX_DOCS_PER_SESSION} reference documents per sitting reached."


def documents_free(session_id: str, *, replacing=(), docs_dir: Path | None = None) -> bool:
    """Whether one more document fits (the ones it would replace do not count)."""
    with _index_lock:
        existing = _read_index(_session_dir(session_id, docs_dir))
    return len([item for item in existing if item.get("id") not in set(replacing)]) < MAX_DOCS_PER_SESSION


def delete_document(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> bool:
    """Remove a reference document by id. Returns True if a document was deleted."""
    folder = _session_dir(session_id, docs_dir)
    with _index_lock:
        existing = _read_index(folder)
        kept = [item for item in existing if item.get("id") != doc_id]
        if len(kept) == len(existing):
            return False
        _write_index(folder, kept)
    txt = folder / f"{doc_id}.txt"
    if txt.is_file():
        txt.unlink(missing_ok=True)
    return True


def read_record(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> dict | None:
    """The metadata record of one reference document, or None."""
    return next((item for item in _read_index(_session_dir(session_id, docs_dir)) if item.get("id") == doc_id), None)


def is_bill_record(record: dict | None) -> bool:
    return bool(record) and record.get("kind") == "bill" and isinstance(record.get("bill"), dict)


def read_document_text(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> tuple[dict, str] | None:
    """Return `(record, full_text)` for a stored reference document, or None if missing."""
    folder = _session_dir(session_id, docs_dir)
    record = next((item for item in _read_index(folder) if item.get("id") == doc_id), None)
    if record is None:
        return None
    txt_path = folder / f"{doc_id}.txt"
    if not txt_path.is_file():
        return None
    return record, txt_path.read_text(encoding="utf-8")


def _overlap_score(query_tokens: set[str], text: str) -> float:
    if not query_tokens or not text:
        return 0.0
    doc_tokens = set(tokens(text[:60_000]))
    if not doc_tokens:
        return 0.0
    return len(query_tokens & doc_tokens) / max(1, len(query_tokens))


def session_evidence(
    session_id: str,
    claim: dict,
    *,
    max_docs: int = 4,
    width: int = 2000,
    max_excerpts: int = 4,
    min_overlap: float = 0.0,
    docs_dir: Path | None = None,
    as_of: AsOf | None = None,
) -> list[dict]:
    """Return ranked, excerpted evidence entries from a sitting's uploaded reference documents.

    With an `as_of` cutoff, a document dated after it is dropped, as every other retrieval path does. An undated
    document is kept even in a replay: the analyst attached it to this sitting as its ground truth.
    """
    folder = _session_dir(session_id, docs_dir)
    # A Bill print's unstructured text never competes here: its clauses come structured from the statute index.
    records = [record for record in _read_index(folder) if not is_bill_record(record)]
    cutoff = as_of.date if isinstance(as_of, AsOf) else None
    if cutoff:
        records = [r for r in records if not ((dated := iso_date(r.get("date"), prefix=True)) and dated > cutoff)]
    if not records:
        return []
    query_text = " ".join(
        str(claim.get(k) or "") for k in ("argument", "quote", "topic")
    ) + " " + " ".join(str(n) for n in (claim.get("numbers") or ()))
    q_tokens = set(tokens(query_text))

    scored: list[tuple[float, dict, str]] = []
    for record in records:
        txt_path = folder / f"{record['id']}.txt"
        if not txt_path.is_file():
            continue
        try:
            full_text = txt_path.read_text(encoding="utf-8")
        except OSError:
            continue
        score = _overlap_score(q_tokens, f"{record.get('label', '')}\n{full_text}")
        if score >= min_overlap:
            scored.append((score, record, full_text))

    scored.sort(key=lambda item: item[0], reverse=True)
    evidence: list[dict] = []
    for _, record, full_text in scored[:max_docs]:
        excerpt = relevant_excerpt(full_text, claim, width=width, maximum=max_excerpts)
        if not excerpt:
            excerpt = full_text[:width]
        entry = {
            "label": record["label"],
            "url": record["url"],
            "publisher": record.get("publisher") or "Reference document",
            "date": record.get("date"),
            "source_type": "reference",
            "text": excerpt,
        }
        evidence.append(entry)
    return evidence
