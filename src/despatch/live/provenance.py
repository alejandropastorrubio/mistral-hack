"""Arco origin and AI-assistance declaration embedded in every analytical export.

One record, one schema (`arco.provenance.v1`), serialised as canonical JSON (sorted keys, no spaces, ASCII) and
carried inside the exported file itself, so it can be read offline with standard tools:

- DOCX: custom document property `arco-provenance` (docProps/custom.xml), plus core properties
  (docProps/core.xml: creator, keywords, description), both registered in [Content_Types].xml and _rels/.rels.
- HTML: `<meta name="arco-provenance" content="{json}">` in the head.
- TXT / email: one final line `Arco-Provenance: {json}`.
- Markdown: one final line `<!-- Arco-Provenance: {json} -->` (invisible when rendered).
- JSON dossier: a top-level `provenance` object.

The record describes Arco's export workflow. Imported text and quoted sources retain their own authorship.
"""

from __future__ import annotations

import html
import json
from xml.sax.saxutils import escape as _xml_escape

SCHEMA = "arco.provenance.v1"
ORIGIN = "arco"
GENERATOR = "Arco Intelligence"
EXECUTIVE_BRIEFING = "executive_briefing"
ANALYTICAL_DOSSIER = "analytical_dossier"
ARTIFACTS = (EXECUTIVE_BRIEFING, ANALYTICAL_DOSSIER)
DECLARATION = "Exported by Arco Intelligence through its AI-assisted analytical workflow."

TEXT_PREFIX = "Arco-Provenance: "
HTML_META_NAME = "arco-provenance"
DOCX_PROPERTY_NAME = "arco-provenance"
DOCX_KEYWORDS = "Arco; AI-assisted"

# OOXML registrations for the two property parts.
DOCX_CORE_PART = "docProps/core.xml"
DOCX_CUSTOM_PART = "docProps/custom.xml"
DOCX_CORE_CONTENT_TYPE = "application/vnd.openxmlformats-package.core-properties+xml"
DOCX_CUSTOM_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
DOCX_CORE_REL_TYPE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
DOCX_CUSTOM_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
_CUSTOM_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"  # the fixed FMTID for user-defined properties


def record(artifact: str) -> dict:
    """The declaration for one artifact kind, as a fresh dict."""
    if artifact not in ARTIFACTS:
        raise ValueError(f"unknown artifact kind: {artifact!r}")
    return {
        "schema": SCHEMA,
        "origin": ORIGIN,
        "generator": GENERATOR,
        "artifact": artifact,
        "ai_assisted": True,
        "scope": "export_workflow",
        "human_review": "not_recorded",
    }


def serialize(artifact: str) -> str:
    """Canonical single-line JSON: byte-identical for the same artifact kind on every run."""
    return json.dumps(record(artifact), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def text_line(artifact: str) -> str:
    """The delimited one-line record for plain text and email: `Arco-Provenance: {json}`."""
    return TEXT_PREFIX + serialize(artifact)


def markdown_comment(artifact: str) -> str:
    """The text record inside an HTML comment, so rendered Markdown does not show it."""
    line = text_line(artifact)
    if "--" in line:  # would end the comment early; the record is constant, so this never happens
        raise ValueError("provenance record cannot be embedded in a Markdown comment")
    return f"<!-- {line} -->"


def html_meta(artifact: str) -> str:
    """Head tags: the standard `generator` meta plus the machine-readable record."""
    return (
        f'<meta name="generator" content="{html.escape(GENERATOR, quote=True)}">\n'
        f'<meta name="{HTML_META_NAME}" content="{html.escape(serialize(artifact), quote=True)}">'
    )


def docx_core_xml() -> str:
    """docProps/core.xml: who made the file and the human-readable declaration. No dates (no per-run values)."""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:creator>{_xml_escape(GENERATOR)}</dc:creator>"
        f"<cp:keywords>{_xml_escape(DOCX_KEYWORDS)}</cp:keywords>"
        f"<dc:description>{_xml_escape(DECLARATION)}</dc:description>"
        "</cp:coreProperties>"
    )


def docx_custom_xml(artifact: str) -> str:
    """docProps/custom.xml: the record as the custom property `arco-provenance` (Word: File > Properties)."""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        f'<property fmtid="{_CUSTOM_FMTID}" pid="2" name="{DOCX_PROPERTY_NAME}">'
        f"<vt:lpwstr>{_xml_escape(serialize(artifact))}</vt:lpwstr></property>"
        "</Properties>"
    )
