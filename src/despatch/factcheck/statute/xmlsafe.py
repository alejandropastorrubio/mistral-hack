"""Stdlib XML parsing that never lets Expat see a DTD, an entity declaration or a re-encoded document hiding one."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET


class UnsafeXML(ValueError):
    """The document was rejected before parsing (encoding, BOM, DOCTYPE/ENTITY, size)."""


# Every byte-order mark is refused, UTF-8's included: the spec admits only plain UTF-8/ASCII documents.
_BOMS = (b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00", b"\xfe\xff", b"\xff\xfe", b"\xef\xbb\xbf")
_DECL = re.compile(r"^\s*<\?xml\b[^>]*?\bencoding\s*=\s*([\"'])([^\"']*)\1", re.IGNORECASE)
_DTD = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_ALLOWED_ENCODINGS = {"utf-8", "utf8", "us-ascii", "ascii"}
_CHARSET = re.compile(r";\s*charset\s*=\s*[\"']?([^\"';\s]+)", re.IGNORECASE)


def check_content_type(content_type: str | None) -> None:
    """A transport-declared charset other than UTF-8/ASCII is refused, even when the bytes happen to decode."""
    declared = _CHARSET.search(content_type or "")
    if declared and declared.group(1).strip().lower() not in _ALLOWED_ENCODINGS:
        raise UnsafeXML("encoding")


def check_bytes(raw: bytes, max_bytes: int | None = None, content_type: str | None = None) -> str:
    """The document as text, or `UnsafeXML`.

    Rejects any BOM (UTF-8/16/32) and NUL bytes (BOM-less UTF-16/32), any encoding other than UTF-8/ASCII declared
    in the XML declaration or the transport `charset`, invalid UTF-8, and `<!DOCTYPE`/`<!ENTITY` anywhere in the
    decoded text.
    """
    if max_bytes is not None and len(raw) > max_bytes:
        raise UnsafeXML("too_large")
    if any(raw.startswith(bom) for bom in _BOMS):
        raise UnsafeXML("bom")
    check_content_type(content_type)
    if b"\x00" in raw:
        raise UnsafeXML("nul_bytes")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise UnsafeXML("invalid_utf8") from error
    declared = _DECL.match(text)
    if declared and declared.group(2).strip().lower() not in _ALLOWED_ENCODINGS:
        raise UnsafeXML("encoding")
    if _DTD.search(text):
        raise UnsafeXML("dtd")
    return text


def parse(raw: bytes, max_bytes: int | None = None, content_type: str | None = None) -> ET.Element:
    text = check_bytes(raw, max_bytes, content_type)
    try:
        return ET.fromstring(text)
    except ET.ParseError as error:
        raise UnsafeXML("parse_error") from error


async def parse_async(raw: bytes, max_bytes: int | None = None, content_type: str | None = None) -> ET.Element:
    """`parse` off the event loop."""
    return await asyncio.to_thread(parse, raw, max_bytes, content_type)


def local(tag: str) -> str:
    """Tag name without its `{namespace}`."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""
