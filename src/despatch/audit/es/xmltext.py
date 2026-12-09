"""BOE ``<bloque>``/``<version>`` parsing (§2.2 R7) and safe XML.

* Safe parsing with the standard library only: any DTD (``<!DOCTYPE``), entity declaration or external entity is
  rejected before it can expand, which is what ``defusedxml`` guards against. No optional dependency needed.
* ``seq`` is the 0-based document order of a ``<version>`` inside its ``<bloque>``; ``fecha_vigencia=""`` becomes
  ``None`` ("never in force"); ``fecha_caducidad`` is read from ``<bloque>``.
* ``raw_xml`` is the verbatim byte slice of each ``<version>`` from the payload (keeps ``<strong>`` semantics).
* Plain text comes from a structure-aware extractor: block elements become paragraphs, inline markup is kept as
  text, and every editorial note (any ``nota*`` class, ``noDesde99999999``) is moved to ``notas``.
* ``version_at`` implements the in-force rule: greatest ``(fecha_vigencia, fecha_publicacion, seq)`` with
  ``fecha_vigencia`` not null and ≤ D, and nothing at all when the block has expired on D.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from xml.parsers import expat

__all__ = [
    "ParsedBloque", "ParsedVersion", "UnsafeXMLError", "block_in_force", "extract_text", "normalize_text",
    "parse_bloque", "parse_diario_xml", "parse_texto", "parse_xml", "text_sha256", "version_at",
]

DEFAULT_MAX_XML_BYTES = 128 * 1024 * 1024


class UnsafeXMLError(ValueError):
    """The payload declares a DTD or entities, or is larger than allowed."""


# --------------------------------------------------------------------------------------------------------------
# Safe parsing with byte spans
# --------------------------------------------------------------------------------------------------------------
def _forbid(kind: str):
    def handler(*_args: object) -> None:
        raise UnsafeXMLError(f"XML {kind} is not allowed in audit payloads")
    return handler


def _end_of_tag(data: bytes, idx: int) -> int:
    """Index just past the ``>`` closing the tag that starts at ``idx`` (quote-aware)."""
    quote: int | None = None
    i = idx
    n = len(data)
    while i < n:
        c = data[i]
        if quote is not None:
            if c == quote:
                quote = None
        elif c in (0x22, 0x27):          # " or '
            quote = c
        elif c == 0x3E:                  # >
            return i + 1
        i += 1
    raise ValueError("unterminated tag")


def _parse_with_spans(data: bytes, span_tags: frozenset[str], max_bytes: int
                      ) -> tuple[ET.Element, dict[ET.Element, tuple[int, int]], str]:
    if len(data) > max_bytes:
        raise UnsafeXMLError(f"XML payload of {len(data)} bytes exceeds {max_bytes}")
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _forbid("DOCTYPE")
    parser.EntityDeclHandler = _forbid("entity declaration")
    parser.UnparsedEntityDeclHandler = _forbid("unparsed entity")
    parser.ExternalEntityRefHandler = _forbid("external entity")
    parser.buffer_text = True
    spans: dict[ET.Element, tuple[int, int]] = {}
    starts: list[tuple[int, int | None]] = []
    encoding = ["utf-8"]

    def xml_decl(_version: str | None, enc: str | None, _standalone: int) -> None:
        if enc:
            encoding[0] = enc

    def start(name: str, attrs: dict[str, str]) -> None:
        if name in span_tags:
            s = parser.CurrentByteIndex
            tag_end = _end_of_tag(data, s)
            starts.append((s, tag_end if data[tag_end - 2:tag_end] == b"/>" else None))
        builder.start(name, attrs)

    def end(name: str) -> None:
        el = builder.end(name)
        if name in span_tags:
            s, empty_end = starts.pop()
            # An empty element (<version/>) ends with its start tag; otherwise expat points at "</name>".
            spans[el] = (s, empty_end if empty_end is not None else _end_of_tag(data, parser.CurrentByteIndex))

    parser.XmlDeclHandler = xml_decl
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise ValueError(f"malformed XML: {exc}") from exc
    return builder.close(), spans, encoding[0]


def parse_xml(data: bytes | str, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> ET.Element:
    """Parse untrusted XML safely (no DTD, no entities). Returns the root element."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    root, _spans, _enc = _parse_with_spans(raw, frozenset(), max_bytes)
    return root


# --------------------------------------------------------------------------------------------------------------
# Text extraction
# --------------------------------------------------------------------------------------------------------------
_BLOCK_TAGS = frozenset({
    "p", "div", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "dl", "dt", "dd", "table",
    "thead", "tbody", "tfoot", "tr", "section", "article", "pre", "caption", "figure", "figcaption", "version",
})
_CELL_TAGS = frozenset({"td", "th"})
_WS_RE = re.compile(r"[\s   ]+")


def _classes(el: ET.Element) -> list[str]:
    return (el.get("class") or "").split()


def _is_note(el: ET.Element) -> bool:
    """Editorial matter, never law (R7): any class starting with ``nota`` and ``noDesde99999999``."""
    return any(c.startswith("nota") or c.casefold() == "nodesde99999999" for c in _classes(el))


class _Paragraphs:
    def __init__(self) -> None:
        self.paragraphs: list[str] = []
        self._current: list[str] = []

    def add(self, text: str | None) -> None:
        if text:
            self._current.append(text)

    def newline(self) -> None:
        line = _WS_RE.sub(" ", "".join(self._current)).strip()
        if line:
            self.paragraphs.append(line)
        self._current = []

    def result(self) -> str:
        self.newline()
        return "\n".join(self.paragraphs)


