"""legislation.gov.uk point-in-time provisions (CLML XML): Act sections, schedule paragraphs and SI provisions.

Path rules (plan 1.3): the dated version `/{type}/{y}/{n}/{provision}/{as_of}/data.xml` by default; `/enacted` (Acts)
or `/made` (SIs) only when the claim is explicitly about the original text. Never the whole-Act `/data.xml`, never an
undated `/data.xml` (silently current), never a date after today.

Validity comes from the nearest ancestor-or-self of the provision carrying `RestrictStartDate`/`RestrictEndDate`,
never from the root `<Legislation>`/`<Body>` window, which only echoes the requested version. A verified not-found
page means the provision did not exist on `as_of`: it is recorded `absent` and never replaced by current text.

Unrevised SIs (spike result): a dated request returns the same 404 as a date before the instrument existed, and the
`/made` document carries no dated `hasVersion`. Only then is the as-made text used, and only when `ukm:Made` is
verifiably on or before `as_of`; it is labelled "as made" and is context-only unless the claim is about the SI as made.
If the SI's revision state cannot be told, the provision fails closed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import quote
from xml.etree.ElementTree import Element

import httpx

from . import xmlsafe
from .cite import CitationRef
from .http import CAPS, LEGISLATION_HOST, bounded_get
from .xmlsafe import local

logger = logging.getLogger("despatch.factcheck.statute")

BASE = "https://" + LEGISLATION_HOST
PUBLISHER = "legislation.gov.uk"
XML_ACCEPT = "application/xml"
FEED_ACCEPT = "application/atom+xml"
ACT_TYPES = frozenset({"ukpga"})
SI_TYPES = frozenset({"uksi"})
CLASS_TYPES = {
    "UnitedKingdomPublicGeneralAct": "ukpga",
    "UnitedKingdomStatutoryInstrument": "uksi",
}
_NUM = re.compile(r"^[0-9]{1,4}[A-Z]{0,3}$")
_SUB = re.compile(r"^[0-9A-Za-z]{1,5}$")
_DMY = re.compile(r"\((\d{1,2})\.(\d{1,2})\.(\d{4})")
# Elements whose Restrict* window describes the requested document version, not the provision.
_DOCUMENT_LEVEL = frozenset({"Legislation", "Primary", "Secondary", "Body", "Schedules", "ScheduleBody", "EUBody"})
_STRUCTURAL = frozenset({"P1", "P1group", "Pblock", "PsubBlock", "Part", "Chapter", "Schedule", "Group"})
_LEVELS = ("P2", "P3", "P4", "P5", "P6")
_SKIP_TEXT = frozenset({"Pnumber", "Title", "Number", "CommentaryRef", "FootnoteRef", "Commentaries", "Footnotes"})
_PROVISION_ABBR = {
    "section": r"ss?\.",
    "regulation": r"regs?\.",
    "article": r"arts?\.",
    "rule": r"(?:rules?|rr?\.)",
}

# Same-year amending instruments whose PUBLICATION date (not date in force) a warm-up lookup verified:
# (type, year, number) -> ISO publication date. Unknown same-year instruments fail closed (retrospective).
VERIFIED_PUBLICATION: dict[tuple[str, int, int], str] = {}


@dataclass
class ProvisionOutcome:
    kind: str  # "ok" | "absent" | "skip"
    reason: str = ""
    item: dict | None = None
    flags: dict = field(default_factory=dict)


def iso(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError:
        return None


def normalize_title(title: str) -> str:
    """Case-folded comparison form: typographic quotes, `&`, a leading "The" and a trailing status marker removed."""
    text = str(title or "").replace("’", "'").replace("‘", "'").replace("&", "and")
    text = re.sub(r"\s*\((?:revoked|repealed)\)\s*$", "", text, flags=re.IGNORECASE)
    text = " ".join(text.split()).casefold()
    return text[4:] if text.startswith("the ") else text


# ---------------------------------------------------------------------------------------------------------------
# Provision paths


@dataclass(frozen=True)
class Provision:
    segment: str     # "section/86" | "schedule/3/paragraph/2" | "regulation/13"
    element_id: str  # CLML id of the P1: "section-86" | "schedule-3-paragraph-2" | "regulation-13"
    display: str     # "s. 86(1)(e)" | "Sch. 3 para. 2" | "reg. 13" (as cited; the pinpoint is unverified)
    kind: str        # section | schedule_paragraph | regulation | article | rule
    base: str = ""   # "s. 86" | "Sch. 3 para. 2": the provision without any subsection pinpoint
    subs: tuple[str, ...] = ()  # cited nested pinpoint, e.g. ("1", "e")

    def shown(self, depth: int) -> str:
        """The display with only the first `depth` pinpoint levels (those verified to exist in the text)."""
        return self.base + "".join(f"({sub})" for sub in self.subs[:depth])


def provision_for(ref: CitationRef) -> Provision | None:
    path = ref.path
    if not path:
        return None
    head = path[0]
    if head in {"section", "regulation", "article", "rule"} and len(path) >= 2 and _NUM.match(path[1]):
        subs = tuple(part for part in path[2:] if _SUB.match(part))
        abbr = {"section": "s.", "regulation": "reg.", "article": "art.", "rule": "r."}[head]
        base = f"{abbr} {path[1]}"
        return Provision(f"{head}/{path[1]}", f"{head}-{path[1]}", base + "".join(f"({sub})" for sub in subs), head,
                         base, subs)
    if head == "schedule" and len(path) >= 4 and path[2] == "paragraph" and _NUM.match(path[1]) and _NUM.match(path[3]):
        subs = tuple(part for part in path[4:] if _SUB.match(part))
        base = f"Sch. {path[1]} para. {path[3]}"
        return Provision(f"schedule/{path[1]}/paragraph/{path[3]}", f"schedule-{path[1]}-paragraph-{path[3]}",
                         base + "".join(f"({sub})" for sub in subs), "schedule_paragraph", base, subs)
    return None


def path_for(ref: CitationRef, key: tuple[str, int, int], as_of: str | None, *, as_passed: bool,
             today: date) -> str | None:
    """The CLML path for a provision, or None (never undated, never whole-Act, never after `today`)."""
    doc_type, year, number = key
    provision = provision_for(ref)
    if provision is None or doc_type not in ACT_TYPES | SI_TYPES:
        return None
    if doc_type in ACT_TYPES and provision.kind in {"regulation", "article", "rule"}:
        return None
    if doc_type in SI_TYPES and provision.kind == "section":
        return None
    base = f"/{doc_type}/{int(year)}/{int(number)}/{provision.segment}"
    try:
        when = date.fromisoformat(str(as_of))  # validated before any request: a bad date returns 500 HTML
    except (TypeError, ValueError):
        return None  # the original text is admitted only against a real cutoff too (made/enacted <= as_of)
    if when > today:
        return None  # a future date silently clamps to current text
    if as_passed:
        return base + ("/enacted/data.xml" if doc_type in ACT_TYPES else "/made/data.xml")
    return f"{base}/{when.isoformat()}/data.xml"


def human_url(path: str, fragment: str) -> str:
    page = path[:-len("/data.xml")] if path.endswith("/data.xml") else path
    return BASE + page + "#" + fragment


# ---------------------------------------------------------------------------------------------------------------
# Not-found detection


def is_not_found_page(status: int, content_type: str, body: bytes) -> bool:
    """legislation.gov.uk's own 404 HTML ("Page Not Found" under its standard title), as sent to our UA."""
    if status != 404 or "html" not in content_type:
        return False
    head = body[:20000].decode("utf-8", errors="replace")
    title = re.search(r"<title>\s*([^<]*?)\s*</title>", head, re.IGNORECASE)
    return bool(title and title.group(1).strip().lower() == "legislation.gov.uk") and "Page Not Found" in head


