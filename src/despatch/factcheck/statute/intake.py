"""The one Bill-print intake behind both `POST /live/sessions/{id}/bill-text` and a Reference Documents upload
marked as a Bill (`POST /live/sessions/{id}/docs` with `kind=bill`).

Same strict validation on both routes: an explicit jurisdiction the sitting supports, a Bill id or title, a
publication date on or before the sitting's evidence cutoff (and never in the future), an official URL on the
sitting pack's trusted domains, and a file of at most 10 MB / 300 pages / 2,000,000 characters. The upload is
streamed to disk, parsed under the global parse slot and indexed clause by clause into the session-scoped statute
index, which is authoritative for extracted clauses. A linked reference record (kind "bill") keeps one entry in the
Desk's single reference list; its unstructured text never enters general retrieval. Deleting that entry removes the
print from both stores and every process's cache.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import uuid
import weakref
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

from despatch.factcheck import grounding
from despatch.factcheck.asof import effective_as_of, iso_date
from despatch.factcheck.packs import is_trusted_url, pack_for
from despatch.live import sessions as live_sessions
from despatch.live.sessions import ROOT
from despatch.live.storage import safe_session_slug

from . import akn, index, xmlsafe
from .slots import ParseCancelled, run_parse

logger = logging.getLogger("despatch.factcheck.statute")

MAX_MB = float(os.getenv("DESPATCH_BILL_UPLOAD_MAX_MB", "10"))
MAX_BYTES = int(MAX_MB * 1024 * 1024)
MAX_PAGES = int(os.getenv("DESPATCH_BILL_UPLOAD_MAX_PAGES", "300"))
MAX_CHARS = 2_000_000
UPLOAD_DIR = ROOT / "_local/statute/uploads"
ES_OPERATOR_FILE = ROOT / "_local/statute/es_bills.json"
EXTENSIONS = {".xml": "akn", ".html": "html", ".htm": "html", ".pdf": "pdf", ".txt": "text"}
JURISDICTIONS = {"uk", "es"}
HOUSES = {"Commons", "Lords", "Congreso", "Senado"}
CHUNK = 1024 * 1024
PUBLISHER = {"uk": "Bill print (uploaded by operator)", "es": "Texto del proyecto (subido por el operador)"}


class IntakeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclasses.dataclass(frozen=True)
class BillMeta:
    jurisdiction: str
    bill_id: str | None
    title: str | None
    print_label: str
    published_on: str
    canonical_url: str
    house: str | None = None
    stage: str | None = None
    publication_id: str | None = None   # the observed Bills API print publication the operator says this file is

    @property
    def key(self) -> str:
        return index.bill_key(self.jurisdiction, self.bill_id, self.title)


def is_bill_upload(fields) -> bool:
    return str((fields or {}).get("kind") or (fields or {}).get("doc_kind") or "").strip().lower() == "bill"


def _today() -> str:
    return max(datetime.now(ZoneInfo("UTC")).date(), datetime.now(ZoneInfo("Europe/London")).date(),
               datetime.now(ZoneInfo("Europe/Madrid")).date()).isoformat()


def canonical(url: str, country: str) -> str:
    """An official http(s) URL on the pack's trusted domains, without credentials or fragment (ours is added)."""
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise IntakeError(400, "The official URL must be an http(s) address.")
    if "\\" in raw or any(part in {".", ".."} for part in parsed.path.split("/")):
        raise IntakeError(400, "The official URL has unsafe path segments.")
    pack = pack_for(country)
    if not is_trusted_url(raw, pack.trusted_domains):
        raise IntakeError(400, "The official URL is not on an official source for this sitting.")
    return urlunparse(parsed._replace(fragment="", params=""))[:500]


