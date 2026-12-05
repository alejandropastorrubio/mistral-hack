"""Source-fidelity checks for generated text (NOT fact-checking).

`issues(generated, source)` compares a generated point or summary bullet with the
source text it cites and reports where the generated text changes what the source
says about figures:

- a figure (value + scale + kind) that does not occur in the cited source, which also
  catches a figure moved from one programme's evidence to another's;
- a self-corrected figure ("£100 million—sorry, £10 million") used instead of the correction;
- percent vs percentage points;
- annual vs total ("a year" added or dropped next to figures);
- forecast / proposal presented as current or completed (future or modal wording dropped);
- a geographic or population scope that the source does not state.

These are deterministic heuristics: they flag likely distortions so the caller can fall
back to verbatim source text. They cannot prove a paraphrase is faithful, and spelled-out
numbers ("ten million") are not parsed (a digit paraphrase of them is flagged, which only
makes the fallback more conservative).
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable

from despatch.text import parse_numbers

_CORRECTION = re.compile(
    r"(?P<bad>[£$€]?\s?\d[\d,.]*\s?(?:bn|billion|m|million|k|thousand|%|per\s?cent)?)\s*"
    r"(?:—|–|-|,|\.{3}|…)?\s*(?:sorry|i mean|or rather|rather|correction|i should say)[,:]?\s*"
    r"(?P<good>[£$€]?\s?\d[\d,.]*\s?(?:bn|billion|m|million|k|thousand|%|per\s?cent)?)",
    re.IGNORECASE)
_ANNUAL = re.compile(r"\b(a|per|each|every)\s+(year|annum)\b|\bannual(ly)?\b|\byearly\b|/\s?(year|yr)\b|\bp\.?a\.?\b",
                     re.IGNORECASE)
_FUTURE = re.compile(r"\b(will|would|shall|could|may|might|forecast\w*|project(ed|ion)s?|expect(ed|s)?|"
                     r"set to|going to|plan(s|ned)? to|propos\w+|intend\w*|aim\w* to|by (19|20)\d\d|pledg\w+|promis\w+)\b",
                     re.IGNORECASE)
_DONE = re.compile(r"\b(has|have|had)\s+(been\s+)?\w+(ed|en|t)\b|\b(built|delivered|completed|introduced|"
                   r"launched|scrapped|abolished|achieved|implemented|opened|recruited|hired|invested|spent)\b",
                   re.IGNORECASE)
_SENT = re.compile(r"(?<=[.?!])\s+")
_SCOPES = ["england", "scotland", "wales", "northern ireland", "uk", "united kingdom", "britain",
           "great britain", "london", "nationally", "nationwide", "locally", "children", "pensioners",
           "households", "families", "young people", "students", "renters", "tenants", "workers",
           "disabled", "constituency", "my constituency", "region", "council"]


def _figures(text: str) -> list[tuple[str, float]]:
    """(kind, value) pairs: kind is 'pct', 'pp' or 'num' (scale applied, currency ignored).

    Delegates to the single script-aware parser in `despatch.text.parse_numbers` so Chinese
    (万/亿/万亿/千, 百分之), Russian (тыс./млн/млрд/трлн, space-grouped thousands, decimal
    commas) and English figures are all parsed and compared by numeric magnitude.
    """
    return [("num" if n.kind == "ordinal" else n.kind, n.value)
            for n in parse_numbers(text, bare_m_as_million=True)]


def _same_figure(a: tuple[str, float], b: tuple[str, float]) -> bool:
    return a[0] == b[0] and math.isclose(a[1], b[1], rel_tol=1e-9, abs_tol=1e-9)


def _has_figure(target: tuple[str, float], pool: Iterable[tuple[str, float]]) -> bool:
    return any(_same_figure(target, other) for other in pool)


def _corrections(text: str) -> list[tuple[tuple[str, float], tuple[str, float]]]:
    out = []
    for m in _CORRECTION.finditer(text):
        bad, good = _figures(m.group("bad")), _figures(m.group("good"))
        if bad and good:
            b, g = bad[0], good[0]
            # "£100 million—sorry, £10 million": a bare correction inherits the scale.
            if b[0] == g[0] == "num" and g[1] < 1e3 <= b[1] and not re.search(r"[a-z%]", m.group("good").lower()):
                scale = b[1] / float(m.group("bad").strip(" £$€").split()[0].replace(",", "") or 1)
                g = ("num", g[1] * scale)
            out.append((b, g))
    return out


def _scopes(text: str) -> set[str]:
    low = f" {text.lower()} "
    return {s for s in _SCOPES if re.search(rf"\b{re.escape(s)}\b", low)}


def issues(generated: str, source: str) -> list[str]:
    found: list[str] = []
    gen_figs, src_figs = _figures(generated), _figures(source)
    corrections = _corrections(source)
    retracted = [bad for bad, good in corrections if not _same_figure(bad, good)]
    for f in gen_figs:
        if _has_figure(f, retracted):
            found.append(f"uses a figure the speaker corrected ({f[1]:g})")
        elif not _has_figure(f, src_figs):
            if f[0] in ("pct", "pp") and _has_figure(("pp" if f[0] == "pct" else "pct", f[1]), src_figs):
                found.append("confuses percent and percentage points")
            elif not (f[0] == "num" and 1900 <= f[1] <= 2100 and _has_figure(("num", f[1]), src_figs)):
                found.append(f"figure not in the cited source ({f[1]:g})")
    if gen_figs:
        if _ANNUAL.search(generated) and not _ANNUAL.search(source):
            found.append("adds 'per year' to a figure the source does not give as annual")
        if _ANNUAL.search(source) and not _ANNUAL.search(generated) and any(_has_figure(f, src_figs) for f in gen_figs):
            found.append("drops 'per year' from an annual figure")
    # Forecast / proposal wording in the source's STATEMENTS (a question such as "will the
    # Prime Minister...?" is not a forecast). Flag only when the generated text then gives a
    # figure or a completed action without any future or modal wording.
    statements = [x for x in _SENT.split(source) if x.strip() and not x.strip().endswith("?")]
    if any(_FUTURE.search(x) for x in statements) and not _FUTURE.search(generated) \
            and (gen_figs or _DONE.search(generated)):
        found.append("presents a forecast or proposal as current or completed")
    extra_scope = _scopes(generated) - _scopes(source)
    if extra_scope:
        found.append(f"adds a scope the source does not state ({', '.join(sorted(extra_scope))})")
    return found