# ---------------------------------------------------------------------------------------------------------------
# CLML extraction


def _parents(root: Element) -> dict[Element, Element]:
    return {child: parent for parent in root.iter() for child in parent}


def _ancestors(element: Element, parents: dict[Element, Element]) -> list[Element]:
    chain = [element]
    while chain[-1] in parents:
        chain.append(parents[chain[-1]])
    return chain


def _meta(root: Element, name: str, attr: str = "Date") -> str | None:
    for element in root.iter():
        if local(element.tag) == name:
            return element.get(attr)
    return None


def _find_targets(root: Element, provision: Provision) -> list[Element]:
    found = [element for element in root.iter() if local(element.tag) == "P1" and element.get("id") == provision.element_id]
    if found:
        return found
    suffix = "/" + provision.segment
    return [element for element in root.iter()
            if local(element.tag) == "P1" and str(element.get("IdURI") or "").endswith(suffix)]


def _alternatives(root: Element, provision: Provision) -> int:
    suffix = "/" + provision.segment
    ids = {element for element in root.iter() if local(element.tag) == "P1"
           and (element.get("id") == provision.element_id or str(element.get("IdURI") or "").endswith(suffix))}
    return len(ids)


def _clean(text: str) -> str:
    return " ".join(text.replace(" ", " ").split())


