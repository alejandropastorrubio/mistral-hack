"""F3 MAND: mandates and deadlines (§3.3). Lane ``detector``."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Iterator

from ..xrefs import MONTHS, block_key_from_title, fold
from ._base import (
    MAND_FULFIL_CODES, NUM_WORD_RE, NUM_WORDS, REGL_FULFIL_CODES, Context, Flag, add_months, block_span, norm_ws,
    parse_ymd, sentences, ymd,
)

FAMILY = "MAND"
LANE = "detector"

_VERBS = (r"aprobara|aprobaran|dictara|dictaran|desarrollara|desarrollaran|regulara|regularan|elaborara|elaboraran|"
          r"establecera|estableceran|adaptara|adaptaran|actualizara|actualizaran|creara|implantara|pondra en marcha")
_SUBJECT = re.compile(
    r"\b(?:el gobierno|el consejo de ministros|el ministerio|la persona titular del ministerio|el ministro|"
    r"la ministra|los ministerios|las administraciones publicas|la administracion general del estado)\b")
_ACTIVE = re.compile(rf"\b(?:{_VERBS})\b")
_PASSIVE = re.compile(rf"\bse\s+(?:{_VERBS})\b")
_PLAZO = re.compile(
    rf"\bplazo\s+(?:maximo\s+)?de\s+(?P<n>\d{{1,3}}|{NUM_WORD_RE})\s+(?P<u>dias|dia|meses|mes|anos|ano)\b")
_ANTES = re.compile(rf"\bantes\s+del?\s+(?:dia\s+)?(?P<d>\d{{1,2}})\s+de\s+(?P<m>{'|'.join(MONTHS)})\s+de\s+(?P<y>\d{{4}})")
# Duties whose fulfilment can only be verified on the Cortes' sites (blocked, §2.4) are never flagged.
_CORTES = re.compile(r"\bcortes\b|\bcongreso\b|\bsenado\b|proyectos? de ley|remitira|remitiran|\bremitir\b")
_FROM_PUBLICATION = re.compile(r"(?:desde|a partir de|siguiente a)\s+(?:la|su)\s+publicacion")


def _mandates(text: str) -> Iterator[tuple[int, int, re.Match, str]]:
    f = fold(text)
    for s, e in sentences(text):
        sent = f[s:e]
        if _CORTES.search(sent):
            continue
        if not ((_SUBJECT.search(sent) and _ACTIVE.search(sent)) or _PASSIVE.search(sent)):
            continue
        m = _PLAZO.search(sent) or _ANTES.search(sent)
        if m:
            yield s, e, m, sent


def _all_versions(ctx: Context, ident: str, bloque: str) -> list[dict]:
    cur = ctx.conn.execute(
        "SELECT seq, id_norma, fecha_publicacion, fecha_vigencia, text FROM version WHERE identificador = ? AND id_bloque = ? "
        "AND fecha_vigencia IS NOT NULL AND fecha_vigencia <> '' ORDER BY fecha_vigencia, COALESCE(fecha_publicacion,''), seq",
        (ident, bloque))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def mand_overdue(ctx: Context) -> Iterator[Flag]:
    """DA/DF text ordering the Government to approve/dictate/develop something within N days/months/years (or
    before a date); the deadline, counted from the ``fecha_vigencia`` of the first version carrying that verbatim
    sentence (or its ``fecha_publicacion`` when the text says so), has passed, and no fulfilment relation exists."""
    as_of = parse_ymd(ctx.as_of)
    for v in ctx.versions():
        key = block_key_from_title(v.get("titulo"), v.get("parent_heading"))
        if not key or key[0] not in ("da", "df"):
            continue
        ctx.mark("MAND-OVERDUE", {v["identificador"]})
        text = v["text"] or ""
        for s, e, m, sent in _mandates(text):
            sentence = norm_ws(text[s:e])
            first = next((x for x in _all_versions(ctx, v["identificador"], v["id_bloque"])
                          if sentence in norm_ws(x["text"])), None) or v
            if _FROM_PUBLICATION.search(sent):
                basis, start = "fecha_publicacion", parse_ymd(first.get("fecha_publicacion"))
            else:
                basis, start = "fecha_vigencia", parse_ymd(first.get("fecha_vigencia"))
            if "n" in m.groupdict() and m.group("n") is not None:
                raw = m.group("n")
                n = int(raw) if raw.isdigit() else NUM_WORDS[raw]
                unit = m.group("u")
                if not start:
                    continue
                if unit.startswith("dia"):
                    deadline = start + timedelta(days=n)
                elif unit.startswith("mes"):
                    deadline = add_months(start, n)
                else:
                    deadline = add_months(start, 12 * n)
                term = {"n": n, "unit": unit, "start": ymd(start), "start_basis": basis}
            else:
                try:
                    deadline = date(int(m.group("y")), MONTHS[m.group("m")], int(m.group("d")))
                except ValueError:
                    continue
                term = {"fixed_date": ymd(deadline)}
            if not as_of or deadline >= as_of:
                continue
            fulfil = ctx.relations_on(v["identificador"], MAND_FULFIL_CODES)
            if fulfil:
                continue
            ev = {"sentence": sentence, "term": term, "deadline": ymd(deadline),
                  "first_version": {"seq": first.get("seq"), "id_norma": first.get("id_norma"),
                                    "fecha_vigencia": first.get("fecha_vigencia"), "fecha_publicacion": first.get("fecha_publicacion")},
                  "fulfilment_codes_checked": sorted(MAND_FULFIL_CODES), "fulfilment_relations": []}
            yield Flag("MAND-OVERDUE", FAMILY, LANE, "P1", {"identificador": v["identificador"], "id_bloque": v["id_bloque"]},
                       [], ev, [block_span(v, s, e)], defective="source",
                       identity=(v["identificador"], v["id_bloque"], sentence),
                       rank_date=ymd(deadline))


_REGL = re.compile(
    r"reglamentariamente\s+se\s+(?:determinaran?|estableceran?|regularan?|fijaran?|desarrollaran?)\b"
    r"|se\s+(?:determinaran?|estableceran?|regularan?|fijaran?|desarrollaran?)\s+reglamentariamente\b"
)


def mand_regl(ctx: Context) -> Iterator[Flag]:
    """"reglamentariamente se determinará" with no later regulation linked through ``490``/``420``/``426``/``427``."""
    for v in ctx.versions():
        ctx.mark("MAND-REGL", {v["identificador"]})
        text = v["text"] or ""
        f = fold(text)
        hits = list(_REGL.finditer(f))
        if not hits:
            continue
        if ctx.relations_on(v["identificador"], REGL_FULFIL_CODES):
            continue
        seen = set()
        for m in hits:
            s, e = next(((s, e) for s, e in sentences(text) if s <= m.start() < e), (m.start(), m.end()))
            sentence = norm_ws(text[s:e])
            if sentence in seen:
                continue
            seen.add(sentence)
            yield Flag("MAND-REGL", FAMILY, LANE, "P3", {"identificador": v["identificador"], "id_bloque": v["id_bloque"]},
                       [], {"sentence": sentence, "phrase": text[m.start():m.end()],
                            "fulfilment_codes_checked": sorted(REGL_FULFIL_CODES)},
                       [block_span(v, s, e)], defective="source", identity=(v["identificador"], v["id_bloque"], sentence),
                       rank_date=v["fecha_vigencia"] or "")


DETECTORS = {
    "MAND-OVERDUE": mand_overdue,
    "MAND-REGL": mand_regl,
}
