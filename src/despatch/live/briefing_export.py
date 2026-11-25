"""The shareable briefing (H1): kept on disk with a stable URL, and exported as Word.

- `BriefingStore`: every briefing written for a sitting is saved as `_local/briefings/<session>/<version>.json`;
  `GET /live/briefing/<session>` serves the latest one and `?v=<version>` a given one.
- `sections(b)`: the fixed sections of the document (What happened, What it means, What to do first,
  Claims that did not hold up, Questions dodged, Commitments, Clips ready), with fallbacks so that
  briefings written before those fields existed still fill them.
- `to_docx(b)`: a valid .docx built with the standard library (zip + WordprocessingML), no dependency.
- `clip_url(...)`: the official parliamentlive.tv clip of a moment (same as clipUrl in ui/src/lib/format.ts).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from .sessions import ROOT

BRIEFINGS_DIR = ROOT / "_local/briefings"
try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:  # noqa: BLE001 - no tz database: UTC is close enough (GMT in winter)
    UK = timezone.utc


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def uk_hhmm(clip_start_utc: str, t: float) -> str:
    """Second `t` of a sitting as UK wall-clock HH:MM."""
    return (_utc(clip_start_utc) + timedelta(seconds=t)).astimezone(UK).strftime("%H:%M")


def clip_url(event: str | None, clip_start_utc: str, t_start: float, t_end: float) -> str | None:
    """parliamentlive.tv clip of [t_start, t_end] (2 s of margin each side), like clipUrl in the UI."""
    if not event:
        return None
    base = _utc(clip_start_utc)
    iso = lambda s: (base + timedelta(seconds=max(0.0, s))).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return (f"https://videoplayback.parliamentlive.tv/Player/Index/{event}"
            f"?in={quote(iso(t_start - 2), safe='')}&out={quote(iso(t_end + 2), safe='')}")


# ------------------------------------------------------------------------------------ storage
def _safe(session: str) -> str:
    return "".join(c for c in session if c.isalnum() or c in "-_")


class BriefingStore:
    """One JSON file per written briefing. Versions sort by time (UTC stamp), the latest wins."""

    def __init__(self, root: Path = BRIEFINGS_DIR):
        self.root = Path(root)

    def save(self, briefing: dict, now: datetime | None = None) -> dict:
        session = _safe(briefing["session"])
        now = now or datetime.now(timezone.utc)
        folder = self.root / session
        folder.mkdir(parents=True, exist_ok=True)
        version = now.strftime("%Y%m%dT%H%M%SZ")
        n = 1
        while (folder / f"{version}.json").exists():     # two in the same second
            n += 1
            version = f"{now:%Y%m%dT%H%M%SZ}-{n}"
        out = {**briefing, "version": version, "written_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
        tmp = folder / f".{version}.tmp"
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
        tmp.replace(folder / f"{version}.json")
        return out

    def versions(self, session: str) -> list[str]:
        folder = self.root / _safe(session)
        if not folder.is_dir():
            return []
        return sorted(p.stem for p in folder.glob("*.json"))

    def get(self, session: str, version: str | None = None) -> dict | None:
        versions = self.versions(session)
        if version is None:
            version = versions[-1] if versions else None
        if not version or version not in versions:
            return None
        return json.loads((self.root / _safe(session) / f"{version}.json").read_text())

    def latest_auto(self, session: str) -> dict | None:
        for version in reversed(self.versions(session)):
            b = self.get(session, version)
            if b and b.get("auto"):
                return b
        return None


# ------------------------------------------------------------------------------------ the document
@dataclass
class Section:
    title: str
    paragraphs: list[str] = field(default_factory=list)
    bullets: list[tuple[str, str | None]] = field(default_factory=list)   # (text, link)
    empty: str = "Nothing recorded."


def kicker(b: dict) -> str:
    """'Prime Minister's Questions, House of Commons, 18 November 2026, 12:00–12:45'."""
    parts = [b.get("title") or "", b.get("house") or ""]
    if b.get("date"):
        try:
            d = datetime.fromisoformat(b["date"])
            parts.append(f"{d.day} {d:%B %Y}")
        except ValueError:
            parts.append(b["date"])
    span = "–".join(x for x in (b.get("from_hhmm"), b.get("until_hhmm")) if x)
    return ", ".join(p for p in parts + [span] if p)