def _pnumber(element: Element) -> str:
    for child in element:
        if local(child.tag) == "Pnumber":
            return _clean("".join(child.itertext()))
    return ""


def _out_of_window(element: Element, as_of: date) -> bool:
    """A nested element (subsection, paragraph, inserted block) that was not law on `as_of`: prospective, repealed,
    or with its own `Restrict*` window not covering `as_of` (an unparseable window counts as not covering it)."""
    if str(element.get("Status") or "") in {"Prospective", "Repealed"}:
        return True
    start, end = element.get("RestrictStartDate"), element.get("RestrictEndDate")
    if start and (not iso(start) or date.fromisoformat(iso(start)) > as_of):
        return True
    return bool(end and (not iso(end) or date.fromisoformat(iso(end)) <= as_of))


@dataclass
class ProvisionText:
    text: str
    spans: dict[str, tuple[int, int]]  # "1" / "1/e" -> character span of that nested pinpoint in `text`
    excluded: int = 0                  # nested elements left out because they were not law on `as_of`


def provision_lines(p1: Element, heading: str, as_of: date | None = None) -> ProvisionText:
    """Whole-provision text with `(1)`, `(2)(a)` markers kept, one subsection or paragraph per line, plus where each
    nested pinpoint sits. With `as_of`, nested elements that were not law on that date are left out."""
    lines: list[tuple[tuple[str, ...], str]] = []
    number = _pnumber(p1)
    head = _clean(f"{number} {heading}") if number or heading else ""
    if head:
        lines.append(((), head))
    excluded = 0

    def walk(element: Element, path: tuple[str, ...], marker: str) -> str:
        nonlocal excluded
        for child in element:
            tag = local(child.tag)
            if tag in _SKIP_TEXT:
                continue
            if as_of is not None and _out_of_window(child, as_of):
                excluded += 1
                continue
            if tag in _LEVELS:
                pnumber = _pnumber(child).strip("() ")
                walk(child, path + ((pnumber,) if pnumber else ()), f"({pnumber})" if pnumber else "")
                continue
            if tag == "Text":
                text = _clean("".join(child.itertext()))
                if text:
                    lines.append((path, f"{marker} {text}".strip() if marker else text))
                    marker = ""
                continue
            marker = walk(child, path, marker)
        return marker

    walk(p1, (), "")
    spans: dict[str, tuple[int, int]] = {}
    offset = 0
    for path, line in lines:
        for depth in range(1, len(path) + 1):
            key = "/".join(path[:depth])
            start, _ = spans.get(key, (offset, offset))
            spans[key] = (start, offset + len(line))
        offset += len(line) + 1
    return ProvisionText("\n".join(line for _, line in lines), spans, excluded)


