"""Consistency with their own record (D6, G4): what someone said before on the same subject, how they
voted, and whether what they say now contradicts it.

- "Said this before": for each point made in a sitting, the earlier points and promises by the same
  person, in earlier sittings, on the same subject. Same subject = same topic and close in meaning
  (mistral-embed cosine, from the vectors already cached; word overlap when there are none). No model
  call: this is what puts the tag on a point.
- The record of one point: those earlier statements, the person's earlier contributions in Hansard
  (official report search), and their recent votes whose title shares the subject's words.
- The contradiction check (one mistral-medium call, cached): only for a point that has an earlier
  statement. The model must quote both sides word for word; both quotes are then looked up in the
  two texts, and if either is not there the verdict becomes "unsure". It is told to abstain when in
  doubt, and a change of position is reported as a shift, not a contradiction.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from .index import STOP, Filters
from .records import UNKNOWN, Doc, moment_link
from .service import embed_text

MODEL = "mistral-medium-latest"
PRICE_IN, PRICE_OUT = 0.40, 2.00
SIM_EMBED = 0.855           # same subject, by meaning (mistral-embed cosine; same speaker, unrelated points
                            # reach 0.84, median 0.78, on PMQs 18 vs 25 Nov 2026: see HANDOFF)
SIM_WORDS = 0.18            # same subject, by shared words (when no vectors)
MAX_EARLIER = 3
# words of a division title that say nothing about its subject
VOTE_STOP = set("""report stage bill amendment amendments reading second third clause clauses new motion draft order
regulations committee lords consideration money resolution ways means people back government opposition day act
programme instruction schedule business house members support""".split())


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z'-]{2,}", (text or "").lower()) if w not in STOP}


def jaccard(a: str, b: str) -> float:
    x, y = words(a), words(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def _point(d: Doc) -> str:
    return d.extra.get("point") or d.extra.get("argument") or d.extra.get("summary") or d.text


def _earlier_item(d: Doc, sim: float, how: str) -> dict:
    return {"doc_id": d.doc_id, "session": d.session, "title": d.title, "date": d.date, "t": d.t, "kind": d.kind,
            "point": _point(d), "quote": d.quote, "verdict": d.verdict, "topic": d.topic,
            "similarity": round(sim, 3), "matched_by": how, "link": moment_link(d.session, d.t)}


def _match(memory, claims: list[Doc], earlier: list[Doc]) -> dict[str, list[dict]]:
    """claim doc_id -> earlier statements on the same subject, closest first."""
    vecs = memory.embedder.cached([embed_text(d) for d in claims + earlier]) if memory.embedder else {}
    vec = lambda d: vecs.get(memory.embedder.key(embed_text(d))) if memory.embedder else None  # noqa: E731
    by_speaker: dict[str, list[Doc]] = defaultdict(list)
    for e in earlier:
        by_speaker[e.speaker_key].append(e)
    out: dict[str, list[dict]] = {}
    for c in claims:
        cv, found = vec(c), []
        for e in by_speaker.get(c.speaker_key, []):
            ev = vec(e)
            if cv is not None and ev is not None:
                sim, how = sum(a * b for a, b in zip(cv, ev)), "meaning"
                ok = sim >= SIM_EMBED and (e.topic_id == c.topic_id or sim >= SIM_EMBED + 0.02)
            else:
                sim, how = jaccard(_point(c) + " " + c.quote, _point(e) + " " + e.quote), "words"
                ok = sim >= SIM_WORDS and (e.topic_id == c.topic_id or sim >= SIM_WORDS * 2)
            if ok:
                found.append((sim, e, how))
        found.sort(key=lambda x: -x[0])
        if found:
            out[c.doc_id] = [_earlier_item(e, s, how) for s, e, how in found]
    return out


def said_before(memory, session: str) -> dict:
    """claim id -> {"n": how many earlier statements, "earlier": the closest three}. No model calls."""
    memory.refresh()
    claims = [d for d in memory.index.docs(Filters(session=[session], kind=["claim"]), limit=5000)
              if d.speaker_key != UNKNOWN]
    if not claims:
        return {"session": session, "claims": {}}
    date = claims[0].date
    earlier: list[Doc] = []
    for k in {c.speaker_key for c in claims}:
        earlier += memory.index.docs(Filters(speaker=k, kind=["claim", "commitment"], before=date), limit=2000)
    earlier = [e for e in earlier if e.speaker_key != UNKNOWN]
    matched = _match(memory, claims, earlier)
    return {"session": session, "claims": {doc_id.split(":claim:", 1)[1]: {"n": len(items), "earlier": items[:MAX_EARLIER]}
                                            for doc_id, items in matched.items()}}


# -- the contradiction check -----------------------------------------------------------------------
class Comparison(BaseModel):
    relation: Literal["contradiction", "shift", "consistent", "unrelated", "unsure"] = Field(
        description="contradiction: the two cannot both be true or both be their position; shift: their position "
                    "changed but they may explain it; consistent: same position; unrelated: different subjects; "
                    "unsure: you cannot tell.")
    earlier: int = Field(description="The number of the earlier statement you compared with (0 if none).")
    current_quote: str = Field(description="The exact words from the CURRENT statement, copied verbatim.")
    earlier_quote: str = Field(description="The exact words from that EARLIER statement, copied verbatim.")
    explanation: str = Field(description="One or two neutral sentences on how the two relate.")


SYSTEM = """You compare what a UK politician says now with what they said before. You are careful and neutral.