def validate(fields, cfg) -> BillMeta:
    """Strict, identical validation for both routes. Raises `IntakeError(400)`."""
    fields = fields or {}

    def text(name: str, limit: int) -> str:
        value = fields.get(name)
        value = "" if value is None else str(value)
        return re.sub(r"\s+", " ", value).strip()[:limit]

    country = str(getattr(cfg, "country", "uk") or "uk").lower()
    jurisdiction = text("jurisdiction", 8).lower() or country
    if jurisdiction not in JURISDICTIONS:
        raise IntakeError(400, "Bill prints are supported for UK and Spanish sittings only.")
    if jurisdiction != country:
        raise IntakeError(400, f"This sitting checks {country.upper()} sources; a {jurisdiction.upper()} Bill does not apply.")
    bill_id = text("bill_id", 40) or None
    if bill_id and not re.fullmatch(r"\d{1,6}" if jurisdiction == "uk" else r"[\w./-]{1,40}", bill_id):
        raise IntakeError(400, "The Bill id is not valid.")
    title = text("title", 200) or None
    if not bill_id and not title:
        raise IntakeError(400, "Give the Bill's title or its id.")
    published = iso_date(text("published_on", 32))
    if not published:
        raise IntakeError(400, "Give the print's publication date (YYYY-MM-DD).")
    cutoff = effective_as_of(None, cfg).date
    if cutoff and published > cutoff:
        raise IntakeError(400, f"The print was published after this sitting's evidence cutoff ({cutoff}).")
    if published > _today():
        raise IntakeError(400, "The publication date is in the future.")
    url = canonical(text("canonical_url", 600) or text("url", 600), country)
    house = text("house", 20) or None
    if house is not None:
        house = next((name for name in HOUSES if name.casefold() == house.casefold()), None)
        if house is None:
            raise IntakeError(400, "Unknown house.")
    label = text("print_label", 120) or f"Print of {published}"
    publication_id = text("publication_id", 12) or None
    if publication_id is not None:
        if jurisdiction != "uk" or not re.fullmatch(r"\d{1,9}", publication_id):
            raise IntakeError(400, "The chosen publication is not valid.")
        if not bill_id:
            raise IntakeError(400, "Give the Bill id with the chosen publication.")
    return BillMeta(jurisdiction, bill_id, title, label, published, url, house, text("stage", 80) or None,
                    publication_id)


def _publication_binding(meta: BillMeta, cutoff: str | None) -> tuple[str, str, str | None]:
    """(group_key, binding, house) for a manual print (SQLite read: call it in a thread).

    `explicit`: the operator picked an observed print publication of this Bill (on the Desk, from the sitting's
    `needs_upload` list). Otherwise `url`: its official URL is a link of exactly one print group; or `label`: its
    print label carries an official print number and version that exactly one group has. Anything else stays
    unbound: never matched by date or title."""
    from .bills import group_key, is_print, print_identity

    pubs = [{**pub, "id": pub.get("publication_id")} for pub in index.publications(meta.key) if is_print(pub)]
    if meta.publication_id is not None:
        pub = next((pub for pub in pubs if str(pub["id"]) == meta.publication_id), None)
        if pub is None:
            raise IntakeError(400, "The chosen publication is not a print of this Bill seen for this sitting.")
        shown = iso_date(pub.get("display_date"), prefix=True)
        if cutoff and shown and shown > (date.fromisoformat(cutoff) + timedelta(days=1)).isoformat():
            raise IntakeError(400, f"The chosen publication is dated {shown}, after this sitting ({cutoff}).")
        if meta.house and pub.get("house") and pub["house"] != meta.house:
            raise IntakeError(400, "The chosen publication belongs to the other House.")
        return group_key(pub), "explicit", pub.get("house")
    groups = {group_key(pub) for pub in pubs if meta.canonical_url in (pub.get("links") or [])}
    if len(groups) == 1:
        return groups.pop(), "url", None
    identity = print_identity(meta.print_label)
    if identity is not None:
        groups = {group_key(pub) for pub in pubs if print_identity(pub.get("title")) == identity
                  and (not meta.house or pub.get("house") == meta.house)}
        if len(groups) == 1:
            return groups.pop(), "label", None
    return "", "", None