def provision_text(p1: Element, heading: str) -> str:
    return provision_lines(p1, heading).text


def verified_depth(spans: dict[str, tuple[int, int]], subs: tuple[str, ...]) -> int:
    """How many levels of a cited nested pinpoint actually exist in the provision text (never assert the rest)."""
    depth = 0
    while depth < len(subs) and "/".join(subs[:depth + 1]) in spans:
        depth += 1
    return depth


def _commentary_refs(scope: Element) -> set[str]:
    refs: set[str] = set()
    for element in scope.iter():
        if local(element.tag) == "CommentaryRef" and element.get("Ref"):
            refs.add(element.get("Ref"))
        if element.get("CommentaryRef"):
            refs.add(element.get("CommentaryRef"))
    return refs


def retrospective_effect(root: Element, scope: Element, as_of: date, self_uri: str = "") -> tuple[bool, list[str]]:
    """Whether a textual or commencement effect applied in `scope` comes from an instrument we cannot show existed
    on `as_of`: a later year, the same year without a verified publication date, no year at all, or an in-force
    date after `as_of` already folded into the text."""
    wanted = _commentary_refs(scope)
    reasons: list[str] = []
    for element in root.iter():
        if local(element.tag) != "Commentary" or element.get("id") not in wanted:
            continue
        if element.get("Type") not in {"F", "I"}:
            continue
        text = "".join(element.itertext())
        for day, month, year in _DMY.findall(text):
            try:
                if date(int(year), int(month), int(day)) > as_of:
                    reasons.append("effect_after_as_of")
            except ValueError:
                reasons.append("effect_date_unparseable")
        for citation in element.iter():
            if local(citation.tag) != "Citation":
                continue
            uri = str(citation.get("URI") or "")
            if self_uri and uri.rstrip("/") == self_uri.rstrip("/"):
                continue
            try:
                year = int(citation.get("Year") or "")
            except ValueError:
                reasons.append("citation_year_unknown")
                continue
            if year > as_of.year:
                reasons.append("citation_after_as_of")
            elif year == as_of.year:
                doc_type = CLASS_TYPES.get(str(citation.get("Class") or ""))
                try:
                    number = int(citation.get("Number") or "")
                except ValueError:
                    number = None
                published = VERIFIED_PUBLICATION.get((doc_type, year, number)) if doc_type and number else None
                if not published or published > as_of.isoformat():
                    reasons.append("citation_same_year_unverified")
    return bool(reasons), sorted(set(reasons))


def _provision_mentioned(affected: str, provision: Provision) -> bool:
    if provision.kind == "schedule_paragraph":
        sch, para = provision.element_id.split("-")[1], provision.element_id.split("-")[3]
        return bool(re.search(rf"\bSch\.?\s*{re.escape(sch)}\b.*?\bparas?\.?\s*{re.escape(para)}(?![0-9A-Z])", affected))
    number = provision.segment.split("/")[1]
    abbr = _PROVISION_ABBR.get(provision.kind)
    if not abbr:
        return False
    for match in re.finditer(rf"(?<![A-Za-z]){abbr}\s*([0-9A-Z]+)(?:\s*[-–]\s*([0-9]+))?", affected):
        first, last = match.group(1), match.group(2)
        lead = re.match(r"\d+", first)
        if first == number or (first.startswith(number) and not first[len(number):len(number) + 1].isalnum()):
            return True
        if last and lead and number.isdigit() and int(lead.group()) <= int(number) <= int(last):
            return True
    return False


def _effect_may_apply(effect: Element, as_of: date) -> bool:
    """Whether an unapplied effect could already have changed the law on `as_of`. Unknown counts as yes; an effect
    from a later year, or whose every in-force date is after `as_of` (or only prospective), cannot have."""
    try:
        if int(effect.get("AffectingYear") or "") > as_of.year:
            return False
    except ValueError:
        return True
    in_force = [element for element in effect.iter() if local(element.tag) == "InForce"]
    if not in_force:
        return True
    for element in in_force:
        when = element.get("Date")
        if when:
            if not iso(when) or date.fromisoformat(iso(when)) <= as_of:
                return True
        elif element.get("Prospective") != "true":
            return True  # undated and not marked prospective: unknown
    return False


