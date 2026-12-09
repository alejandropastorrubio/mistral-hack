"""Deterministic citation grammar for UK and Spanish provisions.

A `CitationRef` is produced only from text the speaker actually said: the claim's `quote` or a bounded window of the
turn around it. Model output never produces a ref: `ContextNote.term` is only a candidate that must be located
verbatim, `claim["argument"]` may only bind a title to a provision already located, and `ContextNote.explanation`
is never read.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from despatch.analysis.postprocess import locate_quote

logger = logging.getLogger("despatch.factcheck.statute")

MAX_REFS = 3
TURN_WINDOW = 600
NOTE_KINDS = frozenset({"law", "bill", "decree"})


@dataclass(frozen=True)
class CitationRef:
    jurisdiction: Literal["uk", "es"]
    instrument: Literal["bill", "act", "si", "ley", "lo", "rdl", "rd", "rdleg"]
    title: str | None          # "Online Safety Act 2023", "Ley 12/2023" (normalised display form)
    year: int | None
    number: str | None         # Act chapter / SI number / "12/2023"
    path: tuple[str, ...]      # ("section","86","1","e") | ("clause","44","6","b") | ("article","18","2","a") ...
    surface: str               # exact text located in the quote or turn (logs and labels only)
    origin: Literal["quote", "turn", "sitting_bill"]
    as_passed: bool = False    # the claim is explicitly about the original (enacted / made) text
    range_end: str | None = None  # "sections 86 to 88": first section fetched, the rest only hinted
    definition: bool = False   # a title-only definition claim mapped to the Act's verified interpretation section


# ---------------------------------------------------------------------------------------------------------------
# Shared pieces

_NUM = r"(\d{1,4}[A-Z]{0,3})"
_SUBS = r"((?:\s?\([0-9A-Za-z]{1,5}\))*)"
_SUB_ITEM = re.compile(r"\(([0-9A-Za-z]{1,5})\)")
_COMMA_SUBS = r"(?:,?\s*(?i:subsection)\s*\(([0-9A-Za-z]{1,5})\))?(?:,?\s*(?i:paragraph)\s*\(([0-9A-Za-z]{1,5})\))?"
_RANGE = r"(?:\s*(?:(?i:to)|-|–)\s*(\d{1,4}[A-Z]{0,3})\b)?"
_LB = r"(?<![\w'’])"
# "As originally enacted" counts only when it is attached to the cited provision (right after it, or after the title
# bound to it), or as "the original text of" right before it. "As made clear by section 86" never asks for old text.
_AS_PASSED_AFTER = {
    "uk": re.compile(
        r"^\s*,?\s*(?:as\s+(?:it\s+was\s+)?(?:originally\s+|first\s+)?(?:enacted|made|passed)|in\s+its\s+original\s+"
        r"(?:form|text|wording|version)|when\s+(?:it\s+was\s+)?(?:first|originally)\s+(?:enacted|made|passed))\b"
        r"(?!\s+(?:clear|plain|explicit|evident|obvious|out|sure|known|public|available|law|good|possible|up)\b)",
        re.IGNORECASE),
    "es": re.compile(
        r"^\s*,?\s*(?:en\s+su\s+(?:redacci[oó]n|versi[oó]n|texto)\s+original|(?:en\s+el\s+)?texto\s+original|"
        r"seg[uú]n\s+su\s+redacci[oó]n\s+original|tal\s+(?:y\s+)?como\s+(?:se\s+aprob[oó]|fue\s+aprobad[oa]))\b",
        re.IGNORECASE),
}
_AS_PASSED_BEFORE = {
    "uk": re.compile(r"\b(?:the\s+)?(?:original|as[-\s]enacted|as[-\s]made)\s+(?:text|wording|version|form)\s+of\s+"
                     r"(?:the\s+)?$", re.IGNORECASE),
    "es": re.compile(r"\b(?:la\s+|el\s+)?(?:redacci[oó]n|versi[oó]n|texto)\s+original\s+(?:del?|de\s+la)\s+$",
                     re.IGNORECASE),
}


@dataclass
class _Found:
    start: int
    end: int
    kind: str                  # provision family
    path: tuple[str, ...]
    range_end: str | None = None


@dataclass
class _Title:
    start: int
    end: int
    instrument: str
    title: str
    year: int | None
    number: str | None


def _subs(raw: str | None, *extra: str | None) -> tuple[str, ...]:
    found = tuple(_SUB_ITEM.findall(raw or ""))
    return found + tuple(item for item in extra if item)


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


# ---------------------------------------------------------------------------------------------------------------
# UK grammar

_UK_SECTION = re.compile(_LB + r"(?i:sections?|ss?\.?)\s*" + _NUM + r"\b" + _SUBS + _COMMA_SUBS + _RANGE)
_UK_CLAUSE = re.compile(_LB + r"((?i:new\s+))?(?i:clauses?|cl\.)\s*" + _NUM + r"\b" + _SUBS + _COMMA_SUBS)
_UK_SCHEDULE = re.compile(_LB + r"(?i:schedule|sch\.?)\s*(\d{1,3}[A-Z]{0,2})\b(?:,?\s*(?i:paragraph|para\.?)\s*"
                          + _NUM + r"\b" + _SUBS + r")?")
_UK_PARA_OF_SCHEDULE = re.compile(_LB + r"(?i:paragraph|para\.?)\s*" + _NUM + r"\b" + _SUBS
                                  + r"\s+(?i:of)\s+(?i:schedule|sch\.?)\s*(\d{1,3}[A-Z]{0,2})\b")
_UK_SI_PROVISION = re.compile(_LB + r"(?i:(regulations?|regs?\.?|articles?|arts?\.|rules?))\s*" + _NUM + r"\b" + _SUBS)
_UK_SI_NUMBER = re.compile(r"(?<![\w])(?i:S\.?\s?I\.?)\s*(\d{4})\s*(?:/\s*|(?i:No\.?)\s*)(\d{1,5})\b")
_UK_TITLE_END = re.compile(r"\b(Act|Regulations|Order|Rules)\s+(\d{4})\b(?:\s*\((?i:c\.?)\s*(\d{1,3})\))?")
_UK_BILL_END = re.compile(r"\bBill(?:\s*\[HL\])?")
_TOKEN = re.compile(r"\(?[\w’'\-\.]+\)?,?")
_CONNECTORS = frozenset({"and", "of", "the", "for", "to", "in", "on", "with", "by", "from", "at", "etc", "etc.", "&"})
_STOP = frozenset({  # capitalised sentence words that never start a title
    "under", "this", "that", "these", "those", "according", "section", "sections", "clause", "clauses", "schedule",
    "regulation", "article", "rule", "but", "so", "if", "when", "since", "as", "our", "their", "his", "her", "its",
    "my", "your", "we", "they", "he", "she", "it", "because", "although", "unlike", "through", "via", "following",
    "after", "before", "during", "despite", "without", "within", "is", "was", "has", "have", "i", "mr", "mrs", "ms",
    "s", "ss", "s.", "ss.", "sch.", "reg.", "regs.", "art.", "cl.", "yes", "no", "now", "today", "here", "there",
})
_SI_KIND = {"regulations": "regulation", "order": "article", "rules": "rule"}


def _title_start(text: str, end: int, limit: int = 16) -> int | None:
    """Walk back from the title keyword over Title-case words, lowercase connectors and parenthesised parts."""
    start = None
    depth = 0
    for count, token in enumerate(reversed(list(_TOKEN.finditer(text[:end])))):
        raw = token.group()
        if raw.endswith(",") and depth == 0:
            break  # a comma outside parentheses ends the run ("Online Safety Act 2023, s. 86" binds separately)
        word = raw.rstrip(",")
        if word.endswith(")"):
            depth += 1
        core = word.strip("()")
        if word.startswith("("):
            depth = max(0, depth - 1)
        if not core:
            break
        lowered = core.lower()
        if lowered in _CONNECTORS:
            if start is None:
                break
            start = token.start()
            continue
        if lowered in _STOP:
            break
        paren_number = word.endswith(")") and core.isdigit() and bool(re.search(r"\(No\.?\s*$", text[:token.start()]))
        if not (core[:1].isupper() or paren_number):
            break
        start = token.start()
        if count + 1 >= limit:
            break
    if start is None:
        return None
    while True:  # leading connectors ("of the ...") are not part of a title
        match = re.match(r"(?:and|of|the|for|to|in|on|with|by|from|at|&)\s+", text[start:end], re.IGNORECASE)
        if not match:
            break
        start += match.end()
    return start if start < end else None


def uk_titles(text: str) -> list[_Title]:
    titles: list[_Title] = []
    for match in _UK_TITLE_END.finditer(text):
        start = _title_start(text, match.start())
        if start is None:
            continue
        name = " ".join(text[start:match.end(2)].split())
        if not re.match(r"[A-Z(]", name):
            continue
        keyword = match.group(1)
        instrument = "act" if keyword == "Act" else "si"
        titles.append(_Title(start, match.end(), instrument, name, int(match.group(2)), match.group(3)))
    for match in _UK_BILL_END.finditer(text):
        start = _title_start(text, match.start())
        if start is None:
            continue
        name = " ".join(text[start:match.end()].split())
        if re.match(r"[A-Z]", name) and len(name.split()) >= 2:
            titles.append(_Title(start, match.end(), "bill", name, None, None))
    for match in _UK_SI_NUMBER.finditer(text):
        titles.append(_Title(match.start(), match.end(), "si", f"S.I. {match.group(1)}/{int(match.group(2))}",
                             int(match.group(1)), str(int(match.group(2)))))
    titles.sort(key=lambda item: item.start)
    return titles


def uk_provisions(text: str, titles: list[_Title]) -> list[_Found]:
    spans = [(title.start, title.end) for title in titles]
    found: list[_Found] = []

    def add(item: _Found) -> None:
        if any(_overlaps((item.start, item.end), span) for span in spans):
            return
        if any(_overlaps((item.start, item.end), (other.start, other.end)) for other in found):
            return
        found.append(item)

    for match in _UK_PARA_OF_SCHEDULE.finditer(text):
        add(_Found(match.start(), match.end(), "schedule",
                   ("schedule", match.group(3), "paragraph", match.group(1), *_subs(match.group(2)))))
    for match in _UK_SCHEDULE.finditer(text):
        if match.group(2):
            add(_Found(match.start(), match.end(), "schedule",
                       ("schedule", match.group(1), "paragraph", match.group(2), *_subs(match.group(3)))))
    for match in _UK_CLAUSE.finditer(text):
        head = "new_clause" if match.group(1) else "clause"
        add(_Found(match.start(), match.end(), "clause", (head, match.group(2), *_subs(match.group(3), match.group(4), match.group(5)))))
    for match in _UK_SECTION.finditer(text):
        add(_Found(match.start(), match.end(), "section",
                   ("section", match.group(1), *_subs(match.group(2), match.group(3), match.group(4))), match.group(5)))
    for match in _UK_SI_PROVISION.finditer(text):
        word = match.group(1).lower().rstrip(".")
        head = "regulation" if word.startswith("reg") else "article" if word.startswith("art") else "rule"
        add(_Found(match.start(), match.end(), head, (head, match.group(2), *_subs(match.group(3)))))
    found.sort(key=lambda item: item.start)
    return found


def _uk_compatible(found: _Found, title: _Title) -> bool:
    if title.instrument == "bill":
        return found.kind in {"clause", "section", "schedule"}
    if found.kind == "clause":
        return False
    if title.instrument == "act":
        return found.kind in {"section", "schedule"}
    return found.kind in {"regulation", "article", "rule", "schedule"}


# Named instruments the grammar cannot resolve (no year or number): "the Human Rights Act", "the European Convention
# on Human Rights", "la Constitución". A provision attached to one never binds to another title, and one standing between
# a provision and an earlier title breaks that binding (fail closed).
_UK_NAMED = re.compile(r"(?<![\w])((?:[A-Z][\w'’\-]*\s+(?:(?:and|of|for|on|in|the|to|&)\s+)*){0,8})"
                       r"(Act|Bill|Regulations|Order|Rules|Convention|Constitution|Treaty|Charter|Code|Directive)\b")
_UK_SELF_NAMING = frozenset({"convention", "constitution", "treaty", "charter", "directive"})
_UK_ANAPHORIC = _STOP | frozenset({"the", "government", "government's", "same", "said", "above", "present", "new",
                                   "original", "whole", "relevant", "principal", "parent"})
_UK_ATTACHED = re.compile(r"^\s*,?\s*(?:of|under)\s+(?:the\s+)?(?=\S)")
_UK_ACRONYM = re.compile(r"[A-Z]{2,6}\b")
_ES_NAMED = re.compile(
    r"(?<![\w])(?:Constituci[oó]n(?:\s+Espa[nñ]ola)?|C[oó]digo\s+(?:de\s+)?[A-ZÁÉÍÓÚ][\wáéíóúñ]+|"
    r"Estatuto\s+(?:de|del)\s+[\wÁÉÍÓÚáéíóúñ]+|Ley\s+(?:Org[aá]nica\s+)?(?:de|del|sobre|para|General)\s+[\wÁÉÍÓÚáéíóúñ]+|"
    r"Reglamento\s+(?:\(?(?:UE|CE)\)?|de|del|General)|Directiva\b|Tratado\s+[\wÁÉÍÓÚáéíóúñ]+|Carta\s+[\wÁÉÍÓÚáéíóúñ]+|"
    r"CE|TFUE|TUE|CEDH|LEC|LECrim|LGT|LBRL)(?![\w])")
_ES_ATTACHED = re.compile(r"^\s*,?\s*(?:(?:de\s+(?:la|las|los|el)|del|de)\s+)?(?=\S)", re.IGNORECASE)


def _named_mentions(text: str, titles: list[_Title], jurisdiction: str) -> list[tuple[int, int]]:
    """Spans of named instruments the grammar did not recognise as titles."""
    spans = [(title.start, title.end) for title in titles]
    found: list[tuple[int, int]] = []
    if jurisdiction == "uk":
        for match in _UK_NAMED.finditer(text):
            words = [word.strip("(),").casefold() for word in match.group(1).split()]
            meaningful = [word for word in words if word[:1].isalpha() and word not in _UK_ANAPHORIC
                          and word not in _CONNECTORS]
            if meaningful or match.group(2).casefold() in _UK_SELF_NAMING:
                start = match.start() + (len(match.group(1)) - len(match.group(1).lstrip()))
                found.append((start, match.end()))
    else:
        found = [(match.start(), match.end()) for match in _ES_NAMED.finditer(text)]
    return [span for span in found if not any(_overlaps(span, other) for other in spans)]


def _attached_elsewhere(text: str, found: _Found, named: list[tuple[int, int]], jurisdiction: str) -> bool:
    """The provision is explicitly attached to a named instrument the grammar could not resolve ("section 3 of the
    Human Rights Act", "artículo 155 de la Constitución", "section 3 of the HRA")."""
    lead = (_UK_ATTACHED if jurisdiction == "uk" else _ES_ATTACHED).match(text[found.end:])
    if lead is None:
        return False
    at = found.end + lead.end()
    if any(start == at for start, _ in named):
        return True
    return jurisdiction == "uk" and bool(_UK_ACRONYM.match(text, at))


_ADJACENT_AFTER = re.compile(r"^\s*,?\s*(?:of|under|in|to)\s+(?:the\s+)?$", re.IGNORECASE)
_ADJACENT_BEFORE = re.compile(r"^\s*,?\s*$")

# ---------------------------------------------------------------------------------------------------------------
# Spanish grammar

_ORDINALS = {
    "primera": 1, "primero": 1, "segunda": 2, "segundo": 2, "tercera": 3, "tercero": 3, "cuarta": 4, "quinta": 5,
    "sexta": 6, "séptima": 7, "septima": 7, "octava": 8, "novena": 9, "décima": 10, "decima": 10,
    "undécima": 11, "undecima": 11, "duodécima": 12, "duodecima": 12, "decimotercera": 13, "decimocuarta": 14,
    "decimoquinta": 15, "decimosexta": 16, "decimoséptima": 17, "decimoseptima": 17, "decimoctava": 18,
    "decimonovena": 19, "vigésima": 20, "vigesima": 20, "única": "unica", "unica": "unica",
}
_ES_NORM = re.compile(
    r"(?<![\w])((?i:ley\s+org[aá]nica)|L\.?\s?O\.?|(?i:real\s+decreto[\s-]+ley)|R\.?\s?D\.?\s?L\.?|"
    r"(?i:real\s+decreto\s+legislativo)|R\.?\s?D\.?\s?Leg\.?|RD\s+(?i:legislativo)|(?i:real\s+decreto)|R\.?\s?D\.?|"
    r"(?i:ley))\s+(\d{1,4})\s*/\s*(\d{4})(\s*,\s*de\s+\d{1,2}\s+de\s+[a-záéíóú]+)?")
_ES_ACRONYMS = {  # version 2026-12: short, explicit, never guessed
    "LOPDGDD": ("lo", "3/2018"),
    "LOREG": ("lo", "5/1985"),
    "LOPJ": ("lo", "6/1985"),
    "LPAC": ("ley", "39/2015"),
    "LRJSP": ("ley", "40/2015"),
    "Código Penal": ("lo", "10/1995"),
    "Estatuto de los Trabajadores": ("rdleg", "2/2015"),
}
_ES_ACRONYM_RE = re.compile(r"(?<![\w])(" + "|".join(re.escape(key) for key in _ES_ACRONYMS) + r")(?![\w])")
_ES_ARTICLE = re.compile(r"(?<![\w])(?i:art[íi]culos?|arts?\.)\s*(\d{1,4})(?:\s*(?i:(bis|ter|quater|quinquies|sexies)))?"
                         r"((?:\.\d{1,3})*)(?:\.?\s*([a-zñ])\))?")
_ES_DISPOSITION = re.compile(r"(?i:disposici[oó]n)\s+(?i:(adicional|transitoria|final|derogatoria))"
                             r"(?:\s+((?i:" + "|".join(sorted(_ORDINALS, key=len, reverse=True)) + r")|\d{1,2}\s*[ªa]?))?")
_ES_DISPOSITION_ABBR = re.compile(r"(?<![\w])(DA|DT|DF|DD)\s*(\d{1,2})\s*ª?(?![\w])")
_DISPOSITION_ABBR = {"DA": "adicional", "DT": "transitoria", "DF": "final", "DD": "derogatoria"}
_ES_INSTRUMENT = (
    (re.compile(r"(?i:ley\s+org[aá]nica)|L\.?\s?O\.?$"), "lo"),
    (re.compile(r"(?i:real\s+decreto[\s-]+ley)|R\.?\s?D\.?\s?L\.?$"), "rdl"),
    (re.compile(r"(?i:real\s+decreto\s+legislativo)|R\.?\s?D\.?\s?Leg\.?|RD\s+(?i:legislativo)"), "rdleg"),
    (re.compile(r"(?i:real\s+decreto)|R\.?\s?D\.?$"), "rd"),
    (re.compile(r"(?i:ley)$"), "ley"),
)
ES_DISPLAY = {"ley": "Ley", "lo": "Ley Orgánica", "rdl": "Real Decreto-ley", "rd": "Real Decreto",
              "rdleg": "Real Decreto Legislativo"}


def _es_instrument(word: str) -> str | None:
    compact = " ".join(word.split())
    for pattern, instrument in _ES_INSTRUMENT:
        if pattern.fullmatch(compact):
            return instrument
    return None


def es_titles(text: str) -> list[_Title]:
    titles: list[_Title] = []
    for match in _ES_NORM.finditer(text):
        instrument = _es_instrument(match.group(1))
        if instrument is None:
            continue
        number = f"{int(match.group(2))}/{match.group(3)}"
        titles.append(_Title(match.start(), match.end(), instrument, f"{ES_DISPLAY[instrument]} {number}",
                             int(match.group(3)), number))
    for match in _ES_ACRONYM_RE.finditer(text):
        instrument, number = _ES_ACRONYMS[match.group(1)]
        if any(_overlaps((match.start(), match.end()), (title.start, title.end)) for title in titles):
            continue
        titles.append(_Title(match.start(), match.end(), instrument, f"{ES_DISPLAY[instrument]} {number}",
                             int(number.split("/")[1]), number))
    titles.sort(key=lambda item: item.start)
    return titles


def _ordinal(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().lower().rstrip("ªa").strip()
    if cleaned.isdigit():
        return str(int(cleaned))
    found = _ORDINALS.get(value.strip().lower())
    return str(found) if found is not None else None


def es_provisions(text: str, titles: list[_Title]) -> list[_Found]:
    spans = [(title.start, title.end) for title in titles]
    found: list[_Found] = []
    for match in _ES_ARTICLE.finditer(text):
        if any(_overlaps((match.start(), match.end()), span) for span in spans):
            continue
        number = match.group(1) + (match.group(2).lower() if match.group(2) else "")
        subs = tuple(part for part in (match.group(3) or "").split(".") if part)
        letter = (match.group(4),) if match.group(4) else ()
        found.append(_Found(match.start(), match.end(), "article", ("article", number, *subs, *letter)))
    for match in _ES_DISPOSITION.finditer(text):
        kind = match.group(1).lower()
        ordinal = _ordinal(match.group(2)) if match.group(2) else ("unica" if kind == "derogatoria" else None)
        if ordinal is None:
            continue
        found.append(_Found(match.start(), match.end(), "disposicion", ("disposicion", kind, ordinal)))
    for match in _ES_DISPOSITION_ABBR.finditer(text):
        if any(_overlaps((match.start(), match.end()), (item.start, item.end)) for item in found):
            continue
        found.append(_Found(match.start(), match.end(), "disposicion",
                            ("disposicion", _DISPOSITION_ABBR[match.group(1)], str(int(match.group(2))))))
    found.sort(key=lambda item: item.start)
    return found


# ---------------------------------------------------------------------------------------------------------------
# Binding


_ATTACHED_ELSEWHERE = _Title(-1, -1, "", "", None, None)  # sentinel: bound to an instrument we cannot resolve


def _bind_in_text(text: str, found: _Found, titles: list[_Title], named: list[tuple[int, int]],
                  jurisdiction: str) -> _Title | None:
    """The title this provision belongs to, `_ATTACHED_ELSEWHERE` when it explicitly belongs to an unresolvable named
    instrument, or None (left to the argument / sitting-Bill fallbacks)."""
    compatible = [title for title in titles if jurisdiction == "es" or _uk_compatible(found, title)]
    adjacency = _ADJACENT_AFTER if jurisdiction == "uk" else re.compile(
        r"^\s*,?\s*(?:de\s+la|del|de)\s+$", re.IGNORECASE)
    following = [title for title in compatible if title.start >= found.end and adjacency.match(text[found.end:title.start])]
    if following:
        return following[0]
    if _attached_elsewhere(text, found, named, jurisdiction):
        return _ATTACHED_ELSEWHERE
    preceding_adjacent = [title for title in compatible if title.end <= found.start
                          and _ADJACENT_BEFORE.match(text[title.end:found.start])]
    if preceding_adjacent:
        return preceding_adjacent[-1]
    preceding = [title for title in compatible if title.end <= found.start]
    if not preceding:
        return None
    nearest = preceding[-1]
    if any(nearest.end <= start and end <= found.start for start, end in named):
        return _ATTACHED_ELSEWHERE  # "the X Act 2023 ... under the Human Rights Act, section 3": not X's section 3
    return nearest


def _as_passed_local(text: str, found: _Found, title: _Title | None, jurisdiction: str) -> bool:
    """An explicit, local request for the original text of THIS provision (see `_AS_PASSED_AFTER`)."""
    end = found.end
    if title is not None and title.start >= found.end:
        end = max(end, title.end)
    if _AS_PASSED_AFTER[jurisdiction].match(text[end:end + 120]):
        return True
    return bool(_AS_PASSED_BEFORE[jurisdiction].search(text[max(0, found.start - 80):found.start]))


def _ref(jurisdiction: str, found: _Found, title: _Title, text: str, origin: str, as_passed: bool) -> CitationRef | None:
    path = found.path
    instrument = title.instrument
    if jurisdiction == "uk" and instrument == "bill" and path[0] == "section":
        path = ("clause", *path[1:])  # speakers often say "section" of a Bill
    if jurisdiction == "uk" and instrument != "bill" and path[0] == "new_clause":
        return None
    surface = text[found.start:found.end].strip()
    return CitationRef(jurisdiction, instrument, title.title, title.year, title.number, path, surface, origin,
                       as_passed, found.range_end)


def _texts(claim: dict, turn: str) -> list[tuple[str, str]]:
    quote = str(claim.get("quote") or "").strip()
    texts: list[tuple[str, str]] = []
    if quote:
        texts.append(("quote", quote))
    turn = str(turn or "")
    if turn and quote:
        located = locate_quote(turn, quote)
        if located is not None:
            fragment, offset = located
            centre = offset + len(fragment) // 2
            start = max(0, centre - TURN_WINDOW // 2)
            window = turn[start:start + TURN_WINDOW]
            texts.append(("turn", window))
    return texts


def _located(surface: str, texts: list[tuple[str, str]]) -> bool:
    needle = " ".join(surface.split()).casefold()
    return bool(needle) and any(needle in " ".join(text.split()).casefold() for _, text in texts)


def _bill_from_sitting(active_bills, jurisdiction: str) -> _Title | None:
    bills = [bill for bill in (active_bills or ()) if isinstance(bill, dict) and str(bill.get("title") or "").strip()
             and str(bill.get("jurisdiction") or jurisdiction) == jurisdiction]
    if len(bills) == 1:
        chosen = bills[0]
    else:
        current = [bill for bill in bills if bill.get("current") is True]
        if len(current) != 1:
            return None
        chosen = current[0]
    return _Title(-1, -1, "bill", " ".join(str(chosen["title"]).split()), None,
                  str(chosen.get("bill_id")) if chosen.get("bill_id") is not None else None)


_ES_BILL_AFTER = re.compile(
    r"^(?:\s*(?:,|\.|apartado|párrafo|parrafo|letra|\d+|[a-zñ]\)|\(|\)))*\s*,?\s*(?:del|de\s+la|de\s+este|de\s+esta|de\s+nuestro|"
    r"de\s+nuestra)\s+(?:propio\s+|propia\s+)?(?:proyecto(?:\s+de\s+ley)?|proposici[oó]n(?:\s+de\s+ley)?|iniciativa|"
    r"texto\s+(?:que|del\s+proyecto|de\s+la\s+proposici[oó]n))\b", re.IGNORECASE)
_ES_BILL_BEFORE = re.compile(
    r"\b(?:el|este|del|la|esta|nuestro|nuestra)\s+(?:proyecto(?:\s+de\s+ley)?|proposici[oó]n(?:\s+de\s+ley)?|iniciativa)"
    r"\s*,?\s*(?:en\s+)?su\s*$", re.IGNORECASE)


def _es_bill_wording(text: str, found) -> bool:
    """Whether a bare Spanish article is said to be the Bill's: "el artículo 3 del proyecto (de ley)", "...de la
    proposición", "...de esta iniciativa", or "el proyecto, en su artículo 3"."""
    return bool(_ES_BILL_AFTER.match(text[found.end:found.end + 80])
                or _ES_BILL_BEFORE.search(text[max(0, found.start - 80):found.start]))


def active_titles(text: str, active_bills, jurisdiction: str) -> list[_Title]:
    """The sitting's own Bills, located verbatim (case-insensitive, any whitespace) in `text`. The UK "[HL]" marker
    is optional; the Bill id rides along so a clause binds to exactly that Bill."""
    found: list[_Title] = []
    for bill in active_bills or ():
        if not isinstance(bill, dict) or str(bill.get("jurisdiction") or jurisdiction) != jurisdiction:
            continue
        title = " ".join(str(bill.get("title") or "").split())
        bare = re.sub(r"\s*\[HL\]$", "", title, flags=re.IGNORECASE)
        if len(bare) < 6 or len(bare.split()) < 2:
            continue
        pattern = (r"(?<![\w])" + r"\s+".join(re.escape(word) for word in bare.split())
                   + r"(?:\s*\[HL\])?(?![\w])")
        bill_id = bill.get("bill_id")
        for match in re.finditer(pattern, text, re.IGNORECASE):
            found.append(_Title(match.start(), match.end(), "bill", title, None,
                                str(bill_id) if bill_id not in (None, "") else None))
    return found


def _with_active(titles: list[_Title], active: list[_Title]) -> list[_Title]:
    if not active:
        return titles
    kept = [title for title in titles if not any(_overlaps((title.start, title.end), (item.start, item.end))
                                                 for item in active)]
    return sorted(kept + active, key=lambda item: item.start)


def _grammar(jurisdiction: str):
    return (uk_titles, uk_provisions) if jurisdiction == "uk" else (es_titles, es_provisions)


def refs_for_claim(claim: dict, session=None, active_bills=(), turn: str = "", *,
                   jurisdiction: str | None = None, limit: int | None = MAX_REFS) -> list[CitationRef]:
    """At most `limit` refs (default three; None = all, for callers that drop unfetchable refs before capping), each
    located verbatim in the quote or the ≤600-character turn window around it."""
    claim = claim or {}
    if isinstance(turn, dict):
        turn = str(turn.get("text") or "")
    jurisdiction = (jurisdiction or str(getattr(session, "country", "") or "uk")).lower()
    if jurisdiction not in {"uk", "es"}:
        return []
    find_titles, find_provisions = _grammar(jurisdiction)
    texts = _texts(claim, turn)
    for note in claim.get("context") or []:  # nomination only: located terms are already in `texts`
        if isinstance(note, dict) and note.get("kind") in NOTE_KINDS:
            term = str(note.get("term") or "").strip()
            if term and find_titles(term) and not _located(term, texts):
                logger.info("Citation candidate dropped (note_unlocated): %r", term[:120])
    argument = str(claim.get("argument") or "")
    argument_titles = _with_active(find_titles(argument), active_titles(argument, active_bills, jurisdiction)) \
        if argument else []
    explicit: list[CitationRef] = []
    sitting: list[CitationRef] = []
    titled_only: list[CitationRef] = []
    for origin, text in texts:
        titles = _with_active(find_titles(text), active_titles(text, active_bills, jurisdiction))
        named = _named_mentions(text, titles, jurisdiction)
        provisions = find_provisions(text, titles)
        bound_titles = set()
        for found in provisions:
            surface = text[found.start:found.end][:80]
            title = _bind_in_text(text, found, titles, named, jurisdiction)
            if title is _ATTACHED_ELSEWHERE:
                logger.info("Citation dropped (attached_elsewhere): %r", surface)
                continue
            if title is not None:
                bound_titles.add(id(title))
                ref = _ref(jurisdiction, found, title, text, origin, _as_passed_local(text, found, title, jurisdiction))
                if ref:
                    explicit.append(ref)
                continue
            if named:
                # The speaker named an instrument the grammar cannot resolve: never guess another from the argument
                # or the sitting.
                logger.info("Citation dropped (named_unresolved): %r", surface)
                continue
            as_passed = _as_passed_local(text, found, None, jurisdiction)
            compatible = [item for item in argument_titles if jurisdiction == "es" or _uk_compatible(found, item)]
            if len({item.title for item in compatible}) == 1:
                ref = _ref(jurisdiction, found, compatible[0], text, origin, as_passed)
                if ref:
                    explicit.append(ref)
                continue
            # A bare UK "clause N" can only be a Bill's; a bare Spanish "artículo N" is usually the Constitution or a
            # law, so it binds to the sitting's Bill only when the speaker says it is the Bill's ("del proyecto").
            if (jurisdiction == "uk" and found.kind in {"clause", "section"}) or (
                    jurisdiction == "es" and found.kind in {"article", "disposicion"} and _es_bill_wording(text, found)):
                bill = _bill_from_sitting(active_bills, jurisdiction)
                if bill is not None:
                    ref = _ref(jurisdiction, found, bill, text, "sitting_bill", as_passed)
                    if ref:
                        sitting.append(ref)
                    continue
            logger.info("Citation dropped (unbound): %r", surface)
        for title in titles:
            if id(title) not in bound_titles and title.instrument != "bill":
                titled_only.append(CitationRef(jurisdiction, title.instrument, title.title, title.year, title.number,
                                               (), text[title.start:title.end].strip(), origin))
    ordered: list[CitationRef] = []
    seen: set[tuple] = set()
    for ref in explicit + sitting + titled_only:
        key = (ref.instrument, (ref.title or "").casefold(), ref.number, ref.path)
        if key in seen:
            continue
        if not ref.path and any((other.title or "").casefold() == (ref.title or "").casefold() for other in ordered):
            continue
        seen.add(key)
        ordered.append(ref)
    return ordered if limit is None else ordered[:limit]
