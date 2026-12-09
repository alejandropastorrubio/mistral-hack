"""Bill clauses and amendments as legal evidence (plan 2.4), read from the session-scoped SQLite index only.

Deterministic: a clause is evidence when the speaker cited it (explicit ref bound to one of the sitting's Bills) or,
when the speaker names a bound Bill without citing any clause, when a clause heading matches the speaker's own words
(the quote and its located turn window, never model-written fields: at least 3 scoring tokens overlapping, at least
one in the heading). A cited clause the selected print does not have yields nothing, never a heading match in its
place. A cited subsection is asserted only when its marker is found nested inside its parent's span; otherwise the
item is labelled with the deepest verified level. Bills are never fetched on the claim path. Items carry all legal
metadata themselves; prints the operator uploaded (or synced) are `source_type="reference"`, priority -1.
"""

from __future__ import annotations

import logging
import re

from despatch.factcheck.asof import AsOf, iso_date

from . import index
from .cite import CitationRef, _texts, active_titles, refs_for_claim

logger = logging.getLogger("despatch.factcheck.statute")

OPERATOR_SOURCES = frozenset({"manual", "operator_file"})
MIN_HEADING_SCORE = 3
MAX_HEADING_CANDIDATES = 2_000


def bound_bills(session) -> list[dict]:
    """The sitting's Bills for the citation parser: manual `cfg.bills` plus `session_bill` rows (auto or manual). A
    title-only manual binding that the warm-up resolved to a Bills API id is that one Bill, never a second one."""
    session_id = getattr(session, "id", None)
    country = str(getattr(session, "country", "uk") or "uk").lower()
    found: dict[str, dict] = {}
    for entry in getattr(session, "bills", ()) or ():
        if not isinstance(entry, dict) or not (entry.get("bill_id") or entry.get("title")):
            continue
        jurisdiction = str(entry.get("jurisdiction") or country).lower()
        key = index.bill_key(jurisdiction, entry.get("bill_id"), entry.get("title"))
        found[key] = {"jurisdiction": jurisdiction, "bill_id": entry.get("bill_id"), "title": entry.get("title"),
                      "key": key, "current": entry.get("current")}
    for row in index.session_bills(session_id) if session_id else []:
        if row.get("status") == "unresolved":
            continue
        detail = row.get("detail") or {}
        alias = detail.get("title_binding")
        if alias:
            found.pop(index.bill_key(row.get("jurisdiction") or country, None, alias), None)
        current = found.get(row["bill_key"], {})
        found[row["bill_key"]] = {"jurisdiction": row.get("jurisdiction") or country,
                                  "bill_id": current.get("bill_id") or detail.get("bill_id"),
                                  "title": current.get("title") or row.get("title"), "key": row["bill_key"],
                                  "current": current.get("current")}
    return [bill for bill in found.values() if bill.get("title")]


def _norm(title: str | None) -> str:
    value = re.sub(r"\[\s*hl\s*\]", "", str(title or ""), flags=re.IGNORECASE)
    return " ".join(re.sub(r"^the\s+", "", value.strip(), flags=re.IGNORECASE).casefold().split())


def key_for(ref: CitationRef, bills: list[dict]) -> str | None:
    """The one bound Bill a ref belongs to, or None (never guessed between several)."""
    if ref.number:
        wanted = index.bill_key(ref.jurisdiction, ref.number)
        return wanted if any(bill["key"] == wanted for bill in bills) else None
    matches = {bill["key"] for bill in bills if _norm(bill["title"]) == _norm(ref.title)}
    if len(matches) == 1:
        return matches.pop()
    if not matches and ref.origin == "sitting_bill":
        same = {bill["key"] for bill in bills if bill["jurisdiction"] == ref.jurisdiction}
        if len(same) == 1:
            return same.pop()
    return None


def provision_ref(path: tuple[str, ...]) -> tuple[str | None, tuple[str, ...]]:
    """('clause','44','6','b') -> ('clause/44', ('6','b')). New clauses (amendment proposals) have no printed text."""
    if not path:
        return None, ()
    head = path[0]
    if head == "clause" and len(path) >= 2:
        return f"clause/{path[1]}", tuple(path[2:])
    if head == "schedule" and len(path) >= 4 and path[2] == "paragraph":
        return f"schedule/{path[1]}/paragraph/{path[3]}", tuple(path[4:])
    if head == "article" and len(path) >= 2:
        return f"article/{path[1]}", tuple(path[2:])
    if head == "disposicion" and len(path) >= 3:
        return f"disposicion/{path[1]}/{path[2]}", ()
    return None, ()