def unapplied_effects(root: Element, provision: Provision, as_of: date | None = None) -> bool:
    for element in root.iter():
        if local(element.tag) == "UnappliedEffect" and _provision_mentioned(str(element.get("AffectedProvisions") or ""), provision):
            if as_of is None or _effect_may_apply(element, as_of):
                return True
    return False


DC_TITLE = "{http://purl.org/dc/elements/1.1/}title"


def document_title(root: Element) -> str | None:
    for element in root.iter(DC_TITLE):
        return _clean("".join(element.itertext()))
    return None


def _status(chain: list[Element]) -> str | None:
    for element in chain:
        status = str(element.get("Status") or "")
        if status in {"Repealed", "Prospective"}:
            return status.lower()
    return None


def extract(root: Element, provision: Provision, as_of: date, *, version: str, self_uri: str = "") -> ProvisionOutcome:
    """Admit the provision from one CLML document, or explain why not. `version` is dated | enacted | made."""
    if local(root.tag) != "Legislation":
        return ProvisionOutcome("skip", "clml_shape")
    if _alternatives(root, provision) > 1:
        return ProvisionOutcome("skip", "extent_ambiguous")
    targets = _find_targets(root, provision)
    if len(targets) != 1:
        return ProvisionOutcome("skip", "clml_shape")
    p1 = targets[0]
    parents = _parents(root)
    chain = _ancestors(p1, parents)
    structural = [element for element in chain if local(element.tag) not in _DOCUMENT_LEVEL]
    heading = ""
    for element in structural:
        if local(element.tag) in {"P1group", "P1"}:
            title = next((child for child in element if local(child.tag) == "Title"), None)
            if title is not None:
                heading = _clean("".join(title.itertext()))
                break
    flags: dict = {"unapplied_effects": False, "retrospective_effect": False}
    valid_from = valid_to = None
    if version == "dated":
        window = next((element for element in structural
                       if local(element.tag) in _STRUCTURAL and (element.get("RestrictStartDate") or element.get("RestrictEndDate"))), None)
        if window is None:
            return ProvisionOutcome("skip", "clml_shape")
        valid_from, valid_to = iso(window.get("RestrictStartDate")), iso(window.get("RestrictEndDate"))
        if not valid_from or (window.get("RestrictEndDate") and not valid_to):
            return ProvisionOutcome("skip", "clml_dates")
        if date.fromisoformat(valid_from) > as_of:
            return ProvisionOutcome("absent", "not_yet_in_window")
        if valid_to and date.fromisoformat(valid_to) <= as_of:
            return ProvisionOutcome("absent", "window_ended")
    else:
        made = iso(_meta(root, "EnactmentDate") if version == "enacted" else _meta(root, "Made"))
        if not made:
            return ProvisionOutcome("skip", "made_date_unknown")
        if date.fromisoformat(made) > as_of:
            return ProvisionOutcome("absent", "made_after_as_of")
        valid_from = made
    scope = next((element for element in chain if local(element.tag) == "P1group"), p1)
    status = _status(structural)
    mismatched = any(element.get("Match") == "false" for element in chain) or any(
        element.get("Match") == "false" for element in p1.iter())  # nested text that does not match the version
    if mismatched or unapplied_effects(root, provision, as_of):
        flags["unapplied_effects"] = True
    if version == "dated":
        retro, reasons = retrospective_effect(root, scope, as_of, self_uri)
        flags["retrospective_effect"] = retro
        if reasons:
            flags["retrospective_reasons"] = reasons
    body = provision_lines(p1, heading, as_of if version == "dated" else None)
    text = body.text
    if len(text) < 20:
        return ProvisionOutcome("skip", "empty_text")
    if body.excluded:
        flags["excluded_children"] = body.excluded
    if version == "dated":
        legal_status = status or "in_force"
    else:
        commencement = iso(next((element.get("Date") for element in root.iter() if local(element.tag) == "DateTime"), None))
        legal_status = "prospective" if commencement and date.fromisoformat(commencement) > as_of else None
    extent = next((element.get("RestrictExtent") for element in structural if element.get("RestrictExtent")), None)
    return ProvisionOutcome("ok", "", {"text": text, "heading": heading, "valid_from": valid_from, "valid_to": valid_to,
                                       "legal_status": legal_status, "extent": extent, "spans": body.spans}, flags)


