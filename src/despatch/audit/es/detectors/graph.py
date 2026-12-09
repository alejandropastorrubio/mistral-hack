"""F2 GRAPH: status and graph consistency (§3.3). Lane ``detector``. Reads ``norma``, ``relacion``, ``version``.

A relation row ``(identificador=A, direction, id_norma=B)`` is read as an edge ``actor → object``: for
``anterior`` A acts on the earlier norm B (A DEROGA B); for ``posterior`` the later norm B acts on A
(A SE DEROGA by B). Both perspectives of one act collapse through the dedup key.
"""

from __future__ import annotations

import re
from typing import Iterator

from .. import xrefs
from ..xrefs import fold, parse, rango_norm
from ._base import (
    CODE_CONVALIDACION, CODE_MODIFICA, CODE_TC, REPEAL_CODES, REPEAL_NEVER_ALONE, Context, Flag, parse_ymd,
    working_days_between,
)

FAMILY = "GRAPH"
LANE = "detector"


def _rel_ev(r: dict) -> dict:
    return {k: r[k] for k in ("identificador", "direction", "id_norma", "codigo", "relacion_texto", "texto", "scope",
                              "por_resolucion")}


def _status(meta: dict) -> dict:
    return {k: meta.get(k) for k in ("estatus_derogacion", "vigencia_agotada", "estatus_anulacion",
                                     "estado_consolidacion_texto", "fecha_actualizacion_ymd")}


def graph_derog(ctx: Context) -> Iterator[Flag]:
    """A full-norm repeal (repeal code, empty scope) of Y while Y's metadata still says in force."""
    ctx.mark("GRAPH-DEROG", {r["object"] for r in ctx.relations()})
    for r in ctx.relations():
        code = r["codigo"]
        if code not in REPEAL_CODES or r["scope"]:
            continue
        if "en cuanto se oponga" in fold(r["texto"]):
            continue
        actor, obj = r["actor"], r["object"]
        if actor == obj:
            continue
        meta = ctx.norma(obj)
        if not meta or meta.get("estatus_derogacion") != "N" or meta.get("vigencia_agotada") != "N":
            continue
        actor_meta = ctx.norma(actor) or {}
        if (actor_meta.get("fecha_vigencia") or "") > ctx.as_of:
            continue  # repeal not yet effective (T05)
        others = [_rel_ev(x) for x in ctx.relations_on(obj, REPEAL_NEVER_ALONE)]
        ev = {"relation": _rel_ev(r), "repealing_norm": actor, "repealing_fecha_vigencia": actor_meta.get("fecha_vigencia"),
              "target_status": _status(meta), "generic_or_tacit_relations": others}
        yield Flag("GRAPH-DEROG", FAMILY, LANE, "P2", {"identificador": actor}, [{"identificador": obj}], ev,
                   defective="targets", identity=(r["identificador"], r["direction"], r["id_norma"], code),
                   dedup=("GRAPH-DEROG", actor, obj), rank_identificador=obj,
                   rank_date=actor_meta.get("fecha_publicacion") or "")


_NULLITY = re.compile(r"inconstitucional(?:es)?\s+y\s+nul[oa]s?")
_NOT_NULLITY = re.compile(
    r"desestim|inadmi|extincion|perdida sobrevenida|interpretad|en la forma indicada|en los terminos|"
    r"sin (?:declaracion de )?nulidad|no es inconstitucional|interpretacion conforme"
)


def graph_tc(ctx: Context) -> Iterator[Flag]:
    """A ``470`` declaring named articles "inconstitucional y nulo" with no judgment-keyed version and no
    ``<strong>`` inciso annotated with the ruling in the target block (P3)."""
    for r in ctx.relations():
        if r["codigo"] != CODE_TC:
            continue
        txt = fold(r["texto"])
        if not _NULLITY.search(txt) or _NOT_NULLITY.search(txt):
            continue
        ruling, target = r["actor"], r["object"]
        # §3.3: a ``BOE-T-…`` ID is never in ``norma``. As the *ruling* it is only an identifier to look for in
        # the target's versions and notes, so a judgment on an inventoried statute is checked normally. As the
        # *affected* norm it resolves as external and is skipped: there is no statute text to inspect.
        if ctx.norma(target) is None:
            continue
        idx = ctx.resolver.index(target)
        if not idx.loaded:
            continue
        ctx.mark("GRAPH-TC", {target})
        refs = [x for x in parse(r["texto"]) if x.kind in ("articulo", "disposicion")]
        for ref in refs:
            res = ctx.resolver.resolve_in_norm(ref, target)
            if res.resolution not in ("ok", "derogado") or not res.tgt_bloque:
                continue
            versions = ctx.conn.execute(
                "SELECT seq, id_norma FROM version WHERE identificador = ? AND id_bloque = ?", (target, res.tgt_bloque)).fetchall()
            if any(v[1] == ruling for v in versions):
                continue
            cur = xrefs.in_force_version(ctx.conn, target, res.tgt_bloque, ctx.as_of)
            if cur is None:
                continue
            raw, notas = cur.get("raw_xml") or "", fold(cur.get("notas") or "")
            if "<strong" in raw and (ruling in raw or ruling in (cur.get("notas") or "")
                                     or ("sentencia" in notas and "constitucional" in notas)):
                continue
            ev = {"relation": _rel_ev(r), "ruling": ruling, "article": ref.label, "target_version":
                  {"seq": cur["seq"], "id_norma": cur["id_norma"], "fecha_vigencia": cur["fecha_vigencia"]},
                  "checked": ["judgment_keyed_version", "strong_inciso_with_note"],
                  "superseded_wording": "en la redaccion dada" in txt}
            yield Flag("GRAPH-TC", FAMILY, LANE, "P3", {"identificador": target, "id_bloque": res.tgt_bloque}, [], ev,
                       defective="source", identity=(ruling, target, res.tgt_bloque),
                       rank_date=(ctx.norma(ruling) or {}).get("fecha_publicacion") or "")


