"""Lords amendment papers (Bills API `publicationType` 7): explicit, verified paper membership for the replay rule.

Plan 1.3 admits a tabled amendment on a mid-stage replay when one Lords amendment paper published by `as_of` lists
it. The Bills API has no structured membership, so the only proof is the paper itself: a PDF served by the API host
(Commons papers are links to challenged hosts and are never fetched). Probed on 2026-12-09 (Bill 4125, papers 67195,
67214, 67283, 67374), a marshalled list or supplementary paper prints, on its first page, the Bill's title and
"... TO BE MOVED ON REPORT" (or "IN GRAND COMMITTEE", "ON THIRD READING"); every amendment as `40_ Clause 6, page 6,
line 18, leave out ...` (a ★ before the underscore marks a new or altered amendment); and, on its first and last pages,
the paper reference `59/2 HL Bill 1—R—I` and the printed date. Running lists print no amendment numbers (`★_ ...`):
nothing in them can be matched, so they are never downloaded.

An amendment is a member of a paper only when everything agrees: the paper's own print number is the print the
amendment was tabled against, its own stage words are the amendment's stage, exactly one entry carries the amendment's
printed number (letter suffix included), that entry's `Clause N, page P, line L` is the amendment's location, and the
entry's whole wording equals the amendment's text (whitespace aside), long enough to identify it. A paper's title,
stage, date, a short phrase or a number alone never prove anything; any other layout is skipped.

Parsing (pure, in a worker thread under the global parse slot) is bounded by bytes, pages and characters.
"""

from __future__ import annotations

import io
import re
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field

from .http import CAPS
from .slots import ParseCancelled

MAX_BYTES = CAPS["bills_paper"]
MAX_PAGES = 80
MAX_CHARS = 500_000
MIN_MATCH_CHARS = 40           # whitespace-free characters of the whole amendment text
MIN_WORDING_CHARS = 15         # ... of which this many after the `Clause N, page P, line L,` location

