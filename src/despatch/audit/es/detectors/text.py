"""F4 TEXT: drafting slips (§3.3). Lane ``statute``. Runs on the in-force version of non-expired blocks only
(``Context.versions`` applies R7: ``fecha_vigencia IS NULL`` versions and blocks with ``fecha_caducidad <= D`` are
never read)."""

from __future__ import annotations

import calendar
import re
from datetime import timedelta
from typing import Iterator

from ..xrefs import MONTHS, apartado_segments, fold, letter_segments, mask_replacement_text
from ._base import Context, Flag, block_source, block_span, parse_ymd

FAMILY = "TEXT"
LANE = "statute"

# ------------------------------------------------------------------------------------------------- TEXT-DUP

_DUP_WORD = re.compile(r"(?<![\w])([a-zñ]{2,})[ \t]+\1(?![\w])")
_DUP_OK = frozenset({"bis", "ter"})


def text_dup(ctx: Context) -> Iterator[Flag]:
    """A word repeated back to back inside one paragraph, or the same paragraph (≥ 40 chars) twice in a row."""
    for v in ctx.versions():
        ctx.mark("TEXT-DUP", {v["identificador"]})
        text = v["text"] or ""
        f = fold(text)
        for m in _DUP_WORD.finditer(f):
            if m.group(1) in _DUP_OK:
                continue
            yield Flag("TEXT-DUP", FAMILY, LANE, "P3", block_source(v), [],
                       {"kind": "word", "word": text[m.start(1):m.end(1)], "context": text[max(0, m.start() - 40):m.end() + 40]},
                       [block_span(v, m.start(), m.end())], defective="source",
                       identity=(v["identificador"], v["id_bloque"], "word", m.start(), m.group(0)),
                       rank_date=v["fecha_vigencia"] or "")
        pos = 0
        prev = None
        for line in text.split("\n"):
            start = pos
            pos += len(line) + 1
            norm = " ".join(line.split())
            if prev and norm and len(norm) >= 40 and norm == prev[0]:
                yield Flag("TEXT-DUP", FAMILY, LANE, "P3", block_source(v), [],
                           {"kind": "paragraph", "paragraph": norm[:300]},
                           [block_span(v, prev[1], start + len(line))], defective="source",
                           identity=(v["identificador"], v["id_bloque"], "paragraph", start, norm[:80]),
                           rank_date=v["fecha_vigencia"] or "")
            prev = (norm, start) if norm else prev


# ------------------------------------------------------------------------------------------------- TEXT-NUM

_ALPHA = "abcdefghijklmnñopqrstuvwxyz"


def _letter_gap(a: str, b: str) -> bool:
    ia, ib = _ALPHA.index(a), _ALPHA.index(b)
    if ib == ia + 1:
        return False
    return not (a == "n" and b == "o")  # lists that skip "ñ" are a legitimate convention


def _sequence_problems(labels: list[str], kind: str) -> list[dict]:
    """Gaps and immediate duplicates; a restart at 1/``a`` opens a new list (nested lists restart)."""
    out = []
    prev = None
    for label in labels:
        base = label.split()[0]
        suffixed = " " in label
        if suffixed:
            prev = (base, True)
            continue
        if prev is not None:
            pb = prev[0]
            if kind == "apartado":
                cur, before = int(base), int(pb)
                if cur == 1 and before != 1:
                    pass
                elif cur == before and not prev[1]:
                    out.append({"problem": "duplicate", "kind": kind, "label": label})
                elif cur > before + 1:
                    out.append({"problem": "gap", "kind": kind, "after": pb, "label": label})
            else:
                if base == "a" and pb != "a":
                    pass
                elif base == pb:
                    out.append({"problem": "duplicate", "kind": kind, "label": label})
                elif _ALPHA.index(base) > _ALPHA.index(pb) and _letter_gap(pb, base):
                    out.append({"problem": "gap", "kind": kind, "after": pb, "label": label})
        prev = (base, False)
    return out


def text_num(ctx: Context) -> Iterator[Flag]:
    """Gaps or duplicates in top-level apartado numbering, or in the lettering inside one apartado. Replacement
    wording quoted by an amending norm («…» after "queda redactado como sigue") is the numbering of the amended
    provision, often partial (only apartados 1 and 3 replaced), so it is blanked before counting."""
    for v in ctx.versions():
        ctx.mark("TEXT-NUM", {v["identificador"]})
        text = mask_replacement_text(v["text"] or "")
        segs = apartado_segments(text)
        problems = [(p, None) for p in _sequence_problems([s[0] for s in segs], "apartado")]
        for label, s, e in (segs or [("", 0, len(text))]):
            letters = letter_segments(text[s:e])
            for p in _sequence_problems([x[0] for x in letters], "letra"):
                problems.append((p, label or None))
        for p, within in problems:
            if within:
                p = {**p, "apartado": within}
            yield Flag("TEXT-NUM", FAMILY, LANE, "P3", block_source(v), [], p,
                       [block_span(v, 0, len(text))], defective="source",
                       identity=(v["identificador"], v["id_bloque"], p["problem"], p["kind"], p.get("apartado"), p["label"]),
                       rank_date=v["fecha_vigencia"] or "")


# ------------------------------------------------------------------------------------------------ TEXT-DATE

_DATE_WORDS = re.compile(rf"\b(?P<d>\d{{1,2}})\s+de\s+(?P<m>{'|'.join(MONTHS)})(?:\s+de\s+(?P<y>\d{{4}}))?\b")
_DATE_NUM = re.compile(r"(?<![\d/])(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})(?![\d/])")