async def receive(upload, session_id: str) -> tuple[Path, str]:
    """Stream an upload to disk with a hard byte cap. Returns (temporary path, safe file name)."""
    name = Path(str(getattr(upload, "filename", "") or "").replace("\\", "/")).name  # never a directory part
    ext = Path(name).suffix.lower()
    if ext not in EXTENSIONS:
        raise IntakeError(415, "Upload the Bill print as AKN XML, HTML, PDF or plain text.")
    folder = UPLOAD_DIR / safe_session_slug(session_id)
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / f".incoming-{uuid.uuid4().hex}{ext}.part"
    written = 0
    try:
        with temp.open("wb") as out:
            while chunk := await upload.read(CHUNK):
                written += len(chunk)
                if written > MAX_BYTES:
                    raise IntakeError(413, f"The Bill print exceeds the {MAX_MB:g} MB limit.")
                await asyncio.to_thread(out.write, chunk)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    finally:
        with contextlib.suppress(Exception):
            await upload.close()
    if written == 0:
        temp.unlink(missing_ok=True)
        raise IntakeError(400, "The uploaded file is empty.")
    return temp, name


# ---------------------------------------------------------------------------------------------------------------
# Parsing (in a worker thread, under the parse slot)


class _BlockText(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.size = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)
            self.size += len(data)
            if self.size > MAX_CHARS:
                raise IntakeError(413, "The Bill print has more than 2,000,000 characters of text.")


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return grounding._decode_bytes(raw)


def _lines(text: str) -> str:
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _pdf_text(path: Path, cancel: threading.Event) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise IntakeError(400, "Encrypted PDFs cannot be indexed.")
        count = len(reader.pages)
    except IntakeError:
        raise
    except Exception as error:  # noqa: BLE001 - a malformed PDF is the operator's input, not a server fault
        raise IntakeError(400, f"Could not read the PDF ({type(error).__name__}).") from error
    if count > MAX_PAGES:
        raise IntakeError(400, f"The PDF has {count} pages; the limit is {MAX_PAGES}.")
    parts: list[str] = []
    total = 0
    for number in range(count):
        if cancel.is_set():
            raise ParseCancelled()
        try:
            found = reader.pages[number].extract_text() or ""
        except Exception as error:  # noqa: BLE001
            raise IntakeError(400, f"Could not read page {number + 1} of the PDF.") from error
        total += len(found)
        if total > MAX_CHARS:
            raise IntakeError(413, "The Bill print has more than 2,000,000 characters of text.")
        parts.append(found)
    return "\n".join(parts)


def parse_file(path: Path, kind: str, jurisdiction: str, cancel: threading.Event) -> akn.BillPrint:
    """A `BillPrint` from an uploaded file. Raises `IntakeError` for anything we cannot index safely."""
    raw_size = path.stat().st_size
    if raw_size > MAX_BYTES:
        raise IntakeError(413, f"The Bill print exceeds the {MAX_MB:g} MB limit.")
    if kind == "akn":
        if jurisdiction != "uk":
            raise IntakeError(400, "AKN XML prints are supported for UK Bills only; upload the BOCG PDF.")
        try:
            found = akn.extract(path.read_bytes(), max_bytes=MAX_BYTES)
        except xmlsafe.UnsafeXML as error:
            raise IntakeError(400, f"The XML file was rejected ({error}).") from error
        except akn.AknError as error:
            raise IntakeError(400, f"The XML file is not an Akoma Ntoso Bill print ({error}).") from error
        if found.frbr_reason in {"inconsistent", "naive", "unparseable"}:
            raise IntakeError(400, f"The print's own publication date is {found.frbr_reason}.")
        if sum(len(item.text) for item in found.provisions) > MAX_CHARS:
            raise IntakeError(413, "The Bill print has more than 2,000,000 characters of text.")
        return found
    if kind == "pdf":
        text = _pdf_text(path, cancel)
    else:
        raw = path.read_bytes()
        if kind == "html":
            parser = _BlockText()
            parser.feed(_decode(raw))
            parser.close()
            text = "".join(parser.parts)
        else:
            text = _decode(raw)
        if len(text) > MAX_CHARS:
            raise IntakeError(413, "The Bill print has more than 2,000,000 characters of text.")
    if cancel.is_set():
        raise ParseCancelled()
    return akn.BillPrint(None, None, "absent", None, akn.split_text(_lines(text), jurisdiction), kind)


# ---------------------------------------------------------------------------------------------------------------
# Storing


