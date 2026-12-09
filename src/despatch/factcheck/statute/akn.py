"""Clause extraction from Bill prints: UK Akoma Ntoso XML, plus deterministic splitters for PDF/HTML/plain text.

UK AKN prints (probed: HL Bill 1 and HL Bill 40 of 2026) are `akomaNtoso > bill > body`. Clauses are
`<section class="prov1" eId="sec_N">` (never only `<clause>`), schedules are `<hcontainer name="schedule">` holding
`<paragraph class="schProv1">`. A clause that inserts new sections into an Act carries them inside a
`<quotedStructure>`: that text stays in the parent clause and is never indexed as a clause of its own.

The print date is the `FRBRdate name="published"` (the `name="draft"` 9999-01-01 value is a placeholder). It must be
present, timezone-aware (or a plain date) and the same everywhere it appears; otherwise the print has no date and the
read-time gate excludes it.

Parsing is streaming (`iterparse`, each top-level clause cleared once rendered) and only ever runs on bytes that
passed `xmlsafe.check_bytes` (no DTD, no entities, UTF-8 only).
"""

from __future__ import annotations

import hashlib
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import xmlsafe
from .xmlsafe import local

UKL = "{https://www.legislation.gov.uk/namespaces/UK-AKN}"
LONDON = ZoneInfo("Europe/London")
MAX_PROVISIONS = 2_000


class AknError(ValueError):
    """The document is not a Bill print we can index (shape, dates, no clauses)."""


@dataclass
class Provision:
    ref: str                   # 'clause/44' | 'schedule/3/paragraph/2' | 'article/18' | 'disposicion/adicional/1'
    number: str
    heading: str
    text: str
    kind: str                  # clause | schedule_paragraph | article | disposicion
    context: str = ""          # part / crossheading / schedule heading (lexical matching only)
    refs: list[str] = field(default_factory=list)  # ref hrefs to legislation.gov.uk inside the clause
    ord: int = 0

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


@dataclass
class BillPrint:
    title: str | None
    frbr_date: str | None      # ISO date (Europe/London calendar day of the published FRBRdate)
    frbr_reason: str | None    # why there is no date: absent | inconsistent | naive | unparseable
    stage_version: str | None
    provisions: list[Provision]
    format: str = "akn"


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def frbr_day(value: str | None) -> tuple[str | None, str | None]:
    """(ISO calendar day in Europe/London, None) or (None, reason). A time without an offset is refused."""
    raw = str(value or "").strip()
    if not raw:
        return None, "absent"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return date.fromisoformat(raw).isoformat(), None
        except ValueError:
            return None, "unparseable"
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, "unparseable"
    if moment.tzinfo is None:
        return None, "naive"
    return moment.astimezone(LONDON).date().isoformat(), None


def _flatten(element: ET.Element, on_block=None) -> str:
    """Inline text, with the quote marks AKN keeps in attributes put back around quoted text and definitions.

    Reference notes (`authorialNote`) are dropped. A nested `quotedStructure` is block content: with `on_block`, the
    text gathered so far and the structure are handed to it, and gathering restarts after it."""
    parts: list[str] = []

    def visit(node: ET.Element, root: bool) -> None:
        tag = local(node.tag)
        if not root and tag == "authorialNote":
            if node.tail:
                parts.append(node.tail)
            return
        if not root and tag == "quotedStructure" and on_block is not None:
            on_block(_clean("".join(parts)), node)
            parts.clear()
            if node.tail:
                parts.append(node.tail)
            return
        start = node.get("startQuote") or node.get(f"{UKL}startQuote") or ""
        end = node.get("endQuote") or node.get(f"{UKL}endQuote") or ""
        parts.append(start)
        if node.text:
            parts.append(node.text)
        for child in node:
            visit(child, False)
        parts.append(end)
        if node.tail and not root:
            parts.append(node.tail)

    visit(element, True)
    return _clean("".join(parts))


def _inline(element: ET.Element) -> str:
    return _flatten(element)


_LINE_TAGS = frozenset({"p", "heading", "th", "td", "docTitle", "subheading"})


def render(element: ET.Element) -> tuple[str, str, str, list[str]]:
    """(number, heading, text, refs) of one clause or schedule paragraph.

    Numbered sub-units become lines that keep their markers ("(1) ...", "(a) ..."), so a pinpoint can be found and the
    second reader can point at it. Quoted structures (new sections inserted into an Act) stay inside, between their
    own quote marks, never as clauses of their own."""
    number = heading = ""
    lines: list[str] = []
    pending: list[str] = []
    refs: list[str] = []
    opened: list[str] = []

    def emit(text: str) -> None:
        if not text and not pending:
            return
        prefix = "".join(opened)
        opened.clear()
        lines.append((prefix + " ".join(filter(None, [*pending, text]))).strip())
        pending.clear()

    def block(text: str, structure: ET.Element) -> None:
        emit(text)
        opened.append(structure.get("startQuote") or "")
        before = len(lines)
        visit(structure, False)
        if pending:
            emit("")
        if len(lines) > before:
            lines[-1] += structure.get("endQuote") or ""
        elif opened:
            opened.pop()

    def visit(node: ET.Element, top: bool) -> None:
        nonlocal number, heading
        for child in node:
            tag = local(child.tag)
            if tag == "authorialNote":
                continue
            for found in child.iter():
                if local(found.tag) == "ref" and found.get("href") and tag in _LINE_TAGS | {"ref"}:
                    refs.append(found.get("href"))
            if top and tag == "num" and not number:
                number = _inline(child)
                continue
            if top and tag == "heading" and not heading:
                heading = _inline(child)
                continue
            if tag == "num":
                pending.append(_inline(child))
                continue
            if tag in _LINE_TAGS:
                emit(_flatten(child, block))
                continue
            if tag == "quotedStructure":
                block("", child)
                continue
            visit(child, False)

    visit(element, True)
    if pending:
        lines.append(" ".join(pending))
    return number, heading, "\n".join(line for line in lines if line), refs


