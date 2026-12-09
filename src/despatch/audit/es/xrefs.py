"""Deterministic Spanish cross-reference grammar and resolver (plan §3.2, R6, R7).

Stdlib only (``re``, ``sqlite3``, ``unicodedata``) so it runs without the ``audit`` dependency group.

Two layers:

* :func:`parse` turns Spanish legal prose into :class:`Ref` objects with character spans into the
  original text.  It covers ``artículo N[.M][ letra)]``, ``apartado``/``número``/``párrafo``/``letra``
  composites, ``bis|ter|quáter…`` suffixes, ordinals in words (``disposición adicional vigésima
  tercera``), numeric ordinals (``3.ª``), lists, ranges (``artículos 127 a 130``), internal qualifiers
  (``de esta ley`` …), self references (``de este artículo``), anaphora (``de la citada ley``) and
  external norms (``Ley 39/2015, de 1 de octubre``, ``Real Decreto Legislativo 2/2015``, EU acts and a
  canonical alias table).
* :class:`Resolver` resolves a :class:`Ref` against the §3.1 SQLite tables (``norma``, ``bloque``,
  ``version``) on a date ``D``.  **It never derives a block ID from a number**: a block is found only by
  matching the parsed reference against the key parsed from ``bloque.titulo`` (plus ``parent_heading``
  for repeated disposition ordinals), or through a grouped range block such as ``as127a130``.

Resolution values are the ``xref.resolution`` enum: ``ok | null | derogado | caducado | external |
ambiguous``.  ``ambiguous`` is never flagged downstream.  Whenever the evidence is insufficient the
resolver prefers ``ok``/``ambiguous`` over ``null`` (precision over recall, G3).
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Iterable, Iterator

__all__ = [
    "ALIASES",
    "BlockIndex",
    "NormCite",
    "Ref",
    "Resolution",
    "Resolver",
    "XrefRow",
    "apartado_segments",
    "block_key_from_title",
    "extract",
    "fold",
    "in_force_version",
    "in_force_versions",
    "is_repeal_marker_only",
    "letter_segments",
    "mask_replacement_text",
    "parse",
    "persist",
    "por_resolucion",
    "relation_scope",
    "replacement_spans",
    "scope_from_texto",
]

RESOLUTIONS = ("ok", "null", "derogado", "caducado", "external", "ambiguous")

# ---------------------------------------------------------------------------------------------
# Folding: casefold + strip accents, one output char per input char so spans map 1:1.


def fold(text: str) -> str:
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c)).lower()
        out.append(base if len(base) == 1 else ch.lower()[:1] or ch)
    return "".join(out)


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------------------------
# Lexicon

SUFFIXES = (
    "bis", "ter", "quater", "quinquies", "sexies", "septies", "octies", "nonies", "novies", "decies",
    "undecies", "duodecies", "terdecies", "quaterdecies", "quindecies", "sexdecies", "septdecies",
    "octodecies", "novodecies", "vicies",
)
SUF = r"(?:" + "|".join(sorted(SUFFIXES, key=len, reverse=True)) + r")"

_UNITS = r"(?:primer[oa]?|segund[oa]|tercer[oa]?|cuart[oa]|quint[oa]|sext[oa]|septim[oa]|setim[oa]|octav[oa]|noven[oa])"
_TEENS = rf"(?:undecim[oa]|duodecim[oa]|decim[oa]?\s?{_UNITS}|decim[oa])"
_TENS = r"(?:vigesim|trigesim|cuadragesim|quincuagesim|sexagesim|septuagesim|octogesim|nonagesim|centesim)[oa]"
ORDW = rf"(?:{_TENS}(?:\s?(?:{_TEENS}|{_UNITS}))?|{_TEENS}|{_UNITS}|unic[oa])"
ORDN = r"(?:\d{1,3}(?:\s?\.?\s?[ªº](?![a-z]))?)"
ORD_ANY = rf"(?:{ORDW}|{ORDN})"

_UNIT_VAL = {
    "primer": 1, "segund": 2, "tercer": 3, "cuart": 4, "quint": 5, "sext": 6, "septim": 7, "setim": 7,
    "octav": 8, "noven": 9,
}
_TENS_VAL = {
    "vigesim": 20, "trigesim": 30, "cuadragesim": 40, "quincuagesim": 50, "sexagesim": 60,
    "septuagesim": 70, "octogesim": 80, "nonagesim": 90, "centesim": 100,
}


def ordinal_value(token: str) -> int | None:
    """Value of a folded ordinal (``vigesima tercera`` → 23, ``3.ª`` → 3, ``unica`` → 1)."""
    s = re.sub(r"[\s.ªº]", "", token)
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if re.fullmatch(r"unic[oa]", s):
        return 1
    total = 0
    m = re.match(r"(vigesim|trigesim|cuadragesim|quincuagesim|sexagesim|septuagesim|octogesim|nonagesim|centesim)[oa]", s)
    if m:
        total += _TENS_VAL[m.group(1)]
        s = s[m.end():]
    if s.startswith("undecim"):
        return total + 11 if re.fullmatch(r"undecim[oa]", s) else None
    if s.startswith("duodecim"):
        return total + 12 if re.fullmatch(r"duodecim[oa]", s) else None
    m = re.match(r"decim[oa]?", s)
    if m:
        total += 10
        s = s[m.end():]
    if s:
        m = re.fullmatch(r"(primer|segund|tercer|cuart|quint|sext|septim|setim|octav|noven)[oa]?", s)
        if not m:
            return None
        total += _UNIT_VAL[m.group(1)]
    return total or None


# Cardinal apartado words ("artículo 20.Uno.16.º de la Ley del IVA"): the LIVA numbers apartados "Uno.", "Dos." …
CARDINALS = (
    "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce", "trece",
    "catorce", "quince", "dieciseis", "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidos",
    "veintitres", "veinticuatro", "veinticinco", "veintiseis", "veintisiete", "veintiocho", "veintinueve", "treinta",
)
CARD = r"(?:" + "|".join(sorted(CARDINALS, key=len, reverse=True)) + r")"


def cardinal_label(word: str) -> str | None:
    """Canonical apartado label for a cardinal word (``uno`` / ``UNO`` → ``Uno``)."""
    w = fold(word.strip())
    return w.capitalize() if w in CARDINALS else None


MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
MONTH_RE = r"(?:" + "|".join(MONTHS) + r")"

DISP_KIND = {"adicional": "da", "transitori": "dt", "derogatori": "dd", "final": "df"}


def _disp_kind(word: str) -> str | None:
    for stem, code in DISP_KIND.items():
        if word.startswith(stem):
            return code
    return None


# ---------------------------------------------------------------------------------------------
# Alias table (§3.2): codes without a usable numero_oficial, plus the flagship statutes' common names.
# Keys are folded.  ``acronym`` aliases are only accepted directly after a reference, never standalone,
# and only when the original spelling carries at least two capitals.  Only identifiers verified in
# plan §4.1 are listed; anything else falls through to numero_oficial + rango or ends ``external``.


@dataclass(frozen=True)
class Alias:
    name: str
    identificador: str
    acronym: bool = False


ALIASES: tuple[Alias, ...] = (
    Alias("constitucion espanola", "BOE-A-1978-31229"),
    Alias("constitucion", "BOE-A-1978-31229"),
    Alias("ce", "BOE-A-1978-31229", True),
    Alias("codigo civil", "BOE-A-1889-4763"),
    Alias("cc", "BOE-A-1889-4763", True),
    Alias("codigo penal", "BOE-A-1995-25444"),
    Alias("cp", "BOE-A-1995-25444", True),
    Alias("ley del impuesto sobre la renta de las personas fisicas", "BOE-A-2006-20764"),
    Alias("ley del irpf", "BOE-A-2006-20764"),
    Alias("ley irpf", "BOE-A-2006-20764"),
    Alias("lirpf", "BOE-A-2006-20764", True),
    Alias("ley del impuesto sobre el valor anadido", "BOE-A-1992-28740"),
    Alias("ley del iva", "BOE-A-1992-28740"),
    Alias("ley iva", "BOE-A-1992-28740"),
    Alias("liva", "BOE-A-1992-28740", True),
    Alias("ley del impuesto sobre sociedades", "BOE-A-2014-12328"),
    Alias("lis", "BOE-A-2014-12328", True),
    Alias("ley general tributaria", "BOE-A-2003-23186"),
    Alias("lgt", "BOE-A-2003-23186", True),
    Alias("ley del estatuto de los trabajadores", "BOE-A-2015-11430"),
    Alias("estatuto de los trabajadores", "BOE-A-2015-11430"),
    Alias("et", "BOE-A-2015-11430", True),
    Alias("ley general de la seguridad social", "BOE-A-2015-11724"),
    Alias("lgss", "BOE-A-2015-11724", True),
    Alias("ley del procedimiento administrativo comun de las administraciones publicas", "BOE-A-2015-10565"),
    Alias("lpac", "BOE-A-2015-10565", True),
    Alias("lpacap", "BOE-A-2015-10565", True),
    Alias("ley de regimen juridico del sector publico", "BOE-A-2015-10566"),
    Alias("lrjsp", "BOE-A-2015-10566", True),
    Alias("ley de contratos del sector publico", "BOE-A-2017-12902"),
    Alias("lcsp", "BOE-A-2017-12902", True),
    Alias("ley por el derecho a la vivienda", "BOE-A-2023-12203"),
    Alias("ley organica de proteccion de datos personales y garantia de los derechos digitales", "BOE-A-2018-16673"),
    Alias("lopdgdd", "BOE-A-2018-16673", True),
    Alias("ley de enjuiciamiento civil", "BOE-A-2000-323"),
    Alias("lec", "BOE-A-2000-323", True),
    Alias("ley de enjuiciamiento criminal", "BOE-A-1882-6036"),
    Alias("lecrim", "BOE-A-1882-6036", True),
    Alias("ley organica sobre derechos y libertades de los extranjeros en espana y su integracion social", "BOE-A-2000-544"),
    Alias("ley sobre trafico, circulacion de vehiculos a motor y seguridad vial", "BOE-A-2015-11722"),
    Alias("ley de arrendamientos urbanos", "BOE-A-1994-26003"),
    Alias("lau", "BOE-A-1994-26003", True),
    Alias("ley de sociedades de capital", "BOE-A-2010-10544"),
    Alias("lsc", "BOE-A-2010-10544", True),
)
_ALIASES_BY_LEN = sorted(ALIASES, key=lambda a: len(a.name), reverse=True)

RANGO_RE = (
    r"(?:ley\s+organica|real\s+decreto\s+legislativo|real\s+decreto[\s-]+ley|real\s+decreto|"
    r"decreto\s+legislativo|decreto[\s-]+ley|decreto\s+foral|decreto|orden(?:\s+ministerial)?|resolucion|ley)"
)
NUMBERED_RE = re.compile(
    rf"(?P<rango>{RANGO_RE})\s+(?:n\.?[ºo]\s*)?(?P<num>(?:[a-z]{{2,5}}/)?\d{{1,5}}/(?P<year>\d{{4}}))"
    rf"(?:\s*,\s*de\s+(?P<day>\d{{1,2}})\s+de\s+(?P<mon>{MONTH_RE})(?:\s+de\s+(?P<yr2>\d{{4}}))?)?"
)
EU_RE = re.compile(
    r"(?:reglamento|directiva|decision)(?:\s+(?:delegad[oa]|de\s+ejecucion))?\s*\((?:ue|ce|cee|euratom)\)\s*"
    r"(?:n\.?\s?[ºo]\s*)?\d{1,4}/\d{1,5}(?:/(?:ue|ce|cee))?"
    r"|directiva\s+\d{2,4}/\d{1,4}/(?:ue|ce|cee)"
)


def rango_norm(text: str) -> str:
    return re.sub(r"[\s-]+", " ", fold(text)).strip()


# ---------------------------------------------------------------------------------------------
# Data classes


@dataclass(frozen=True)
class NormCite:
    kind: str  # numbered | alias | eu | generic
    text: str
    rango: str | None = None
    numero: str | None = None
    fecha: str | None = None  # YYYYMMDD when cited
    alias_id: str | None = None
    year_qualified: bool = False  # "Ley de Arrendamientos Urbanos de 1964": an older homonym


@dataclass(frozen=True)
class Ref:
    kind: str  # articulo | disposicion | apartado | norma
    span: str
    char_start: int
    char_end: int
    key: tuple | None = None  # ('art', 12, 'bis') | ('da', 23, '')
    range_end: tuple | None = None
    apartado: str | None = None
    letra: str | None = None
    parrafo: int | None = None
    qualifier: str = "unqualified"  # unqualified|internal|self|external|anaphoric|relative
    norm: NormCite | None = None
    # Further divisions below the apartado, outermost first: ``("1", "6.º")`` for ``artículo 91.Uno.1.6.º``.
    subdivision: tuple[str, ...] = ()
    # "quoted" inside replacement wording («…» after "queda redactado"), "lead_in" in the clause introducing it.
    context: str = ""

    @property
    def label(self) -> str:
        """Canonical label used in ``relacion.scope_json`` and tests (``art:12bis.3.f)``)."""
        if self.kind == "norma":
            return "norma"
        if self.key is None:
            base = "self"
        else:
            base = f"{self.key[0]}:{self.key[1]}{self.key[2]}"
            if self.range_end:
                base += f"-{self.range_end[1]}{self.range_end[2]}"
        return base + (f".{self.apartado_label}" if self.apartado_label else "")

    @property
    def apartado_label(self) -> str | None:
        parts = []
        if self.apartado:
            parts.append(self.apartado)
        parts.extend(self.subdivision)
        if self.letra:
            parts.append(f"{self.letra})")
        if self.parrafo:
            parts.append(f"párrafo {self.parrafo}")
        return ".".join(parts) or None


@dataclass(frozen=True)
class Resolution:
    resolution: str
    tgt_identificador: str | None = None
    tgt_bloque: str | None = None
    tgt_apartado: str | None = None
    reason: str | None = None
    tgt_seq: int | None = None
    tgt_fecha_vigencia: str | None = None
    tgt_fecha_publicacion: str | None = None
    tgt_id_norma: str | None = None
    fecha_caducidad: str | None = None
    marker: str | None = None
    candidates: tuple[str, ...] = ()

    def evidence(self) -> dict:
        out = {k: v for k, v in self.__dict__.items() if v not in (None, ())}
        if self.candidates:
            out["candidates"] = list(self.candidates)
        return out


@dataclass
class XrefRow:
    """One row of the §3.1 ``xref`` table plus the parsed reference and the resolution evidence."""

    src_identificador: str
    src_bloque: str
    src_seq: int
    span: str
    char_start: int
    char_end: int
    ref: Ref
    res: Resolution
    src_fecha_vigencia: str | None = None
    src_fecha_publicacion: str | None = None
    src_id_norma: str | None = None

    @property
    def tgt_identificador(self) -> str | None:
        return self.res.tgt_identificador

    @property
    def tgt_bloque(self) -> str | None:
        return self.res.tgt_bloque

    @property
    def tgt_apartado(self) -> str | None:
        return self.res.tgt_apartado

    @property
    def resolution(self) -> str:
        return self.res.resolution

    def as_db_row(self) -> tuple:
        return (
            self.src_identificador, self.src_bloque, self.src_seq, self.span, self.char_start, self.char_end,
            self.res.tgt_identificador, self.res.tgt_bloque, self.res.tgt_apartado, self.res.resolution,
        )


# ---------------------------------------------------------------------------------------------
# Parser

_SEP_LIST = re.compile(r"\s*,\s*(?:y\s+|e\s+)?|\s+(?:y|e|o|u)\s+")
_SEP_RANGE = re.compile(r"\s+(?:a|al|hasta(?:\s+el)?)\s+(?:los?\s+)?")
_ART_HEAD = re.compile(r"(?:articulos?|arts?\s?\.)\s*")
_ORD_ITEM = r"\d{1,3}\s?\.?\s?[ºª]"   # "16.º", "6.º", "3ª"
_ART_ITEM = re.compile(
    rf"(?P<n>\d{{1,4}})(?:(?:\s+|-)(?P<suf>{SUF})\b)?"
    # LIVA composites: 20.Uno.16.º / 91.uno.1.6.º / 7.Dos
    rf"(?:\.(?P<apw>{CARD})(?![a-z])"
    rf"(?:\.(?P<sub>\d{{1,3}})(?!\d|\s?\.?\s?[ºª]))?(?:\.(?P<ord>{_ORD_ITEM}))?"
    rf"|\.(?P<ap>\d{{1,3}})(?!\d|\s?\.?\s?[ºª])(?:\s+(?P<apsuf>bis|ter|quater)\b)?(?:\.(?P<ord2>{_ORD_ITEM}))?"
    rf"|\.(?P<ord3>{_ORD_ITEM}))?"
    rf"(?:\s*\.?\s*(?P<le>[a-z])\)|\.(?P<le2>[a-z])(?![a-z]))?"
)
_ART_WORD = re.compile(rf"(?P<w>{ORDW})\b")
_DISP_HEAD = re.compile(r"disposici(?:on|ones)\s+(?P<dk>adicional(?:es)?|transitori[ao]s?|derogatori[ao]s?|final(?:es)?)\s+")
# Abbreviated dispositions ("la DA 3ª", "D.T. 2.ª", "disp. adic. tercera"). The bare two-letter form must be
# upper case in the original text (folded "da" is also the verb "da").
_DISP_ABBR = re.compile(
    r"(?:d\.\s?(?P<k1>[atfd])\.|disp\.\s?(?P<k2>adic|transit|trans|derog|fin)(?:\.|ional|oria|atoria|al)?|(?P<k3>d[atfd]))"
    rf"\s*(?={ORD_ANY}(?![a-z0-9]))"
)
_ABBR_KIND = {"a": "da", "t": "dt", "d": "dd", "f": "df", "adic": "da", "trans": "dt", "transit": "dt",
              "derog": "dd", "fin": "df"}
_DISP_ITEM = re.compile(rf"(?P<o>{ORD_ANY})(?![a-z0-9])(?:(?:\s+|-)(?P<suf>{SUF})\b)?")
_DISP_LIST_KIND = re.compile(r"(?:la\s+)?(?:disposicion\s+)?(?P<dk>adicional|transitoria|derogatoria|final)\s+")
_PRE = re.compile(
    rf"(?:(?:la\s+|las\s+)?letras?\s+(?P<le>[a-z]\)(?:\s*(?:,|\by\b|\be\b|\bo\b)\s*[a-z]\))*)\s*,?\s+(?:del|de\s+la|de)\s+)?"
    rf"(?:(?:el\s+|los\s+)?(?P<pk>apartados?|numeros?|parrafos?)\s+"
    rf"(?P<pv>(?:\d{{1,3}}(?:\s+(?:bis|ter))?|{ORDW})(?:\s*(?:,|\by\b)\s*(?:\d{{1,3}}(?:\s+(?:bis|ter))?|{ORDW}))*)"
    rf"(?:\s*\.?\s*(?P<le3>[a-z])\))?\s*,?\s+(?:del|de\s+la|de)\s+)?"
)
_POST_AP = re.compile(
    r"\s*,\s*(?:(?:apartado|numero)\s+(?P<ap>\d{1,3})(?:\s*,\s*letra\s+(?P<le>[a-z])\))?|letra\s+(?P<le_only>[a-z])\))"
)
_STANDALONE_AP = re.compile(
    r"(?:el\s+|los\s+)?apartados?\s+(?P<a1>\d{1,3}(?:\s+(?:bis|ter))?)"
    r"(?:\s*\.?\s*(?P<le>[a-z])\)|\s*,\s*letra\s+(?P<le2>[a-z])\))?"
    r"(?P<more>(?:\s*(?:,|\by\b)\s*\d{1,3}(?![\d,]|\.\d))*)"
)
_SELF_TAIL = re.compile(
    r"\s*,?\s*(?:del|de)\s+(?:este|esta|el\s+presente|la\s+presente|el\s+mismo|la\s+misma|presente|mismo|misma)\s+"
    r"(?:articulo|disposicion|precepto)\b"
)
_SELF_ART = re.compile(r"(?:este|el\s+presente|el\s+mismo|presente|mismo)\s+articulo\b")
_SELF_DISP = re.compile(r"(?:esta|la\s+presente|la\s+misma)\s+disposicion\b")
_REL_OTHER = re.compile(r"(?:el\s+)?articulo\s+(?:anterior|siguiente|precedente)\b")
_INTERNAL_Q = re.compile(
    r"\s*,?\s*(?:de\s+(?:esta|este|la\s+presente|el\s+presente)|del\s+presente)\s+"
    r"(?:ley(?:\s+organica)?|codigo|real\s+decreto(?:[\s-]+ley|\s+legislativo)?|decreto(?:[\s-]+ley|\s+legislativo)?"
    r"|texto(?:\s+refundido)?|reglamento|norma|orden|constitucion|estatuto)\b"
)
_ANAPHOR_Q = re.compile(
    r"\s*,?\s*(?:de\s+la\s+(?:citada|mencionada|referida|precitada|misma)|de\s+dicha|del\s+(?:citado|mencionado|referido|precitado|mismo)|de\s+dicho)"
    r"(?:\s+(?:ley(?:\s+organica)?|real\s+decreto(?:[\s-]+ley|\s+legislativo)?|codigo|norma|texto(?:\s+refundido)?|reglamento|decreto))?\b"
)
_EXT_LEAD = re.compile(r"\s*,?\s*(?:de\s+la|del|de)\s+(?:texto\s+refundido\s+de\s+la\s+)?")
_GENERIC_Q = re.compile(
    r"\s*,?\s*(?:de\s+la|del|de)\s+(?:ley|reglamento|real\s+decreto|decreto|codigo|texto\s+refundido|orden|directiva|convenio|tratado|estatuto)\b"
)
_START = re.compile(
    r"(?:(?<![a-z])(?:la\s+|las\s+)?letras?\s+[a-z]\)"
    rf"|(?<![a-z])(?:el\s+|los\s+)?(?:apartados?|numeros?|parrafos?)\s+(?:\d|{ORDW}\b)"
    r"|(?<![a-z])articulos?(?![a-z])|(?<![a-z])arts?\s?\.\s*\d"
    r"|(?<![a-z])disposici(?:on|ones)\s+(?:adicional|transitori|derogatori|final)"
    r"|(?<![a-z])(?:d\.\s?[atfd]\.|disp\.\s?(?:adic|trans|derog|fin)|d[atfd](?=\s*\d|\s+(?:primer|segund|tercer|cuart|quint|sext|septim|octav|noven|decim|undecim|duodecim|vigesim|trigesim|unic))))"
)


def _suffix(s: str | None) -> str:
    return (s or "").strip()


def _ord_label(raw: str | None) -> str | None:
    """``16.º`` / ``16 º`` / ``3ª`` → ``16.º`` / ``3.ª`` (the canonical ordinal item label)."""
    if not raw:
        return None
    digits = re.match(r"\d+", raw).group(0)
    return f"{int(digits)}.{'ª' if 'ª' in raw else 'º'}"


def _apartado_value(raw: str | None) -> str | None:
    if not raw:
        return None
    raw = _ws(raw)
    if raw[:1].isdigit():
        return raw
    val = ordinal_value(raw)
    return str(val) if val else None


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.f = fold(text)
        self.refs: list[Ref] = []

    # -- norm designations -------------------------------------------------------------------
    def norm_at(self, pos: int, *, allow_acronym: bool) -> tuple[NormCite, int] | None:
        f = self.f
        m = EU_RE.match(f, pos)
        if m:
            return NormCite("eu", self.text[m.start():m.end()]), m.end()
        m = NUMBERED_RE.match(f, pos)
        if m:
            fecha = None
            if m.group("day") and m.group("mon"):
                yr = m.group("yr2") or m.group("year")
                try:
                    fecha = date(int(yr), MONTHS[m.group("mon")], int(m.group("day"))).strftime("%Y%m%d")
                except ValueError:
                    fecha = None
            return (
                NormCite("numbered", self.text[m.start():m.end()], rango=rango_norm(m.group("rango")),
                         numero=self.text[m.start("num"):m.end("num")],
                         fecha=fecha),
                m.end(),
            )
        for alias in _ALIASES_BY_LEN:
            if alias.acronym and not allow_acronym:
                continue
            end = pos + len(alias.name)
            if f.startswith(alias.name, pos) and (end >= len(f) or not f[end].isalnum()):
                if alias.acronym:
                    orig = self.text[pos:end]
                    if sum(1 for c in orig if c.isupper()) < 2:
                        continue
                ym = re.match(r"\s*,?\s+de\s+(?:\d{1,2}\s+de\s+" + MONTH_RE + r"\s+de\s+)?(\d{4})\b", f[end:])
                year_q = bool(ym)
                return NormCite("alias", self.text[pos:end], alias_id=alias.identificador, year_qualified=year_q), end
        return None

    # -- qualifiers ----------------------------------------------------------------------------
    def qualifier(self, pos: int) -> tuple[str, NormCite | None, int]:
        f = self.f
        m = re.compile(r"\s*,?\s*(?:de\s+|del\s+)").match(f, pos)
        if m:
            after = m.end()
            if _SELF_ART.match(f, after) or _SELF_DISP.match(f, after):
                sm = _SELF_ART.match(f, after) or _SELF_DISP.match(f, after)
                return "self", None, sm.end()
        m = _INTERNAL_Q.match(f, pos)
        if m:
            end = m.end()
            # "de esta Ley Orgánica", "del presente real decreto-ley": swallow trailing rango words.
            tail = re.match(r"(?:\s+organica|\s+legislativo|\s*-?\s*ley|\s+refundido)*", f[end:])
            return "internal", None, end + (tail.end() if tail else 0)
        m = _ANAPHOR_Q.match(f, pos)
        if m:
            return "anaphoric", None, m.end()
        m = _EXT_LEAD.match(f, pos)
        if m:
            got = self.norm_at(m.end(), allow_acronym=True)
            if got:
                cite, end = got
                return "external", cite, end
        m = re.compile(r"\s+").match(f, pos)
        if m:
            got = self.norm_at(m.end(), allow_acronym=True)
            if got and got[0].kind == "alias":
                cite, end = got
                return "external", cite, end
        m = _GENERIC_Q.match(f, pos)
        if m:
            return "generic", NormCite("generic", self.text[m.start():m.end()].strip(" ,")), m.end()
        return "unqualified", None, pos

    # -- items -----------------------------------------------------------------------------------
    def art_items(self, pos: int) -> tuple[list[dict], int]:
        f = self.f
        items: list[dict] = []
        m = _ART_ITEM.match(f, pos)
        if not m:
            w = _ART_WORD.match(f, pos)
            if w and ordinal_value(w.group("w")):
                return [{"n": ordinal_value(w.group("w")), "suf": "", "start": pos, "end": w.end()}], w.end()
            return [], pos
        items.append(self._art_item(m))
        end = m.end()
        while True:
            r = _SEP_RANGE.match(f, end)
            if r:
                m2 = _ART_ITEM.match(f, r.end())
                if m2 and not m2.group("ap"):
                    items[-1]["range_end"] = self._art_item(m2)
                    end = m2.end()
                    continue
            s = _SEP_LIST.match(f, end)
            if s:
                m2 = _ART_ITEM.match(f, s.end())
                if m2 and not re.match(r"\d*\s*(?:de|del)\s+(?:" + MONTH_RE + r")", f[m2.start():m2.end() + 12]):
                    # avoid swallowing "…y 5 de octubre" style dates and "y 2.000 euros" amounts
                    if re.match(r"\d+(?:[.,]\d{3})+", f[m2.start():]):
                        break
                    items.append(self._art_item(m2))
                    end = m2.end()
                    continue
            break
        return items, end

    @staticmethod
    def _art_item(m: re.Match) -> dict:
        n, ap = int(m.group("n")), m.group("ap")
        if ap and len(ap) == 3 and n < 10 and not m.group("suf") and not m.group("ord2"):
            # "artículo 1.255" is article 1255 (thousands separator), never apartado 255
            n, ap = n * 1000 + int(ap), None
        sub: tuple[str, ...] = ()
        if m.group("apw"):
            ap = cardinal_label(m.group("apw"))
            sub = tuple(x for x in (m.group("sub"), _ord_label(m.group("ord"))) if x)
        elif ap:
            ap = ap + (" " + m.group("apsuf") if m.group("apsuf") else "")
            sub = tuple(x for x in (_ord_label(m.group("ord2")),) if x)
        elif m.group("ord3"):
            sub = (_ord_label(m.group("ord3")),)
        return {
            "n": n, "suf": _suffix(m.group("suf")), "ap": ap or None, "sub": sub,
            "le": m.group("le") or m.group("le2"), "start": m.start(), "end": m.end(),
        }

    def disp_items(self, pos: int, kind: str) -> tuple[list[dict], int]:
        f = self.f
        items: list[dict] = []
        m = _DISP_ITEM.match(f, pos)
        if not m or ordinal_value(m.group("o")) is None:
            return [], pos
        items.append({"kind": kind, "n": ordinal_value(m.group("o")), "suf": _suffix(m.group("suf")),
                      "start": m.start(), "end": m.end()})
        end = m.end()
        while True:
            s = _SEP_LIST.match(f, end)
            if not s:
                break
            k2 = kind
            p2 = s.end()
            km = _DISP_LIST_KIND.match(f, p2)
            if km:
                k2 = DISP_KIND_FROM(km.group("dk"))
                p2 = km.end()
            m2 = _DISP_ITEM.match(f, p2)
            if not m2 or ordinal_value(m2.group("o")) is None:
                break
            # do not read "y 2015", "y 3 de octubre" or ", segundo párrafo" as dispositions
            if re.match(r"\d{4}\b|\d+\s+de\s+" + MONTH_RE, f[m2.start():]):
                break
            word = m2.group("o")
            if word[:1].isalpha() and not word.endswith("a"):
                break
            if re.match(r"\s+(?:parrafo|inciso|apartado|letra)", f[m2.end():]):
                break
            items.append({"kind": k2, "n": ordinal_value(m2.group("o")), "suf": _suffix(m2.group("suf")),
                          "start": m2.start(), "end": m2.end()})
            end = m2.end()
        return items, end

    # -- main --------------------------------------------------------------------------------------
    def run(self) -> list[Ref]:
        f = self.f
        pos = 0
        n = len(f)
        while pos < n:
            ms = _START.search(f, pos)
            mn = self._next_norm(pos)
            if ms is None and mn is None:
                break
            if ms is not None and (mn is None or ms.start() <= mn[0]):
                end = self.parse_ref(ms.start())
                pos = max(end, ms.start() + 1)
            else:
                start, cite, end = mn
                self.refs.append(Ref("norma", self.text[start:end], start, end, qualifier="external", norm=cite))
                pos = end
        return self.refs

    _NORM_START = re.compile(
        rf"(?<![a-z])(?:{RANGO_RE})\s+(?:n\.?[ºo]\s*)?(?:[a-z]{{2,5}}/)?\d{{1,5}}/\d{{4}}"
        r"|(?<![a-z])(?:reglamento|directiva|decision)\b"
        r"|(?<![a-z])(?:constitucion|codigo|ley|estatuto)\b"
    )

    def _next_norm(self, pos: int) -> tuple[int, NormCite, int] | None:
        for m in self._NORM_START.finditer(self.f, pos):
            got = self.norm_at(m.start(), allow_acronym=False)
            if got:
                return m.start(), got[0], got[1]
        return None

    def parse_ref(self, start: int) -> int:
        f = self.f
        pre = _PRE.match(f, start)
        has_pre = pre.end() > start
        head_pos = pre.end()
        pf = self._pre_fields(pre) if has_pre else [{}]

        # 1. article(s)
        am = _ART_HEAD.match(f, head_pos)
        if am:
            rel = _REL_OTHER.match(f, head_pos)
            if rel:
                for extra in pf:
                    self.refs.append(Ref("articulo", self.text[start:rel.end()], start, rel.end(),
                                         qualifier="relative", **extra))
                return rel.end()
            items, end = self.art_items(am.end())
            if not items:
                return am.end()
            post = _POST_AP.match(f, end)
            if post and len(items) == 1 and not has_pre and not items[0].get("le"):
                if post.group("ap") and not items[0].get("ap"):
                    items[0]["ap"] = post.group("ap")
                    items[0]["le"] = post.group("le")
                    end = post.end()
                elif post.group("le_only"):
                    items[0]["le"] = post.group("le_only")
                    end = post.end()
            refs = []
            for i, it in enumerate(items):
                rng = it.get("range_end")
                s = start if i == 0 else it["start"]
                e = rng["end"] if rng else it["end"]
                own = {}
                if it.get("ap"):
                    own["apartado"] = it["ap"]
                if it.get("sub"):
                    own["subdivision"] = it["sub"]
                if it.get("le"):
                    own["letra"] = it["le"]
                pres = pf if (i == 0 and len(items) == 1) else ([pf[0]] if i == 0 else [{}])
                for j, extra in enumerate(pres):
                    ss, ee = (extra["_start"], extra["_end"]) if (j > 0 and "_start" in extra) else (s, e)
                    merged = {k: v for k, v in extra.items() if not k.startswith("_")}
                    merged.update(own)
                    refs.append(Ref("articulo", self.text[ss:ee], ss, ee, key=("art", it["n"], it["suf"]),
                                    range_end=("art", rng["n"], rng["suf"]) if rng else None, **merged))
            return self._finish(refs, end)

        # 2. disposition(s)
        dm = _DISP_HEAD.match(f, head_pos)
        kind = DISP_KIND_FROM(dm.group("dk")) if dm else None
        if not dm:
            dm = _DISP_ABBR.match(f, head_pos)
            if dm and dm.group("k3") and not self.text[dm.start("k3"):dm.end("k3")].isupper():
                dm = None
            if dm:
                kind = _ABBR_KIND[(dm.group("k1") or dm.group("k2") or dm.group("k3")[1:])]
        if dm:
            items, end = self.disp_items(dm.end(), kind)
            if not items:
                return dm.end()
            refs = []
            for i, it in enumerate(items):
                s = start if i == 0 else it["start"]
                pres = pf if (i == 0 and len(items) == 1) else ([pf[0]] if i == 0 else [{}])
                for j, extra in enumerate(pres):
                    ss, ee = (s, it["end"])
                    if j > 0 and "_start" in extra:
                        ss, ee = extra["_start"], extra["_end"]
                    merged = {k: v for k, v in extra.items() if not k.startswith("_")}
                    refs.append(Ref("disposicion", self.text[ss:ee], ss, ee,
                                    key=(it["kind"], it["n"], it["suf"]), **merged))
            return self._finish(refs, end)

        # 3. composite pointing at "este artículo" / "esta disposición" / "artículo anterior"
        if has_pre:
            sm = _SELF_ART.match(f, head_pos) or _SELF_DISP.match(f, head_pos)
            if sm:
                for j, extra in enumerate(pf):
                    ss, ee = (start, sm.end()) if j == 0 else (extra["_start"], extra["_end"])
                    merged = {k: v for k, v in extra.items() if not k.startswith("_")}
                    self.refs.append(Ref("apartado", self.text[ss:ee], ss, ee, qualifier="self", **merged))
                return sm.end()

        # 4. standalone "apartado(s) N" = same block, unless it points elsewhere
        sm = _STANDALONE_AP.match(f, start)
        if sm:
            after = f[sm.end():]
            if re.match(r"\s+(?:anterior(?:es)?|siguientes?|precedentes?)\b", after):
                return sm.end()
            tail = _SELF_TAIL.match(f, sm.end())
            if not tail and re.match(r"\s*,?\s*(?:del|de\s+la|de\s+los|de\s+las|de)\s+", after):
                return sm.end()
            nums = [sm.group("a1")] + re.findall(r"\d{1,3}", sm.group("more") or "")
            for i, num in enumerate(nums):
                if i == 0:
                    s, e = start, sm.start("more") if sm.group("more") else sm.end()
                else:
                    s = f.find(num, sm.start("more") if i == 1 else e)
                    e = s + len(num)
                self.refs.append(Ref("apartado", self.text[s:e], s, e, apartado=_ws(num),
                                     letra=(sm.group("le") or sm.group("le2")) if i == 0 else None, qualifier="self"))
            return tail.end() if tail else sm.end()
        return head_pos if has_pre else start + 1

    def _pre_fields(self, pre: re.Match) -> list[dict]:
        """Apartado/párrafo/letra fields from a composite prefix: one dict per (apartado × letra) listed.

        Every dict after the first carries ``_start``/``_end``: the span of its own number or letter.
        """
        letters: list[tuple[str, int, int]] = []
        if pre.group("le"):
            base = pre.start("le")
            letters = [(m.group(1), base + m.start(1), base + m.end(1) + 1) for m in re.finditer(r"([a-z])\)", pre.group("le"))]
        elif pre.group("le3"):
            letters = [(pre.group("le3"), pre.start("le3"), pre.end("le3") + 1)]
        aps: list[tuple[str, int, int]] = []
        pk, pv = pre.group("pk"), pre.group("pv")
        if pk and pv:
            base = pre.start("pv")
            aps = [(m.group(0), base + m.start(), base + m.end())
                   for m in re.finditer(rf"\d{{1,3}}(?:\s+(?:bis|ter))?|{ORDW}", pv)]
        out: list[dict] = []
        for i, ap in enumerate(aps or [None]):
            for j, le in enumerate(letters or [None]):
                d: dict = {}
                if ap:
                    if pk.startswith("parrafo"):
                        d["parrafo"] = int(ap[0]) if ap[0][:1].isdigit() else ordinal_value(ap[0])
                    else:
                        d["apartado"] = _apartado_value(ap[0])
                if le:
                    d["letra"] = le[0]
                if i or j:
                    own = le if j else ap
                    d["_start"], d["_end"] = own[1], own[2]
                out.append(d)
        return out

    def _finish(self, refs: list[Ref], end: int) -> int:
        qual, cite, qend = self.qualifier(end)
        for r in refs:
            q = r.qualifier if r.qualifier in ("self", "relative") else qual
            self.refs.append(replace(r, qualifier=q, norm=cite if q in ("external", "generic") else None))
        return qend



def DISP_KIND_FROM(word: str) -> str:  # noqa: N802 - tiny helper kept next to the parser
    return _disp_kind(word) or "da"


def parse(text: str) -> list[Ref]:
    """Parse every cross-reference in ``text`` (in document order).

    References inside replacement wording (``queda redactado como sigue: «…»``) carry ``context="quoted"``; those in
    the clause introducing it carry ``context="lead_in"``. The resolver abstains on them (see :meth:`Resolver.resolve`).
    """
    if not text:
        return []
    refs = _Parser(text).run()
    spans = replacement_spans(text)
    if not spans:
        return refs
    out = []
    for r in refs:
        ctx = next((kind for kind, s, e in spans if s <= r.char_start < e), "")
        out.append(replace(r, context=ctx) if ctx else r)
    return out


# ---------------------------------------------------------------------------------------------
# Replacement wording (M2): «…» introduced by "queda redactado", "con la siguiente redacción" … is the new text of
# ANOTHER provision (usually of another norm). Ordinary quotes («Boletín Oficial del Estado») are left alone.

_REPLACEMENT_TRIGGER = re.compile(
    r"\bquedan?\s+(?:\w+\s+){0,3}?(?:redactad|modificad|sustituid|reemplazad|anadid|incorporad)"
    r"|\bredactad[oa]s?\s+(?:como\s+sigue|del\s+siguiente\s+modo|de\s+la\s+siguiente\s+(?:forma|manera)|en\s+los\s+siguientes\s+terminos)"
    r"|\b(?:con|en|de|por)\s+(?:la|el|los|las)\s+siguientes?\s+(?:redaccion|texto|tenor|contenido|terminos|literal|parrafos?|apartados?)"
    r"|\bnueva\s+redaccion\b|\bcomo\s+sigue\b|\bredaccion\s+siguiente\b"
    r"|\bse\s+(?:sustituyen?|reemplazan?)\b[^«»]*\bpor\s*$"
)


def _quote_spans(text: str) -> list[tuple[int, int]]:
    """Top-level «…» spans (guillemets included). A ``»`` that opens a line followed by more text is the Spanish
    continuation mark of a multi-paragraph quote, not a close; an unclosed quote runs to the end of the text."""
    spans: list[tuple[int, int]] = []
    depth, start = 0, 0
    for i, ch in enumerate(text):
        if ch == "«":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "»" and depth:
            ls = text.rfind("\n", 0, i) + 1
            le = text.find("\n", i)
            le = len(text) if le < 0 else le
            if not text[ls:i].strip() and text[i + 1:le].strip():
                continue
            depth -= 1
            if depth == 0:
                spans.append((start, i + 1))
    if depth:
        spans.append((start, len(text)))
    return spans


def replacement_spans(text: str | None) -> list[tuple[str, int, int]]:
    """``("quoted", start, end)`` for every «…» that is replacement wording, plus ``("lead_in", start, end)`` for
    the line that introduces it (``El artículo 9 queda redactado como sigue:``)."""
    if not text or "«" not in text:
        return []
    out: list[tuple[str, int, int]] = []
    prev_end = 0
    for s, e in _quote_spans(text):
        lo = max(prev_end, s - 400)
        lead = text[lo:s].rstrip()
        line_start = lo + lead.rfind("\n") + 1
        lead_line = text[line_start:lo + len(lead)]
        prev_end = e
        if _REPLACEMENT_TRIGGER.search(fold(lead_line)):
            out.append(("lead_in", line_start, s))
            out.append(("quoted", s, e))
    return out


def mask_replacement_text(text: str | None) -> str:
    """``text`` with replacement wording blanked (newlines kept, so offsets and line structure survive)."""
    text = text or ""
    spans = [(s, e) for kind, s, e in replacement_spans(text) if kind == "quoted"]
    if not spans:
        return text
    chars = list(text)
    for s, e in spans:
        for i in range(s, e):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


# ---------------------------------------------------------------------------------------------
# /analisis helpers (R8): article scope and "por Resolución"

_STRUCT = re.compile(
    r"(?<![a-z])(?:titulos?|capitulos?|secciones|seccion|subseccion(?:es)?|libros?|anexos?|apartados?|parrafos?|letras?"
    r"|incisos?|puntos?|reglas?|tarifas?|epigrafes?|disp\.|d\.\s?[aftd]\.|arts?\s?\.|preambulo)(?![a-z])"
)
_POR_RESOLUCION = re.compile(r"(?:^|,)\s*por\s+resolucion\s+de\b")
# Wording that limits an act to part of a norm without naming the part in a parseable way ("deroga lo indicado",
# "en la forma indicada", "con la salvedad indicada"). It keeps the scope non-empty (``partial:<phrase>``) so a
# partial repeal is never read as a whole-norm one.
_PARTIAL = re.compile(
    r"\blo\s+(?:indicad|senalad|mencionad|citad|referid|relativ|dispuesto\s+en)\w*"
    r"|\ben\s+(?:la\s+forma|los\s+terminos|el\s+sentido|la\s+medida)\s+(?:indicad|senalad|expresad|mencionad|previst)\w*"
    r"|\bcon\s+(?:la|las)\s+(?:salvedad|excepcion)(?:es)?\b(?:\s+(?:indicad|senalad|mencionad)\w*)?"
    r"|\b(?:salvo|excepto|exceptuando|con\s+excepcion\s+de)\b"
    r"|\ben\s+lo\s+(?:que\s+(?:se\s+refiere|afecta|respecta)|relativo|referente)\b"
    r"|\b(?:parcialmente|en\s+parte)\b"
    r"|\b(?:los|las|determinad[oa]s)\s+(?:preceptos|disposiciones|articulos)\s+(?:indicad|citad|mencionad|senalad)\w*"
)


def scope_from_texto(texto: str | None) -> list[str]:
    """Articles/blocks named in an ``/analisis`` ``texto``; ``[]`` means the whole norm.

    Structural words that the grammar does not resolve (``título``, ``anexo``, ``capítulo`` …) still
    make the scope non-empty (``struct:<word>``) so a partial repeal is never read as a full one.
    """
    if not texto:
        return []
    labels = []
    for r in parse(texto):
        if r.kind != "norma":
            labels.append(r.label)
    f = fold(texto)
    for m in _STRUCT.finditer(f):
        labels.append("struct:" + re.sub(r"\W", "", m.group(0)))
    for m in _PARTIAL.finditer(f):
        labels.append("partial:" + _ws(m.group(0)))
    seen: list[str] = []
    for lab in labels:
        if lab not in seen:
            seen.append(lab)
    return seen


relation_scope = scope_from_texto  # hook looked up by relations.extract_scope


def por_resolucion(texto: str | None) -> bool:
    return bool(texto and _POR_RESOLUCION.search(fold(texto)))


# ---------------------------------------------------------------------------------------------
# Block keys and the per-norm index (R6)

_TITLE_RANGE = re.compile(rf"^articulos\s+(\d{{1,4}})(?:\s+({SUF}))?\s+(?:a|al|y)\s+(\d{{1,4}})(?:\s+({SUF}))?\b")
_TITLE_ART = re.compile(rf"^articulo\s+(\d{{1,4}})(?:(?:\s+|-)({SUF}))?(?![\w])")
_TITLE_ART_W = re.compile(rf"^articulo\s+({ORDW})\b")
_TITLE_DISP = re.compile(
    rf"^disposicion\s+(adicional|transitoria|derogatoria|final)\s+({ORD_ANY})(?:(?:\s+|-)({SUF}))?\b"
)
_TITLE_ORD = re.compile(rf"^({ORDW})(?:(?:\s+|-)({SUF}))?\b")


def block_key_from_title(titulo: str | None, parent_heading: str | None = None) -> tuple | None:
    """Key parsed from ``bloque.titulo`` (``Artículo 249 quater `` → ('art', 249, 'quater'))."""
    if not titulo:
        return None
    t = _ws(fold(titulo))
    m = _TITLE_RANGE.match(t)
    if m:
        return ("art-range", int(m.group(1)), _suffix(m.group(2)), int(m.group(3)), _suffix(m.group(4)))
    m = _TITLE_ART.match(t)
    if m:
        return ("art", int(m.group(1)), _suffix(m.group(2)))
    m = _TITLE_ART_W.match(t)
    if m and ordinal_value(m.group(1)):
        return ("art", ordinal_value(m.group(1)), "")
    m = _TITLE_DISP.match(t)
    if m and ordinal_value(m.group(2)):
        return (DISP_KIND_FROM(m.group(1)), ordinal_value(m.group(2)), _suffix(m.group(3)))
    m = _TITLE_ORD.match(t)
    if m and parent_heading and ordinal_value(m.group(1)):
        kind = _disp_kind_from_heading(parent_heading)
        if kind:
            return (kind, ordinal_value(m.group(1)), _suffix(m.group(2)))
    return None


def _disp_kind_from_heading(heading: str) -> str | None:
    h = fold(heading)
    m = re.search(r"disposici(?:on|ones)\s+(adicional|transitori|derogatori|final)", h)
    if m:
        return _disp_kind(m.group(1))
    return None


_SUF_ORDER = {s: i + 1 for i, s in enumerate(SUFFIXES)}


def _num_order(n: int, suf: str) -> tuple[int, int]:
    return (n, _SUF_ORDER.get(suf, 0))


@dataclass
class BlockInfo:
    identificador: str
    id_bloque: str
    titulo: str | None
    parent_heading: str | None
    fecha_caducidad: str | None
    url: str | None
    ordinal: int | None
    key: tuple | None


@dataclass
class BlockIndex:
    identificador: str
    blocks: list[BlockInfo] = field(default_factory=list)
    by_key: dict[tuple, list[BlockInfo]] = field(default_factory=dict)
    ranges: list[BlockInfo] = field(default_factory=list)
    by_id: dict[str, BlockInfo] = field(default_factory=dict)

    @classmethod
    def load(cls, conn: sqlite3.Connection, identificador: str) -> "BlockIndex":
        idx = cls(identificador)
        cur = conn.execute(
            "SELECT id_bloque, titulo, titulo_norm, parent_heading, fecha_caducidad, url, ordinal "
            "FROM bloque WHERE identificador = ? ORDER BY ordinal, id_bloque",
            (identificador,),
        )
        for id_bloque, titulo, titulo_norm, parent, cad, url, ordinal in cur.fetchall():
            key = block_key_from_title(titulo if titulo is not None else titulo_norm, parent)
            info = BlockInfo(identificador, id_bloque, titulo, parent, cad or None, url, ordinal, key)
            idx.blocks.append(info)
            idx.by_id[id_bloque] = info
            if key is None:
                continue
            if key[0] == "art-range":
                idx.ranges.append(info)
            else:
                idx.by_key.setdefault(key, []).append(info)
        return idx

    def find(self, key: tuple) -> list[BlockInfo]:
        return list(self.by_key.get(key, []))

    def containing_range(self, key: tuple) -> list[BlockInfo]:
        if key[0] != "art":
            return []
        out = []
        for b in self.ranges:
            _, lo, lsuf, hi, hsuf = b.key
            if _num_order(lo, lsuf) <= _num_order(key[1], key[2]) <= _num_order(hi, hsuf):
                out.append(b)
        return out

    def exact_range(self, lo: tuple, hi: tuple) -> list[BlockInfo]:
        return [b for b in self.ranges if (b.key[1], b.key[2], b.key[3], b.key[4]) == (lo[1], lo[2], hi[1], hi[2])]

    @property
    def loaded(self) -> bool:
        return bool(self.blocks)


# ---------------------------------------------------------------------------------------------
# In-force lookups (R7): greatest (fecha_vigencia, fecha_publicacion, seq), fecha_vigencia not null,
# block not expired on D.


def in_force_version(conn: sqlite3.Connection, identificador: str, id_bloque: str, as_of: str) -> sqlite3.Row | dict | None:
    cur = conn.execute(
        "SELECT identificador, id_bloque, seq, id_norma, fecha_publicacion, fecha_vigencia, tipo, raw_xml, text, notas, "
        "text_sha256 FROM version WHERE identificador = ? AND id_bloque = ? AND fecha_vigencia IS NOT NULL "
        "AND fecha_vigencia <> '' AND fecha_vigencia <= ? "
        "ORDER BY fecha_vigencia DESC, COALESCE(fecha_publicacion, '') DESC, seq DESC LIMIT 1",
        (identificador, id_bloque, as_of),
    )
    row = cur.fetchone()
    return _row_dict(cur, row) if row else None


def in_force_versions(conn: sqlite3.Connection, as_of: str, identificador: str | None = None,
                      *, include_expired: bool = False) -> Iterator[dict]:
    """Every block's in-force version on ``as_of`` (R7), joined with its ``bloque`` row.

    Expired blocks (``fecha_caducidad <= D``) are excluded unless ``include_expired``.
    """
    where = "WHERE v.fecha_vigencia IS NOT NULL AND v.fecha_vigencia <> '' AND v.fecha_vigencia <= :d"
    params: dict = {"d": as_of}
    if identificador:
        where += " AND v.identificador = :i"
        params["i"] = identificador
    sql = (
        "SELECT * FROM (SELECT v.identificador, v.id_bloque, v.seq, v.id_norma, v.fecha_publicacion, v.fecha_vigencia, "
        "v.tipo, v.raw_xml, v.text, v.notas, v.text_sha256, b.titulo, b.parent_heading, b.fecha_caducidad, b.url, "
        "b.ordinal, ROW_NUMBER() OVER (PARTITION BY v.identificador, v.id_bloque ORDER BY v.fecha_vigencia DESC, "
        "COALESCE(v.fecha_publicacion, '') DESC, v.seq DESC) AS rk FROM version v JOIN bloque b "
        f"ON b.identificador = v.identificador AND b.id_bloque = v.id_bloque {where}) WHERE rk = 1"
    )
    if not include_expired:
        sql += " AND (fecha_caducidad IS NULL OR fecha_caducidad = '' OR fecha_caducidad > :d)"
    sql += " ORDER BY identificador, ordinal, id_bloque"
    cur = conn.execute(sql, params)
    for row in cur.fetchall():
        yield _row_dict(cur, row)


def _row_dict(cur: sqlite3.Cursor, row) -> dict:
    if isinstance(row, dict):
        return row
    return {d[0]: row[i] for i, d in enumerate(cur.description)}


# ---------------------------------------------------------------------------------------------
# Text structure: apartados and letters (used by the resolver and TEXT-NUM)

_APARTADO_LINE = re.compile(rf"(?m)^[ \t]*(\d{{1,3}})(?:[ \t]+({SUF}))?\.(?=[ \t]|$)")
_LETTER_LINE = re.compile(r"(?m)^[ \t]*([a-zñ])\)(?=[ \t]|$)")
REPEAL_MARKER = re.compile(r"\((?:Derogad[oa]s?|Sin contenido|Suprimid[oa]s?)\)", re.IGNORECASE)


def apartado_segments(text: str) -> list[tuple[str, int, int]]:
    """Top-level numbered apartados (``1.``, ``2 bis.``) as (label, start, end) over ``text``."""
    hits = [(m.group(1) + (f" {m.group(2)}" if m.group(2) else ""), m.start()) for m in _APARTADO_LINE.finditer(text or "")]
    out = []
    for i, (label, start) in enumerate(hits):
        end = hits[i + 1][1] if i + 1 < len(hits) else len(text)
        out.append((label, start, end))
    return out


_CARDINAL_LINE = re.compile(rf"(?m)^[ \t]*({CARD})\.(?=[ \t]|$)")
_ORDINAL_ITEM_LINE = re.compile(r"(?m)^[ \t]*(\d{1,3})\s?\.?\s?[ºª](?=[ \t.]|$)")


def _segments(rx: re.Pattern, text: str, label) -> list[tuple[str, int, int]]:
    hits = [(label(m), m.start()) for m in rx.finditer(text or "")]
    return [(lab, start, hits[i + 1][1] if i + 1 < len(hits) else len(text)) for i, (lab, start) in enumerate(hits)]


def cardinal_segments(text: str) -> list[tuple[str, int, int]]:
    """Word apartados (``Uno.``, ``Dos.`` — LIVA style) as (``Uno``, start, end)."""
    return _segments(_CARDINAL_LINE, fold(text or ""), lambda m: cardinal_label(m.group(1)))


def ordinal_item_segments(text: str) -> list[tuple[str, int, int]]:
    """Ordinal items (``1.º``, ``16.º``) as (``16``, start, end)."""
    return _segments(_ORDINAL_ITEM_LINE, text or "", lambda m: str(int(m.group(1))))


def letter_segments(text: str) -> list[tuple[str, int, int]]:
    hits = [(m.group(1), m.start()) for m in _LETTER_LINE.finditer(text or "")]
    out = []
    for i, (label, start) in enumerate(hits):
        end = hits[i + 1][1] if i + 1 < len(hits) else len(text)
        out.append((label, start, end))
    return out


_NOTE_P = re.compile(r"<p\b[^>]*class=\"nota[^\"]*\"[^>]*>.*?</p>", re.S | re.I)
_BLOCKQUOTE = re.compile(r"<blockquote\b[^>]*>.*?</blockquote>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_HEADING_LINE = re.compile(
    rf"^(?:articulos?|disposicion(?:es)?\s+\w+|{ORDW})\b[^.]{{0,120}}\.(?:\s*[^.]{{0,120}}\.)?\s*$"
)


def is_repeal_marker_only(raw_xml: str | None, text: str | None = None) -> str | None:
    """Return the marker when the block's normative content is only a repeal marker (R7 / REF-DER).

    Works on ``raw_xml`` with every ``nota*`` paragraph and blockquote removed (falling back to the
    plain ``text``).  The first line is dropped when it is a heading (``Artículo 12. Objeto.``,
    ``Primera.``); everything else must be the marker alone.  A marker inside one apartado of a longer
    text therefore never makes the whole block repealed.
    """
    if raw_xml:
        body = _TAG.sub("\n", _BLOCKQUOTE.sub(" ", _NOTE_P.sub(" ", raw_xml)))
    else:
        body = text or ""
    body = body.replace("&nbsp;", " ")
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    found = None
    for ln in lines:
        m = REPEAL_MARKER.search(ln)
        if m:
            found = m.group(0)
            break
    if not found:
        return None
    if lines:
        first = _ws(REPEAL_MARKER.sub(" ", lines[0]))
        if not first or _HEADING_LINE.match(fold(first)):
            lines = lines[1:]
    rest = re.sub(r"[\s.,;:\-–—]+", "", REPEAL_MARKER.sub(" ", " ".join(lines)))
    return found if not rest else None


def _segment_marker(segment: str) -> str | None:
    m = REPEAL_MARKER.search(segment)
    if not m:
        return None
    rest = REPEAL_MARKER.sub(" ", segment)
    rest = re.sub(rf"^\s*(?:\d{{1,3}}(?:\s+{SUF})?\.|[a-zñ]\))", " ", rest.strip())
    rest = re.sub(r"[\s.,;:\-–—]+", "", rest)
    return m.group(0) if not rest else None


# ---------------------------------------------------------------------------------------------
# Resolver


class Resolver:
    """Resolves :class:`Ref` objects against the §3.1 tables on date ``as_of`` (``YYYYMMDD``)."""

    def __init__(self, conn: sqlite3.Connection, as_of: str):
        self.conn = conn
        self.as_of = as_of
        self._idx: dict[str, BlockIndex] = {}
        self._norma: dict[str, dict | None] = {}

    # -- caches ------------------------------------------------------------------------------------
    def index(self, identificador: str) -> BlockIndex:
        if identificador not in self._idx:
            self._idx[identificador] = BlockIndex.load(self.conn, identificador)
        return self._idx[identificador]

    def norma(self, identificador: str) -> dict | None:
        if identificador not in self._norma:
            cur = self.conn.execute("SELECT * FROM norma WHERE identificador = ?", (identificador,))
            row = cur.fetchone()
            self._norma[identificador] = _row_dict(cur, row) if row else None
        return self._norma[identificador]

    # -- external norms ----------------------------------------------------------------------------
    def resolve_norm(self, cite: NormCite, src_identificador: str | None) -> Resolution:
        if cite.kind == "eu":
            return Resolution("external", reason="eu_act")
        if cite.kind == "generic":
            return Resolution("ambiguous", reason="generic_norm")
        if cite.kind == "alias":
            if cite.year_qualified:
                return Resolution("ambiguous", reason="alias_year_qualified")
            if self.norma(cite.alias_id) is None and not self.index(cite.alias_id).loaded:
                return Resolution("external", reason="alias_not_in_corpus", tgt_identificador=cite.alias_id)
            return Resolution("ok", tgt_identificador=cite.alias_id, reason="alias")
        # numbered: numero_oficial + rango, disambiguated by fecha_disposicion then ambito
        cur = self.conn.execute(
            "SELECT identificador, rango_texto, fecha_disposicion, ambito_codigo FROM norma WHERE numero_oficial = ?",
            (cite.numero,),
        )
        rows = [r for r in cur.fetchall() if rango_norm(r[1] or "") == cite.rango]
        if not rows:
            return Resolution("external", reason="not_in_corpus")
        if cite.fecha:
            dated = [r for r in rows if (r[2] or "")[:8] == cite.fecha]
            if len(dated) == 1:
                return Resolution("ok", tgt_identificador=dated[0][0], reason="numero_oficial+fecha")
            if not dated:
                return Resolution("ambiguous", reason="fecha_mismatch", candidates=tuple(r[0] for r in rows))
            rows = dated
        if len(rows) == 1:
            return Resolution("ok", tgt_identificador=rows[0][0], reason="numero_oficial")
        src = self.norma(src_identificador) if src_identificador else None
        if src and src.get("ambito_codigo"):
            same = [r for r in rows if r[3] == src["ambito_codigo"]]
            if len(same) == 1:
                return Resolution("ok", tgt_identificador=same[0][0], reason="numero_oficial+ambito")
        return Resolution("ambiguous", reason="numero_oficial_collision", candidates=tuple(sorted(r[0] for r in rows)))

    # -- blocks ----------------------------------------------------------------------------------------
    def resolve_in_norm(self, ref: Ref, identificador: str) -> Resolution:
        idx = self.index(identificador)
        if not idx.loaded:
            # metadata-only target (text not ingested): resolves at norm level only
            return Resolution("ok", tgt_identificador=identificador, tgt_apartado=ref.apartado_label,
                              reason="target_text_not_loaded")
        key = ref.key
        if ref.range_end is not None:
            exact = idx.exact_range(key, ref.range_end)
            if len(exact) == 1:
                return self._status(ref, exact[0], apartado_check=False)
            lo = idx.find(key) or idx.containing_range(key)
            hi = idx.find(ref.range_end) or idx.containing_range(ref.range_end)
            if not lo or not hi:
                missing = key if not lo else ref.range_end
                return Resolution("null", tgt_identificador=identificador, reason="range_endpoint_absent",
                                  tgt_apartado=f"{missing[1]}{missing[2]}")
            if len(lo) > 1:
                return Resolution("ambiguous", tgt_identificador=identificador, reason="duplicate_key",
                                  candidates=tuple(b.id_bloque for b in lo))
            res = self._status(ref, lo[0], apartado_check=False)
            if res.resolution in ("caducado", "derogado"):
                # one expired/repealed member does not make the whole range defective
                return Resolution("ok", tgt_identificador=identificador, tgt_bloque=lo[0].id_bloque, reason="range")
            return res
        cands = idx.find(key)
        if not cands:
            cands = idx.containing_range(key)
            if len(cands) == 1:
                return self._status(ref, cands[0], apartado_check=False)
        if not cands:
            return Resolution("null", tgt_identificador=identificador, reason="block_absent",
                              tgt_apartado=ref.apartado_label)
        if len(cands) > 1:
            live = [b for b in cands if not (b.fecha_caducidad and b.fecha_caducidad <= self.as_of)]
            if len(live) == 1:
                cands = live
            else:
                return Resolution("ambiguous", tgt_identificador=identificador, reason="duplicate_key",
                                  candidates=tuple(b.id_bloque for b in cands))
        return self._status(ref, cands[0], apartado_check=True)

    def _status(self, ref: Ref, block: BlockInfo, *, apartado_check: bool) -> Resolution:
        base = dict(tgt_identificador=block.identificador, tgt_bloque=block.id_bloque,
                    tgt_apartado=ref.apartado_label if apartado_check else None)
        if block.fecha_caducidad and block.fecha_caducidad <= self.as_of:
            return Resolution("caducado", reason="block_expired", fecha_caducidad=block.fecha_caducidad, **base)
        v = in_force_version(self.conn, block.identificador, block.id_bloque, self.as_of)
        if v is None:
            return Resolution("ok", reason="no_version_in_force_on_date", **base)
        vinfo = dict(tgt_seq=v["seq"], tgt_fecha_vigencia=v["fecha_vigencia"],
                     tgt_fecha_publicacion=v["fecha_publicacion"], tgt_id_norma=v["id_norma"])
        marker = is_repeal_marker_only(v["raw_xml"], v["text"])
        if marker:
            return Resolution("derogado", reason="block_repeal_marker", marker=marker, **base, **vinfo)
        if apartado_check and (ref.apartado or ref.letra or ref.subdivision):
            text = mask_replacement_text(v["text"] or "")
            seg_text = text
            if ref.apartado and cardinal_label(ref.apartado):
                segs = cardinal_segments(text)
                if not segs:
                    return Resolution("ok", reason="apartado_unverifiable", **base, **vinfo)
                hit = [s for s in segs if s[0] == ref.apartado]
                if not hit:
                    return Resolution("null", reason="apartado_absent", **base, **vinfo)
                seg_text = text[hit[0][1]:hit[0][2]]
                mk = _segment_marker(seg_text)
                if mk:
                    return Resolution("derogado", reason="apartado_repeal_marker", marker=mk, **base, **vinfo)
            elif ref.apartado:
                segs = apartado_segments(text)
                if segs and cardinal_segments(text):
                    # "Uno. … 1. … 2." — numbered lines are nested inside word apartados: not top level
                    return Resolution("ok", reason="apartado_unverifiable", **base, **vinfo)
                if segs:
                    hit = [s for s in segs if fold(s[0]) == fold(ref.apartado)]
                    if not hit:
                        return Resolution("null", reason="apartado_absent", **base, **vinfo)
                    seg_text = text[hit[0][1]:hit[0][2]]
                    mk = _segment_marker(seg_text)
                    if mk:
                        return Resolution("derogado", reason="apartado_repeal_marker", marker=mk, **base, **vinfo)
                else:
                    return Resolution("ok", reason="apartado_unverifiable", **base, **vinfo)
            for part in ref.subdivision:
                ordinal = part[-1:] in ("º", "ª")
                segs = ordinal_item_segments(seg_text) if ordinal else apartado_segments(seg_text)
                if not segs:
                    return Resolution("ok", reason="subdivision_unverifiable", **base, **vinfo)
                want = re.match(r"\d+", part).group(0)
                hit = [s for s in segs if s[0].split()[0] == want]
                if not hit:
                    return Resolution("null", reason="ordinal_absent" if ordinal else "numero_absent", **base, **vinfo)
                seg_text = seg_text[hit[0][1]:hit[0][2]]
                mk = _segment_marker(seg_text)
                if mk:
                    return Resolution("derogado", reason="subdivision_repeal_marker", marker=mk, **base, **vinfo)
            if ref.letra:
                letters = letter_segments(seg_text)
                if letters:
                    hit = [s for s in letters if s[0] == ref.letra]
                    if not hit:
                        return Resolution("null", reason="letra_absent", **base, **vinfo)
                    mk = _segment_marker(seg_text[hit[0][1]:hit[0][2]])
                    if mk:
                        return Resolution("derogado", reason="letra_repeal_marker", marker=mk, **base, **vinfo)
                else:
                    return Resolution("ok", reason="letra_unverifiable", **base, **vinfo)
        return Resolution("ok", **base, **vinfo)

    # -- entry point ---------------------------------------------------------------------------------
    def resolve_all(self, refs: Iterable[Ref], src_identificador: str | None, src_bloque: str | None = None) -> list[Resolution]:
        out: list[Resolution] = []
        last_external: str | None = None
        for ref in refs:
            res = self.resolve(ref, src_identificador, src_bloque, last_external=last_external)
            if ref.kind == "norma" or ref.qualifier == "external":
                if res.tgt_identificador and res.tgt_identificador != src_identificador:
                    last_external = res.tgt_identificador
            out.append(res)
        return out

    def resolve(self, ref: Ref, src_identificador: str | None, src_bloque: str | None = None,
                *, last_external: str | None = None) -> Resolution:
        if ref.context == "quoted" and not (ref.kind == "norma" or ref.qualifier == "external"):
            # replacement wording belongs to the amended provision: never resolve it against the amending norm
            return Resolution("ambiguous", reason="quoted_replacement_text")
        if ref.context == "lead_in" and ref.qualifier == "unqualified":
            return Resolution("ambiguous", reason="replacement_lead_in")
        if ref.qualifier == "relative":
            return Resolution("ambiguous", reason="relative_reference")
        if ref.kind == "norma":
            res = self.resolve_norm(ref.norm, src_identificador)
            return res
        if ref.qualifier == "self" or ref.kind == "apartado":
            if not (src_identificador and src_bloque):
                return Resolution("ambiguous", reason="no_source_block")
            block = self.index(src_identificador).by_id.get(src_bloque)
            if block is None:
                return Resolution("ambiguous", reason="source_block_unknown")
            return self._status(ref, block, apartado_check=True)
        if ref.qualifier in ("unqualified", "internal"):
            if not src_identificador:
                return Resolution("ambiguous", reason="no_source_norm")
            return self.resolve_in_norm(ref, src_identificador)
        if ref.qualifier == "anaphoric":
            if not last_external:
                return Resolution("ambiguous", reason="anaphor_without_antecedent")
            return self.resolve_in_norm(ref, last_external)
        if ref.qualifier == "generic":
            return Resolution("ambiguous", reason="generic_norm")
        # external
        nres = self.resolve_norm(ref.norm, src_identificador)
        if nres.resolution != "ok":
            return nres
        return self.resolve_in_norm(ref, nres.tgt_identificador)


# ---------------------------------------------------------------------------------------------
# Corpus extraction and persistence


def extract(conn: sqlite3.Connection, as_of: str, identificadores: Iterable[str] | None = None,
            resolver: Resolver | None = None) -> list[XrefRow]:
    """Parse and resolve every reference in the in-force text of non-expired blocks on ``as_of``."""
    resolver = resolver or Resolver(conn, as_of)
    wanted = set(identificadores) if identificadores else None
    rows: list[XrefRow] = []
    for v in in_force_versions(conn, as_of):
        if wanted is not None and v["identificador"] not in wanted:
            continue
        text = v["text"] or ""
        refs = [r for r in parse(text) if not _in_heading(text, r)]
        if not refs:
            continue
        for ref, res in zip(refs, resolver.resolve_all(refs, v["identificador"], v["id_bloque"])):
            rows.append(XrefRow(
                v["identificador"], v["id_bloque"], v["seq"], ref.span, ref.char_start, ref.char_end, ref, res,
                src_fecha_vigencia=v["fecha_vigencia"], src_fecha_publicacion=v["fecha_publicacion"],
                src_id_norma=v["id_norma"],
            ))
    return rows


def _in_heading(text: str, ref: Ref) -> bool:
    """True when ``ref`` is the block's own heading (``Artículo 12. Objeto.`` on the first line)."""
    first_end = text.find("\n")
    first_end = len(text) if first_end < 0 else first_end
    if ref.char_start >= first_end or text[:ref.char_start].strip():
        return False
    return bool(_HEADING_LINE.match(fold(_ws(text[:first_end]))))


def persist(conn: sqlite3.Connection, rows: list[XrefRow]) -> int:
    """Replace the ``xref`` rows of every source block present in ``rows``."""
    sources = {(r.src_identificador, r.src_bloque) for r in rows}
    with conn:
        for ident, bloque in sources:
            conn.execute("DELETE FROM xref WHERE src_identificador = ? AND src_bloque = ?", (ident, bloque))
        conn.executemany(
            "INSERT INTO xref (src_identificador, src_bloque, src_seq, span, char_start, char_end, "
            "tgt_identificador, tgt_bloque, tgt_apartado, resolution) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [r.as_db_row() for r in rows],
        )
    return len(rows)
