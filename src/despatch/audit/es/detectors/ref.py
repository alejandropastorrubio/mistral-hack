"""F1 REF: cross-reference integrity (§3.3). Lane ``statute``. Reads ``xrefs.extract`` on in-force text."""

from __future__ import annotations

import re
from typing import Iterator

from .. import xrefs
from ..xrefs import XrefRow, apartado_segments, block_key_from_title, fold, letter_segments
from ._base import STALE_CODES, Context, Flag, sentence_at, version_meta

FAMILY = "REF"
LANE = "statute"


def _src(row: XrefRow) -> dict:
    return {"identificador": row.src_identificador, "id_bloque": row.src_bloque}


def _span(row: XrefRow) -> dict:
    return {"identificador": row.src_identificador, "id_bloque": row.src_bloque, "seq": row.src_seq,
            "char_start": row.char_start, "char_end": row.char_end, "text": row.span}


def _target(row: XrefRow) -> dict:
    t = {"identificador": row.tgt_identificador}
    if row.tgt_bloque:
        t["id_bloque"] = row.tgt_bloque
    return t


def _ref_evidence(row: XrefRow) -> dict:
    ref = row.ref
    out = {
        "span": row.span, "label": ref.label, "qualifier": ref.qualifier,
        "cited_norm": ref.norm.text if ref.norm else None,
        "resolution": row.res.evidence(),
        "source_version": {"seq": row.src_seq, "fecha_vigencia": row.src_fecha_vigencia,
                           "fecha_publicacion": row.src_fecha_publicacion, "id_norma": row.src_id_norma},
    }
    return out


def _identity(row: XrefRow) -> tuple:
    return (row.src_identificador, row.src_bloque, row.char_start, row.char_end, row.span,
            row.tgt_identificador, row.tgt_bloque, row.tgt_apartado)


def _dedup(code: str, row: XrefRow) -> tuple:
    # same citing block, same cited expression, same target: one root cause (§3.3 "duplicate")
    return (code, row.src_identificador, row.src_bloque, fold(row.span), row.tgt_identificador, row.tgt_bloque,
            row.tgt_apartado)


def _mark_scanned(ctx: Context, code: str) -> None:
    ctx.mark(code, {v["identificador"] for v in ctx.versions()})


def ref_null(ctx: Context) -> Iterator[Flag]:
    """The target block/apartado/letter is absent, or the target block has expired (``fecha_caducidad <= D``)."""
    _mark_scanned(ctx, "REF-NULL")
    for row in ctx.xrefs():
        if row.resolution not in ("null", "caducado"):
            continue
        ev = _ref_evidence(row)
        if row.tgt_identificador:
            idx = ctx.resolver.index(row.tgt_identificador)
            if row.ref.key and idx.loaded:
                same_number = [b.titulo.strip() for b in idx.blocks
                               if b.key and b.key[0] == row.ref.key[0] and len(b.key) > 1 and b.key[1] == row.ref.key[1]]
                ev["target_titles_same_number"] = same_number[:10]
        yield Flag("REF-NULL", FAMILY, LANE, "P1", _src(row), [_target(row)] if row.tgt_identificador else [], ev,
                   [_span(row)], identity=_identity(row), dedup=_dedup("REF-NULL", row),
                   rank_date=row.src_fecha_vigencia or "")


def ref_der(ctx: Context) -> Iterator[Flag]:
    """The target's in-force version (block, apartado or letter) is only a repeal marker (R7 markers)."""
    _mark_scanned(ctx, "REF-DER")
    for row in ctx.xrefs():
        if row.resolution != "derogado":
            continue
        yield Flag("REF-DER", FAMILY, LANE, "P1", _src(row), [_target(row)], _ref_evidence(row), [_span(row)],
                   identity=_identity(row), dedup=_dedup("REF-DER", row), rank_date=row.src_fecha_vigencia or "")


_DEROG_CONTEXT = re.compile(r"derog|queda(?:n)? sin efecto|se suprime")
_BUDGET = re.compile(r"presupuestos generales del estado")


