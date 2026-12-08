"""Hub-subscribing translation service with restart backfill, prewarmed English, and numeric verifier.

Model defaults (env-overridable):
- Primary:  `mistral-small-2603`  (`DESPATCH_TRANSLATE_MODEL`)
- Fallback: `mistral-medium-2604` (`DESPATCH_TRANSLATE_FALLBACK_MODEL`)

Never republishes `claim` events; always emits `{type: "translation", ...}` pinned to exact
`(revision, source_hash)`. Never translates verbatim quote fields in place; only emits
`*_en` companion fields labelled as translations.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
import os
import re
from typing import Any

import httpx
from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

from despatch.factcheck.messages import fixed_check_translation
from despatch.live.sessions import SessionConfig, all_sessions
from despatch.text import NumericVerification, verify_numbers

from .glossary import SessionGlossary, build_glossary
from .schema import (
    CONTENT_TYPES,
    TRANSLATABLE_TYPES,
    compute_source_hash,
    content_id,
    has_translatable_content,
    normalize_lang,
    numeric_field_pairs,
    translated_text_pairs,
    translation_matches,
    turn_stamp,
)

logger = logging.getLogger("despatch.translate")

DEFAULT_TRANSLATE_MODEL = "mistral-small-2603"
DEFAULT_FALLBACK_MODEL = "mistral-medium-2604"

LANG_NAMES = {
    "en": "English",
    "es": "Spanish",
    "ru": "Russian",
    "zh": "Simplified Chinese",
}

SUBSCRIBE_TYPES = "claim,check,topic,points,point,insight,briefing,turn,session.reset,claim.retract"
_NATIVE_SCRIPT_RE = re.compile(r"[\u0400-\u052f\u3400-\u9fff\U00020000-\U0002ebef]")


def get_primary_model() -> str:
    return os.getenv("DESPATCH_TRANSLATE_MODEL", DEFAULT_TRANSLATE_MODEL)


def get_fallback_model() -> str:
    return os.getenv("DESPATCH_TRANSLATE_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL)


# ------------------------------------------------------------------------------------ structured output schemas


class ContextItemTranslation(BaseModel):
    term: str = Field(description="Original term verbatim; preserve this key exactly")
    explanation: str = Field(description="Accurate neutral translation of the explanation")


class ClaimTranslationOut(BaseModel):
    argument: str = Field(
        description="Neutral translation preserving every figure, unit, negation, and attribution verb"
    )
    topic: str = Field(description="Short translated topic label")
    quote_en: str = Field(description="Translate quote; empty only if the original is empty")
    context: list[ContextItemTranslation] = Field(default_factory=list)


class SourceQuoteTranslation(BaseModel):
    url: str = Field(description="Exact source URL verbatim; do not modify")
    quote_en: str = Field(description="Translation of the original evidence quote")


class CheckTranslationOut(BaseModel):
    summary: str
    conclusion: str
    source_quotes: list[SourceQuoteTranslation]


class TopicSideTranslation(BaseModel):
    speaker: str = Field(description="Original speaker name verbatim; preserve this key exactly")
    says: str = Field(description="Translation of what this speaker argues on the topic")


class TopicTranslationOut(BaseModel):
    label: str
    title: str
    what_it_is: str
    the_argument: str
    where_it_stands: str
    sides: list[TopicSideTranslation]


class PointItemTranslation(BaseModel):
    id: str = Field(description="Exact claim id verbatim; preserve this key exactly")
    point: str = Field(description="Accurate neutral translation of the point")


class PointsTranslationOut(BaseModel):
    points: list[PointItemTranslation] = Field(default_factory=list)


class SinglePointTranslationOut(BaseModel):
    point: str = Field(description="Accurate neutral translation of the point")


class SingleTurnTranslationOut(BaseModel):
    text: str = Field(description="Complete, faithful translation of the spoken turn")


class TurnBatchTranslationItem(BaseModel):
    id: str = Field(description="Exact turn id verbatim; preserve this key exactly")
    text: str = Field(description="Complete, faithful translation of this turn")


class TurnBatchTranslationOut(BaseModel):
    turns: list[TurnBatchTranslationItem] = Field(default_factory=list)


class InsightTranslationOut(BaseModel):
    headline: str
    now: str
    answer_note: str
    position_reason: str
    position_quote_en: str = Field(description="Translate position_quote; empty only if the original is empty")


class BriefingMomentTranslation(BaseModel):
    index: int
    what: str


class BriefingSideTranslation(BaseModel):
    index: int
    side: str
    case: str
    strongest: str
    weakest: str


class BriefingUnansweredTranslation(BaseModel):
    index: int
    question: str


class BriefingFlaggedTranslation(BaseModel):
    index: int
    claim: str
    why: str


class BriefingCommitmentTranslation(BaseModel):
    index: int
    commitment: str


class BriefingQuoteTranslation(BaseModel):
    index: int
    quote_en: str = Field("", description="Companion translation of the verbatim quote")


class BriefingTranslationOut(BaseModel):
    headline: str
    summary: str
    key_moments: list[BriefingMomentTranslation] = Field(default_factory=list)
    sides: list[BriefingSideTranslation] = Field(default_factory=list)
    unanswered: list[BriefingUnansweredTranslation] = Field(default_factory=list)
    flagged: list[BriefingFlaggedTranslation] = Field(default_factory=list)
    commitments: list[BriefingCommitmentTranslation] = Field(default_factory=list)
    quotes: list[BriefingQuoteTranslation] = Field(default_factory=list)
    watch_next: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------------------ prompts & normalization


def _number_hints(source_lang: str) -> str:
    if source_lang == "zh":
        return (
            "\n1万 = 10,000; 1亿 = 100 million; 6万亿元 = 6 trillion yuan. "
            "Preserve 不是…而是, 不得超过, 不得突破 and 不低于."
        )
    if source_lang == "ru":
        return (
            "\nтыс. = thousand; млн = million; млрд = billion; трлн = trillion; 9,52% = 9.52%. "
            "Preserve не…а and не должен превышать."
        )
    return ""


def _turn_system_prompt(
    source_lang: str, target_lang: str, glossary: SessionGlossary, payload: dict, *, batch: bool = False
) -> str:
    """Prompt for verbatim transcript turns: faithful, complete, never summarized."""
    src_name = LANG_NAMES.get(normalize_lang(source_lang), source_lang)
    dst_name = LANG_NAMES.get(normalize_lang(target_lang), target_lang)
    base = (
        f"Translate spoken remarks from a parliamentary sitting or press conference from {src_name} to {dst_name}. "
        "Return JSON in the output schema.\n"
        "This is a verbatim transcript: translate faithfully and completely, sentence by sentence. Never summarize, "
        "shorten, merge, explain or omit sentences, including repetitions and interruptions. Preserve every figure, "
        "unit, date, negation, speaker reference and form of address, and keep the speaker's tone, register and "
        "person (first-person speech stays first person). Transliterate unfamiliar names without guessing an identity. "
        "Do not add notes or commentary."
    )
    if batch:
        base += (
            " Translate each turn independently. Copy each id verbatim and return exactly one item per input turn, "
            "in the same order."
        )
    base += _number_hints(normalize_lang(source_lang))
    gloss_text = glossary.format_for_prompt(target_lang, text=json.dumps(payload, ensure_ascii=False))
    if gloss_text:
        base += "\n\nSESSION GLOSSARY (apply consistently):\n" + gloss_text
    return base


def _system_prompt(source_lang: str, target_lang: str, glossary: SessionGlossary, payload: dict) -> str:
    src_name = LANG_NAMES.get(normalize_lang(source_lang), source_lang)
    dst_name = LANG_NAMES.get(normalize_lang(target_lang), target_lang)
    base = (
        f"Translate this parliamentary card from {src_name} to {dst_name}. Return JSON in the output schema.\n"
        "Translate each nonempty text field in full, including repeated information. Preserve every figure, unit, "
        "attribution and negation in its own field. Preserve both halves of contrasts and mandatory caps. "
        "Keep the neutral tone and preserve who is named. Transliterate unfamiliar names without guessing an identity. "
        "Use the destination language even for titles, labels and units. "
        "Copy id, term, url, speaker and index verbatim. "
        "Put the translation of each quote (including position_quote) in the corresponding _en field. "
        "Return empty strings and lists for empty input fields."
    )
    if source_lang == "zh":
        base += (
            "\n1万 = 10,000; 1亿 = 100 million; 6万亿元 = 6 trillion yuan. "
            "Preserve 不是…而是, 不得超过, 不得突破 and 不低于."
        )
    elif source_lang == "ru":
        base += (
            "\nтыс. = thousand; млн = million; млрд = billion; трлн = trillion; 9,52% = 9.52%. "
            "Preserve не…а and не должен превышать."
        )
    gloss_text = glossary.format_for_prompt(target_lang, text=json.dumps(payload, ensure_ascii=False))
    if gloss_text:
        base += "\n\nSESSION GLOSSARY (apply consistently):\n" + gloss_text
    return base


def _build_request(event: dict, target_lang: str) -> tuple[type[BaseModel], dict] | None:
    """Build `(response_schema, user_payload)` for a content event, or None if untranslatable."""
    kind = event.get("type")
    if kind == "claim":
        payload: dict[str, Any] = {
            "type": "claim",
            "argument": event.get("argument") or "",
            "topic": event.get("topic") or "",
            "quote": event.get("quote") or "",
            "context": [
                {"term": c.get("term") or "", "explanation": c.get("explanation") or ""}
                for c in (event.get("context") or [])
                if isinstance(c, dict)
            ],
        }
        return ClaimTranslationOut, payload

    if kind == "check":
        payload = {
            "type": "check",
            "summary": event.get("summary") or "",
            "conclusion": event.get("conclusion") or "",
            "source_quotes": [
                {"url": s.get("url") or "", "quote": s.get("quote") or ""}
                for s in (event.get("sources") or [])
                if isinstance(s, dict) and s.get("quote")
            ],
        }
        return CheckTranslationOut, payload

    if kind == "topic":
        payload = {
            "type": "topic",
            "label": event.get("label") or "",
            "title": event.get("title") or "",
            "what_it_is": event.get("what_it_is") or "",
            "the_argument": event.get("the_argument") or "",
            "where_it_stands": event.get("where_it_stands") or "",
            "sides": [
                {"speaker": s.get("speaker") or "", "says": s.get("says") or ""}
                for s in (event.get("sides") or [])
                if isinstance(s, dict)
            ],
        }
        return TopicTranslationOut, payload

    if kind == "points":
        pts = event.get("points") or {}
        items = [
            {"id": str(cid), "point": str(entry.get("point") or "")}
            for cid, entry in sorted(pts.items())
            if isinstance(entry, dict) and entry.get("point")
        ]
        if not items:
            return None
        return PointsTranslationOut, {"type": "points", "points": items}

    if kind == "point":
        text = str(event.get("point") or "")
        if not text.strip():
            return None
        return SinglePointTranslationOut, {"type": "point", "point": text}

    if kind == "turn":
        text = str(event.get("text") or "")
        if not text.strip():
            return None
        return SingleTurnTranslationOut, {"type": "turn", "text": text}

    if kind == "insight":
        payload = {
            "type": "insight",
            "headline": event.get("headline") or "",
            "now": event.get("now") or "",
            "answer_note": event.get("answer_note") or "",
            "position_reason": event.get("position_reason") or "",
            "position_quote": event.get("position_quote") or "",
        }
        return InsightTranslationOut, payload

    if kind == "briefing":
        payload = {
            "type": "briefing",
            "headline": event.get("headline") or "",
            "summary": event.get("summary") or "",
            "key_moments": [
                {"index": i, "what": m.get("what") or ""}
                for i, m in enumerate(event.get("key_moments") or [])
                if isinstance(m, dict)
            ],
            "sides": [
                {
                    "index": i,
                    "side": s.get("side") or "",
                    "case": s.get("case") or "",
                    "strongest": s.get("strongest") or "",
                    "weakest": s.get("weakest") or "",
                }
                for i, s in enumerate(event.get("sides") or [])
                if isinstance(s, dict)
            ],
            "unanswered": [
                {"index": i, "question": u.get("question") or ""}
                for i, u in enumerate(event.get("unanswered") or [])
                if isinstance(u, dict)
            ],
            "flagged": [
                {"index": i, "claim": f.get("claim") or "", "why": f.get("why") or ""}
                for i, f in enumerate(event.get("flagged") or [])
                if isinstance(f, dict)
            ],
            "commitments": [
                {"index": i, "commitment": c.get("commitment") or ""}
                for i, c in enumerate(event.get("commitments") or [])
                if isinstance(c, dict)
            ],
            "quotes": [
                {"index": i, "quote": q.get("quote") or ""}
                for i, q in enumerate(event.get("quotes") or [])
                if isinstance(q, dict)
            ],
            "watch_next": [str(w) for w in (event.get("watch_next") or [])],
        }
        return BriefingTranslationOut, payload

    return None


def _normalize_output(event: dict, parsed: BaseModel, target_lang: str) -> dict:
    """Convert a structured Pydantic output into the canonical `translation.fields` dict.

    Guarantees:
    - Keys (term, url, speaker, claim_id, index) match the source event.
    - Verbatim quote fields (`quote`, `position_quote`) are NEVER emitted; only companion
      `quote_<lang>` / `position_quote_<lang>` labelled as translations.
    - Status codes (`status`, `verdict`, `kind`, `stance`) are NEVER emitted.
    """
    kind = event.get("type")
    lang = normalize_lang(target_lang)
    q_key = f"quote_{lang}"
    pq_key = f"position_quote_{lang}"

    if kind == "claim":
        assert isinstance(parsed, ClaimTranslationOut)
        fields: dict[str, Any] = {
            "argument": parsed.argument.strip(),
            "topic": parsed.topic.strip(),
        }
        if event.get("quote") and parsed.quote_en.strip():
            fields[q_key] = parsed.quote_en.strip()
            fields[f"{q_key}_is_translation"] = True
        src_ctx = [c for c in (event.get("context") or []) if isinstance(c, dict)]
        if src_ctx:
            by_term = {c.term: c.explanation.strip() for c in parsed.context}
            out_ctx = []
            for i, c in enumerate(src_ctx):
                term = str(c.get("term") or "")
                expl = by_term.get(term)
                if expl is None and i < len(parsed.context):
                    expl = parsed.context[i].explanation.strip()
                out_ctx.append({"term": term, "explanation": expl or ""})
            fields["context"] = out_ctx
        return fields

    if kind == "check":
        assert isinstance(parsed, CheckTranslationOut)
        fields = {}
        if event.get("summary") or parsed.summary.strip():
            fields["summary"] = parsed.summary.strip()
        if event.get("conclusion") or parsed.conclusion.strip():
            fields["conclusion"] = parsed.conclusion.strip()
        src_sources = [s for s in (event.get("sources") or []) if isinstance(s, dict) and s.get("quote")]
        if src_sources:
            by_url = {s.url: s.quote_en.strip() for s in parsed.source_quotes}
            out_sources = []
            for s in src_sources:
                url = str(s.get("url") or "")
                q_tx = by_url.get(url)
                if q_tx:
                    out_sources.append({"url": url, q_key: q_tx, "quote_is_translation": True})
            if out_sources:
                fields["sources"] = out_sources
        return fields

    if kind == "topic":
        assert isinstance(parsed, TopicTranslationOut)
        fields = {
            k: getattr(parsed, k).strip()
            for k in ("label", "title", "what_it_is", "the_argument", "where_it_stands")
            if event.get(k) or getattr(parsed, k).strip()
        }
        src_sides = [s for s in (event.get("sides") or []) if isinstance(s, dict)]
        if src_sides:
            by_sp = {s.speaker: s.says.strip() for s in parsed.sides}
            out_sides = []
            for i, s in enumerate(src_sides):
                sp = str(s.get("speaker") or "")
                says = by_sp.get(sp)
                if says is None and i < len(parsed.sides):
                    says = parsed.sides[i].says.strip()
                out_sides.append({"speaker": sp, "says": says or ""})
            fields["sides"] = out_sides
        return fields

    if kind == "points":
        assert isinstance(parsed, PointsTranslationOut)
        src_pts = event.get("points") or {}
        by_id = {p.id: p.point.strip() for p in parsed.points}
        out_pts = {}
        for cid in sorted(src_pts):
            if cid in by_id:
                out_pts[cid] = {"point": by_id[cid]}
        return {"points": out_pts}

    if kind == "point":
        assert isinstance(parsed, SinglePointTranslationOut)
        return {"point": parsed.point.strip()}

    if kind == "turn":
        assert isinstance(parsed, SingleTurnTranslationOut)
        return {"text": parsed.text.strip()}

    if kind == "insight":
        assert isinstance(parsed, InsightTranslationOut)
        fields = {}
        for k in ("headline", "now", "answer_note", "position_reason"):
            val = getattr(parsed, k).strip()
            if event.get(k) or val:
                fields[k] = val
        if event.get("position_quote") and parsed.position_quote_en.strip():
            fields[pq_key] = parsed.position_quote_en.strip()
            fields[f"{pq_key}_is_translation"] = True
        return fields

    if kind == "briefing":
        assert isinstance(parsed, BriefingTranslationOut)
        moments_by_i = {m.index: m.what.strip() for m in parsed.key_moments}
        sides_by_i = {s.index: s for s in parsed.sides}
        unans_by_i = {u.index: u.question.strip() for u in parsed.unanswered}
        flagged_by_i = {f.index: f for f in parsed.flagged}
        comm_by_i = {c.index: c.commitment.strip() for c in parsed.commitments}
        quotes_by_i = {q.index: q.quote_en.strip() for q in parsed.quotes}

        fields = {
            "headline": parsed.headline.strip(),
            "summary": parsed.summary.strip(),
            "key_moments": [
                {"what": moments_by_i.get(i, "")}
                for i in range(len(event.get("key_moments") or []))
            ],
            "sides": [
                {
                    "side": sides_by_i[i].side.strip() if i in sides_by_i else "",
                    "case": sides_by_i[i].case.strip() if i in sides_by_i else "",
                    "strongest": sides_by_i[i].strongest.strip() if i in sides_by_i else "",
                    "weakest": sides_by_i[i].weakest.strip() if i in sides_by_i else "",
                }
                for i in range(len(event.get("sides") or []))
            ],
            "unanswered": [
                {"question": unans_by_i.get(i, "")}
                for i in range(len(event.get("unanswered") or []))
            ],
            "flagged": [
                {
                    "claim": flagged_by_i[i].claim.strip() if i in flagged_by_i else "",
                    "why": flagged_by_i[i].why.strip() if i in flagged_by_i else "",
                }
                for i in range(len(event.get("flagged") or []))
            ],
            "commitments": [
                {"commitment": comm_by_i.get(i, "")}
                for i in range(len(event.get("commitments") or []))
            ],
            "quotes": [
                {q_key: quotes_by_i.get(i, ""), "quote_is_translation": True}
                for i in range(len(event.get("quotes") or []))
            ],
            "watch_next": [w.strip() for w in parsed.watch_next],
        }
        return fields

    return {}


def verify_translation_numbers(
    event: dict,
    fields: dict,
    target_lang: str = "en",
) -> list[tuple[str, NumericVerification]]:
    """Run deterministic numeric verification on every translated text pair of `event`.

    Returns a list of `(field_path, NumericVerification)` failures (empty list means PASS).
    """
    failures: list[tuple[str, NumericVerification]] = []
    for path, src_text, tx_text in numeric_field_pairs(event, fields, target_lang):
        res = verify_numbers(src_text, tx_text)
        if not res.ok:
            failures.append((path, res))
    return failures


def _translation_problems(event: dict, candidate: dict, src_lang: str, target: str) -> list[str]:
    """Retry hints for a candidate translation: missing/untranslated fields and numeric mismatches."""
    missing = [path for path, src, dst in translated_text_pairs(event, candidate, target)
               if src.strip() and (not dst.strip() or (
                   target == "en" and src_lang in {"ru", "zh"}
                   and src.strip() == dst.strip() and _NATIVE_SCRIPT_RE.search(src)
               ))]
    numbers = verify_translation_numbers(event, candidate, target)
    problems = [f"{path}: provide the missing translation" for path in missing]
    problems.extend(
        f"{path}: preserve " + ", ".join(f"{n.raw} (value {n.value:g})" for n in result.missing)
        for path, result in numbers if result.missing
    )
    problems.extend(
        f"{path}: remove incorrect added amounts " + ", ".join(n.raw for n in result.unexpected)
        for path, result in numbers if result.unexpected
    )
    return problems


def _extract_content(response) -> str:
    content = response.choices[0].message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces = []
        for chunk in content:
            text = chunk.get("text") if isinstance(chunk, dict) else getattr(chunk, "text", None)
            if isinstance(text, str):
                pieces.append(text)
        return "".join(pieces)
    raise ValueError("Model returned empty content")


# ------------------------------------------------------------------------------------ TranslatorService


class TranslatorService:
    """Hub subscriber that translates content events with glossary, prewarmed English, and numeric verification."""

    def __init__(
        self,
        hub_url: str | None = None,
        *,
        mistral=None,
        sessions_fn: Callable[[], dict[str, SessionConfig]] = all_sessions,
        primary_model: str | None = None,
        fallback_model: str | None = None,
        concurrency: int = 8,
        prewarm_all: bool = False,
        explicit_glossaries: dict[str, dict[str, str]] | None = None,
        publish_fn: Callable[[dict], Any] | None = None,
    ):
        self.hub_url = (hub_url or os.getenv("DESPATCH_HUB", "http://127.0.0.1:8080/hub")).rstrip("/")
        self._mistral = mistral
        self._sessions_fn = sessions_fn
        self._primary_model = primary_model
        self._fallback_model = fallback_model
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self.prewarm_all = prewarm_all
        self._explicit_glossaries = dict(explicit_glossaries or {})
        self._publish_fn = publish_fn

        # Active viewer counts per (session, lang) for prewarmed English trigger
        self._viewers: dict[tuple[str, str], int] = {}
        # Side-by-side transcript viewers per (session, lang): the only trigger for live turn translation
        self._turn_viewers: dict[tuple[str, str], int] = {}
        # Deduplication & state tracking keyed by (session, target_type, id, revision, source_hash, lang)
        self.done: set[tuple[str, str, str, int, str, str]] = set()
        self.failed: set[tuple[str, str, str, int, str, str]] = set()
        self.inflight: dict[tuple[str, str, str, int, str, str], asyncio.Task] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._client: httpx.AsyncClient | None = None
        self._processed_seq = 0
        self._stream_progress = asyncio.Event()

    @property
    def primary_model(self) -> str:
        return self._primary_model or get_primary_model()

    @property
    def fallback_model(self) -> str:
        return self._fallback_model or get_fallback_model()

    def mistral(self):
        if self._mistral is None:
            from mistralai.client import Mistral
            api_key = os.getenv("MISTRAL_API_KEY")
            if not api_key:
                raise RuntimeError("MISTRAL_API_KEY is missing")
            self._mistral = Mistral(api_key=api_key, timeout_ms=90_000)
        return self._mistral

    def session_config(self, session_id: str) -> SessionConfig | None:
        return self._sessions_fn().get(session_id)

    def session_source_lang(self, session_id: str, event: dict | None = None) -> str:
        if event and event.get("source_lang"):
            return normalize_lang(event["source_lang"])
        cfg = self.session_config(session_id)
        return normalize_lang(cfg.source_language if cfg else "en")

    def glossary_for(self, session_id: str) -> SessionGlossary:
        cfg = self.session_config(session_id)
        return build_glossary(cfg, explicit_map=self._explicit_glossaries.get(session_id))

    # -- viewer presence / prewarmed English ---------------------------------------
    def viewer_count(self, session: str, lang: str) -> int:
        return self._viewers.get((session, normalize_lang(lang)), 0)

    def is_prewarmed(self, session: str, lang: str) -> bool:
        return self.prewarm_all or self.viewer_count(session, lang) > 0

    def active_target_langs(self, session: str, source_lang: str) -> list[str]:
        src = normalize_lang(source_lang)
        langs: list[str] = []
        if self.prewarm_all and src != "en":
            langs.append("en")
        for (sess, lang), count in list(self._viewers.items()):
            if sess == session and count > 0 and lang != src and lang not in langs:
                langs.append(lang)
        return langs

    def viewer_joined(self, session: str, lang: str, *, trigger_backfill: bool = True) -> int:
        target = normalize_lang(lang)
        key = (session, target)
        prev = self._viewers.get(key, 0)
        self._viewers[key] = prev + 1
        if prev == 0 and trigger_backfill and self._client is not None:
            src = self.session_source_lang(session)
            if target != src:
                self._spawn(self.backfill(self._client, session=session, langs=[target]))
        return self._viewers[key]

    def viewer_left(self, session: str, lang: str) -> int:
        target = normalize_lang(lang)
        key = (session, target)
        cur = max(0, self._viewers.get(key, 0) - 1)
        if cur == 0:
            self._viewers.pop(key, None)
        else:
            self._viewers[key] = cur
        return cur

    # -- side-by-side transcript viewers (live per-turn translation) ----------------
    def turn_viewer_joined(self, session: str, lang: str) -> int:
        key = (session, normalize_lang(lang))
        self._turn_viewers[key] = self._turn_viewers.get(key, 0) + 1
        return self._turn_viewers[key]

    def turn_viewer_left(self, session: str, lang: str) -> int:
        key = (session, normalize_lang(lang))
        cur = max(0, self._turn_viewers.get(key, 0) - 1)
        if cur == 0:
            self._turn_viewers.pop(key, None)
        else:
            self._turn_viewers[key] = cur
        return cur

    def active_turn_target_langs(self, session: str, source_lang: str) -> list[str]:
        src = normalize_lang(source_lang)
        return [lang for (sess, lang), count in list(self._turn_viewers.items())
                if sess == session and count > 0 and lang != src]

    def clear_session(self, session: str) -> None:
        for k in [k for k in self.done if k[0] == session]:
            self.done.discard(k)
        for k in [k for k in self.failed if k[0] == session]:
            self.failed.discard(k)
        for k in [k for k in self.inflight if k[0] == session]:
            task = self.inflight.pop(k, None)
            if task and not task.done():
                task.cancel()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    # -- single-event translation with numeric verifier + medium fallback ----------
    async def _call_model(
        self,
        model: str,
        schema: type[BaseModel],
        system: str,
        user_payload: dict,
        retry_hint: str | None = None,
        *,
        max_tokens: int = 2048,
    ) -> BaseModel:
        user_text = json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))
        if retry_hint:
            user_text += "\n\n" + retry_hint
        response = await self.mistral().chat.complete_async(
            model=model,
            temperature=0.0,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_text},
            ],
            response_format=response_format_from_pydantic_model(schema),
        )
        return schema.model_validate_json(_extract_content(response))

    async def translate_event(
        self,
        event: dict,
        target_lang: str,
        *,
        client: httpx.AsyncClient | None = None,
        publish: bool = True,
        retry_hint: str | None = None,
    ) -> dict | None:
        """Translate one content event to `target_lang`, verify numbers, retry on fallback, and optionally publish.

        Returns a translation event (including terminal failures), or `None` if skipped.
        `retry_hint` seeds the first attempt (e.g. a turn rejected from a batch).
        """
        kind = event.get("type")
        if kind not in TRANSLATABLE_TYPES:
            return None
        session = event.get("session")
        eid = content_id(event)
        if not session or not eid or not has_translatable_content(event):
            return None

        target = normalize_lang(target_lang)
        src_lang = self.session_source_lang(session, event)
        if src_lang == target:
            return None

        if kind == "turn":
            revision, source_hash, _ = turn_stamp(event, src_lang)
        else:
            revision = event.get("revision")
            source_hash = event.get("source_hash") or compute_source_hash(event)
            if not isinstance(revision, int):
                revision = 1

        tx_key = (session, kind, eid, revision, source_hash, target)
        if tx_key in self.failed:
            return None

        fields = None
        chosen_model = None
        if kind == "check" and not any(source.get("quote") for source in event.get("sources") or []
                                       if isinstance(source, dict)):
            fixed = {}
            for key in ("summary", "conclusion"):
                if event.get(key):
                    fixed[key] = fixed_check_translation(event[key], src_lang, target)
            if fixed and all(fixed.values()):
                fields = fixed

        if fields is None:
            req = _build_request(event, target)
            if req is None:
                return None
            schema, payload = req
            prompt = _turn_system_prompt if kind == "turn" else _system_prompt
            system = prompt(src_lang, target, self.glossary_for(session), payload)
            call_kwargs = {"max_tokens": 4096} if kind == "turn" else {}
            for chosen_model in (self.primary_model, self.fallback_model):
                try:
                    async with self._sem:
                        parsed = await self._call_model(
                            chosen_model, schema, system, payload, retry_hint, **call_kwargs
                        )
                    candidate = _normalize_output(event, parsed, target)
                    problems = _translation_problems(event, candidate, src_lang, target)
                    if not problems:
                        fields = candidate
                        break
                    retry_hint = "Fix these fields in your translation: " + "; ".join(problems)
                except Exception as exc:
                    retry_hint = "Return the complete JSON object with all required output fields."
                    problems = [type(exc).__name__]
                logger.warning("Translation rejected for %s/%s rev=%d with %s (%s)",
                               kind, eid, revision, chosen_model, "; ".join(problems))

        tx_event = {
            "type": "translation",
            "session": session,
            "target_type": kind,
            "id": eid,
            "revision": revision,
            "source_hash": source_hash,
            "lang": target,
            "model": chosen_model,
        }
        if fields is None:
            tx_event["status"] = "failed"
        else:
            tx_event["fields"] = fields

        if publish:
            await self._publish(tx_event, client)
            (self.failed if fields is None else self.done).add(tx_key)
        return tx_event

    async def _publish(self, tx_event: dict, client: httpx.AsyncClient | None = None) -> None:
        if self._publish_fn is not None:
            res = self._publish_fn(tx_event)
            if asyncio.iscoroutine(res):
                await res
            return
        http = client or self._client
        if http is not None:
            resp = await http.post(f"{self.hub_url}/events", json=tx_event, timeout=10)
            resp.raise_for_status()
            return
        async with httpx.AsyncClient() as tmp_client:
            resp = await tmp_client.post(f"{self.hub_url}/events", json=tx_event, timeout=10)
            resp.raise_for_status()

    def schedule(
        self,
        event: dict,
        target_lang: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> asyncio.Task | None:
        """Schedule translation of `event` if not already done, failed, or in-flight."""
        kind = event.get("type")
        session = event.get("session")
        eid = content_id(event)
        if kind not in TRANSLATABLE_TYPES or not session or not eid or not has_translatable_content(event):
            return None
        target = normalize_lang(target_lang)
        src_lang = self.session_source_lang(session, event)
        if src_lang == target:
            return None
        if kind == "turn":
            rev, shash, _ = turn_stamp(event, src_lang)
        else:
            rev = event.get("revision")
            shash = event.get("source_hash")
        if not isinstance(rev, int) or not shash:
            return None

        key = (session, kind, eid, rev, shash, target)
        if key in self.done or key in self.failed:
            return None
        existing = self.inflight.get(key)
        if existing and not existing.done():
            return existing

        async def _run():
            try:
                return await self.translate_event(event, target, client=client, publish=True)
            finally:
                if self.inflight.get(key) is task:
                    self.inflight.pop(key, None)

        task = asyncio.create_task(_run())
        self.inflight[key] = task
        return task

    # -- on-demand transcript translation (side-by-side view and export) -------------
    async def translate_turns(
        self,
        session: str,
        turns: list[dict],
        target_lang: str,
        *,
        existing_translations: dict | None = None,
        publish: bool = True,
        chunk_size: int = 8,
        max_chunk_chars: int = 3500,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Translate transcript turns into `target_lang` in chunked structured calls.

        Exact `(turn_id, revision, source_hash, lang)` matches in `existing_translations`
        (turn_id -> translation event) are reused at no cost. Each chunk is one primary-model
        call; a turn missing from the chunk output or failing validation is retried alone with
        the primary and fallback models, so valid turns in the chunk are never re-translated.
        Every result (including terminal failures) is published, pinning the cache.
        """
        target = normalize_lang(target_lang)
        default_src = self.session_source_lang(session)
        existing = existing_translations or {}
        out: dict[str, dict] = {}
        failed: list[str] = []
        cached = 0
        waiting: dict[str, asyncio.Task] = {}
        by_src: dict[str, list[dict]] = {}

        for turn in turns:
            tid = turn.get("id")
            text = str(turn.get("text") or "")
            if not tid or not text.strip():
                continue
            rev, shash, src = turn_stamp(turn, default_src)
            if src == target:
                continue
            view = {**turn, "type": "turn", "session": session, "revision": rev, "source_hash": shash,
                    "source_lang": src}
            key = (session, "turn", tid, rev, shash, target)
            prior = existing.get(tid)
            if translation_matches(view, prior, target):
                out[tid] = prior
                cached += 1
                if prior.get("status") == "failed":
                    failed.append(tid)
                    self.failed.add(key)
                else:
                    self.done.add(key)
                continue
            task = self.inflight.get(key)
            if task is not None and not task.done():
                waiting[tid] = task      # already being translated live: share that call
                continue
            by_src.setdefault(src, []).append(view)

        chunks: list[tuple[str, list[dict]]] = []
        for src, items in by_src.items():
            current: list[dict] = []
            chars = 0
            for item in items:
                size = len(item["text"])
                if current and (len(current) >= chunk_size or chars + size > max_chunk_chars):
                    chunks.append((src, current))
                    current, chars = [], 0
                current.append(item)
                chars += size
            if current:
                chunks.append((src, current))

        glossary = self.glossary_for(session) if chunks else None
        results: dict[str, dict | None] = {}

        async def one(view: dict, hint: str | None = None) -> None:
            results[view["id"]] = await self.translate_event(
                view, target, client=client, publish=publish, retry_hint=hint
            )

        async def run_chunk(src: str, items: list[dict]) -> None:
            payload = {"type": "transcript_turns", "turns": [{"id": v["id"], "text": v["text"]} for v in items]}
            system = _turn_system_prompt(src, target, glossary, payload, batch=True)
            model = self.primary_model
            try:
                async with self._sem:
                    parsed = await self._call_model(model, TurnBatchTranslationOut, system, payload, max_tokens=4096)
            except Exception as exc:
                logger.warning("Turn batch of %d failed with %s (%s); translating one by one",
                               len(items), model, type(exc).__name__)
                await asyncio.gather(*(one(v) for v in items))
                return
            by_id: dict[str, str] = {}
            for item in parsed.turns:
                by_id.setdefault(item.id, item.text.strip())
            retries = []
            for view in items:
                tid = view["id"]
                if tid not in by_id:
                    retries.append(one(view, "Translate the complete turn."))
                    continue
                candidate = {"text": by_id[tid]}
                problems = _translation_problems(view, candidate, src, target)
                if problems:
                    logger.warning("Turn %s rejected from batch (%s); retrying alone", tid, "; ".join(problems))
                    retries.append(one(view, "Fix these fields in your translation: " + "; ".join(problems)))
                    continue
                tx_event = {
                    "type": "translation", "session": session, "target_type": "turn", "id": tid,
                    "revision": view["revision"], "source_hash": view["source_hash"], "lang": target,
                    "model": model, "fields": candidate,
                }
                if publish:
                    await self._publish(tx_event, client)
                    self.done.add((session, "turn", tid, view["revision"], view["source_hash"], target))
                results[tid] = tx_event
            if retries:
                await asyncio.gather(*retries)

        await asyncio.gather(*(run_chunk(src, items) for src, items in chunks))
        for tid, task in waiting.items():
            try:
                results[tid] = await task
            except (asyncio.CancelledError, Exception):
                results[tid] = None

        translated = 0
        for tid, tx_event in results.items():
            if tx_event is None or tx_event.get("status") == "failed":
                failed.append(tid)
                if tx_event is not None:
                    out[tid] = tx_event
                continue
            out[tid] = tx_event
            translated += 1
        return {"translations": out, "translated": translated, "cached": cached, "failed": failed}

    async def drain(self, *, through_seq: int = 0) -> None:
        """Wait for the subscriber to consume a hub cursor and finish its queued work."""
        while self._processed_seq < through_seq:
            self._stream_progress.clear()
            await self._stream_progress.wait()
        while tasks := {*self.inflight.values(), *self._bg_tasks}:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- restart backfill ----------------------------------------------------------
    def _items_from_snapshot(self, snap: dict) -> list[dict]:
        items: list[dict] = []
        items.extend(snap.get("claims") or [])
        items.extend(snap.get("checks") or [])
        items.extend(snap.get("topics") or [])
        items.extend(snap.get("insights") or [])
        items.extend(snap.get("points") or [])
        if snap.get("briefing"):
            items.append(snap["briefing"])
        return items

    async def backfill(
        self,
        client: httpx.AsyncClient,
        *,
        session: str | None = None,
        langs: list[str] | None = None,
        wait: bool = True,
    ) -> int:
        """Read hub state and translate any content item missing a matching translation.

        Returns the hub `seq` observed in `/state`.
        """
        params = {"session": session} if session else None
        resp = await client.get(f"{self.hub_url}/state", params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        seq = int(data.get("seq", 0))

        if session is not None:
            snapshots = {session: data}
        else:
            snapshots = data.get("sessions") or {}

        tasks: list[asyncio.Task] = []
        for sess_id, snap in snapshots.items():
            src_lang = self.session_source_lang(sess_id)
            target_langs = (
                [normalize_lang(l) for l in langs] if langs is not None else self.active_target_langs(sess_id, src_lang)
            )
            target_langs = [l for l in dict.fromkeys(target_langs) if l != src_lang]
            if not target_langs:
                continue

            existing_tx = snap.get("translations") or {}
            for item in self._items_from_snapshot(snap):
                kind = item.get("type")
                eid = content_id(item)
                rev = item.get("revision")
                shash = item.get("source_hash")
                if not kind or not eid or not isinstance(rev, int) or not shash:
                    continue
                if not has_translatable_content(item):
                    continue
                item_src = self.session_source_lang(sess_id, item)
                for lang in target_langs:
                    if lang == item_src:
                        continue
                    tx = existing_tx.get(kind, {}).get(eid, {}).get(lang)
                    if translation_matches(item, tx, lang):
                        completed = self.failed if tx.get("status") == "failed" else self.done
                        completed.add((sess_id, kind, eid, rev, shash, lang))
                        continue
                    task = self.schedule(item, lang, client=client)
                    if task is not None:
                        tasks.append(task)

        if wait and tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return seq

    # -- hub event handler & SSE subscriber loop -----------------------------------
    def handle_event(self, event: dict, *, client: httpx.AsyncClient | None = None) -> list[asyncio.Task]:
        """Process one incoming hub event; returns any newly scheduled translation tasks."""
        kind = event.get("type")
        sess = event.get("session")
        if not sess:
            return []
        if kind == "session.reset":
            self.clear_session(sess)
            return []
        if kind == "claim.retract":
            cid = event.get("id")
            if cid:
                for k in [k for k in self.inflight if k[0] == sess and k[1] in ("claim", "check") and k[2] == cid]:
                    t = self.inflight.pop(k, None)
                    if t and not t.done():
                        t.cancel()
            return []
        if kind == "turn":
            src_lang = self.session_source_lang(sess, event)
            # Only side-by-side transcript viewers trigger live turn translation: no viewer, no cost.
            langs = self.active_turn_target_langs(sess, src_lang)
        elif kind in CONTENT_TYPES:
            src_lang = self.session_source_lang(sess, event)
            langs = self.active_target_langs(sess, src_lang)
        else:
            return []
        scheduled: list[asyncio.Task] = []
        for lang in langs:
            t = self.schedule(event, lang, client=client)
            if t is not None:
                scheduled.append(t)
        return scheduled

    async def run(self, client: httpx.AsyncClient | None = None) -> None:
        """Main hub-subscriber loop with startup backfill and automatic SSE reconnect."""
        own_client = client is None
        http = client or httpx.AsyncClient(headers={"User-Agent": "DespatchTranslator/0.1"})
        self._client = http
        last_seq: int | None = None
        try:
            # Wait for hub /state and run startup backfill (same startup resilience as HubClient).
            backoff = 1.0
            while last_seq is None:
                try:
                    last_seq = await self.backfill(http, wait=False)
                    self._processed_seq = last_seq
                    self._stream_progress.set()
                    logger.info("Translator backfilled hub %s at seq=%d", self.hub_url, last_seq)
                except (httpx.HTTPError, OSError, ValueError) as exc:
                    logger.warning(
                        "Waiting for hub at %s (%s); retry in %.1fs", self.hub_url, type(exc).__name__, backoff
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 15.0)

            # Subscribe to hub SSE stream (same pattern as factcheck/worker.py main()).
            while True:
                try:
                    params = {"types": SUBSCRIBE_TYPES} | ({"since": str(last_seq)} if last_seq is not None else {})
                    async with http.stream("GET", f"{self.hub_url}/stream", params=params, timeout=None) as response:
                        response.raise_for_status()
                        logger.info("Translator listening at %s (since=%s)", self.hub_url, last_seq)
                        event_seq = last_seq
                        async for line in response.aiter_lines():
                            if line.startswith("id:"):
                                raw = line[3:].strip()
                                if raw.isdigit():
                                    event_seq = int(raw)
                                continue
                            if not line.startswith("data:"):
                                continue
                            try:
                                ev = json.loads(line[5:].strip())
                                self.handle_event(ev, client=http)
                            except (ValueError, KeyError, TypeError):
                                logger.warning("Ignoring invalid hub event in translator")
                            last_seq = self._processed_seq = event_seq
                            self._stream_progress.set()
                except asyncio.CancelledError:
                    raise
                except (httpx.HTTPError, OSError) as exc:
                    logger.warning("Translator hub stream disconnected (%s); reconnecting", exc)
                    await asyncio.sleep(2.0)
        finally:
            for t in list(self.inflight.values()) + list(self._bg_tasks):
                if not t.done():
                    t.cancel()
            self._client = None
            if own_client:
                await http.aclose()
