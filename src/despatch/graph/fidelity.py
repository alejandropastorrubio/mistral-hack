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

import re

_SCALE = {"bn": 1e9, "billion": 1e9, "m": 1e6, "million": 1e6, "k": 1e3, "thousand": 1e3,
          "trillion": 1e12, "tn": 1e12}
_NUM = re.compile(
    r"(?P<cur>[£$€])?\s?(?P<val>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?"
    r"(?P<unit>%|percentage\s+points?|per\s?cent(?![a-z])|pp|bn|billion|tn|trillion|m(?![a-z])|million|k(?![a-z])|thousand)?",
    re.IGNORECASE)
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
    """(kind, value) pairs: kind is 'pct', 'pp' or 'num' (scale applied, currency ignored)."""
    out = []
    for m in _NUM.finditer(text):
        raw = m.group("val").replace(",", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        unit = (m.group("unit") or "").lower().replace(" ", "")
        if unit in ("%", "percent"):
            out.append(("pct", v))
        elif unit.startswith("percentagepoint") or unit == "pp":
            out.append(("pp", v))
        else:
            out.append(("num", v * _SCALE.get(unit, 1.0)))
    return out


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
    src_set = set(src_figs)
    corrections = _corrections(source)
    retracted = {bad for bad, good in corrections if bad != good}
    for f in gen_figs:
        if f in retracted:
            found.append(f"uses a figure the speaker corrected ({f[1]:g})")
        elif f not in src_set:
            if f[0] in ("pct", "pp") and ((("pp" if f[0] == "pct" else "pct"), f[1]) in src_set):
                found.append("confuses percent and percentage points")
            elif not (f[0] == "num" and 1900 <= f[1] <= 2100 and ("num", f[1]) in src_set):
                found.append(f"figure not in the cited source ({f[1]:g})")
    if gen_figs:
        if _ANNUAL.search(generated) and not _ANNUAL.search(source):
            found.append("adds 'per year' to a figure the source does not give as annual")
        if _ANNUAL.search(source) and not _ANNUAL.search(generated) and any(f in src_set for f in gen_figs):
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
