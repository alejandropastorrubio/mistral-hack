"""Ask the record (G2): an answer in which every sentence cites the moments it comes from.

1. Retrieval, inside the chosen scope (this sitting, one chapter, one speaker, everything): the
   index's best matches for the question (full text, plus vectors when they exist), and for the
   usual questions ("which questions were dodged?", "which claims failed?", "what was promised?")
   the matching records themselves, straight from the filters.
2. mistral-medium-latest writes the answer as sentences, each with the numbers of the sources it
   rests on, or abstains when the sources do not answer the question.
3. The answer is checked before it is shown: a sentence that cites nothing, cites a source it was
   not given, or quotes a figure that none of its sources contains is dropped. If nothing is left,
   the answer is an abstention. Marx never answers beyond the evidence it can link to.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field

from .index import Filters
from .records import Doc, moment_link

MODEL = "mistral-medium-latest"
PRICE_IN, PRICE_OUT = 0.40, 2.00            # USD per million tokens, mistral-medium-latest
MAX_SOURCES = 16
SOURCE_CHARS = 900

QUICK = [
    {"id": "dodged", "label": "Which questions were dodged?"},
    {"id": "failed", "label": "Which claims failed?"},
    {"id": "promised", "label": "What was promised?"},
    {"id": "clashes", "label": "Where did they disagree most?"},
]

INTENTS: list[tuple[str, Filters]] = [
    (r"dodg|evad|evasi|did(n.t| not) answer|not answer|unanswer|avoid|sidestep|deflect",
     Filters(kind=["qa"], evasion=True)),
    (r"\bfail|false|wrong|mislead|contradict|untrue|incorrect|inaccura|lie\b|lied",
     Filters(kind=["claim"], verdict=["contradicted", "misleading"])),
    (r"promis|commit|pledg|undertak|will deliver",
     Filters(kind=["commitment"])),
]

KIND_LABEL = {"turn": "speech", "claim": "point", "qa": "question and answer", "commitment": "promise"}


@dataclass
class Scope:
    kind: str = "all"                   # session | chapter | speaker | all
    session: str | None = None
    chapter: str | None = None
    speaker: str | None = None

    @classmethod
    def from_dict(cls, d: dict | None) -> "Scope":
        d = d or {}
        return cls(kind=d.get("kind") or "all", session=d.get("session") or None,
                   chapter=d.get("chapter") or None, speaker=d.get("speaker") or None)

    def filters(self) -> Filters:
        f = Filters()
        if self.kind in ("session", "chapter") and self.session:
            f.session = [self.session]
        if self.kind == "chapter" and self.chapter:
            f.chapter = self.chapter
        if self.kind == "speaker" and self.speaker:
            f.speaker = self.speaker
            if self.session:            # a speaker within one sitting
                f.session = [self.session]
        return f


def _merge(base: Filters, extra: Filters) -> Filters:
    f = Filters(**{**base.__dict__})
    for name in ("kind", "verdict"):
        if getattr(extra, name):
            setattr(f, name, list(getattr(extra, name)))
    for name in ("evasion", "commitment"):
        if getattr(extra, name) is not None:
            setattr(f, name, getattr(extra, name))
    return f


async def retrieve(memory, question: str, scope: Scope, k: int = 12) -> list[Doc]:
    base = scope.filters()
    picked: list[Doc] = []
    for pattern, extra in INTENTS:
        if re.search(pattern, question, re.I):
            picked += memory.index.docs(_merge(base, extra), limit=10, order="recent")
    found = await memory.search(question, base, limit=k, semantic=True)
    ids = [r["doc_id"] for r in found["results"]]
    picked += memory.index.get(ids)
    out, seen = [], set()
    for d in picked:
        if d.doc_id not in seen:
            seen.add(d.doc_id)
            out.append(d)
    return out[:MAX_SOURCES]


def _hhmm(t: float | None) -> str:
    t = int(t or 0)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def source_block(n: int, d: Doc) -> str:
    who = d.speaker + (f" ({', '.join(x for x in (d.party, d.role) if x)})" if d.party or d.role else "")
    tags = [KIND_LABEL.get(d.kind, d.kind)]
    if d.verdict:
        tags.append(f"fact-check: {d.verdict}")
    if d.kind == "qa":
        tags.append(f"answer: {d.quality or 'not rated'}" + (f", {d.evasion_type}" if d.evasion_type else ""))
    if d.topic:
        tags.append(f"topic: {d.topic}")
    text = re.sub(r"\s+", " ", d.text).strip()
    if len(text) > SOURCE_CHARS:
        text = text[:SOURCE_CHARS].rsplit(" ", 1)[0] + "…"
    return f"[{n}] {d.date} · {d.title} · at {_hhmm(d.t)} · {who} · {'; '.join(tags)}\n{text}"


SYSTEM = """You answer questions about UK parliamentary sittings using ONLY the numbered sources you are given: \
transcribed speeches, the points made in them with their fact-check verdicts, questions with how they were answered, \
and promises. They come from Marx, a live analysis tool, and may contain transcription errors.