def fragment(ref: str) -> str:
    parts = ref.split("/")
    if parts[0] == "article":
        return "articulo-" + "-".join(parts[1:])
    return "-".join(parts)


def provision_rows(found: akn.BillPrint, base_url: str, publisher: str) -> list[dict]:
    return [{"ref": item.ref, "heading": item.heading, "text": item.text, "url": f"{base_url}#{fragment(item.ref)}",
             "publisher": publisher, "flags": {"kind": item.kind, "number": item.number, "refs": item.refs},
             "sha256": item.sha256, "ord": item.ord, "context": item.context} for item in found.provisions]


def _store_dir(session_id: str) -> Path:
    return UPLOAD_DIR / safe_session_slug(session_id)


def _stored_file(session_id: str, print_id: str, ext: str) -> Path:
    return _store_dir(session_id) / f"{hashlib.sha256(print_id.encode()).hexdigest()[:24]}{ext}"


def _bill_entries(cfg) -> list[dict]:
    return [dict(entry) for entry in getattr(cfg, "bills", ()) or () if isinstance(entry, dict)]


def _origins(entry: dict) -> set[str]:
    return {part.strip() for part in str(entry.get("via") or "").split(",") if part.strip()}


def _entry_key(entry: dict, jurisdiction: str) -> str:
    return index.bill_key(entry.get("jurisdiction") or jurisdiction, entry.get("bill_id"), entry.get("title"))


def bind(cfg, meta: BillMeta, *, title: str):
    """The upload's manual binding, as a new config (`dataclasses.replace`). An explicit Desk binding of the same Bill
    keeps its own fields and gains the `upload` origin; it is never overwritten by the upload's metadata."""
    entries = _bill_entries(cfg)
    previous = next((item for item in entries if _entry_key(item, meta.jurisdiction) == meta.key), None)
    kept = [item for item in entries if item is not previous]
    if previous is not None and _origins(previous) - {"upload"}:
        entry = {**previous, "via": ",".join(sorted(_origins(previous) | {"upload"}))}
    else:
        entry = {"jurisdiction": meta.jurisdiction, "bill_id": meta.bill_id, "title": title, "house": meta.house,
                 "stage": meta.stage, "via": "upload"}
    return dataclasses.replace(cfg, bills=tuple(kept + [entry]))


def unbind(cfg, key: str):
    """Remove the `upload` origin of a binding: an upload-only entry goes, an explicit one stays as it was."""
    changed = False
    kept = []
    for item in _bill_entries(cfg):
        if _entry_key(item, str(getattr(cfg, "country", "uk") or "uk")) == key and "upload" in _origins(item):
            changed = True
            rest = _origins(item) - {"upload"}
            if not rest:
                continue
            item = {**item, "via": ",".join(sorted(rest))}
        kept.append(item)
    return dataclasses.replace(cfg, bills=tuple(kept)) if changed else cfg


def _update_config(session_id: str, change):
    """Read-replace-save under the sessions lock (built-in sittings persist too). Returns the config in force."""
    return live_sessions.update_config(session_id, change)


_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()   # loop -> {session: Lock}


def session_lock(session_id: str) -> asyncio.Lock:
    """Serialises Bill uploads, replacements and deletions of one sitting (per event loop)."""
    found = _locks.setdefault(asyncio.get_running_loop(), {})
    return found.setdefault(session_id, asyncio.Lock())


def _print_files(session_id: str, print_id: str) -> list[Path]:
    return list(_store_dir(session_id).glob(f"{hashlib.sha256(print_id.encode()).hexdigest()[:24]}.*"))


