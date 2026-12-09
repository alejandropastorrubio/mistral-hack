"""F5 GUIA: AEAT manual sections vs the LIRPF/LIVA version in force for the manual's tax year (§3.3, §4.2).

Strictly deterministic. The unit is one manual section (``external_doc`` row) linked to the blocks it cites with
an explicit norm (``de la Ley del IRPF``, ``Ley 37/1992`` …); unqualified "artículo N" in a manual is never
assumed to mean the statute. All lookups use the version in force on the manual's law date (T15).
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Iterator

from .. import xrefs
from ..xrefs import Resolver, fold, parse
from ._base import NUM_WORD_RE, Context, Flag, number_value, sentences

FAMILY = "GUIA"
LANE = "statute"

# Fallback when sources/aeat.py is unavailable; the live map comes from ``aeat.MANUALS``.
_DEFAULT_MANUALS = {
    "aeat_renta_2025": ("BOE-A-2006-20764", 2025),
    "aeat_iva_2026": ("BOE-A-1992-28740", 2026),
}


def manuals(ctx: Context) -> dict[str, dict]:
    """``source → {identificador, tax_year, law_date}``. ``law_date`` is 31 December of the tax year, capped at D."""
    raw = ctx.options.get("guia_manuals")
    if raw is None:
        try:
            from ..sources.aeat import MANUALS
            raw = {m.source: (m.law_identificador, m.tax_year) for m in MANUALS.values()}
        except Exception:  # pragma: no cover - optional sibling module
            raw = dict(_DEFAULT_MANUALS)
    out = {}
    for source, spec in raw.items():
        ident, year = (spec["identificador"], spec["tax_year"]) if isinstance(spec, dict) else spec
        out[source] = {"identificador": ident, "tax_year": int(year), "law_date": min(f"{int(year)}1231", ctx.as_of)}
    return out


def _sections(ctx: Context) -> Iterator[tuple[dict, dict]]:
    specs = manuals(ctx)
    if not specs:
        return
    cur = ctx.conn.execute(
        "SELECT doc_id, lane, source, url, segment_id, text FROM external_doc WHERE source IN (%s) ORDER BY doc_id"
        % ",".join("?" * len(specs)), tuple(specs))
    for doc_id, lane, source, url, segment_id, text in cur.fetchall():
        yield {"doc_id": doc_id, "lane": lane, "source": source, "url": url, "segment_id": segment_id, "text": text or ""}, specs[source]


def _citations(ctx: Context, doc: dict, spec: dict, resolver: Resolver):
    refs = parse(doc["text"])
    for ref, res in zip(refs, resolver.resolve_all(refs, None, None)):
        if ref.kind not in ("articulo", "disposicion") or ref.qualifier not in ("external", "anaphoric"):
            continue
        yield ref, res


def _span(doc: dict, start: int, end: int) -> dict:
    return {"doc_id": doc["doc_id"], "char_start": start, "char_end": end, "text": doc["text"][start:end]}


def _ext(doc: dict, spec: dict) -> dict:
    return {"doc_id": doc["doc_id"], "source": doc["source"], "segment_id": doc["segment_id"], "url": doc["url"],
            "tax_year": spec["tax_year"], "law_date": spec["law_date"]}


# ------------------------------------------------------------------------------------------------- GUIA-NUM

_PCT = re.compile(r"(?P<n>\d+(?:,\d+)?)\s*(?:%|por\s+(?:100|ciento)\b)")
_EUR = re.compile(r"(?P<n>\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)\s*(?:euros\b|€)")
_TIME = re.compile(rf"(?P<n>\d{{1,3}}|{NUM_WORD_RE})\s+(?:dias|meses|anos)\b")
_LAW_NUM = re.compile(rf"\d{{1,3}}(?:\.\d{{3}})+(?:,\d+)?|\d+(?:,\d+)?|(?<![\w]){NUM_WORD_RE}(?![\w])")
_POR_100 = re.compile(r"por\s+100\b")
# T16/T17: the law delegates the figure elsewhere (LPGE, Orden, IPREM, Reglamento) → numbers are not compared.
_DELEGATION = re.compile(
    r"ley de presupuestos|presupuestos generales|reglamentariamente|se determinar|por orden|orden ministerial|"
    r"iprem|indicador publico de renta|en los terminos que se establezcan|que se fije")


def _manual_numbers(f: str, s: int, e: int, exclude: list[tuple[int, int]]) -> list[dict]:
    out = []
    for rx, unit in ((_PCT, "pct"), (_EUR, "eur"), (_TIME, "time")):
        for m in rx.finditer(f, s, e):
            if any(a <= m.start("n") < b for a, b in exclude):
                continue
            val = number_value(m.group("n"))
            if val is not None:
                out.append({"value": val, "unit": unit, "char_start": m.start(), "char_end": m.end()})
    return out


def _num(v: Decimal) -> str:
    """Plain decimal notation for evidence (``Decimal('2E+3')`` → ``'2000'``)."""
    return format(v, "f")


def _law_numbers(text: str) -> set[Decimal]:
    f = fold(text)
    skip = {m.end() - 3 for m in _POR_100.finditer(f)}
    vals = set()
    for m in _LAW_NUM.finditer(f):
        if m.start() in skip:
            continue
        v = number_value(m.group(0))
        if v is not None:
            vals.add(v)
    return vals


def guia_num(ctx: Context) -> Iterator[Flag]:
    """A percentage, euro amount or time limit in the same sentence as an explicit citation differs from every
    number in the cited block of the tax-year version. Delegated figures (T16/T17) are skipped."""
    for doc, spec in _sections(ctx):
        resolver = Resolver(ctx.conn, spec["law_date"])
        text, f = doc["text"], fold(doc["text"])
        cites = [(ref, res) for ref, res in _citations(ctx, doc, spec, resolver)
                 if res.resolution == "ok" and res.tgt_identificador == spec["identificador"] and res.tgt_bloque]
        if not cites:
            continue
        ctx.mark("GUIA-NUM", {spec["identificador"]})
        all_refs = [(r.char_start, r.char_end) for r in parse(text)]
        for s, e in sentences(text):
            here = [(ref, res) for ref, res in cites if s <= ref.char_start < e]
            if not here:
                continue
            nums = _manual_numbers(f, s, e, all_refs)
            if not nums:
                continue
            blocks = sorted({res.tgt_bloque for _, res in here})
            law_vals: set[Decimal] = set()
            delegated = []
            versions = {}
            for b in blocks:
                v = xrefs.in_force_version(ctx.conn, spec["identificador"], b, spec["law_date"])
                if v is None:
                    continue
                versions[b] = {"seq": v["seq"], "fecha_vigencia": v["fecha_vigencia"], "id_norma": v["id_norma"]}
                if _DELEGATION.search(fold(v["text"] or "")):
                    delegated.append(b)
                law_vals |= _law_numbers(v["text"] or "")
            if delegated or not versions:
                continue
            mismatched = [n for n in nums if n["value"] not in law_vals]
            if not mismatched:
                continue
            ev = {"tax_year": spec["tax_year"], "law_date": spec["law_date"], "sentence": text[s:e].strip(),
                  "citations": [{"span": r.span, "label": r.label, "tgt_bloque": x.tgt_bloque} for r, x in here],
                  "manual_numbers": [{**n, "value": _num(n["value"])} for n in nums],
                  "mismatched": [{**n, "value": _num(n["value"])} for n in mismatched],
                  "law_numbers": [_num(x) for x in sorted(law_vals)][:60], "law_versions": versions,
                  "t16_t17": {"delegation_markers_found": False, "checked": True}}
            targets = [{"identificador": spec["identificador"], "id_bloque": b, "as_of": spec["law_date"]} for b in blocks]
            yield Flag("GUIA-NUM", FAMILY, LANE, "P1", None, targets, ev,
                       [_span(doc, n["char_start"], n["char_end"]) for n in mismatched], external=_ext(doc, spec),
                       defective="external", identity=(doc["doc_id"], s, tuple(blocks), tuple(_num(n["value"]) for n in mismatched)),
                       rank_identificador=spec["identificador"], rank_date=spec["law_date"])


# ------------------------------------------------------------------------------------------------- GUIA-REF


def guia_ref(ctx: Context) -> Iterator[Flag]:
    """The manual cites an article/apartado that resolves to ``null``, ``derogado`` or ``caducado`` on the tax-year
    date."""
    for doc, spec in _sections(ctx):
        resolver = Resolver(ctx.conn, spec["law_date"])
        for ref, res in _citations(ctx, doc, spec, resolver):
            if res.tgt_identificador:
                ctx.mark("GUIA-REF", {res.tgt_identificador})
            if res.resolution not in ("null", "derogado", "caducado"):
                continue
            target = {"identificador": res.tgt_identificador, "as_of": spec["law_date"]}
            if res.tgt_bloque:
                target["id_bloque"] = res.tgt_bloque
            ev = {"tax_year": spec["tax_year"], "law_date": spec["law_date"], "span": ref.span, "label": ref.label,
                  "resolution": res.evidence()}
            yield Flag("GUIA-REF", FAMILY, LANE, "P2", None, [target], ev, [_span(doc, ref.char_start, ref.char_end)],
                       external=_ext(doc, spec), defective="external",
                       identity=(doc["doc_id"], ref.char_start, ref.span, res.tgt_identificador, res.tgt_bloque, res.tgt_apartado),
                       dedup=("GUIA-REF", doc["doc_id"], fold(ref.span), res.tgt_identificador, res.tgt_bloque, res.tgt_apartado),
                       rank_identificador=res.tgt_identificador, rank_date=spec["law_date"])


# ------------------------------------------------------------------------------------------------ GUIA-PAIR


def guia_pair(ctx: Context) -> Iterator[Flag]:
    """A section citing a block whose ``text_sha256`` changed in the 24 months before the tax year starts. It only
    builds a Stage 3 package (``GUIA-STALE``/``GUIA-CONTRADICTS`` are decided by the reader); it asserts no defect."""
    for doc, spec in _sections(ctx):
        resolver = Resolver(ctx.conn, spec["law_date"])
        window_start = f"{spec['tax_year'] - 2}0101"
        seen = set()
        for ref, res in _citations(ctx, doc, spec, resolver):
            if res.resolution != "ok" or res.tgt_identificador != spec["identificador"] or not res.tgt_bloque:
                continue
            ctx.mark("GUIA-PAIR", {spec["identificador"]})
            if res.tgt_bloque in seen:
                continue
            seen.add(res.tgt_bloque)
            rows = ctx.conn.execute(
                "SELECT seq, id_norma, fecha_publicacion, fecha_vigencia, text_sha256 FROM version WHERE identificador = ? "
                "AND id_bloque = ? AND fecha_vigencia IS NOT NULL AND fecha_vigencia <> '' "
                "ORDER BY fecha_vigencia, COALESCE(fecha_publicacion,''), seq", (spec["identificador"], res.tgt_bloque)).fetchall()
            changes, prev = [], None
            for seq, id_norma, fp, fv, h in rows:
                if prev is not None and h != prev and window_start <= fv <= spec["law_date"]:
                    changes.append({"seq": seq, "id_norma": id_norma, "fecha_vigencia": fv, "fecha_publicacion": fp})
                prev = h
            if not changes:
                continue
            ev = {"tax_year": spec["tax_year"], "law_date": spec["law_date"], "window_start": window_start,
                  "span": ref.span, "label": ref.label, "changes": changes, "package_only": True}
            yield Flag("GUIA-PAIR", FAMILY, LANE, "P2", None,
                       [{"identificador": spec["identificador"], "id_bloque": res.tgt_bloque, "as_of": spec["law_date"]}], ev,
                       [_span(doc, ref.char_start, ref.char_end)], external=_ext(doc, spec), defective="external",
                       identity=(doc["doc_id"], spec["identificador"], res.tgt_bloque),
                       rank_identificador=spec["identificador"], rank_date=max(c["fecha_vigencia"] for c in changes))


DETECTORS = {
    "GUIA-NUM": guia_num,
    "GUIA-REF": guia_ref,
    "GUIA-PAIR": guia_pair,
}
