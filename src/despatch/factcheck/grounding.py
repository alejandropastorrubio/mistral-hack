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
LEGACY_ID = re.compile(r"doc_[a-f0-9]{12}")
DOCUMENT_ID = re.compile(r"doc_(?:[a-f0-9]{12}|[a-f0-9]{64})")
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
    return _bounded(text)


def _bounded(text: str) -> str:
    # A truncated tail could hide the only difference between two versions.
    if len(text) > MAX_DOC_CHARS:
        raise ValueError(f"Reference text exceeds {MAX_DOC_CHARS:,} characters. Split the document before uploading.")
    return text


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


def _read_index(folder: Path, *, writing: bool = False) -> list[dict]:
    index_path = folder / "index.json"
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
        if not isinstance(data, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str)
                                                and DOCUMENT_ID.fullmatch(r["id"]) for r in data):
            raise ValueError("Invalid reference index.")
        return data
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        if writing:
            raise ValueError("Cannot update an unreadable reference index.") from error
        log.warning("Could not read reference index: %s", type(error).__name__)
        return []


def _write_index(folder: Path, items: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "index.json.tmp"
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(folder / "index.json")


def list_documents(session_id: str, *, docs_dir: Path | None = None, include_history: bool = False) -> list[dict]:
    """Replaced Bill prints are available for old citations, never for active verification."""
    records = _read_index(_session_dir(session_id, docs_dir))
    return records if include_history else [r for r in records if not r.get("superseded")]


def version_url(session_id: str, doc_id: str) -> str:
    # The editor cites evidence by URL. A public URL may describe several distinct editions.
    return f"https://docs.arco.local/{safe_session_slug(session_id)}/{doc_id}"


def cited_document_id(session_id: str, source: dict) -> str | None:
    """Prefer the version selected during verification. Older checks only carry a synthetic URL."""
    doc_id = source.get("doc_id")
    if isinstance(doc_id, str) and DOCUMENT_ID.fullmatch(doc_id):
        return doc_id
    url = source.get("url")
    if isinstance(url, str):
        part = url.rsplit("/", 1)[-1]
        if DOCUMENT_ID.fullmatch(part) and url == version_url(session_id, part):
            return part
    return None


def _version_id(metadata: dict) -> str:
    encoded = json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "doc_" + hashlib.sha256(encoded).hexdigest()


class DocumentMismatch(ValueError):
    """The stored text no longer matches its citation."""


def _read_text(folder: Path, record: dict) -> str | None:
    path = folder / f"{record['id']}.txt"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    if not LEGACY_ID.fullmatch(record["id"]):
        metadata = {key: record[key] for key in ("label", "publisher", "date", "url", "source_type",
                                                "content_sha256", "kind", "bill") if key in record}
        if metadata.get("url") == f"https://docs.arco.local/{folder.name}/{record['id']}":
            metadata["url"] = None
        if _version_id(metadata) != record["id"] or hashlib.sha256(raw).hexdigest() != record.get("content_sha256"):
            raise DocumentMismatch("Stored reference does not match this version.")
    return raw.decode("utf-8")


def _same_legacy_version(folder: Path, record: dict, metadata: dict, text: str) -> bool:
    """Only reuse a legacy ID after comparing the whole stored text and citation metadata."""
    if not LEGACY_ID.fullmatch(record["id"]) or record.get("chars") != len(text) or record.get("kind") != metadata.get("kind"):
        return False
    expected = {**metadata, "url": metadata["url"] or f"https://docs.arco.local/{folder.name}/{record['id']}"}
    return all(record.get(k) == v for k, v in expected.items() if k != "content_sha256") and _read_text(folder, record) == text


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
    `replace_ids` retire previous Bill prints in the same index write. The old extracted text remains available
    for citations until explicitly deleted. Ordinary documents are independent versions.
    """
    clean_text = _bounded(re.sub(r"\n{3,}", "\n\n", str(text or "")).strip())
    if len(clean_text) < 20:
        raise ValueError("Reference document text is too short (minimum 20 characters).")
    if date and not iso_date(date):
        raise ValueError("Use a valid publication date (YYYY-MM-DD).")
    if url and not _valid_http_url(url):
        raise ValueError("Use an HTTP or HTTPS reference URL.")
    content = clean_text.encode("utf-8")
    metadata = {
        "label": re.sub(r"\s+", " ", str(label or filename or "Reference document")).strip()[:160],
        "publisher": re.sub(r"\s+", " ", str(publisher or "Reference document")).strip()[:100] or "Reference document",
        "date": iso_date(date),
        "url": _valid_http_url(url),
        "source_type": "reference",
        "content_sha256": hashlib.sha256(content).hexdigest(),
        **{k: v for k, v in (extra or {}).items() if k in ("kind", "bill")},
    }
    doc_id = _version_id(metadata)
    folder = _session_dir(session_id, docs_dir)
    replacing = set(replace_ids or ())
    with _index_lock:
        existing = _read_index(folder, writing=True)
        match = next((r for r in existing if r["id"] == doc_id), None)
        if not match:
            match = next((r for r in existing if _same_legacy_version(folder, r, metadata, clean_text)), None)
        if match:
            doc_id = match["id"]
            if _read_text(folder, match) != clean_text:
                raise DocumentMismatch("This version is missing or damaged.")
            if not match.get("superseded") and not replacing - {doc_id}:
                return match
        kept = [{**item, "superseded": True} if item["id"] in replacing else item
                for item in existing if item["id"] != doc_id]
        if sum(not item.get("superseded") for item in kept) >= MAX_DOCS_PER_SESSION:
            raise ValueError(cap_message())
        if match:
            record = {k: v for k, v in match.items() if k != "superseded"}
        else:
            record = {**metadata, "id": doc_id, "filename": Path(filename).name if filename else "",
                      "url": metadata["url"] or version_url(session_id, doc_id), "chars": len(clean_text),
                      "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{doc_id}.txt"
            tmp = path.with_suffix(".txt.tmp")
            try:
                tmp.write_bytes(content)
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
        try:
            _write_index(folder, kept + [record])
        except BaseException:
            if not match:
                path.unlink(missing_ok=True)
            raise
        return record


def cap_message() -> str:
    return f"Maximum of {MAX_DOCS_PER_SESSION} reference documents per sitting reached."


def documents_free(session_id: str, *, replacing=(), docs_dir: Path | None = None) -> bool:
    """Whether one more document fits (the ones it would replace do not count)."""
    with _index_lock:
        existing = _read_index(_session_dir(session_id, docs_dir))
    excluded = set(replacing)
    return sum(not r.get("superseded") and r["id"] not in excluded for r in existing) < MAX_DOCS_PER_SESSION


def delete_document(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> bool:
    """Remove a reference document by id. Returns True if a document was deleted."""
    folder = _session_dir(session_id, docs_dir)
    with _index_lock:
        existing = _read_index(folder, writing=True)
        kept = [item for item in existing if item.get("id") != doc_id]
        if len(kept) == len(existing):
            return False
        _write_index(folder, kept)
        (folder / f"{doc_id}.txt").unlink(missing_ok=True)
    return True


def read_record(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> dict | None:
    """The active metadata record. Removing an archived print must never change active Bill bindings."""
    return next((item for item in list_documents(session_id, docs_dir=docs_dir) if item.get("id") == doc_id), None)


def is_bill_record(record: dict | None) -> bool:
    return bool(record) and record.get("kind") == "bill" and isinstance(record.get("bill"), dict)


def read_document_text(session_id: str, doc_id: str, *, docs_dir: Path | None = None) -> tuple[dict, str] | None:
    """Return `(record, full_text)` for a stored reference document, or None if missing."""
    folder = _session_dir(session_id, docs_dir)
    record = next((item for item in _read_index(folder) if item.get("id") == doc_id), None)
    if record is None:
        return None
    text = _read_text(folder, record)
    return (record, text) if text is not None else None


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
    records = [r for r in list_documents(session_id, docs_dir=docs_dir) if not is_bill_record(r)]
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
        try:
            full_text = _read_text(folder, record)
        except (OSError, DocumentMismatch, UnicodeError):
            log.warning("Skipping unreadable reference %s", record["id"])
            continue
        if not full_text:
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
            "url": version_url(session_id, record["id"]),
            "doc_id": record["id"],
            "publisher": record.get("publisher") or "Reference document",
            "date": record.get("date"),
            "source_type": "reference",
            "text": excerpt,
        }
        evidence.append(entry)
    return evidence