_MONTHS = {name: number for number, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"), start=1)}
_DATE_LINE = re.compile(r"^(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})$")
_ENTRY = re.compile(r"^(\d{1,3}[A-Z]{0,2})\s*★?\s*_\s*(.*)$")
_REFERENCE = re.compile(r"^\d{1,3}/\d{1,2}\s+HL\s+Bill\s+(\d{1,4})\b")
# "Clause 6, page 6, line 17, ..." or "Clause 7, page 7, leave out lines 18 to 22 ..." (the location is the first line)
_LOCATION = re.compile(r"^\s*clause\s+(\d+)\s*,\s*page\s+(\d+)\s*,\s*(?:line\s+(\d+)\s*,?|(?=leave\s+out\s+lines?\s+(\d+)))",
                       re.IGNORECASE)
_STAGE = re.compile(r"TO BE MOVED\s+(?:ON|IN)\s+(REPORT|THIRD READING|GRAND COMMITTEE|COMMITTEE(?: OF THE WHOLE HOUSE)?)\b")
_HEADING = re.compile(r"^(?:(?:Before|After)\s+)?(?:Clause|Schedule)\s+\d+[A-Z]?(?:\s+Amendment\s+No\.?)?$|"
                      r"^(?:Title|Amendment\s+No\.?)$")
_MARGIN = re.compile(r"^(?:[1-9]?[05])\s+(?=\()")    # a printed line number before "(e) ..." in quoted text


class PaperError(Exception):
    """A paper we cannot read safely (not a PDF, encrypted, over a cap)."""


@dataclass(frozen=True)
class Entry:
    number: str
    location: tuple[int, int, int] | None
    text: str          # the whole printed wording, squashed (`squash`)


@dataclass(frozen=True)
class Paper:
    print_number: str  # 'hl bill 1'
    stage: str         # 'report' | 'committee' | 'third'
    printed_date: str  # ISO
    title: str         # the Bill title printed in the header
    entries: dict[str, tuple[Entry, ...]] = field(default_factory=dict)


def squash(text: str | None) -> str:
    """Comparison form: NFKC, straight quotes and hyphens, no ★ or rule marks, case-folded, whitespace removed."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    for chars, plain in (("‘’‛′", "'"), ("“”„″", '"'),
                         ("‐‑‒–—―−", "-")):
        for char in chars:
            value = value.replace(char, plain)
    value = value.replace("★", "").replace("_", "")
    return re.sub(r"\s+", "", value.casefold())


def stage_kind(description: str | None) -> str | None:
    """'report' | 'committee' | 'third' for a Lords stage description; None for any stage a paper cannot prove."""
    value = " ".join(str(description or "").casefold().split())
    if "report" in value:
        return "report"
    if "3rd reading" in value or "third reading" in value:
        return "third"
    if "committee" in value:
        return "committee"
    return None


def location(text: str | None) -> tuple[int, int, int] | None:
    match = _LOCATION.match(str(text or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or match.group(4))


def _iso(match: re.Match) -> str | None:
    month = _MONTHS.get(match.group(2).casefold())
    if not month:
        return None
    day = int(match.group(1))
    return f"{int(match.group(3)):04d}-{month:02d}-{day:02d}" if 1 <= day <= 31 else None


def _pages(raw: bytes, cancel: threading.Event) -> list[str]:
    if len(raw) > MAX_BYTES:
        raise PaperError("bytes")
    if not raw.startswith(b"%PDF-"):
        raise PaperError("not_pdf")
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise PaperError("encrypted")
        count = len(reader.pages)
    except PaperError:
        raise
    except Exception as error:  # noqa: BLE001 - a malformed PDF is skipped, never a server fault
        raise PaperError(type(error).__name__) from error
    if count > MAX_PAGES:
        raise PaperError("pages")
    pages, total = [], 0
    for number in range(count):
        if cancel.is_set():
            raise ParseCancelled()
        try:
            text = reader.pages[number].extract_text() or ""
        except Exception as error:  # noqa: BLE001
            raise PaperError(type(error).__name__) from error
        total += len(text)
        if total > MAX_CHARS:
            raise PaperError("chars")
        pages.append(text)
    return pages


def _furniture(line: str, title: str) -> bool:
    """Running heads and folios: the Bill title (with or without a page number), "[HL]", a bare number."""
    if re.fullmatch(r"\d{1,3}", line):
        return True
    bare = squash(re.sub(r"^\d{1,3}\s+|\s+\d{1,3}$", "", line))
    return len(bare) >= 4 and bare in title


def _stop(line: str) -> bool:
    plain = line.replace("’", "'").casefold()
    if "explanatory statement" in plain or plain.startswith("the above-named"):
        return True
    if _HEADING.match(line) or _DATE_LINE.match(line) or _REFERENCE.match(line):
        return True
    # A sponsor ("LORD HENDY OF RICHMOND HILL") or a heading in capitals ("MARSHALLED", "TO BE MOVED")
    return bool(re.search(r"[A-Z]{4}", line)) and not re.search(r"[a-z]", line)


def parse(raw: bytes, cancel: threading.Event) -> Paper | None:
    """The numbered entries of one Lords amendment paper, or None when its layout is not the one probed."""
    pages = _pages(raw, cancel)
    if not pages:
        return None
    lines = [[" ".join(line.split()) for line in page.splitlines()] for page in pages]
    lines = [[line for line in page if line] for page in lines]
    head: list[str] = []
    for line in lines[0]:
        if re.search(r"[A-Z]{4}", line) and not re.search(r"[a-z]", line):
            break
        head.append(line)
    title = " ".join(head)
    if not title or len(head) > 4:
        return None
    squashed_title = squash(title)
    whole = "\n".join("\n".join(page) for page in lines)
    stages = {match.group(1).split()[0] for match in _STAGE.finditer(" ".join(whole.split()))}
    stages = {"third" if stage == "THIRD" else "committee" if stage in {"GRAND", "COMMITTEE"} else "report"
              for stage in stages}
    references = {match.group(1) for page in lines for line in page if (match := _REFERENCE.match(line))}
    # The printed date sits in the colophon on the last page ("9 July 2026" above "PUBLISHED BY AUTHORITY ...")
    dates = {when for line in lines[-1] if (match := _DATE_LINE.match(line)) and (when := _iso(match))}
    if len(stages) != 1 or len(references) != 1 or len(dates) != 1:
        return None
    entries: dict[str, list[Entry]] = {}
    number, body = None, []

    def close():
        if number is not None:
            text = " ".join(body)
            entries.setdefault(number, []).append(Entry(number, location(text), squash(text)))

    for page in lines:
        if cancel.is_set():
            raise ParseCancelled()
        for line in page:
            if _furniture(line, squashed_title):
                continue
            match = _ENTRY.match(line)
            if match:
                close()
                number, body = match.group(1), [match.group(2)]
                continue
            if number is None:
                continue
            if _stop(line):
                close()
                number, body = None, []
                continue
            body.append(_MARGIN.sub("", line))
    close()
    if not entries:
        return None
    return Paper(print_number=f"hl bill {references.pop()}", stage=stages.pop(), printed_date=dates.pop(),
                 title=title, entries={key: tuple(value) for key, value in entries.items()})


def member(paper: Paper, *, number: str | None, text: str | None, where: tuple[int, int, int] | None,
           print_number: str | None, stage: str | None) -> bool:
    """True only when `paper` explicitly lists this amendment (see the module docstring)."""
    if not (number and text and where and print_number and stage):
        return False
    if paper.print_number != print_number or paper.stage != stage:
        return False
    found = paper.entries.get(str(number).strip())
    if not found or len(found) != 1:
        return False
    entry = found[0]
    wanted = squash(text)
    if entry.location != where or location(text) != where:
        return False
    prefix = _LOCATION.match(text)
    wording = squash(text[prefix.end():]) if prefix else ""
    return len(wanted) >= MIN_MATCH_CHARS and len(wording) >= MIN_WORDING_CHARS and entry.text == wanted


# ---------------------------------------------------------------------------------------------------------------
# A small per-process cache of parsed papers (two replays of one Bill never download the same paper twice)

_cache: OrderedDict[str, Paper | None] = OrderedDict()
_cache_lock = threading.Lock()
CACHE_PAPERS = 4


def cached(key: str) -> tuple[bool, Paper | None]:
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return True, _cache[key]
    return False, None


def remember(key: str, paper: Paper | None) -> None:
    with _cache_lock:
        _cache[key] = paper
        _cache.move_to_end(key)
        while len(_cache) > CACHE_PAPERS:
            _cache.popitem(last=False)


def clear() -> None:
    with _cache_lock:
        _cache.clear()