def unrevised_made(root: Element, as_of: date) -> tuple[bool, str]:
    """True only when the `/made` document shows an unrevised SI (final status, no dated version) made by `as_of`."""
    if local(root.tag) != "Legislation":
        return False, "clml_shape"
    status = _meta(root, "DocumentStatus", "Value")
    versions = [element.get("title") or "" for element in root.iter()
                if local(element.tag) == "link" and str(element.get("rel") or "").endswith("/hasVersion")]
    if status != "final":
        return False, "revision_state_unknown"
    if any(re.fullmatch(r"\d{4}-\d{2}-\d{2}", title) for title in versions):
        return False, "revised_si"
    made = iso(_meta(root, "Made"))
    if not made:
        return False, "made_date_unknown"
    if date.fromisoformat(made) > as_of:
        return False, "made_after_as_of"
    return True, ""


# ---------------------------------------------------------------------------------------------------------------
# Fetch


async def _get_xml(client: httpx.AsyncClient, path: str, deadline: float | None):
    return await bounded_get(client, BASE + path, accept=XML_ACCEPT, max_bytes=CAPS["clml"], hosts=(LEGISLATION_HOST,),
                             deadline=deadline)


def _is_xml(content_type: str) -> bool:
    return "xml" in content_type and "html" not in content_type