def graph_state(ctx: Context) -> Iterator[Flag]:
    """``estado_consolidacion = Desactualizado`` crossed with ``270`` modifications newer than the last update."""
    rows = ctx.conn.execute(
        "SELECT identificador FROM norma WHERE lower(estado_consolidacion_texto) = 'desactualizado'").fetchall()
    ctx.mark("GRAPH-STATE", {r[0] for r in rows})
    for (ident,) in rows:
        meta = ctx.norma(ident)
        last = (meta.get("fecha_actualizacion_ymd") or (meta.get("fecha_actualizacion") or "")[:8]) or ""
        newer = []
        for r in ctx.relations_on(ident, {CODE_MODIFICA}):
            m = ctx.norma(r["actor"]) or {}
            pub = m.get("fecha_publicacion") or ""
            if pub and pub > last and pub <= ctx.as_of:
                newer.append({"modifying_norm": r["actor"], "fecha_publicacion": pub, "texto": r["texto"],
                              "relation": _rel_ev(r)})   # provenance: whose /analisis entry, which direction
        if not newer:
            continue
        uniq = {n["modifying_norm"]: n for n in newer}
        ev = {"estado_consolidacion": meta.get("estado_consolidacion_texto"), "fecha_actualizacion_ymd": last,
              "modifications_after_update": sorted(uniq.values(), key=lambda n: n["fecha_publicacion"])}
        yield Flag("GRAPH-STATE", FAMILY, LANE, "P3", {"identificador": ident}, [], ev, defective="source",
                   identity=(ident, last), rank_date=max(n["fecha_publicacion"] for n in newer))


def graph_rdl(ctx: Context) -> Iterator[Flag]:
    """Real Decreto-ley consistency (Art. 86.2 CE): (a) neither convalidated (``301``) nor repealed by Resolución
    after more than 30 working days; (b) repealed by Resolución but ``estatus_derogacion=N``; (c) repealed by
    Resolución while a block it modified is still in force in its wording."""
    rows = ctx.conn.execute("SELECT identificador FROM norma WHERE rango_texto IS NOT NULL").fetchall()
    rdls = [i for (i,) in rows if rango_norm(ctx.norma(i).get("rango_texto") or "") == "real decreto ley"]
    ctx.mark("GRAPH-RDL", rdls)
    as_of = parse_ymd(ctx.as_of)
    for ident in rdls:
        meta = ctx.norma(ident)
        conval = ctx.relations_on(ident, {CODE_CONVALIDACION})
        by_res = [r for r in ctx.relations_on(ident, {"210"}) if r["por_resolucion"]]
        pub = parse_ymd(meta.get("fecha_publicacion"))
        base = {"rdl": ident, "titulo": meta.get("titulo"), "rango_texto": meta.get("rango_texto"),
                "fecha_publicacion": meta.get("fecha_publicacion"), "status": _status(meta), "convalidacion": [_rel_ev(r) for r in conval],
                "derogacion_por_resolucion": [_rel_ev(r) for r in by_res]}
        if not conval and not by_res and pub and as_of and pub.year >= 1979:
            wd = working_days_between(pub, as_of)
            if wd > 30:
                yield Flag("GRAPH-RDL", FAMILY, LANE, "P2", {"identificador": ident}, [],
                           {**base, "case": "a", "working_days_since_publication": wd}, defective="source",
                           identity=(ident, "a"), rank_date=meta.get("fecha_publicacion") or "")
        if by_res and meta.get("estatus_derogacion") == "N":
            yield Flag("GRAPH-RDL", FAMILY, LANE, "P2", {"identificador": ident}, [], {**base, "case": "b"},
                       defective="source", identity=(ident, "b"), rank_date=meta.get("fecha_publicacion") or "")
        if by_res:
            for v in ctx.versions():
                if v["id_norma"] != ident:
                    continue
                ev = {**base, "case": "c", "block_version": {"identificador": v["identificador"], "id_bloque": v["id_bloque"],
                      "seq": v["seq"], "fecha_vigencia": v["fecha_vigencia"], "id_norma": v["id_norma"]}}
                yield Flag("GRAPH-RDL", FAMILY, LANE, "P2", {"identificador": v["identificador"], "id_bloque": v["id_bloque"]},
                           [{"identificador": ident}], ev, defective="source",
                           identity=(ident, "c", v["identificador"], v["id_bloque"]),
                           rank_identificador=v["identificador"], rank_date=v["fecha_vigencia"] or "")


DETECTORS = {
    "GRAPH-DEROG": graph_derog,
    "GRAPH-TC": graph_tc,
    "GRAPH-STATE": graph_state,
    "GRAPH-RDL": graph_rdl,
}