def _digits(value: str) -> str:
    match = re.search(r"(\d+[A-Z]{0,3})\s*$", value or "")
    return match.group(1) if match else ""


def extract(raw: bytes, *, max_bytes: int | None = None, content_type: str | None = None) -> BillPrint:
    """Index one AKN Bill print. Raises `xmlsafe.UnsafeXML` (unsafe bytes) or `AknError` (not a Bill print)."""
    xmlsafe.check_bytes(raw, max_bytes, content_type)
    stack: list[tuple[str, dict]] = []
    published: list[str] = []
    title = stage = None
    provisions: list[Provision] = []
    context = {"part": "", "crossheading": "", "schedule": "", "schedule_heading": ""}
    seen_body = seen_bill = False
    quoted = 0
    try:
        for event, elem in ET.iterparse(io.BytesIO(raw), events=("start", "end")):
            tag = local(elem.tag)
            if event == "start":
                if not stack and tag != "akomaNtoso":
                    raise AknError("akn_root")
                if len(stack) == 1 and tag == "bill":
                    seen_bill = True
                if len(stack) == 2 and tag == "body" and stack[1][0] == "bill":
                    seen_body = True
                if tag == "quotedStructure":
                    quoted += 1
                stack.append((tag, dict(elem.attrib)))
                continue
            stack.pop()
            parent = stack[-1] if stack else ("", {})
            if tag == "quotedStructure":
                quoted -= 1
                continue
            in_body = len(stack) >= 2 and stack[1][0] == "bill" and len(stack) >= 3 and stack[2][0] == "body"
            if tag == "FRBRdate" and elem.get("name") == "published":
                published.append(elem.get("date") or "")
            elif tag == "TLCConcept" and elem.get("eId") == "varBillTitle":
                title = _clean(elem.get("showAs") or "") or None
            elif tag == "TLCProcess" and elem.get("eId") == "varStageVersion":
                stage = _clean(elem.get("showAs") or "") or None
            if not in_body or quoted:
                continue
            if tag == "heading" and parent[0] == "part":
                context["part"] = _inline(elem)
            elif tag == "heading" and parent[0] == "hcontainer" and parent[1].get("name") == "crossheading":
                context["crossheading"] = _inline(elem)
            elif tag == "num" and parent[0] == "hcontainer" and parent[1].get("name") == "schedule":
                context["schedule"] = _digits(_inline(elem))
            elif tag == "heading" and parent[0] == "hcontainer" and parent[1].get("name") == "schedule":
                context["schedule_heading"] = _inline(elem)
            elif tag == "hcontainer" and elem.get("name") == "schedule":
                context["schedule"] = context["schedule_heading"] = ""
                elem.clear()
            elif tag == "hcontainer" and elem.get("name") == "crossheading":
                context["crossheading"] = ""
            elif (tag == "section" and elem.get("class") == "prov1") or tag == "clause":
                number, heading, text, refs = render(elem)
                number = _digits(number)
                if number and text:
                    provisions.append(Provision(f"clause/{number}", number, heading, text, "clause",
                                                " / ".join(filter(None, (context["part"], context["crossheading"]))),
                                                refs[:20], len(provisions)))
                elem.clear()
            elif tag == "paragraph" and elem.get("class") == "schProv1" and context["schedule"]:
                number, heading, text, refs = render(elem)
                number = _digits(number)
                if number and text:
                    ref = f"schedule/{context['schedule']}/paragraph/{number}"
                    provisions.append(Provision(ref, number, heading, text, "schedule_paragraph",
                                                " / ".join(filter(None, (f"Schedule {context['schedule']}",
                                                                         context["schedule_heading"],
                                                                         context["crossheading"]))),
                                                refs[:20], len(provisions)))
                elem.clear()
            if len(provisions) > MAX_PROVISIONS:
                raise AknError("too_many_provisions")
    except ET.ParseError as error:
        raise xmlsafe.UnsafeXML("parse_error") from error
    if not seen_bill or not seen_body:
        raise AknError("akn_shape")
    days = {frbr_day(value) for value in published}
    frbr_date = reason = None
    if not published:
        reason = "absent"
    elif any(found is None for found, _ in days):
        reason = next(why for found, why in days if found is None)
    elif len({found for found, _ in days}) != 1:
        reason = "inconsistent"
    else:
        frbr_date = next(iter(days))[0]
    seen: set[str] = set()
    unique = []
    for item in provisions:
        if item.ref in seen:
            raise AknError("duplicate_provision")
        seen.add(item.ref)
        unique.append(item)
    return BillPrint(title, frbr_date, reason, stage, unique, "akn")