def ref_ext(ctx: Context) -> Iterator[Flag]:
    """An external target norm has ``estatus_derogacion=S``, ``vigencia_agotada=S`` or ``estatus_anulacion=S``.

    Never fires on ``external`` resolutions (EU acts, norms outside the corpus, T19), on references made inside a
    derogatory disposition or a sentence that itself repeals (citing the repealed norm is the point there), on
    amending clauses and the wording they quote (``context`` ``lead_in`` / ``quoted``), or on ambiguous references.
    ``vigencia_agotada=S`` on a budget law is marked for the T17 check.
    """
    _mark_scanned(ctx, "REF-EXT")
    texts = {(v["identificador"], v["id_bloque"]): v for v in ctx.versions()}
    for row in ctx.xrefs():
        tgt = row.tgt_identificador
        if row.resolution not in ("ok", "null", "derogado") or not tgt or tgt == row.src_identificador:
            continue
        if row.ref.qualifier not in ("external", "anaphoric") and row.ref.kind != "norma":
            continue
        if row.ref.context in ("quoted", "lead_in"):
            # an amending clause names the norm it amends, and the wording it inserts belongs to that norm: a later
            # repeal of either is no defect of the (spent) amending provision
            continue
        meta = ctx.norma(tgt)
        if not meta:
            continue
        status = {k: meta.get(k) for k in ("estatus_derogacion", "vigencia_agotada", "estatus_anulacion")}
        if "S" not in status.values():
            continue
        v = texts.get((row.src_identificador, row.src_bloque))
        key = block_key_from_title(v.get("titulo"), v.get("parent_heading")) if v else None
        if key and key[0] == "dd":
            continue
        text = (v or {}).get("text") or ""
        s, e = sentence_at(text, row.char_start)
        if _DEROG_CONTEXT.search(fold(text[s:e])):
            continue
        ev = _ref_evidence(row)
        ev["target_status"] = status
        ev["target_titulo"] = meta.get("titulo")
        ev["target_rango"] = meta.get("rango_texto")
        ev["t17_budget_law"] = bool(status["vigencia_agotada"] == "S" and _BUDGET.search(fold(meta.get("titulo") or "")))
        targets = [{"identificador": tgt, **({"id_bloque": row.tgt_bloque} if row.tgt_bloque else {})}]
        yield Flag("REF-EXT", FAMILY, LANE, "P2", _src(row), targets, ev, [_span(row)],
                   identity=_identity(row), dedup=("REF-EXT", row.src_identificador, row.src_bloque, tgt),
                   rank_date=row.src_fecha_vigencia or "")


def _counts(text: str) -> dict:
    return {"apartados": len(apartado_segments(text or "")), "letras": len(letter_segments(text or ""))}


def _versions(ctx: Context, identificador: str, id_bloque: str) -> list[dict]:
    cur = ctx.conn.execute(
        "SELECT seq, id_norma, fecha_publicacion, fecha_vigencia, text, text_sha256 FROM version "
        "WHERE identificador = ? AND id_bloque = ? AND fecha_vigencia IS NOT NULL AND fecha_vigencia <> '' "
        "ORDER BY fecha_vigencia, COALESCE(fecha_publicacion, ''), seq", (identificador, id_bloque))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def ref_stale(ctx: Context) -> Iterator[Flag]:
    """The cited block's normalised text hash changed after the citing block's in-force version, through a
    text-changing relation, and its apartado or letter count changed. Mere extra versions never fire: if the hash
    is back to its earlier value (RDL → Resolución → replacement churn) nothing fires."""
    _mark_scanned(ctx, "REF-STALE")
    for row in ctx.xrefs():
        if row.resolution != "ok" or not row.tgt_bloque or not row.src_fecha_vigencia:
            continue
        if row.ref.qualifier in ("self", "relative") or (row.tgt_identificador, row.tgt_bloque) == (row.src_identificador, row.src_bloque):
            continue
        tgt_id, tgt_b = row.tgt_identificador, row.tgt_bloque
        then = xrefs.in_force_version(ctx.conn, tgt_id, tgt_b, row.src_fecha_vigencia)
        now = xrefs.in_force_version(ctx.conn, tgt_id, tgt_b, ctx.as_of)
        if not then or not now or then["text_sha256"] == now["text_sha256"]:
            continue
        c_then, c_now = _counts(then["text"]), _counts(now["text"])
        if c_then == c_now:
            continue
        changes = []
        prev = None
        for v in _versions(ctx, tgt_id, tgt_b):
            if prev is not None and row.src_fecha_vigencia < v["fecha_vigencia"] <= ctx.as_of and v["text_sha256"] != prev["text_sha256"]:
                rels = [r for r in ctx.relations_on(tgt_id, STALE_CODES) if r["actor"] == v["id_norma"]]
                if rels:
                    changes.append({"seq": v["seq"], "id_norma": v["id_norma"], "fecha_vigencia": v["fecha_vigencia"],
                                    "relaciones": sorted({r["codigo"] for r in rels})})
            prev = v
        if not changes:
            continue
        ev = _ref_evidence(row)
        ev.update({"target_then": version_meta(then), "target_now": version_meta(now), "counts_then": c_then,
                   "counts_now": c_now, "changes": changes})
        targets = [{"identificador": tgt_id, "id_bloque": tgt_b}]
        yield Flag("REF-STALE", FAMILY, LANE, "P2", _src(row), targets, ev, [_span(row)], defective="source",
                   identity=_identity(row) + (now["text_sha256"],), dedup=_dedup("REF-STALE", row),
                   rank_date=max(c["fecha_vigencia"] for c in changes))


DETECTORS = {
    "REF-NULL": ref_null,
    "REF-DER": ref_der,
    "REF-EXT": ref_ext,
    "REF-STALE": ref_stale,
}