async def ingest(cfg, temp: Path, filename: str, meta: BillMeta, *, docs_dir: Path | None = None) -> tuple[dict, object]:
    """Parse, index and link one uploaded print. Returns (reference record (never the text), config in force).

    Atomic or recoverable: the new print, its binding and its reference record are committed first (the record swap
    with the print it replaces is one write); only then are the replaced print, its stored file and its record text
    removed. Any failure before that removes what this upload added and leaves the previous print in place."""
    session_id = cfg.id
    ext = Path(filename).suffix.lower()
    kind = EXTENSIONS[ext]
    try:
        try:
            found = await run_parse(parse_file, temp, kind, meta.jurisdiction)
        except ParseCancelled as error:
            raise asyncio.CancelledError() from error
        if not found.provisions:
            raise IntakeError(400, "No clauses or articles were found in this print; attach it as a plain reference "
                                   "document instead.")
        as_of = effective_as_of(None, cfg)
        if found.frbr_date and as_of.date and found.frbr_date > as_of.date:
            raise IntakeError(400, f"The print's own publication date ({found.frbr_date}) is after this sitting's "
                                   f"evidence cutoff ({as_of.date}).")
        digest = await asyncio.to_thread(lambda: hashlib.sha256(temp.read_bytes()).hexdigest())
        async with session_lock(session_id):
            return await _commit(cfg, temp, filename, meta, found, digest, as_of, docs_dir=docs_dir)
    finally:
        temp.unlink(missing_ok=True)


async def _commit(cfg, temp: Path, filename: str, meta: BillMeta, found: akn.BillPrint, digest: str, as_of, *,
                  docs_dir: Path | None):
    session_id = cfg.id
    ext = Path(filename).suffix.lower()
    known = await asyncio.to_thread(_known_title, session_id, meta.key)
    title = meta.title or found.title or known or f"Bill {meta.bill_id}"
    print_id = f"manual:{session_id}:{meta.key}:{hashlib.sha256(f'{digest}|{meta.print_label}'.encode()).hexdigest()[:16]}"
    publisher = PUBLISHER[meta.jurisdiction]
    rows = provision_rows(found, meta.canonical_url, publisher)
    record_text = "\n\n".join(f"{row['ref']} {row['heading']}\n{row['text']}".strip() for row in rows)
    records = await asyncio.to_thread(grounding.list_documents, session_id, docs_dir=docs_dir)
    old_records = [record for record in records if grounding.is_bill_record(record)
                   and record["bill"].get("bill_key") == meta.key and record["bill"].get("print_label") == meta.print_label]
    old_prints = [str(record["bill"].get("print_id") or "") for record in old_records]
    old_prints = [old for old in old_prints if old and old != print_id]
    if not await asyncio.to_thread(grounding.documents_free, session_id, replacing=[r["id"] for r in old_records],
                                   docs_dir=docs_dir):
        raise IntakeError(400, grounding.cap_message())   # the same refusal (and status) on both routes
    group, binding, pub_house = await asyncio.to_thread(_publication_binding, meta, as_of.date)
    house = meta.house or pub_house
    existed = await asyncio.to_thread(index.has_print, print_id)
    before_rows = await asyncio.to_thread(index.session_bills, session_id)
    had_upload = any(row["bill_key"] == meta.key and row.get("via_upload") for row in before_rows)
    before_cfg = await asyncio.to_thread(lambda: live_sessions.all_sessions().get(session_id))
    print_row = {
        "print_id": print_id, "bill_key": meta.key, "jurisdiction": meta.jurisdiction, "house": house,
        "label": meta.print_label, "scope_session": session_id, "source": "manual", "format": found.format,
        "group_key": group, "binding": binding, "publication_id": meta.publication_id or "",
        "display_date": None, "frbr_date": found.frbr_date, "published_on": meta.published_on,
        "url": meta.canonical_url, "sha256": digest, "title": title,
    }
    record = None
    try:
        await asyncio.to_thread(index.store_print, print_row, rows)
        await asyncio.to_thread(index.upsert_session_bill, session_id, meta.key, title=title, source="manual",
                                status="resolved", jurisdiction=meta.jurisdiction, house=house, stage=meta.stage,
                                print_id=print_id, detail={"bill_id": meta.bill_id}, via="upload")
        new_cfg = await asyncio.to_thread(_update_config, session_id, lambda current: bind(current, meta, title=title))
        try:
            record = await asyncio.to_thread(
                grounding.add_document, session_id, label=f"{title} ({meta.print_label})", text=record_text,
                filename=filename, publisher=publisher, date=meta.published_on, url=meta.canonical_url,
                docs_dir=docs_dir, replace_ids=[item["id"] for item in old_records],
                extra={"kind": "bill", "bill": {
                    "jurisdiction": meta.jurisdiction, "bill_id": meta.bill_id, "bill_key": meta.key, "title": title,
                    "print_label": meta.print_label, "published_on": meta.published_on, "print_id": print_id,
                    "house": house, "stage": meta.stage, "clauses": len(rows), "format": found.format,
                    "publication_id": meta.publication_id, "binding": binding or None}})
        except ValueError as error:
            raise IntakeError(400, str(error)) from error
        await asyncio.to_thread(index.set_print_doc, print_id, record["id"])
    except BaseException:
        await asyncio.shield(_rollback(session_id, meta.key, print_id, existed=existed, had_upload=had_upload,
                                       before_cfg=before_cfg))
        raise
    # Committed. Only now may the print this upload replaced, and its stored file, go.
    stored = _stored_file(session_id, print_id, ext)
    try:
        await asyncio.to_thread(shutil.move, str(temp), str(stored))
    except OSError as error:   # the bytes are a convenience copy (the index holds the clauses): never a failure
        logger.info("%s: Bill print file not kept (%s)", session_id, type(error).__name__)
    for old in old_prints:
        await asyncio.to_thread(index.delete_print, old, session=session_id)
        for leftover in _print_files(session_id, old):
            leftover.unlink(missing_ok=True)
    index.lru.clear()
    logger.info("%s: indexed Bill print %s (%d provisions, %s)", session_id, meta.print_label, len(rows), found.format)
    return record, new_cfg