def shown(ref: str, subs: tuple[str, ...] = (), jurisdiction: str = "uk") -> str:
    parts = ref.split("/")
    if parts[0] == "clause":
        return f"Clause {parts[1]}" + "".join(f"({sub})" for sub in subs)
    if parts[0] == "schedule":
        return f"Schedule {parts[1]}, paragraph {parts[3]}" + "".join(f"({sub})" for sub in subs)
    if parts[0] == "article":
        return f"Artículo {parts[1]}" + "".join(f".{sub}" if sub.isdigit() else f".{sub})" for sub in subs)
    if parts[0] == "disposicion":
        return f"Disposición {parts[1]} {parts[2]}"
    return ref


_ROMAN = re.compile(r"^(?=[ivxl]+$)l?x{0,3}(?:ix|iv|v?i{0,3})$")
_FAMILY = {"number": r"\d+[A-Z]*", "letter": r"[a-z]{1,3}", "roman": r"[ivxl]{1,6}", "capital": r"[A-Z]{1,3}"}


def _kind(sub: str, depth: int) -> str:
    """The numbering family of one pinpoint level: number (1, 1A), letter (a, aa), roman (i, iv), capital (A)."""
    if re.fullmatch(r"\d+[A-Z]*", sub):
        return "number"
    if depth >= 2 and _ROMAN.match(sub):
        return "roman"
    if re.fullmatch(r"[a-z]{1,3}", sub):
        return "letter"
    if re.fullmatch(r"[A-Z]{1,3}", sub):
        return "capital"
    return "other"


def _line_marker(token: str, jurisdiction: str) -> re.Pattern:
    """A marker opening a line (UK "(6)", "(b)"; ES "2.", "a)"), possibly after its ancestors' markers on that line
    ("(6)(a) ..." or "2. a) ...")."""
    if jurisdiction == "uk":
        ancestors, marker = r"(?:\s*\([0-9A-Za-z]{1,4}\))*?", r"\(" + token + r"\)"
    else:
        ancestors, marker = r"(?:\s*(?:\d{1,3}\.|[a-z]{1,3}\)))*?", token + (r"\." if token[:2] == r"\d" or
                                                                         token[:1].isdigit() else r"\)")
    return re.compile(r"(?m)^" + ancestors + r"\s*(" + marker + r")(?=\s|$)")


def _token(marker: str) -> str:
    found = re.findall(r"[0-9A-Za-z]+", marker)
    return found[-1] if found else ""


def _roman(value: str) -> int:
    numbers = {"i": 1, "v": 5, "x": 10, "l": 50}
    total = 0
    for here, after in zip(value, value[1:] + " "):
        total += -numbers[here] if numbers.get(after, 0) > numbers[here] else numbers[here]
    return total


def _ends_level(sub: str, family: str, marker: str, upper: str) -> bool:
    """Whether a following marker closes the span of `sub`: any marker of an ancestor's family, or this level's next
    sibling. A letter "(i)" after "(b)" is not "(b)"'s sibling (it may be a nested roman numeral)."""
    if upper != family:
        return True
    token = _token(marker)
    if family == "number":
        return token != sub
    if family == "letter":
        return len(token) == len(sub) and token[:-1] == sub[:-1] and ord(token[-1]) == ord(sub[-1]) + 1
    if family == "roman":
        return bool(_ROMAN.match(token)) and _roman(token) == _roman(sub) + 1
    return token != sub


def _pinpoint_span(text: str, subs: tuple[str, ...], jurisdiction: str) -> tuple[list[int] | None, int]:
    """([start, end] of the deepest cited level found nested inside its parent's span, the verified depth).

    Each level is searched only inside the span of the level above (from its marker to the next sibling or
    ancestor-level marker), so "(6)(b)" never matches the "(b)" of subsection (7), and "(1)" never "(1A)"."""
    start, end = 0, len(text)
    span = None
    depth = 0
    families: list[str] = []
    for number, sub in enumerate(subs):
        family = _kind(sub, number)
        if family == "other":
            break
        found = _line_marker(re.escape(sub), jurisdiction).search(text, start, end)
        if found is None:
            break
        families.append(family)
        stop = end
        for upper in dict.fromkeys(families):
            for nxt in _line_marker(_FAMILY[upper], jurisdiction).finditer(text, found.end(), end):
                if nxt.start(1) <= found.end(1):
                    continue
                if _ends_level(sub, family, nxt.group(1), upper):
                    stop = min(stop, text.rfind("\n", found.end(1), nxt.start(1)) + 1 or nxt.start(1))
                    break
        start, end = found.start(1), max(stop, found.end(1))
        span = [start, end]
        depth = number + 1
    return span, depth