def _walk(el: ET.Element, buf: _Paragraphs, notes: _Paragraphs) -> None:
    tag = el.tag
    if tag in _BLOCK_TAGS:
        buf.newline()
    elif tag in _CELL_TAGS:
        buf.add(" ")
    buf.add(el.text)
    for child in el:
        if child.tag == "br":
            buf.newline()
        elif _is_note(child):
            notes.newline()
            _walk(child, notes, notes)
            notes.newline()
        else:
            _walk(child, buf, notes)
        buf.add(child.tail)
    if tag in _BLOCK_TAGS:
        buf.newline()
    elif tag in _CELL_TAGS:
        buf.add(" ")


def extract_text(el: ET.Element) -> tuple[str, str]:
    """Return ``(text, notas)``: normative paragraphs joined by newlines, and editorial notes kept apart."""
    buf, notes = _Paragraphs(), _Paragraphs()
    if _is_note(el):
        _walk(el, notes, notes)
    else:
        _walk(el, buf, notes)
    return buf.result(), notes.result()


def normalize_text(text: str) -> str:
    """Normalisation used for hashing and comparisons: NFC, whitespace runs collapsed to one space, stripped."""
    return _WS_RE.sub(" ", unicodedata.normalize("NFC", text or "")).strip()


def text_sha256(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------------------------------
# <bloque>/<version>
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ParsedVersion:
    seq: int
    id_norma: str | None
    fecha_publicacion: str | None
    fecha_vigencia: str | None          # None when served as "": never in force (R7)
    raw_xml: str
    text: str
    notas: str
    text_sha256: str


@dataclass
class ParsedBloque:
    id_bloque: str
    tipo: str | None
    titulo: str | None
    fecha_caducidad: str | None
    parent_heading: str | None
    versions: list[ParsedVersion] = field(default_factory=list)


def _attr(el: ET.Element, name: str) -> str | None:
    value = el.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_bloques(data: bytes, max_bytes: int) -> list[ParsedBloque]:
    root, spans, encoding = _parse_with_spans(data, frozenset({"version"}), max_bytes)
    bloques: list[ParsedBloque] = []
    heading: str | None = None
    for b in root.iter("bloque"):
        id_bloque = b.get("id")
        if not id_bloque:
            raise ValueError("<bloque> without id")
        tipo = _attr(b, "tipo")
        titulo = b.get("titulo")
        pb = ParsedBloque(id_bloque=id_bloque, tipo=tipo, titulo=titulo, fecha_caducidad=_attr(b, "fecha_caducidad"),
                          parent_heading=heading)
        for seq, v in enumerate(b.findall("version")):
            start, end = spans[v]
            raw = data[start:end].decode(encoding, errors="replace")
            text, notas = extract_text(v)
            pb.versions.append(ParsedVersion(
                seq=seq, id_norma=_attr(v, "id_norma"), fecha_publicacion=_attr(v, "fecha_publicacion"),
                fecha_vigencia=_attr(v, "fecha_vigencia"), raw_xml=raw, text=text, notas=notas,
                text_sha256=text_sha256(text)))
        bloques.append(pb)
        if tipo == "encabezado" and titulo:
            heading = " ".join(titulo.split())
    return bloques


def parse_texto(data: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> list[ParsedBloque]:
    """Parse an S5 ``/texto`` payload: every ``<bloque>`` with every historical ``<version>``, in document order."""
    return _parse_bloques(data, max_bytes)


def parse_bloque(data: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> ParsedBloque:
    """Parse an S6 ``/texto/bloque/{id}`` payload (exactly one ``<bloque>``)."""
    bloques = _parse_bloques(data, max_bytes)
    if len(bloques) != 1:
        raise ValueError(f"expected one <bloque>, found {len(bloques)}")
    return bloques[0]


def block_in_force(fecha_caducidad: str | None, on: str) -> bool:
    """R7: a block with ``fecha_caducidad <= D`` is not in force on D."""
    return fecha_caducidad is None or fecha_caducidad > on


def version_at(versions: Iterable[ParsedVersion], on: str, fecha_caducidad: str | None = None
               ) -> ParsedVersion | None:
    """The version in force on ``on`` (YYYYMMDD), or None (never in force yet, or block expired)."""
    if not block_in_force(fecha_caducidad, on):
        return None
    candidates = [v for v in versions if v.fecha_vigencia is not None and v.fecha_vigencia <= on]
    if not candidates:
        return None
    return max(candidates, key=lambda v: (v.fecha_vigencia or "", v.fecha_publicacion or "", v.seq))


# --------------------------------------------------------------------------------------------------------------
# S10 xml.php metadata
# --------------------------------------------------------------------------------------------------------------
DIARIO_FIELDS: Sequence[str] = (
    "identificador", "titulo", "rango", "fecha_publicacion", "fecha_vigencia", "fecha_derogacion",
    "estatus_legislativo", "estatus_derogacion", "judicialmente_anulada", "vigencia_agotada", "url_pdf",
    "url_pdf_catalan", "url_pdf_euskera", "url_pdf_gallego", "url_pdf_valenciano",
)


def parse_diario_xml(data: bytes) -> dict[str, str | None]:
    """Fields of S10 ``xml.php`` (first occurrence under ``<metadatos>``). ``url_pdf_*`` stay relative (R11)."""
    root = parse_xml(data)
    meta = root.find("metadatos")
    scope = meta if meta is not None else root
    out: dict[str, str | None] = {}
    for name in DIARIO_FIELDS:
        el = scope.find(f".//{name}")
        value = "".join(el.itertext()).strip() if el is not None else ""
        out[name] = value or None
    return out