def sections(b: dict) -> list[Section]:
    """The fixed sections of a briefing, in order. Older briefings (no what_it_means, do_first or
    clips) still fill every section from the fields they have."""
    out = []
    happened = Section("What happened", [b.get("summary", "")] if b.get("summary") else [])
    happened.bullets = [(f"{m.get('time', '')} {m.get('speaker', '')}: {m.get('what', '')}".strip(), None)
                        for m in b.get("key_moments") or []]
    out.append(happened)
    means = Section("What it means", [b["what_it_means"]] if b.get("what_it_means") else [])
    for s in b.get("sides") or []:
        line = f"{s.get('side', '')}: {s.get('case', '')}"
        if s.get("strongest"):
            line += f" Best moment: {s['strongest']}"
        if s.get("weakest"):
            line += f" Weak spot: {s['weakest']}"
        means.bullets.append((line, None))
    out.append(means)
    first = b.get("do_first") or b.get("watch_next") or []
    out.append(Section("What to do first", bullets=[(x, None) for x in first]))
    out.append(Section("Claims that did not hold up", empty="No claim was found false or misleading.", bullets=[
        (f"{f.get('speaker', '')} ({f.get('verdict', '')}): “{f.get('claim', '')}” {f.get('why', '')}".strip(), None)
        for f in b.get("flagged") or []]))
    out.append(Section("Questions dodged", empty="No question was left unanswered.", bullets=[
        (f"{u.get('asked_by', '')} to {u.get('asked_to', '')}: {u.get('question', '')}", None)
        for u in b.get("unanswered") or []]))
    out.append(Section("Commitments", empty="No commitment was made.", bullets=[
        (f"{c.get('speaker', '')}: {c.get('commitment', '')}", None) for c in b.get("commitments") or []]))
    out.append(Section("Clips ready", empty="No clips were picked.", bullets=[
        (f"{c.get('time', '')} {c.get('speaker', '')}: {c.get('why', '')}".strip(), c.get("url"))
        for c in b.get("clips") or []]))
    if b.get("quotes"):
        out.append(Section("Lines to quote", bullets=[(f"“{q.get('quote', '')}” {q.get('speaker', '')}", None)
                                                      for q in b["quotes"]]))
    if b.get("do_first") and b.get("watch_next"):
        out.append(Section("Follow up", bullets=[(x, None) for x in b["watch_next"]]))
    return out


# ------------------------------------------------------------------------------------ DOCX
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _x(text: str) -> str:
    return escape(_BAD_XML.sub("", str(text)), {'"': "&quot;"})


def _run(text: str, bold: bool = False, style: str | None = None) -> str:
    props = (f'<w:rStyle w:val="{style}"/>' if style else "") + ("<w:b/>" if bold else "")
    return f'<w:r>{f"<w:rPr>{props}</w:rPr>" if props else ""}<w:t xml:space="preserve">{_x(text)}</w:t></w:r>'


def _para(content: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}{content}</w:p>"


_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W}">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:spacing w:after="160"/></w:pPr><w:rPr><w:b/><w:sz w:val="40"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:qFormat/>
<w:rPr><w:color w:val="595959"/><w:sz w:val="20"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="280" w:after="80"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:after="60"/><w:ind w:left="360" w:hanging="360"/></w:pPr></w:style>
<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/><w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>
</w:styles>"""


def to_docx(b: dict) -> bytes:
    """The briefing as a Word document (Office Open XML), written with zipfile only."""
    links: list[str] = []
    body = [_para(_run(b.get("headline") or "Briefing"), "Title")]
    if kicker(b):
        body.append(_para(_run(kicker(b)), "Subtitle"))
    for s in sections(b):
        body.append(_para(_run(s.title), "Heading1"))
        body += [_para(_run(p)) for p in s.paragraphs if p]
        for text, link in s.bullets:
            content = _run("•\t" + text)
            if link:
                links.append(link)
                content += (f'<w:r><w:t xml:space="preserve"> </w:t></w:r><w:hyperlink r:id="rIdLink{len(links)}" '
                            f'w:history="1">{_run("Watch the clip", style="Hyperlink")}</w:hyperlink>')
            body.append(_para(content, "ListBullet"))
        if not s.paragraphs and not s.bullets:
            body.append(_para(_run(s.empty)))
    if b.get("written_at"):
        body.append(_para(_run(f"Written by Marx at {b['written_at'].replace('T', ' ').rstrip('Z')} UTC"
                               f"{' (automatically, when the sitting ended)' if b.get('auto') else ''}."), "Subtitle"))
    body.append('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>{"".join(body)}</w:body></w:document>')
    rels = "".join(f'<Relationship Id="rIdLink{i}" Type="{R}/hyperlink" Target="{_x(url)}" TargetMode="External"/>'
                   for i, url in enumerate(links, 1))
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>'),
        "word/_rels/document.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rIdStyles" Type="{R}/styles" Target="styles.xml"/>{rels}</Relationships>'),
        "word/document.xml": document,
        "word/styles.xml": _STYLES,
        "docProps/core.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_x(b.get("headline") or "Briefing")}</dc:title><dc:creator>Marx</dc:creator>'
            '</cp:coreProperties>'),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():     # [Content_Types].xml first, as Word expects
            z.writestr(name, text)
    return buf.getvalue()


def docx_name(b: dict) -> str:
    return f"briefing-{_safe(b.get('session', 'sitting'))}.docx"
