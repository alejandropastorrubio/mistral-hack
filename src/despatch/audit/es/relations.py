"""Relations: the S8 relation-code dictionary (R9) and /analisis references (R8).

* ``load_relation_dictionary`` fetches both directions of S8 and stores them; ``RelationDictionary.require`` fails
  the build when a code a detector depends on is missing from the live dictionary.
* ``iter_references`` / ``iter_materias`` / ``iter_notas`` walk /analisis with ``as_list`` on every container.
* ``por_resolucion`` flags Congreso's repeal of a non-convalidated RDL (``210 … , por Resolución de …``).
* ``extract_scope`` returns the articles/blocks named in a relation's free text (``[]`` = the whole norm).
  It delegates to ``xrefs.relation_scope(texto) -> list[str]`` when the xrefs module provides it (§3.2) and
  otherwise uses the conservative built-in grammar below, which errs towards "has a scope" so a partial repeal is
  never mistaken for a full-norm repeal.
"""

from __future__ import annotations

import importlib
import logging
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .boe_client import as_list

if TYPE_CHECKING:
    from .boe_client import BoeClient
    from .store import Store

log = logging.getLogger(__name__)

__all__ = [
    "DETECTOR_RELATION_CODES", "MissingRelationCodesError", "RelationDictionary", "extract_scope", "iter_materias",
    "iter_notas", "iter_references", "load_relation_dictionary", "normalise_references", "por_resolucion",
]

# Codes the v1 detectors rely on (R9). The build fails if any is missing from the live S8 dictionary.
DETECTOR_RELATION_CODES: frozenset[str] = frozenset({
    "201", "202", "203", "204", "210", "211", "212", "213", "214", "215", "216", "217", "220", "230", "231", "235",
    "245", "270", "272", "301", "330", "331", "404", "406", "407", "408", "420", "426", "427", "440", "470", "480",
    "490", "530", "552", "693",
})

_DIRECTIONS = {"anteriores": "anterior", "posteriores": "posterior"}


class MissingRelationCodesError(RuntimeError):
    """A relation code a detector depends on is absent from the live S8 dictionary (R9)."""


# --------------------------------------------------------------------------------------------------------------
# S8 dictionary
# --------------------------------------------------------------------------------------------------------------
def _entry_code(entry: Mapping[str, Any]) -> str | None:
    for key in ("codigo", "code", "id"):
        value = entry.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return None