async def fetch_provision(client: httpx.AsyncClient, ref: CitationRef, key: tuple[str, int, int], title: str,
                          as_of: str, *, today: date, deadline: float | None = None,
                          expect_title: str | None = None) -> ProvisionOutcome:
    """Fetch one provision point-in-time and build its evidence item (or `absent`/`skip`). No current-text fallback.

    `expect_title`: the title the speaker gave; the document's own `dc:title` must match it (a spoken chapter number
    that belongs to another Act never yields that Act's text under the spoken name)."""
    provision = provision_for(ref)
    path = path_for(ref, key, as_of, as_passed=ref.as_passed, today=today) if provision else None
    if path is None or provision is None:
        return ProvisionOutcome("skip", "no_path")
    when = date.fromisoformat(as_of)
    doc_type = key[0]
    self_uri = f"http://www.legislation.gov.uk/id/{doc_type}/{key[1]}/{key[2]}"
    version = ("enacted" if doc_type in ACT_TYPES else "made") if ref.as_passed else "dated"
    result = await _get_xml(client, path, deadline)
    context_only = False
    if result.reason:
        return ProvisionOutcome("skip", result.reason)
    if result.status == 404:
        if not is_not_found_page(result.status, result.content_type, result.body):
            return ProvisionOutcome("skip", "unexpected_404")
        if version != "dated" or doc_type not in SI_TYPES:
            return ProvisionOutcome("absent", "not_found_on_as_of")
        # Dated SI 404: only an unrevised SI may fall back to its as-made text (never to current text).
        made_path = path.rsplit("/", 2)[0] + "/made/data.xml"
        made = await _get_xml(client, made_path, deadline)
        if made.reason:
            return ProvisionOutcome("skip", made.reason)
        if made.status == 404:
            return ProvisionOutcome("absent", "not_found_on_as_of")
        if made.status != 200 or not _is_xml(made.content_type):
            return ProvisionOutcome("skip", "made_unavailable")
        try:
            made_root = await xmlsafe.parse_async(made.body, CAPS["clml"], made.content_type)
        except xmlsafe.UnsafeXML as error:
            return ProvisionOutcome("skip", f"xml_{error}")
        unrevised, why = unrevised_made(made_root, when)
        if not unrevised:
            return ProvisionOutcome("absent" if why in {"revised_si", "made_after_as_of"} else "skip", why)
        path, version, context_only, root = made_path, "made", True, made_root
    elif result.status != 200 or not _is_xml(result.content_type):
        return ProvisionOutcome("skip", f"http_{result.status}" if result.status != 200 else "content_type")
    else:
        try:
            root = await xmlsafe.parse_async(result.body, CAPS["clml"], result.content_type)
        except xmlsafe.UnsafeXML as error:
            return ProvisionOutcome("skip", f"xml_{error}")
    if expect_title:
        found_title = document_title(root)
        if not found_title or normalize_title(found_title) != normalize_title(expect_title):
            logger.info("CLML title %r does not match the cited %r (title_mismatch)", (found_title or "")[:120],
                        expect_title[:120])
            return ProvisionOutcome("skip", "title_mismatch")
    outcome = extract(root, provision, when, version=version, self_uri=self_uri)
    if outcome.kind != "ok":
        return outcome
    data = outcome.item or {}
    if version == "dated":
        suffix = f"as at {as_of}"
    elif version == "enacted":
        suffix = "as enacted"
    else:
        suffix = "as made; later amendments not shown"
    depth = verified_depth(data.get("spans") or {}, provision.subs)
    shown = provision.shown(depth)
    label = f"{title}, {shown} ({suffix})"
    if data["legal_status"] == "repealed":
        label += ", repealed"
    elif data["legal_status"] == "prospective":
        label += ", not yet in force"
    legal = {
        "jurisdiction": "uk",
        "instrument": "act" if doc_type in ACT_TYPES else "si",
        "instrument_key": f"{doc_type}/{key[1]}/{key[2]}",
        "provision": shown,
        "ref": provision.segment,
        "pinpoint": "/".join(provision.subs[:depth]) or None,
        "as_of": as_of,
        "legal_kind": "statute",
        "legal_status": data["legal_status"],
        "valid_from": data["valid_from"],
        # An admitted window always ends after `as_of`; that end date is knowable only with hindsight, so never shown.
        "valid_to": None,
        "version": "point_in_time" if version == "dated" else version,
        "unapplied_effects": bool(outcome.flags.get("unapplied_effects")),
        "retrospective_effect": bool(outcome.flags.get("retrospective_effect")),
        "context_only": context_only,
        "as_passed": bool(ref.as_passed),
        "extent": data.get("extent"),
    }
    if outcome.flags.get("retrospective_reasons"):
        legal["retrospective_reasons"] = outcome.flags["retrospective_reasons"]
    if depth:
        legal["pinpoint_span"] = list(data["spans"]["/".join(provision.subs[:depth])])
    if depth < len(provision.subs):
        legal["pinpoint_unverified"] = "/".join(provision.subs[depth:])  # cited, but not in the text on `as_of`
    if outcome.flags.get("excluded_children"):
        legal["excluded_children"] = outcome.flags["excluded_children"]
    item = {"url": human_url(path, provision.element_id), "label": label[:300], "text": data["text"],
            "publisher": PUBLISHER, "date": data["valid_from"], "source_type": "official", "legal": legal}
    return ProvisionOutcome("ok", "", item, outcome.flags)


# ---------------------------------------------------------------------------------------------------------------
# Title search (warm-up and seed generation only; never on the claim path)


@dataclass(frozen=True)
class TitleHit:
    title: str
    doc_type: str
    year: int
    number: int
    published: str | None
    created: str | None


def _int_text(element: Element) -> int:
    try:
        return int((element.text or "").strip())
    except ValueError:
        return 0