- Pick the earlier statement most relevant to the current one and say how they relate.
- "contradiction" only when the two statements cannot both hold (opposite facts or opposite positions on the same \
specific question). A change of emphasis, a new detail, or a different sub-question is NOT a contradiction.
- "shift" when their position on the same question moved. "consistent" when it did not.
- Quote both sides word for word: current_quote from the current statement and earlier_quote from the earlier one. \
Copy the words exactly; do not paraphrase or join separate sentences.
- If you are not sure, answer "unsure". Transcripts may contain errors."""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower().replace("’", "'"))).strip()


def quote_in(quote: str, text: str) -> bool:
    """Is `quote` word for word in `text`? Punctuation and case are ignored and a misspelt word is
    tolerated, but not a changed, added or missing word: "will cut" never matches "will not reduce".
    A quote joined with an ellipsis must have every part in the text."""
    parts = [p for p in re.split(r"\.\.\.|…", quote or "") if len(_norm(p).split()) >= 3]
    if not parts or len(_norm(quote)) < 12:
        return False
    words_t = _norm(text).split()
    for part in parts:
        q = _norm(part).split()
        if " ".join(q) in " ".join(words_t):
            continue
        n, ok = len(q), False
        for i in range(0, max(0, len(words_t) - n) + 1):
            window = words_t[i:i + n]
            slips = [a != b for a, b in zip(q, window)]
            if all(not s or SequenceMatcher(None, a, b).ratio() >= 0.8 for s, a, b in zip(slips, q, window)) \
                    and sum(slips) <= max(1, n // 8):
                ok = True
                break
        if not ok:
            return False
    return True


async def mistral_compare(system: str, user: str, model: str = MODEL) -> tuple[dict, dict]:
    from mistralai.extra.utils.response_format import response_format_from_pydantic_model

    from despatch.analysis.llm import _chat_client, _text_of
    res = await _chat_client().chat.complete_async(
        model=model, temperature=0.0, max_tokens=700,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format=response_format_from_pydantic_model(Comparison))
    usage = {"prompt_tokens": getattr(res.usage, "prompt_tokens", 0) or 0,
             "completion_tokens": getattr(res.usage, "completion_tokens", 0) or 0}
    return Comparison.model_validate_json(_text_of(res.choices[0].message.content)).model_dump(), usage


async def compare(current: dict, earlier: list[dict], cache_dir: Path | None, llm=None) -> dict:
    """current/earlier: {"text", "date", "where"}. Returns the checked comparison (cached by content)."""
    payload = json.dumps([current, earlier], sort_keys=True, ensure_ascii=False)
    h = hashlib.sha256(f"{MODEL}|v1|{payload}".encode()).hexdigest()[:24]
    path = cache_dir / f"{h}.json" if cache_dir else None
    if path and path.exists():
        return {**json.loads(path.read_text()), "cached": True}
    user = (f"CURRENT statement ({current['date']}, {current['where']}):\n{current['text']}\n\n" +
            "\n\n".join(f"EARLIER statement {i + 1} ({e['date']}, {e['where']}):\n{e['text']}" for i, e in enumerate(earlier)))
    raw, usage = await (llm or mistral_compare)(SYSTEM, user)
    n = raw.get("earlier") or 0
    other = earlier[n - 1] if 1 <= n <= len(earlier) else None
    ok_now = quote_in(raw.get("current_quote", ""), current["text"])
    ok_then = bool(other) and quote_in(raw.get("earlier_quote", ""), other["text"])
    relation = raw.get("relation", "unsure")
    verified = ok_now and ok_then
    if relation in ("contradiction", "shift") and not verified:
        relation = "unsure"             # a flag needs both quotes, found in both texts
    out = {"relation": relation, "model_relation": raw.get("relation"), "verified_quotes": verified,
           "current_quote": raw.get("current_quote") if ok_now else None,
           "earlier_quote": raw.get("earlier_quote") if ok_then else None,
           "earlier_index": n if other else None, "earlier": other, "explanation": raw.get("explanation", ""),
           "flag": relation in ("contradiction", "shift"), "usage": usage,
           "cost_usd": round(usage.get("prompt_tokens", 0) * PRICE_IN / 1e6 + usage.get("completion_tokens", 0) * PRICE_OUT / 1e6, 5)}
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False))
    return {**out, "cached": False}


def _hansard_terms(d: Doc) -> str:
    """A few distinctive words of the point for the Hansard search."""
    ws = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]{3,}", _point(d)) if w.lower() not in STOP]
    ws.sort(key=len, reverse=True)
    return " ".join(dict.fromkeys(ws[:3])) or (d.topic or "")


async def record(memory, session: str, claim_id: str, parliament=None, check: bool = True, llm=None,
                 cache_dir: Path | None = None) -> dict | None:
    """The record behind one point: earlier statements (Marx, Hansard), votes, and the consistency check."""
    memory.refresh()
    found = memory.index.get([f"{session}:claim:{claim_id}"])
    if not found:
        return None
    c = found[0]
    out = {"claim": {"id": claim_id, "session": session, "speaker": c.speaker, "speaker_key": c.speaker_key,
                     "point": _point(c), "quote": c.quote, "topic": c.topic, "date": c.date,
                     "link": moment_link(session, c.t)},
           "earlier": [], "hansard": [], "votes": [], "consistency": None, "notes": []}
    if c.speaker_key == UNKNOWN:
        out["notes"].append("The speaker is not identified, so there is no record to compare with.")
        return out
    earlier = memory.index.docs(Filters(speaker=c.speaker_key, kind=["claim", "commitment"], before=c.date), limit=2000)
    if memory.embedder and memory.embedder.available and earlier:     # make sure this point and its candidates have vectors
        await memory.embedder.vectors([embed_text(d) for d in [c, *earlier]])
    out["earlier"] = _match(memory, [c], earlier).get(c.doc_id, [])[:MAX_EARLIER]

    if c.member_id and parliament is not None:
        terms = _hansard_terms(c)
        try:
            found = await parliament.hansard(int(c.member_id), terms, before=c.date, take=6)
            if not found and c.topic:
                found = await parliament.hansard(int(c.member_id), c.topic, before=c.date, take=6)
            # Hansard's search ORs the words and ranks loosely: keep what shares at least two of the point's words
            subject = words(_point(c) + " " + c.quote)
            out["hansard"] = [h for h in found if len(words(h["text"]) & subject) >= 2][:3]
        except (httpx.HTTPError, ValueError) as exc:
            out["notes"].append(f"Hansard search unavailable ({type(exc).__name__}).")
        try:
            subject = words(" ".join(filter(None, [c.topic, _point(c)]))) - VOTE_STOP
            votes = await parliament.member_votes(int(c.member_id), take=50)
            out["votes"] = [v for v in votes if v["date"] < c.date and (words(v.get("title") or "") - VOTE_STOP) & subject][:4]
        except (httpx.HTTPError, ValueError) as exc:
            out["notes"].append(f"Commons Votes unavailable ({type(exc).__name__}).")
    elif not c.member_id:
        out["notes"].append("No Parliament member id for this speaker: Hansard and votes are not searched.")

    comparable = [{"text": f"{e['point']} {('“' + e['quote'] + '”') if e.get('quote') else ''}".strip(),
                   "date": e["date"], "where": f"Marx, {e['title']}", "source": "marx", "link": e["link"]}
                  for e in out["earlier"]]
    comparable += [{"text": h["text"], "date": h["date"], "where": f"Hansard, {h.get('debate') or 'debate'}",
                    "source": "hansard", "link": h["url"]}
                   for h in out["hansard"]][:2]
    if check and comparable:
        current = {"text": f"{_point(c)} “{c.quote}”" if c.quote else _point(c), "date": c.date, "where": f"Marx, {c.title}"}
        out["consistency"] = await compare(current, comparable[:4], cache_dir, llm=llm)
    elif not comparable:
        out["notes"].append("Nothing earlier on this subject by this person: no consistency check was run.")
    return out