def _entry_label(entry: Mapping[str, Any]) -> str | None:
    for key in ("texto", "descripcion", "nombre", "relacion"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


@dataclass(frozen=True)
class RelationDictionary:
    anterior: dict[str, str | None]
    posterior: dict[str, str | None]

    def label(self, direction: str, codigo: str) -> str | None:
        table = self.anterior if direction == "anterior" else self.posterior
        return table.get(str(codigo))

    def codes(self) -> frozenset[str]:
        return frozenset(self.anterior) | frozenset(self.posterior)

    def require(self, codes: Iterable[str] = DETECTOR_RELATION_CODES) -> None:
        missing = sorted(set(map(str, codes)) - self.codes())
        if missing:
            raise MissingRelationCodesError(f"relation codes missing from the S8 dictionary: {', '.join(missing)}")

    @classmethod
    def from_store(cls, store: Store) -> RelationDictionary:
        anterior: dict[str, str | None] = {}
        posterior: dict[str, str | None] = {}
        for row in store.relation_codes():
            (anterior if row["direction"] == "anterior" else posterior)[row["codigo"]] = row["texto"]
        return cls(anterior=anterior, posterior=posterior)


def load_relation_dictionary(client: BoeClient, store: Store | None = None, *,
                             required: Iterable[str] | None = DETECTOR_RELATION_CODES) -> RelationDictionary:
    """Fetch S8 (both directions), store it and check that every required code is present."""
    tables: dict[str, dict[str, str | None]] = {}
    for plural, singular in _DIRECTIONS.items():
        entries = []
        for raw in client.relaciones(plural):
            code = _entry_code(raw)
            if code is None:
                log.warning("S8 %s entry without a code: %r", plural, raw)
                continue
            entries.append({"codigo": code, "texto": _entry_label(raw), "entry": raw})
        if store is not None:
            store.replace_relation_codes(singular, entries)
        tables[singular] = {e["codigo"]: e["texto"] for e in entries}
    dictionary = RelationDictionary(anterior=tables["anterior"], posterior=tables["posterior"])
    if required is not None:
        dictionary.require(required)
    return dictionary


# --------------------------------------------------------------------------------------------------------------
# /analisis walking (R8)
# --------------------------------------------------------------------------------------------------------------
def _unwrap(items: Iterable[Any], key: str) -> Iterator[Any]:
    """Items may be the objects themselves or wrappers ``{key: obj | [obj, …]}``; yield the objects."""
    for item in items:
        if isinstance(item, Mapping) and key in item and len(item) == 1:
            yield from as_list(item[key])
        else:
            yield item


def iter_references(analisis: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield ``{direction, id_norma, relacion_codigo, relacion_texto, texto}`` for every reference."""
    for refs in as_list(analisis.get("referencias")):
        if not isinstance(refs, Mapping):
            continue
        for plural, singular in _DIRECTIONS.items():
            for container in as_list(refs.get(plural)):
                if not isinstance(container, Mapping):
                    continue
                items = as_list(container[singular]) if singular in container else [container]
                for ref in items:
                    if not isinstance(ref, Mapping) or not ref.get("id_norma"):
                        continue
                    relacion = ref.get("relacion")
                    if isinstance(relacion, Mapping):
                        codigo, rtexto = relacion.get("codigo"), relacion.get("texto")
                    else:
                        codigo, rtexto = None, relacion
                    if codigo in (None, ""):
                        log.warning("reference without relacion.codigo: %r", ref)
                        continue
                    yield {
                        "direction": singular,
                        "id_norma": str(ref["id_norma"]).strip(),   # may be BOE-T-… (not in norma), kept as-is
                        "relacion_codigo": str(codigo).strip(),
                        "relacion_texto": (rtexto or None) and str(rtexto).strip(),
                        "texto": ref.get("texto"),
                    }


def iter_materias(analisis: Mapping[str, Any]) -> Iterator[Any]:
    yield from _unwrap(as_list(analisis.get("materias")), "materia")


def iter_notas(analisis: Mapping[str, Any]) -> Iterator[Any]:
    yield from _unwrap(as_list(analisis.get("notas")), "nota")


# --------------------------------------------------------------------------------------------------------------
# Relation free text: por Resolución, scope
# --------------------------------------------------------------------------------------------------------------
_POR_RESOLUCION_RE = re.compile(r"(?:^|,)\s*por\s+(?:la\s+)?Resoluci[oó]n\s+de\b", re.IGNORECASE)


def por_resolucion(texto: str | None) -> bool:
    """True when the relation text reads ``", por Resolución de …"`` (Congreso's repeal of an RDL, GRAPH-RDL)."""
    return bool(texto and _POR_RESOLUCION_RE.search(texto))


_NUM = r"\d+(?:\.\d+)*(?:\s*(?:bis|ter|qu[aá]ter|quinquies|sexies|septies|octies|nonies|decies))?(?:\s*[a-zñ]\))?"
_ARTICLE_RE = re.compile(
    rf"\b(?:arts?\.|art[ií]culos?)\s+(?P<list>{_NUM}(?:\s*(?:,|y|e|a|al|o)\s*(?:los\s+|el\s+)?{_NUM})*)",
    re.IGNORECASE)
_ORDINAL_WORD = (r"(?:[uú]nica|primer[ao]?|segund[ao]|tercer[ao]?|cuart[ao]|quint[ao]|sext[ao]|s[eé]ptim[ao]|"
                 r"octav[ao]|noven[ao]|d[eé]cim[ao]|und[eé]cim[ao]|duod[eé]cim[ao]|vig[eé]sim[ao]|trig[eé]sim[ao]|"
                 r"cuadrag[eé]sim[ao]|quincuag[eé]sim[ao]|sexag[eé]sim[ao]|septuag[eé]sim[ao]|octog[eé]sim[ao]|"
                 r"nonag[eé]sim[ao]|cent[eé]sim[ao]|\d+\.?)")
_DISPOSICION_RE = re.compile(
    rf"\b(?:disp\.|disposici[oó]n(?:es)?)\s+(?P<kind>adicional|transitoria|derogatoria|final)(?:es)?"
    rf"(?P<ord>(?:\s+{_ORDINAL_WORD})+)?", re.IGNORECASE)
_UNIT_RE = re.compile(
    r"\b(?P<unit>anexos?|ap[eé]ndices?|cap[ií]tulos?|t[ií]tulos?|secci[oó]n(?:es)?|apartados?|p[aá]rrafos?|"
    r"letras?|incisos?|pre[aá]mbulo|tarifas?|cuadros?|tablas?)\b(?P<rest>\s+[\w.ºª]+)?",
    re.IGNORECASE)
_REF_TAIL_RE = re.compile(r"\(Ref\.[^)]*\)")


def _builtin_scope(texto: str) -> list[str]:
    text = _REF_TAIL_RE.sub(" ", texto)
    found: list[tuple[int, str]] = []
    for m in _ARTICLE_RE.finditer(text):
        found.append((m.start(), "art. " + " ".join(m.group("list").split())))
    for m in _DISPOSICION_RE.finditer(text):
        ordinal = " ".join((m.group("ord") or "").split())
        found.append((m.start(), f"disposición {m.group('kind').lower()}" + (f" {ordinal.lower()}" if ordinal else "")))
    covered = [(m.start(), m.end()) for m in (*_ARTICLE_RE.finditer(text), *_DISPOSICION_RE.finditer(text))]
    for m in _UNIT_RE.finditer(text):
        if any(s <= m.start() < e for s, e in covered):
            continue
        rest = (m.group("rest") or "").strip()
        found.append((m.start(), " ".join(f"{m.group('unit').lower()} {rest}".split())))
    out: list[str] = []
    for _pos, token in sorted(found):
        if token not in out:
            out.append(token)
    return out


def _xrefs_scope_fn():
    try:
        module = importlib.import_module(f"{__package__}.xrefs")
    except ImportError:
        return None
    fn = getattr(module, "relation_scope", None)
    return fn if callable(fn) else None


def extract_scope(texto: str | None, *, use_xrefs: bool = True) -> list[str]:
    """Articles/blocks named in a relation's ``texto``; ``[]`` means the whole norm (R8)."""
    if not texto or not texto.strip():
        return []
    if use_xrefs:
        fn = _xrefs_scope_fn()
        if fn is not None:
            return list(fn(texto))
    return _builtin_scope(texto)


def normalise_references(analisis: Mapping[str, Any], *, use_xrefs: bool = True) -> list[dict[str, Any]]:
    """References ready for ``Store.replace_analisis``: adds ``scope`` and ``por_resolucion``."""
    out = []
    for ref in iter_references(analisis):
        ref["scope"] = extract_scope(ref.get("texto"), use_xrefs=use_xrefs)
        ref["por_resolucion"] = por_resolucion(ref.get("texto"))
        out.append(ref)
    return out