# ---------------------------------------------------------------------------------------------------------------
# Plain text (PDF, HTML, TXT prints)

_UK_CLAUSE_LINE = re.compile(r"^\s*(?:Clause\s+)?(\d{1,3}[A-Z]{0,2})\s{1,4}([A-Z][^\n]{2,160}?)\s*$")
_UK_SCHEDULE_LINE = re.compile(r"^\s*SCHEDULES?\b|^\s*Schedule\s+\d+\s*$", re.IGNORECASE)
_ES_ARTICLE_LINE = re.compile(r"^\s*Art[íi]culo\s+(\d{1,3})(?:\s*(bis|ter|quater))?\s*\.?\s*(.*)$", re.IGNORECASE)
_ES_DISPOSITION_LINE = re.compile(
    r"^\s*Disposici[oó]n\s+(adicional|transitoria|final|derogatoria)\s*([a-záéíóúñ]+)?\s*\.?\s*(.*)$", re.IGNORECASE)
_MARGIN_NUMBER = re.compile(r"^\s*\d{1,3}\s*$")


def _number_value(number: str) -> tuple[int, str]:
    match = re.match(r"(\d+)([A-Z]*)", number)
    return (int(match.group(1)), match.group(2)) if match else (0, "")


def split_uk(text: str) -> list[Provision]:
    """Clauses of a UK Bill print in plain text: '<n> <Heading>' lines, numbered in sequence from 1, each followed by
    its body. A heading line out of sequence is body text; schedules end the clause run."""
    lines = [line.rstrip() for line in str(text or "").replace("\r", "").split("\n")]
    provisions: list[Provision] = []
    current: dict | None = None
    expected = 1
    for index, line in enumerate(lines):
        if _UK_SCHEDULE_LINE.match(line) and provisions:
            break
        match = _UK_CLAUSE_LINE.match(line)
        if match:
            value, suffix = _number_value(match.group(1))
            nxt = next((other.strip() for other in lines[index + 1:index + 4] if other.strip()
                        and not _MARGIN_NUMBER.match(other)), "")
            plausible = (value == expected or (suffix and value == expected - 1)) and (
                nxt.startswith("(1)") or nxt[:1].isupper() or nxt[:1] == "(")
            if plausible and not match.group(2).rstrip().endswith((".", ";", ",")):
                if current:
                    provisions.append(_close(current, len(provisions)))
                current = {"number": match.group(1), "heading": match.group(2).strip(), "body": []}
                expected = value + 1
                continue
        if current is not None and line.strip() and not _MARGIN_NUMBER.match(line):
            current["body"].append(line.strip())
    if current:
        provisions.append(_close(current, len(provisions)))
    return [item for item in provisions if item.text]


def _close(current: dict, order: int, *, kind: str = "clause", ref: str | None = None) -> Provision:
    body = "\n".join(current["body"])
    number = current["number"]
    return Provision(ref or f"clause/{number}", number, current["heading"], body, kind, "", [], order)


def split_es(text: str) -> list[Provision]:
    """Articles ('Artículo N.') and dispositions of a Spanish Bill (BOCG) in plain text; each number once."""
    from .cite import _ordinal

    lines = [line.rstrip() for line in str(text or "").replace("\r", "").split("\n")]
    provisions: list[Provision] = []
    current: dict | None = None
    seen: set[str] = set()
    for line in lines:
        article = _ES_ARTICLE_LINE.match(line)
        disposition = _ES_DISPOSITION_LINE.match(line) if not article else None
        ref = heading = number = None
        if article:
            number = article.group(1) + (article.group(2).lower() if article.group(2) else "")
            ref, heading = f"article/{number}", article.group(3).strip()
        elif disposition:
            kind = disposition.group(1).lower()
            ordinal = _ordinal(disposition.group(2)) if disposition.group(2) else ("unica" if kind == "derogatoria" else None)
            if ordinal:
                number = f"{kind} {ordinal}"
                ref, heading = f"disposicion/{kind}/{ordinal}", disposition.group(3).strip()
        if ref and ref not in seen:
            seen.add(ref)
            if current:
                provisions.append(_close(current, len(provisions), kind=current["kind"], ref=current["ref"]))
            current = {"number": number, "heading": heading, "body": [], "ref": ref,
                       "kind": "article" if article else "disposicion"}
            continue
        if current is not None and line.strip():
            current["body"].append(line.strip())
    if current:
        provisions.append(_close(current, len(provisions), kind=current["kind"], ref=current["ref"]))
    for item in provisions:  # an article whose heading carries its whole (one-line) text
        if not item.text and item.heading:
            item.text = item.heading
    return [item for item in provisions if item.text]


def split_text(text: str, jurisdiction: str) -> list[Provision]:
    return split_es(text) if jurisdiction == "es" else split_uk(text)
