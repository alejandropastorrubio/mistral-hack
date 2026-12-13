"""Client-ready Executive Briefing exports: native Word (.docx), print-ready HTML/PDF memo, and email brief.

Pure stdlib (zero extra dependencies): builds a valid OOXML `.docx` archive with clean headings,
structured sections, verbatim callouts, and clickable source hyperlinks for Microsoft Word,
Google Docs, and Apple Pages. Every rendering carries the Arco origin / AI-assistance declaration
(`despatch.live.provenance`) in the file itself: DOCX document properties, an HTML meta tag, a final TXT line.
"""

from __future__ import annotations

import html as _html
import io
import re
import zipfile
from urllib.parse import urlparse
from xml.sax.saxutils import escape as _xml_escape

from . import provenance
from .briefing_freshness import notice
from .quotations import quote_credit

_REVIEW_NOTE = "AI-assisted briefing. Check quotations against the transcript and figures against cited sources before sharing."

_VERDICT_LABELS = {
    "supported": "Supported by source",
    "contradicted": "Contradicted by source",
    "misleading": "Misleading / omits context",
    "context": "Needs context",
    "unverified": "Unverified",
}


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _safe_http_url(url) -> str:
    """Allow only http/https schemes when rendering clickable HTML or DOCX source links."""
    cleaned = _clean(url)
    return cleaned if urlparse(cleaned).scheme.lower() in {"http", "https"} else ""