def parse_title_feed(root: Element) -> tuple[list[TitleHit], bool]:
    """Entries of an Atom search feed, and whether more pages exist (from `totalResults`, `startIndex` and
    `itemsPerPage`; `leg:morePages` counts pages, so it is not a flag)."""
    hits: list[TitleHit] = []
    total = start = per_page = 0
    for element in root:
        name = local(element.tag)
        if name == "totalResults":
            total = _int_text(element)
        elif name == "startIndex":
            start = _int_text(element)
        elif name == "itemsPerPage":
            per_page = _int_text(element)
        if name != "entry":
            continue
        fields: dict[str, str] = {}
        for child in element:
            name = local(child.tag)
            if name in {"title", "id", "published"}:
                fields[name] = (child.text or "").strip()
            elif name in {"Year", "Number", "DocumentMainType"}:
                fields[name] = str(child.get("Value") or "")
            elif name == "CreationDate":
                fields["created"] = str(child.get("Date") or "")
        match = re.search(r"/id/([a-z]+)/(\d{4})/(\d+)$", fields.get("id", ""))
        if not match:
            continue
        hits.append(TitleHit(fields.get("title", ""), match.group(1), int(match.group(2)), int(match.group(3)),
                             iso(fields.get("published")), iso(fields.get("created"))))
    more = total > max(start, 1) - 1 + max(per_page, len(hits)) if total else False
    return hits, more


async def find_by_title(client: httpx.AsyncClient, doc_type: str, year: int, title: str, *, max_pages: int = 5,
                        timeout: float = 20.0) -> TitleHit | None:
    """The unique instrument of `doc_type` and `year` whose normalised title equals `title` exactly.

    Confirmed path: `/{type}/{year}/data.feed?title=` (a `year=` query parameter is ignored). Zero or several exact
    matches: None. Warm-up and seed generation only (seconds per call), never on the claim path.
    """
    wanted = normalize_title(title)
    query = re.sub(r"\s+\d{4}$", "", " ".join(str(title).split()))
    exact: dict[tuple[str, int, int], TitleHit] = {}
    for page in range(1, max_pages + 1):
        params = {"title": query} | ({"page": str(page)} if page > 1 else {})
        result = await bounded_get(client, f"{BASE}/{doc_type}/{int(year)}/data.feed", accept=FEED_ACCEPT,
                                   max_bytes=CAPS["clml_feed"], hosts=(LEGISLATION_HOST,), timeout=timeout, params=params)
        if not result.ok or "xml" not in result.content_type:
            return None
        try:
            root = await xmlsafe.parse_async(result.body, CAPS["clml_feed"], result.content_type)
        except xmlsafe.UnsafeXML:
            return None
        hits, more = parse_title_feed(root)
        for hit in hits:
            if hit.doc_type == doc_type and hit.year == int(year) and normalize_title(hit.title) == wanted:
                exact[(hit.doc_type, hit.year, hit.number)] = hit
        if not more:
            break
    else:
        return None  # more pages than we read: uniqueness unproven
    return next(iter(exact.values())) if len(exact) == 1 else None


async def verify_publication(client: httpx.AsyncClient, citation_class: str, year: int, number: int, title: str,
                             as_of: str) -> bool:
    """Warm-up disambiguation for a same-year amending instrument: record it only when its feed PUBLICATION date
    and creation (made/enacted) date are both on or before `as_of`. A date in force never qualifies."""
    doc_type = CLASS_TYPES.get(citation_class)
    if not doc_type or not iso(as_of):
        return False
    hit = await find_by_title(client, doc_type, year, title)
    if hit is None or hit.number != int(number) or not hit.published or not hit.created:
        return False
    if hit.published > as_of or hit.created > as_of:
        return False
    VERIFIED_PUBLICATION[(doc_type, int(year), int(number))] = hit.published
    return True


def feed_url(doc_type: str, year: int, title: str) -> str:
    return f"{BASE}/{doc_type}/{int(year)}/data.feed?title={quote(title)}"