Rules:
- Every sentence of your answer must cite the source numbers it rests on, and say nothing those sources do not say.
- Do not use outside knowledge, even if you are sure of it. Do not guess motives or fill gaps.
- Name who said what and keep their words when it matters (short quotes from the sources).
- "Dodged" means a question whose answer is rated ambivalent or clear_non_reply. "Failed" means a fact-check of \
contradicted or misleading. Report these ratings as Marx's assessment, not as fact.
- If the sources do not answer the question, set abstain to true, say briefly in `reason` what the record does \
contain, and leave `sentences` empty. A partial answer is fine if each sentence is supported.
- At most 8 sentences. Plain English. British spelling."""


class Sentence(BaseModel):
    text: str = Field(description="One sentence of the answer.")
    sources: list[int] = Field(description="The numbers of the sources this sentence rests on (at least one).")


class Answer(BaseModel):
    abstain: bool = Field(description="True when the sources do not answer the question.")
    reason: str = Field(default="", description="When abstaining: what the record does contain, in one sentence.")
    sentences: list[Sentence] = Field(default_factory=list)


LlmFn = Callable[[str, str], Awaitable[tuple[dict, dict]]]


async def mistral_answer(system: str, user: str, model: str = MODEL) -> tuple[dict, dict]:
    """(answer as a dict, token usage) from Mistral with a JSON-schema response format."""
    from mistralai.extra.utils.response_format import response_format_from_pydantic_model

    from despatch.analysis.llm import _chat_client, _text_of
    res = await _chat_client().chat.complete_async(
        model=model, temperature=0.1, max_tokens=1800,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format=response_format_from_pydantic_model(Answer))
    text = _text_of(res.choices[0].message.content)
    usage = {"prompt_tokens": getattr(res.usage, "prompt_tokens", 0) or 0,
             "completion_tokens": getattr(res.usage, "completion_tokens", 0) or 0}
    return Answer.model_validate_json(text).model_dump(), usage


_NUM = re.compile(r"\d[\d,.]*\d|\d")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text or "")}


def validate(answer: dict, sources: list[Doc]) -> tuple[list[dict], list[dict]]:
    """Keep the sentences that cite given sources and whose figures appear in them; report the rest."""
    kept, dropped = [], []
    for s in answer.get("sentences") or []:
        text = (s.get("text") or "").strip()
        cites = sorted({n for n in s.get("sources") or [] if isinstance(n, int) and 1 <= n <= len(sources)})
        if not text:
            continue
        if not cites:
            dropped.append({"text": text, "why": "cites no source it was given"})
            continue
        evidence = " ".join(f"{sources[n - 1].text} {sources[n - 1].date} {sources[n - 1].title} {_hhmm(sources[n - 1].t)}"
                            for n in cites)
        stray = {n for n in _numbers(text) - _numbers(evidence) if len(n) > 1}   # "three"/"3" is not worth a fight
        if stray:
            dropped.append({"text": text, "why": f"figures not in its sources: {', '.join(sorted(stray))}"})
            continue
        kept.append({"text": text, "cites": cites})
    return kept, dropped


async def ask(memory, question: str, scope: Scope, llm: LlmFn | None = None) -> dict:
    started = time.monotonic()
    question = (question or "").strip()[:500]
    sources = await retrieve(memory, question, scope) if question else []
    out = {"question": question, "scope": scope.__dict__, "model": MODEL, "sources": [], "sentences": [],
           "abstained": True, "reason": "", "dropped": [], "usage": {}, "cost_usd": 0.0}
    if not sources:
        out["reason"] = "Marx has nothing on this in the sittings it has followed" + (" within this scope." if scope.kind != "all" else ".")
        return out
    user = "Sources:\n\n" + "\n\n".join(source_block(i + 1, d) for i, d in enumerate(sources)) + f"\n\nQuestion: {question}"
    answer, usage = await (llm or mistral_answer)(SYSTEM, user)
    kept, dropped = validate(answer, sources)
    used = sorted({n for s in kept for n in s["cites"]})
    out.update({
        "sentences": kept, "dropped": dropped, "usage": usage,
        "abstained": not kept,
        "reason": (answer.get("reason") or "").strip() if not kept else "",
        "cost_usd": round(usage.get("prompt_tokens", 0) * PRICE_IN / 1e6 + usage.get("completion_tokens", 0) * PRICE_OUT / 1e6, 5),
        "seconds": round(time.monotonic() - started, 2),
        "sources": [{"n": i + 1, "cited": i + 1 in used, **_source(d)} for i, d in enumerate(sources)],
    })
    if out["abstained"] and not out["reason"]:
        out["reason"] = "The sources found do not answer this question."
    return out


def _source(d: Doc) -> dict:
    return {"doc_id": d.doc_id, "session": d.session, "title": d.title, "date": d.date, "t": d.t, "kind": d.kind,
            "speaker": d.speaker, "speaker_key": d.speaker_key, "party": d.party, "verdict": d.verdict,
            "quality": d.quality, "quote": d.quote or "", "text": d.text[:400], "link": moment_link(d.session, d.t)}


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False, indent=2)