def _xml_safe(value) -> str:
    """Strip XML 1.0 control characters and escape XML entities."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value or ""))
    return _xml_escape(text, {'"': "&quot;"})


def _briefing_data(report: dict, cfg) -> dict:
    briefing = report.get("briefing") or {}
    claims = list(report.get("claims") or [])
    sourced_claims = [c for c in claims if c.get("sources") or c.get("verdict") in ("supported", "contradicted", "misleading", "context")]
    return {
        "notice": notice(briefing),
        "title": _clean(getattr(cfg, "title", "") or "Executive Briefing"),
        "house": _clean(getattr(cfg, "house", "")),
        "date": _clean(getattr(cfg, "report_date", getattr(cfg, "date", ""))),
        "country": _clean(getattr(cfg, "country", "")).upper(),
        "language": _clean(getattr(cfg, "source_language", "en")).upper(),
        "question": _clean(getattr(cfg, "question", "")),
        "headline": _clean(briefing.get("headline") or report.get("headline") or getattr(cfg, "title", "")),
        "summary": _clean(briefing.get("summary") or getattr(cfg, "briefing", "")),
        "sides": list(briefing.get("sides") or []),
        "key_moments": list(briefing.get("key_moments") or []),
        "unanswered": list(briefing.get("unanswered") or []),
        "flagged": list(briefing.get("flagged") or []),
        "commitments": list(briefing.get("commitments") or []),
        "quotes": list(briefing.get("quotes") or []),
        "watch_next": [_clean(x) for x in (briefing.get("watch_next") or []) if _clean(x)],
        "claims": sourced_claims[:25],
        "verdicts": dict(report.get("verdicts") or {}),
    }


def render_briefing_email(
    report: dict,
    cfg,
    *,
    prepared_for: str = "",
    prepared_by: str = "Arco Intelligence",
) -> str:
    """Crisp executive flash note formatted for immediate Email / Slack distribution."""
    d = _briefing_data(report, cfg)
    lines: list[str] = []
    meta_bits = [b for b in (d["house"], d["date"], d["country"]) if b]
    lines.append(f"EXECUTIVE BRIEFING: {d['title']}")
    if meta_bits:
        lines.append(" | ".join(meta_bits))
    if prepared_for:
        lines.append(f"Prepared for: {_clean(prepared_for)}")
    if d["notice"]:
        lines.append(d["notice"])
    lines.append("")
    if d["headline"] and d["headline"] != d["title"]:
        lines.append(d["headline"])
        lines.append("")
    if d["summary"]:
        lines.append(d["summary"])
        lines.append("")

    if d["sides"]:
        lines.append("KEY POSITIONS")
        for s in d["sides"]:
            lines.append(f"- {_clean(s.get('side'))}: {_clean(s.get('case'))}")
            if s.get("strongest"):
                lines.append(f"  Strongest point: {_clean(s.get('strongest'))}")
            if s.get("weakest"):
                lines.append(f"  Challenge/weakness: {_clean(s.get('weakest'))}")
        lines.append("")

    if d["flagged"]:
        lines.append("CLAIMS FLAGGED AGAINST SOURCES")
        for f in d["flagged"]:
            label = _VERDICT_LABELS.get(str(f.get("verdict") or ""), _clean(f.get("verdict") or "Context"))
            lines.append(f"- {_clean(f.get('speaker'))} [{label}]: {_clean(f.get('claim'))} — {_clean(f.get('why'))}")
        lines.append("")

    if d["claims"]:
        lines.append("SOURCE-VERIFIED CLAIMS & CITATIONS")
        for c in d["claims"][:12]:
            verdict = _VERDICT_LABELS.get(str(c.get("verdict") or ""), _clean(c.get("verdict") or ""))
            tag = f" [{verdict}]" if verdict else ""
            when = f" ({c['when']})" if c.get("when") else ""
            lines.append(f"- {_clean(c.get('speaker'))}{when}{tag}: {_clean(c.get('argument'))}")
            if c.get("quote"):
                lines.append(f"  Quote: \"{_clean(c.get('quote'))}\"")
            if c.get("conclusion"):
                lines.append(f"  Evidence note: {_clean(c.get('conclusion'))}")
            for src in c.get("sources") or []:
                slabel = _clean(src.get("label") or src.get("url"))
                surl = _clean(src.get("url"))
                lines.append(f"  Source: {slabel}" + (f" ({surl})" if surl else ""))
        lines.append("")

    if d["commitments"]:
        lines.append("COMMITMENTS MADE")
        for c in d["commitments"]:
            lines.append(f"- {_clean(c.get('speaker'))}: {_clean(c.get('commitment'))}")
        lines.append("")

    if d["unanswered"]:
        lines.append("QUESTIONS NOT FULLY ANSWERED")
        for u in d["unanswered"]:
            lines.append(f"- {_clean(u.get('asked_by'))} to {_clean(u.get('asked_to'))}: {_clean(u.get('question'))}")
        lines.append("")

    if d["quotes"]:
        lines.append("VERBATIM QUOTES")
        for q in d["quotes"]:
            lines.append(f"- \"{_clean(q.get('quote'))}\" — {_clean(quote_credit(q))}")
        lines.append("")

    if d["watch_next"]:
        lines.append("WHAT TO WATCH NEXT")
        for item in d["watch_next"]:
            lines.append(f"- {item}")
        lines.append("")

    lines.append("---")
    lines.append(f"Prepared by {_clean(prepared_by) or 'Arco Intelligence'}. {_REVIEW_NOTE}")
    # Reserve the record prefix even when a headline or summary quotes a provenance record.
    lines = [f"> {line}" if line.startswith(provenance.TEXT_PREFIX) else line for line in lines]
    lines.append(provenance.text_line(provenance.EXECUTIVE_BRIEFING))
    return "\n".join(lines).rstrip() + "\n"


_MEMO_CSS = """
@page { size: A4; margin: 18mm 16mm; }
:root { color-scheme: light; --ink: #171614; --muted: #5e5a52; --rule: #dedad0; --paper: #ffffff; --tint: #f7f5f0; --accent: #1c3d5a; --warn: #9b2c2c; }
* { box-sizing: border-box; }
body { margin: 0; background: #efede8; color: var(--ink); font: 15px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; }
.toolbar { position: sticky; top: 0; z-index: 10; background: #171614; color: #fff; padding: .65rem 1.25rem; display: flex; justify-content: space-between; align-items: center; gap: 1rem; font-size: .85rem; }
.toolbar button { background: #fff; color: #171614; border: 0; border-radius: 4px; padding: .4rem .85rem; font-weight: 600; cursor: pointer; }
.sheet { max-width: 820px; margin: 1.5rem auto 3rem; background: var(--paper); padding: 2.5rem 2.75rem; box-shadow: 0 2px 16px rgba(0,0,0,.07); }
.masthead { border-bottom: 2px solid var(--accent); padding-bottom: 1rem; margin-bottom: 1.5rem; display: flex; justify-content: space-between; align-items: flex-end; gap: 1rem; flex-wrap: wrap; }
.kicker { font-size: .72rem; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; color: var(--accent); margin: 0 0 .35rem; }
h1 { font: 700 1.7rem/1.2 Georgia, "Times New Roman", serif; margin: 0; }
.meta { font-size: .82rem; color: var(--muted); text-align: right; }
.summary-box { background: var(--tint); border-left: 4px solid var(--accent); padding: 1rem 1.25rem; margin: 1.25rem 0 1.75rem; }
.summary-box .lede { font: 600 1.08rem/1.35 Georgia, serif; margin: 0 0 .5rem; }
.summary-box p { margin: 0; }
h2 { font-size: .78rem; font-weight: 700; letter-spacing: .1em; text-transform: uppercase; color: var(--accent); border-bottom: 1px solid var(--rule); padding-bottom: .3rem; margin: 1.75rem 0 .85rem; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 1rem; }
.card { border: 1px solid var(--rule); border-radius: 4px; padding: .85rem 1rem; break-inside: avoid; }
.card h3 { margin: 0 0 .35rem; font-size: .95rem; }
.small { font-size: .84rem; color: var(--muted); }
.claim { border-left: 3px solid var(--rule); padding: .15rem 0 .15rem .9rem; margin: .9rem 0; break-inside: avoid; }
.badge { display: inline-block; font-size: .7rem; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; padding: .1rem .45rem; border-radius: 3px; background: var(--tint); color: var(--accent); margin-left: .4rem; }
.badge.contradicted, .badge.misleading { background: #fdecec; color: var(--warn); }
blockquote { margin: .35rem 0; padding-left: .75rem; border-left: 2px solid var(--rule); font: italic .95rem/1.5 Georgia, serif; color: #2b2926; }
ul, ol { padding-left: 1.25rem; margin: .4rem 0; }
li { margin: .35rem 0; }
a { color: var(--accent); word-break: break-word; }
footer { margin-top: 2.25rem; padding-top: .85rem; border-top: 1px solid var(--rule); font-size: .76rem; color: var(--muted); }
@media print {
  body { background: #fff; }
  .toolbar { display: none; }
  .sheet { margin: 0; padding: 0; box-shadow: none; max-width: none; }
}
"""


def render_briefing_html(
    report: dict,
    cfg,
    *,
    prepared_for: str = "",
    prepared_by: str = "Arco Intelligence",
) -> str:
    """Standalone, print-to-PDF Executive Briefing Memo HTML."""
    esc = lambda v: _html.escape(str(v or ""), quote=True)  # noqa: E731
    d = _briefing_data(report, cfg)
    org = _clean(prepared_by) or "Arco Intelligence"
    meta_lines = [b for b in (d["house"], d["date"], f"Source: {d['language']}" if d["language"] else "") if b]
    if prepared_for:
        meta_lines.insert(0, f"Prepared for: {_clean(prepared_for)}")

    parts = [
        "<!doctype html>",
        f'<html lang="{esc(getattr(cfg, "source_language", "en"))}">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        provenance.html_meta(provenance.EXECUTIVE_BRIEFING),
        f"<title>{esc(d['title'])} — Executive Briefing</title>",
        f"<style>{_MEMO_CSS}</style>",
        "</head>",
        "<body>",
        f'<div class="toolbar"><span>{esc(org)} · Executive Briefing</span>'
        '<button type="button" onclick="window.print()">Print / Save as PDF</button></div>',
        '<article class="sheet">',
        '<header class="masthead"><div>',
        f'<p class="kicker">{esc(org)} · Executive Briefing</p>',
        f"<h1>{esc(d['title'])}</h1>",
        '</div><div class="meta">' + "<br>".join(esc(x) for x in meta_lines) + "</div></header>",
    ]

    if d["notice"]:
        parts.append(f"<p><strong>{esc(d['notice'])}</strong></p>")
    if d["headline"] or d["summary"]:
        parts.append('<section class="summary-box">')
        if d["headline"]:
            parts.append(f'<p class="lede">{esc(d["headline"])}</p>')
        if d["summary"]:
            parts.append(f"<p>{esc(d['summary'])}</p>")
        parts.append("</section>")

    if d["sides"]:
        parts.append('<h2>Key Positions</h2><div class="grid">')
        for s in d["sides"]:
            parts.append('<div class="card">')
            parts.append(f"<h3>{esc(_clean(s.get('side')))}</h3>")
            parts.append(f"<p>{esc(_clean(s.get('case')))}</p>")
            if s.get("strongest"):
                parts.append(f'<p class="small"><b>Strongest point:</b> {esc(_clean(s.get("strongest")))}</p>')
            if s.get("weakest"):
                parts.append(f'<p class="small"><b>Challenge:</b> {esc(_clean(s.get("weakest")))}</p>')
            parts.append("</div>")
        parts.append("</div>")

    if d["flagged"]:
        parts.append("<h2>Claims Flagged Against Sources</h2><ul>")
        for f in d["flagged"]:
            v = str(f.get("verdict") or "context")
            label = _VERDICT_LABELS.get(v, v)
            parts.append(
                f'<li><b>{esc(_clean(f.get("speaker")))}</b>'
                f'<span class="badge {esc(v)}">{esc(label)}</span>: '
                f'{esc(_clean(f.get("claim")))} '
                f'<span class="small">— {esc(_clean(f.get("why")))}</span></li>'
            )
        parts.append("</ul>")

    if d["claims"]:
        parts.append("<h2>Evidence &amp; Source Cross-Checks</h2>")
        for c in d["claims"]:
            v = str(c.get("verdict") or "")
            label = _VERDICT_LABELS.get(v, v)
            when = f' <span class="small">{esc(c["when"])}</span>' if c.get("when") else ""
            badge = f'<span class="badge {esc(v)}">{esc(label)}</span>' if label else ""
            parts.append(f'<div class="claim"><div><b>{esc(_clean(c.get("speaker")))}</b>{when}{badge}</div>')
            if c.get("quote"):
                parts.append(f"<blockquote>“{esc(_clean(c.get('quote')))}”</blockquote>")
            if c.get("argument"):
                parts.append(f"<p>{esc(_clean(c.get('argument')))}</p>")
            if c.get("conclusion"):
                parts.append(f'<p class="small"><b>Evidence note:</b> {esc(_clean(c.get("conclusion")))}</p>')
            if c.get("sources"):
                links = []
                for src in c["sources"]:
                    slabel = esc(_clean(src.get("label") or src.get("url")))
                    surl = _safe_http_url(src.get("url"))
                    if surl:
                        links.append(f'<a href="{esc(surl)}" target="_blank" rel="noopener noreferrer">{slabel}</a>')
                    else:
                        links.append(slabel)
                parts.append(f'<p class="small">Sources: {" · ".join(links)}</p>')
            parts.append("</div>")

    if d["quotes"]:
        parts.append("<h2>Verbatim Quotes</h2>")
        for q in d["quotes"]:
            parts.append(f"<blockquote>“{esc(_clean(q.get('quote')))}” — <b>{esc(_clean(quote_credit(q)))}</b></blockquote>")

    if d["commitments"]:
        parts.append("<h2>Commitments Made</h2><ul>")
        for c in d["commitments"]:
            parts.append(f"<li><b>{esc(_clean(c.get('speaker')))}:</b> {esc(_clean(c.get('commitment')))}</li>")
        parts.append("</ul>")

    if d["unanswered"]:
        parts.append("<h2>Questions Not Fully Answered</h2><ul>")
        for u in d["unanswered"]:
            parts.append(
                f"<li><b>{esc(_clean(u.get('asked_by')))}</b> to <b>{esc(_clean(u.get('asked_to')))}</b>: "
                f"{esc(_clean(u.get('question')))}</li>"
            )
        parts.append("</ul>")

    if d["key_moments"]:
        parts.append("<h2>Key Moments</h2><ol>")
        for m in d["key_moments"]:
            parts.append(
                f'<li><span class="small">{esc(_clean(m.get("time")))}</span> '
                f'<b>{esc(_clean(m.get("speaker")))}:</b> {esc(_clean(m.get("what")))}</li>'
            )
        parts.append("</ol>")

    if d["watch_next"]:
        parts.append("<h2>What to Watch Next</h2><ul>")
        for item in d["watch_next"]:
            parts.append(f"<li>{esc(item)}</li>")
        parts.append("</ul>")

    parts.append(
        f"<footer>Prepared by {esc(org)}. {_REVIEW_NOTE}</footer>"
    )
    parts.append("</article></body></html>")
    return "\n".join(parts) + "\n"


# -------------------------------------------------------------------------------------- Native OOXML .docx
_CONTENT_TYPES_XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/{provenance.DOCX_CORE_PART}" ContentType="{provenance.DOCX_CORE_CONTENT_TYPE}"/>
  <Override PartName="/{provenance.DOCX_CUSTOM_PART}" ContentType="{provenance.DOCX_CUSTOM_CONTENT_TYPE}"/>
</Types>"""

_ROOT_RELS_XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="{provenance.DOCX_CORE_REL_TYPE}" Target="{provenance.DOCX_CORE_PART}"/>
  <Relationship Id="rId3" Type="{provenance.DOCX_CUSTOM_REL_TYPE}" Target="{provenance.DOCX_CUSTOM_PART}"/>
</Relationships>"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
        <w:sz w:val="21"/>
        <w:color w:val="1F1F1F"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr><w:spacing w:after="100" w:line="260" w:lineRule="auto"/></w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:pPr><w:spacing w:before="0" w:after="80"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="36"/><w:color w:val="171614"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr>
      <w:spacing w:before="220" w:after="80"/>
      <w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="DEDAD0"/></w:pBdr>
    </w:pPr>
    <w:rPr><w:b/><w:sz w:val="22"/><w:color w:val="1C3D5A"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Quote">
    <w:name w:val="Quote"/>
    <w:pPr>
      <w:ind w:left="360"/>
      <w:pBdr><w:left w:val="single" w:sz="12" w:space="8" w:color="1C3D5A"/></w:pBdr>
      <w:spacing w:before="60" w:after="80"/>
    </w:pPr>
    <w:rPr><w:i/><w:color w:val="3A3732"/></w:rPr>
  </w:style>
</w:styles>"""


def _w_run(text: str, *, bold: bool = False, italic: bool = False, color: str | None = None, size: int | None = None, underline: bool = False) -> str:
    props = []
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    if underline:
        props.append('<w:u w:val="single"/>')
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    if size:
        props.append(f'<w:sz w:val="{size}"/>')
    rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_xml_safe(text)}</w:t></w:r>'


def _w_p(runs_xml: str, *, style: str | None = None, indent_left: int = 0) -> str:
    ppr_parts = []
    if style:
        ppr_parts.append(f'<w:pStyle w:val="{style}"/>')
    if indent_left:
        ppr_parts.append(f'<w:ind w:left="{indent_left}"/>')
    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>" if ppr_parts else ""
    return f"<w:p>{ppr}{runs_xml}</w:p>"


def render_briefing_docx(
    report: dict,
    cfg,
    *,
    prepared_for: str = "",
    prepared_by: str = "Arco Intelligence",
) -> bytes:
    """Build a native Microsoft Word `.docx` executive briefing with clickable source links."""
    d = _briefing_data(report, cfg)
    org = _clean(prepared_by) or "Arco Intelligence"
    hyperlinks: list[tuple[str, str]] = []

    def link_run(label: str, url: str) -> str:
        rid = f"rId{len(hyperlinks) + 2}"  # rId1 is styles.xml
        hyperlinks.append((rid, url))
        return (
            f'<w:hyperlink r:id="{rid}" w:history="1">'
            + _w_run(label, color="1C3D5A", underline=True, size=18)
            + "</w:hyperlink>"
        )

    body: list[str] = []
    kicker = f"{org.upper()}  |  EXECUTIVE BRIEFING"
    if prepared_for:
        kicker += f"  |  PREPARED FOR {_clean(prepared_for).upper()}"
    body.append(_w_p(_w_run(kicker, bold=True, color="1C3D5A", size=17)))
    body.append(_w_p(_w_run(d["title"]), style="Title"))

    meta_bits = [b for b in (d["house"], d["date"], d["country"], f"Language: {d['language']}" if d["language"] else "") if b]
    if meta_bits:
        body.append(_w_p(_w_run(" · ".join(meta_bits), color="5E5A52", size=19)))

    if d["notice"]:
        body.append(_w_p(_w_run(d["notice"], bold=True, color="9B2C2C")))
    if d["headline"] and d["headline"] != d["title"]:
        body.append(_w_p(_w_run(d["headline"], bold=True, size=23)))
    if d["summary"]:
        body.append(_w_p(_w_run(d["summary"])))

    if d["sides"]:
        body.append(_w_p(_w_run("KEY POSITIONS"), style="Heading1"))
        for s in d["sides"]:
            body.append(_w_p(
                _w_run(f"{_clean(s.get('side'))}: ", bold=True)
                + _w_run(_clean(s.get("case")))
            ))
            if s.get("strongest"):
                body.append(_w_p(
                    _w_run("Strongest point: ", bold=True, color="5E5A52", size=19)
                    + _w_run(_clean(s.get("strongest")), size=19),
                    indent_left=360,
                ))
            if s.get("weakest"):
                body.append(_w_p(
                    _w_run("Challenge: ", bold=True, color="5E5A52", size=19)
                    + _w_run(_clean(s.get("weakest")), size=19),
                    indent_left=360,
                ))

    if d["flagged"]:
        body.append(_w_p(_w_run("CLAIMS FLAGGED AGAINST SOURCES"), style="Heading1"))
        for f in d["flagged"]:
            v = str(f.get("verdict") or "context")
            vlabel = _VERDICT_LABELS.get(v, v)
            vcolor = "9B2C2C" if v in ("contradicted", "misleading") else "1C3D5A"
            body.append(_w_p(
                _w_run(f"• {_clean(f.get('speaker'))} ", bold=True)
                + _w_run(f"[{vlabel}] ", bold=True, color=vcolor)
                + _w_run(f"{_clean(f.get('claim'))} — ")
                + _w_run(_clean(f.get("why")), color="5E5A52")
            ))

    if d["claims"]:
        body.append(_w_p(_w_run("EVIDENCE & SOURCE CROSS-CHECKS"), style="Heading1"))
        for c in d["claims"]:
            v = str(c.get("verdict") or "")
            vlabel = _VERDICT_LABELS.get(v, v)
            vcolor = "9B2C2C" if v in ("contradicted", "misleading") else "1C3D5A"
            when = f" ({c['when']})" if c.get("when") else ""
            header_runs = _w_run(f"{_clean(c.get('speaker'))}{when}", bold=True)
            if vlabel:
                header_runs += _w_run(f"  [{vlabel}]", bold=True, color=vcolor, size=18)
            body.append(_w_p(header_runs))
            if c.get("quote"):
                body.append(_w_p(_w_run(f"“{_clean(c.get('quote'))}”"), style="Quote"))
            if c.get("argument"):
                body.append(_w_p(_w_run(_clean(c.get("argument"))), indent_left=240))
            if c.get("conclusion"):
                body.append(_w_p(
                    _w_run("Evidence note: ", bold=True, color="5E5A52", size=19)
                    + _w_run(_clean(c.get("conclusion")), color="5E5A52", size=19),
                    indent_left=240,
                ))
            if c.get("sources"):
                src_runs = [_w_run("Sources: ", bold=True, color="5E5A52", size=18)]
                for idx, src in enumerate(c["sources"]):
                    if idx:
                        src_runs.append(_w_run(" · ", color="5E5A52", size=18))
                    slabel = _clean(src.get("label") or src.get("url"))
                    surl = _safe_http_url(src.get("url"))
                    if surl:
                        src_runs.append(link_run(slabel, surl))
                    else:
                        src_runs.append(_w_run(slabel, color="5E5A52", size=18))
                body.append(_w_p("".join(src_runs), indent_left=240))

    if d["quotes"]:
        body.append(_w_p(_w_run("VERBATIM QUOTES"), style="Heading1"))
        for q in d["quotes"]:
            body.append(_w_p(
                _w_run(f"“{_clean(q.get('quote'))}” — ", italic=True)
                + _w_run(_clean(quote_credit(q)), bold=True),
                style="Quote",
            ))

    if d["commitments"]:
        body.append(_w_p(_w_run("COMMITMENTS MADE"), style="Heading1"))
        for c in d["commitments"]:
            body.append(_w_p(
                _w_run(f"• {_clean(c.get('speaker'))}: ", bold=True)
                + _w_run(_clean(c.get("commitment")))
            ))

    if d["unanswered"]:
        body.append(_w_p(_w_run("QUESTIONS NOT FULLY ANSWERED"), style="Heading1"))
        for u in d["unanswered"]:
            body.append(_w_p(
                _w_run(f"• {_clean(u.get('asked_by'))} to {_clean(u.get('asked_to'))}: ", bold=True)
                + _w_run(_clean(u.get("question")))
            ))

    if d["key_moments"]:
        body.append(_w_p(_w_run("KEY MOMENTS"), style="Heading1"))
        for m in d["key_moments"]:
            body.append(_w_p(
                _w_run(f"• {_clean(m.get('time'))} ", color="5E5A52")
                + _w_run(f"{_clean(m.get('speaker'))}: ", bold=True)
                + _w_run(_clean(m.get("what")))
            ))

    if d["watch_next"]:
        body.append(_w_p(_w_run("WHAT TO WATCH NEXT"), style="Heading1"))
        for item in d["watch_next"]:
            body.append(_w_p(_w_run(f"• {item}")))

    body.append(_w_p(
        _w_run(
            f"Prepared by {org}. {_REVIEW_NOTE}",
            italic=True,
            color="5E5A52",
            size=17,
        )
    ))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<w:body>"
        + "".join(body)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr>'
        "</w:body></w:document>"
    )

    rel_entries = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    for rid, url in hyperlinks:
        rel_entries.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            f'Target="{_xml_safe(url)}" TargetMode="External"/>'
        )
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rel_entries)
        + "</Relationships>"
    )

    parts = (
        ("[Content_Types].xml", _CONTENT_TYPES_XML),
        ("_rels/.rels", _ROOT_RELS_XML),
        (provenance.DOCX_CORE_PART, provenance.docx_core_xml()),
        (provenance.DOCX_CUSTOM_PART, provenance.docx_custom_xml(provenance.EXECUTIVE_BRIEFING)),
        ("word/styles.xml", _STYLES_XML),
        ("word/_rels/document.xml.rels", doc_rels_xml),
        ("word/document.xml", document_xml),
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, xml in parts:
            # A fixed entry timestamp: the same briefing renders to the same bytes on every run.
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, xml)
    return buf.getvalue()