async def _rollback(session_id: str, key: str, print_id: str, *, existed: bool, had_upload: bool, before_cfg) -> None:
    try:
        if not existed:
            await asyncio.to_thread(index.delete_print, print_id, session=session_id)
        if not had_upload:
            remaining = await asyncio.to_thread(index.session_prints, session_id)
            if not any(row.get("bill_key") == key for row in remaining):
                await asyncio.to_thread(index.drop_binding_origin, session_id, key, "upload")
                if before_cfg is not None and not any(_entry_key(item, before_cfg.country) == key and
                                                      "upload" in _origins(item) for item in _bill_entries(before_cfg)):
                    await asyncio.to_thread(_update_config, session_id, lambda current: unbind(current, key))
    except Exception as error:  # noqa: BLE001 - the original failure is what the caller reports
        logger.warning("%s: Bill upload rollback incomplete (%s)", session_id, type(error).__name__)
    index.lru.clear()


FIELDS = ("kind", "jurisdiction", "bill_id", "title", "print_label", "published_on", "canonical_url", "url", "house",
          "stage", "publication_id")


def form_fields(form) -> dict:
    """The Bill metadata of a multipart form (never the file)."""
    return {name: form.get(name) for name in FIELDS if isinstance(form.get(name), str)}


async def accept(cfg, fields: dict, upload, *, docs_dir: Path | None = None):
    """The one Bill intake, for `/bill-text` and for a Reference Documents upload marked as a Bill.

    Validates first (nothing is written for a rejected upload), streams the file to disk, parses and indexes it, links
    one reference record and binds the Bill to the sitting. Returns (record, config in force). Raises `IntakeError`."""
    if upload is None or not hasattr(upload, "read"):
        raise IntakeError(400, "Upload the Bill print in the 'file' field.")
    meta = validate(fields, cfg)
    temp, name = await receive(upload, cfg.id)
    return await ingest(cfg, temp, name, meta, docs_dir=docs_dir)


def _known_title(session_id: str, key: str) -> str | None:
    found = next((row for row in index.session_bills(session_id) if row["bill_key"] == key), None)
    return found.get("title") if found else None