def _print_date(row: dict) -> str | None:
    if row.get("source") in OPERATOR_SOURCES:
        return iso_date(row.get("published_on"), prefix=True)
    return iso_date(row.get("display_date"), prefix=True)


def clause_item(provision: dict, chosen: dict, as_of: AsOf, *, subs: tuple[str, ...] = (), how: str) -> dict:
    jurisdiction = chosen.get("jurisdiction") or "uk"
    ref = provision["ref"]
    printed = _print_date(chosen)
    source = chosen.get("source")
    operator = source in OPERATOR_SOURCES
    title = chosen.get("title") or "Bill"
    number = ref.split("/")[1] if ref.startswith(("clause/", "article/")) else ""
    head = " ".join(part for part in (number, provision.get("heading") or "") if part)
    text = f"{head}\n{provision['text']}" if head else provision["text"]
    span, depth = _pinpoint_span(text, subs, jurisdiction) if subs else (None, 0)
    verified = tuple(subs[:depth])
    label_ref = shown(ref, verified, jurisdiction)   # never a level the print does not show
    label = f"{title}, {label_ref} (as printed {printed})"
    if source == "manual":
        label += "; uploaded by operator"
    elif source == "operator_file":
        label += "; operator-synced text"
    legal = {
        "jurisdiction": jurisdiction, "instrument": "bill", "instrument_key": chosen["bill_key"],
        "provision": label_ref, "ref": ref, "pinpoint": "/".join(verified) or None, "as_of": as_of.date,
        "legal_kind": "bill", "legal_status": "printed", "print_id": chosen["print_id"],
        "print_label": chosen.get("label") or None, "print_date": printed,
        "provenance": {"manual": "uploaded_by_operator", "operator_file": "operator_file"}.get(source, "bills_api"),
        "doc_id": chosen.get("doc_id") or None, "match": how,
    }
    if span:
        legal["pinpoint_span"] = span
    if len(verified) < len(subs):
        legal["pinpoint_unverified"] = shown(ref, subs, jurisdiction)   # what the speaker cited, not found as such
    item = {"url": provision["url"], "label": label[:300], "text": text, "publisher": provision.get("publisher"),
            "date": printed, "source_type": "reference" if operator else "official", "legal": legal}
    if operator:
        item["priority"] = -1
    return item


def amendment_item(row: dict, chosen: dict, provision: dict, as_of: AsOf) -> dict:
    from .bills import decision_label

    target = shown(provision["ref"])
    number = row.get("number") or row.get("amendment_id")
    decided = decision_label(row.get("decision")) if row.get("decision") else None
    if decided:
        state = f"{decided} on {row.get('decision_sitting_date')}"
    else:
        state = f"tabled; not decided by {as_of.date}"
    stage = " ".join(part for part in (row.get("house"), row.get("stage_label")) if part)
    label = f"Amendment {number} to {target} ({state})" + (f", {stage}" if stage else "")
    shown_date = next((when for when in (iso_date(row.get("paper_date"), prefix=True),
                                         iso_date(row.get("stage_last_sitting"), prefix=True))
                       if when and as_of.date and when <= as_of.date), None)
    legal = {
        "jurisdiction": chosen.get("jurisdiction") or "uk", "instrument": "bill", "instrument_key": chosen["bill_key"],
        "provision": f"Amendment {number} to {target}", "ref": provision["ref"], "as_of": as_of.date,
        "legal_kind": "amendment", "legal_status": "tabled", "amendment_id": row.get("amendment_id"),
        "decision": decided, "decision_raw": row.get("decision") if decided else None,
        "decision_sitting_date": row.get("decision_sitting_date") if decided else None,
        "print_id": chosen["print_id"], "provenance": "bills_api",
    }
    return {"url": row["url"], "label": label[:300], "text": row["text"], "publisher": "UK Parliament Bills",
            "date": shown_date, "source_type": "official", "legal": legal}


def _scoring(text: str) -> set[str]:
    from despatch.factcheck.retrieval import scoring_tokens

    return scoring_tokens(text or "")