def _impossible(day: int, month: int, year: int | None) -> bool:
    if not 1 <= month <= 12 or day < 1:
        return True
    limit = calendar.monthrange(year, month)[1] if year else (29 if month == 2 else calendar.monthrange(2001, month)[1])
    return day > limit


def text_date(ctx: Context) -> Iterator[Flag]:
    """Dates that cannot exist (``31 de abril``, ``29 de febrero de 2023``, ``30/02/2020``)."""
    for v in ctx.versions():
        ctx.mark("TEXT-DATE", {v["identificador"]})
        text = v["text"] or ""
        f = fold(text)
        for rx, numeric in ((_DATE_WORDS, False), (_DATE_NUM, True)):
            for m in rx.finditer(f):
                month = int(m.group("m")) if numeric else MONTHS[m.group("m")]
                year = int(m.group("y")) if m.group("y") else None
                if not _impossible(int(m.group("d")), month, year):
                    continue
                yield Flag("TEXT-DATE", FAMILY, LANE, "P3", block_source(v), [],
                           {"date": text[m.start():m.end()], "day": int(m.group("d")), "month": month, "year": year},
                           [block_span(v, m.start(), m.end())], defective="source",
                           identity=(v["identificador"], v["id_bloque"], m.start(), m.group(0)),
                           rank_date=v["fecha_vigencia"] or "")


# ------------------------------------------------------------------------------------------------- TEXT-PTA

_PTA = re.compile(
    r"(?P<amount>\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?|(?:un|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|cien|mil)"
    r"(?:\s+(?:mil|millones?|cientas?))*)\s+(?:de\s+)?(?:pesetas|ptas\.?|pts\.?)(?![\w])"
)


def text_pta(ctx: Context) -> Iterator[Flag]:
    """Amounts expressed in pesetas in the in-force version (T13 caps the finding at S3 later)."""
    for v in ctx.versions():
        ctx.mark("TEXT-PTA", {v["identificador"]})
        text = v["text"] or ""
        f = fold(text)
        for m in _PTA.finditer(f):
            sent_euros = "euro" in f[max(0, m.start() - 120):m.end() + 120]
            yield Flag("TEXT-PTA", FAMILY, LANE, "P2", block_source(v), [],
                       {"amount": text[m.start():m.end()], "euros_nearby": sent_euros},
                       [block_span(v, m.start(), m.end())], defective="source",
                       identity=(v["identificador"], v["id_bloque"], m.start(), m.group(0)),
                       rank_date=v["fecha_vigencia"] or "")


# ------------------------------------------------------------------------------------------------- TEXT-ORG


def defunct_bodies(ctx: Context) -> tuple[dict[str, dict], set[str]]:
    """Ministry names from ``norma.departamento_texto`` history: a name is defunct when it has issued no norm in
    the ``org_defunct_after_days`` (default 730) before the newest ministry-issued norm. Returns
    ``(defunct name → history, current names)``, both keyed by the folded name."""
    window = int(ctx.options.get("org_defunct_after_days", 730))
    rows = ctx.conn.execute(
        "SELECT departamento_texto, MIN(fecha_disposicion), MAX(fecha_disposicion), COUNT(*) FROM norma "
        "WHERE departamento_texto LIKE 'Ministerio%' AND fecha_disposicion IS NOT NULL GROUP BY departamento_texto").fetchall()
    newest = parse_ymd(max(r[2] for r in rows)) if rows else None
    cutoff = (newest - timedelta(days=window)).strftime("%Y%m%d") if newest else ""
    defunct, current = {}, set()
    for name, first, last, n in rows:
        key = " ".join(fold(name).split())
        if last < cutoff:
            defunct[key] = {"name": name, "first_seen": first, "last_seen": last, "norms": n}
        else:
            current.add(key)
    for extra in ctx.options.get("extra_defunct_bodies", ()):
        defunct.setdefault(" ".join(fold(extra).split()), {"name": extra, "source": "option"})
    return defunct, current - set(defunct)


def text_org(ctx: Context) -> Iterator[Flag]:
    """Names of ministries that no longer exist. Longest match wins, so a current name that extends a defunct one
    ("Ministerio de Hacienda y Función Pública" vs "Ministerio de Hacienda") never fires."""
    defunct, current = defunct_bodies(ctx)
    if not defunct:
        return  # no dictionary, nothing inspected: no coverage is claimed
    names = sorted(set(defunct) | current, key=len, reverse=True)
    rx = re.compile(r"(?<![\w])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w])")
    for v in ctx.versions():
        ctx.mark("TEXT-ORG", {v["identificador"]})
        text = v["text"] or ""
        for m in rx.finditer(fold(text)):
            name = m.group(0)
            if name not in defunct:
                continue
            yield Flag("TEXT-ORG", FAMILY, LANE, "P2", block_source(v), [],
                       {"name": text[m.start():m.end()], "history": defunct[name]},
                       [block_span(v, m.start(), m.end())], defective="source",
                       identity=(v["identificador"], v["id_bloque"], m.start(), name),
                       rank_date=v["fecha_vigencia"] or "")


DETECTORS = {
    "TEXT-DUP": text_dup,
    "TEXT-NUM": text_num,
    "TEXT-DATE": text_date,
    "TEXT-PTA": text_pta,
    "TEXT-ORG": text_org,
}

__all__ = ["DETECTORS", "defunct_bodies"]