async def delete(cfg, doc_id: str, *, docs_dir: Path | None = None):
    """Delete a Bill reference record and its print from both stores. Returns (handled, config in force).

    The print leaves the index first (evidence stops at once); if anything fails after that, deleting the record
    again finishes the job. Only the upload origin of the binding goes: an explicit binding, or an auto-resolved
    one, stays."""
    session_id = cfg.id
    async with session_lock(session_id):
        record = await asyncio.to_thread(grounding.read_record, session_id, doc_id, docs_dir=docs_dir)
        if not grounding.is_bill_record(record):
            return False, cfg
        bill = record["bill"]
        print_id = str(bill.get("print_id") or "")
        if print_id:
            await asyncio.to_thread(index.delete_print, print_id, session=session_id)
            for leftover in _print_files(session_id, print_id):
                leftover.unlink(missing_ok=True)
        await asyncio.to_thread(grounding.delete_document, session_id, doc_id, docs_dir=docs_dir)
        key = str(bill.get("bill_key") or "")
        new_cfg = cfg
        if key:
            remaining = await asyncio.to_thread(index.session_prints, session_id)
            if not any(row.get("bill_key") == key and row.get("source") == "manual" for row in remaining):
                await asyncio.to_thread(index.drop_binding_origin, session_id, key, "upload")
                new_cfg = await asyncio.to_thread(_update_config, session_id, lambda current: unbind(current, key)) \
                    or cfg
        index.lru.clear()
        return True, new_cfg


def forget_session(session_id: str) -> None:
    index.forget_session(session_id)
    shutil.rmtree(_store_dir(session_id), ignore_errors=True)


# ---------------------------------------------------------------------------------------------------------------
# Spanish operator file (`_local/statute/es_bills.json`)


def load_operator_file(path: Path | None = None) -> list[dict]:
    """Validated Spanish Bills synced by an operator: the `cfg.bills` schema plus `published_on`, `canonical_url`,
    an optional `sessions` list and `articles[]` ({number, heading, text}). Invalid entries are skipped."""
    source = Path(path or ES_OPERATOR_FILE)
    if not source.is_file():
        return []
    try:
        if source.stat().st_size > MAX_BYTES:
            logger.warning("ES operator Bill file over %d bytes: ignored", MAX_BYTES)
            return []
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("ES operator Bill file unreadable: ignored")
        return []
    entries = payload.get("bills") if isinstance(payload, dict) else payload
    found = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            found.append(_operator_entry(entry))
        except (IntakeError, ValueError, TypeError, KeyError) as error:
            logger.info("ES operator Bill entry skipped: %s", error)
    return found


def _operator_entry(entry: dict) -> dict:
    if not isinstance(entry, dict) or str(entry.get("jurisdiction") or "es").lower() != "es":
        raise ValueError("not a Spanish Bill")
    title = re.sub(r"\s+", " ", str(entry.get("title") or "")).strip()[:200]
    if not title:
        raise ValueError("title missing")
    published = iso_date(str(entry.get("published_on") or ""))
    if not published or published > _today():
        raise ValueError("published_on missing or in the future")
    url = canonical(str(entry.get("canonical_url") or ""), "es")
    articles = []
    seen = set()
    for item in entry.get("articles") or []:
        number = str((item or {}).get("number") or "").strip().lower()
        text = " ".join(str((item or {}).get("text") or "").split())
        if not re.fullmatch(r"\d{1,3}(?:bis|ter|quater)?", number) or not text or number in seen:
            continue
        seen.add(number)
        articles.append(akn.Provision(f"article/{number}", number, str((item or {}).get("heading") or "")[:300],
                                      text[:200_000], "article", "", [], len(articles)))
    if not articles:
        raise ValueError("no articles")
    sessions = entry.get("sessions")
    return {"jurisdiction": "es", "bill_id": str(entry.get("bill_id") or "") or None, "title": title,
            "published_on": published, "canonical_url": url, "print_label": str(entry.get("print_label") or
                                                                                  f"Texto de {published}")[:120],
            "house": entry.get("house") if entry.get("house") in HOUSES else None,
            "sessions": [str(item) for item in sessions] if isinstance(sessions, list) else None,
            "print": akn.BillPrint(title, None, "absent", None, articles, "operator_file")}


def operator_print_id(key: str, entry: dict, *, session: str) -> str:
    """Operator-file prints are stored per sitting: one sitting's entry never bleeds into another sitting that binds a
    Bill with the same key."""
    digest = hashlib.sha256(json.dumps([entry["published_on"], entry["canonical_url"], entry["print_label"],
                                        [(item.ref, item.sha256) for item in entry["print"].provisions]]).encode())
    return f"opfile:{session}:{key}:{digest.hexdigest()[:16]}"


def iso_today() -> date:
    return date.fromisoformat(_today())