def heading_matches(provisions: list[dict], words_text: str) -> list[tuple[int, dict]]:
    """Clauses whose heading shares a scoring token with the speaker's words and whose heading plus text share at
    least `MIN_HEADING_SCORE` with them, best first."""
    words = _scoring(words_text)
    found = []
    for provision in provisions[:MAX_HEADING_CANDIDATES]:
        heading = _scoring(provision.get("heading") or "")
        if not heading & words:
            continue
        score = len(words & (heading | _scoring(provision.get("text") or "")))
        if score >= MIN_HEADING_SCORE:
            found.append((score, provision))
    found.sort(key=lambda item: (-item[0], int(item[1].get("ord") or 0)))
    return found


def bill_items(claim: dict, session, as_of: AsOf, *, turn: str = "", jurisdiction: str,
               only: str = "all", bills: list[dict] | None = None) -> list[dict]:
    """Ordered, uncapped Bill evidence for one claim: exact clauses, their admitted amendments, heading matches.

    `only`: "all", "reference" (operator-sourced prints only) or "official" (Bills API prints only)."""
    session_id = getattr(session, "id", None)
    if not session_id or not as_of.date:
        return []
    bills = bound_bills(session) if bills is None else bills
    bills = [bill for bill in bills if bill["jurisdiction"] == jurisdiction]
    if not bills:
        return []
    tz = getattr(session, "timezone", None) or index.DEFAULT_TZ.get(jurisdiction)
    from .bills import house_of

    house = house_of(getattr(session, "house", None))
    refs = [ref for ref in refs_for_claim(claim, session, bills, turn=turn, jurisdiction=jurisdiction, limit=None)
            if ref.instrument == "bill"]
    wanted: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
    cited = False
    for ref in refs:
        key = key_for(ref, bills)
        target, subs = provision_ref(ref.path)
        if target:
            cited = True   # the speaker cited a provision: never replaced by a heading match below
        if key and target:
            wanted.setdefault(key, []).append((target, subs))
    exact: list[dict] = []
    amendments: list[dict] = []
    for key, targets in wanted.items():
        found = index.lookup(session_id, key, [target for target, _ in targets], as_of, tz=tz, house=house)
        chosen = found["print"]
        if chosen is None:
            logger.info("%s: no Bill evidence for %s (%s)", claim.get("id"), key, found["reason"])
            continue
        if not _wanted(chosen, only):
            continue
        by_ref = {row["ref"]: row for row in found["provisions"]}
        for target, subs in targets:
            provision = by_ref.get(target)
            if provision is None:
                # Never an older print's clause: the latest admissible print does not have this number.
                logger.info("%s: %s not in the latest admissible print of %s", claim.get("id"), target, key)
                continue
            exact.append(clause_item(provision, chosen, as_of, subs=subs, how="ref"))
            for row in found["amendments"].get(target, []):
                if row.get("text") and row.get("url"):
                    amendments.append(amendment_item(row, chosen, provision, as_of))
    if exact or cited:
        return exact + amendments
    texts = " ".join(text for _, text in _texts(claim, turn))  # the speaker's words: quote and located turn window
    named = {bill["key"] for bill in bills for title in active_titles(texts, [bill], jurisdiction)}
    headings: list[dict] = []
    for key in sorted(named):
        found = index.lookup(session_id, key, [], as_of, want_amendments=False, want_all=True, tz=tz, house=house)
        chosen = found["print"]
        if chosen is None or not _wanted(chosen, only):
            continue
        best = [provision["ref"] for _, provision in heading_matches(found["provisions"], texts)[:3]]
        if not best:
            continue
        full = index.lookup(session_id, key, best, as_of, tz=tz, house=house)
        if full["print"] is None or full["print"]["print_id"] != chosen["print_id"]:
            continue
        by_ref = {row["ref"]: row for row in full["provisions"]}
        for position, ref in enumerate(best):
            if ref not in by_ref:
                continue
            headings.append(clause_item(by_ref[ref], chosen, as_of, how="heading"))
            if position == 0:
                for row in full["amendments"].get(ref, []):
                    if row.get("text") and row.get("url"):
                        amendments.append(amendment_item(row, chosen, by_ref[ref], as_of))
    if not headings:
        return []
    return [headings[0], *amendments, *headings[1:]]


def _wanted(chosen: dict, only: str) -> bool:
    operator = chosen.get("source") in OPERATOR_SOURCES
    return only == "all" or (only == "reference") == operator
