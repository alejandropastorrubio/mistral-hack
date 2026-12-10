"""Bloque 2: turn -> lista de claims (con contexto), usando Mistral.

Uso desde código (p. ej. Bernardo con los fixtures):

    from despatch.analysis import analyse_turns
    claims = await analyse_turns(turns)          # list[Claim] (+ ClaimRetract si un turno se repite)

Uso en vivo (un turno cada vez, en orden):

    analyzer = TurnAnalyzer(session="2026-11-18-pmqs")
    analyzer.observe(turn)                        # en cuanto llega
    for event in await analyzer.analyse(turn):    # Claim y, si hace falta, ClaimRetract
        publish(event.model_dump())               # POST /events, en este orden
"""

from __future__ import annotations

import asyncio
import os
import re
import unicodedata
from difflib import SequenceMatcher

from despatch.text import parse_numbers, to_simplified, token_count

from .briefing import briefing_for
from .llm import DEFAULT_REASONING, extract, model_for_language
from .models import Claim, ClaimRetract, Event, ProjectedTurnAnalysis
from .postprocess import estimate_t_audio, locate_quote, neutral_argument, slugify
from .prompt import build_system_prompt, build_user_prompt, normalize_lang

MIN_WORDS = 8  # por debajo (y sin cifras) es protocolo: "Prime Minister.", "Order."

# Red de seguridad por si el modelo no hace caso al prompt (English lists stay unchanged)
RITUAL_TOPICS = ("ritual", "tribute", "condolence", "thanks", "greeting", "procedure")
RITUAL_TOPICS_BY_LANG: dict[str, tuple[str, ...]] = {
    "en": RITUAL_TOPICS,
    "es": RITUAL_TOPICS + (
        "saludo", "agradecimiento", "condolencia", "pesame", "homenaje",
        "procedimiento", "protocolo", "cortesia",
    ),
    "ru": RITUAL_TOPICS + (
        "ритуал", "приветствие", "благодарность", "соболезнование",
        "поздравление", "процедура", "регламент", "протокол", "ведение",
    ),
    "zh": RITUAL_TOPICS + (
        "礼节", "礼仪", "寒暄", "问候", "致谢", "感谢",
        "哀悼", "悼念", "祝贺", "程序", "议事程序", "开场白", "主持",
    ),
}

CEREMONIAL_TOPICS = frozenset({
    "engagements",
    "parliamentary-business",
    "points-of-order",
    "business-of-the-house",
    "presentation-of-bills",
    "congratulations",
    "courtesy",
})
_CEREMONIAL_WORD = re.compile(r"\b(tribute|condolence)", re.IGNORECASE)


CONTEXT_STOPLIST = {
    "welfare", "dispatchbox", "mrspeaker", "speaker", "primeminister", "thehouse", "house",
    "nhs", "honourablemember", "righthonourablelady", "righthonourablegentleman", "parliament",
}
CONTEXT_STOPLIST_BY_LANG: dict[str, set[str]] = {
    "en": CONTEXT_STOPLIST,
    "es": {
        "presidente", "senorpresidente", "senorapresidenta", "senoria", "susenoria",
        "senorias", "camara", "congreso", "parlamento", "gobierno", "moderador", "moderadora",
    },
    "ru": {
        "председательствующий", "уважаемыйпредседательствующий", "председатель",
        "уважаемыеколлеги", "коллеги", "депутат", "депутаты", "парламент", "палата",
        "правительство", "президент", "премьерминистр",
    },
    "zh": {
        "主席", "各位委员", "各位代表", "主持人", "本席", "院长", "部长",
        "政府", "国务院", "国会", "议会", "人民群众",
    },
}


def _term_key(term: str) -> str:
    norm = to_simplified(unicodedata.normalize("NFKC", term)).lower()
    key = "".join(ch for ch in norm if ch.isalnum())
    if key.isascii():
        key = key.removeprefix("the").removesuffix("s")
    return key


SEED_TOPICS: dict[str, str] = {
    "welfare": "Welfare",
    "economy": "Economy",
    "cost-of-living": "Cost of living",
    "nhs": "NHS & health",
    "housing": "Housing",
    "immigration": "Immigration",
    "defence": "Defence",
    "education": "Education",
    "energy": "Energy",
    "europe": "Europe",
    "crime-justice": "Crime & justice",
    "transport": "Transport",
}

SEED_TOPICS_BY_LANG: dict[str, dict[str, str]] = {
    "en": SEED_TOPICS,
    "es": {
        "welfare": "Bienestar social",
        "economy": "Economía",
        "cost-of-living": "Coste de la vida",
        "health": "Sanidad",
        "housing": "Vivienda",
        "immigration": "Inmigración",
        "defence": "Defensa",
        "education": "Educación",
        "energy": "Energía",
        "europe": "Europa",
        "crime-justice": "Justicia y seguridad",
        "transport": "Transporte",
    },
    "ru": {
        "welfare": "Социальная политика",
        "economy": "Экономика",
        "cost-of-living": "Стоимость жизни",
        "health": "Здравоохранение",
        "housing": "Жильё",
        "immigration": "Миграция",
        "defence": "Оборона",
        "education": "Образование",
        "energy": "Энергетика",
        "foreign-policy": "Внешняя политика",
        "crime-justice": "Право и безопасность",
        "transport": "Транспорт",
    },
    "zh": {
        "welfare": "社会保障",
        "economy": "经济",
        "cost-of-living": "民生与物价",
        "health": "医疗卫生",
        "housing": "住房",
        "immigration": "人口与移民",
        "defence": "国防",
        "education": "教育",
        "energy": "能源",
        "foreign-policy": "外交与国际关系",
        "crime-justice": "法治与安全",
        "transport": "交通",
    },
}

SEED_TOPICS_EN_LABELS: dict[str, str] = {
    **SEED_TOPICS,
    "health": "Health",
    "foreign-policy": "Foreign policy",
}


def seed_topics_for(lang: str | None = "en") -> dict[str, str]:
    return dict(SEED_TOPICS_BY_LANG.get(normalize_lang(lang), SEED_TOPICS))


def context_stoplist_for(lang: str | None = "en") -> set[str]:
    code = normalize_lang(lang)
    if code == "en":
        return set(CONTEXT_STOPLIST)
    extra = {_term_key(t) for t in CONTEXT_STOPLIST_BY_LANG.get(code, ())}
    return set(CONTEXT_STOPLIST) | {t for t in extra if t}


def is_ritual_topic(topic: str, topic_id: str, lang: str | None = "en") -> bool:
    code = normalize_lang(lang)
    slug = slugify(topic_id or topic)
    if slug.startswith(RITUAL_TOPICS):
        return True
    if code == "en":
        for raw in (topic, topic_id):
            if not raw:
                continue
            ceremonial_slug = slugify(raw)
            if ceremonial_slug in CEREMONIAL_TOPICS or _CEREMONIAL_WORD.search(ceremonial_slug):
                return True
        return False
    prefixes = RITUAL_TOPICS_BY_LANG.get(code, RITUAL_TOPICS)
    for raw in (topic_id, topic):
        if not raw:
            continue
        norm = to_simplified(unicodedata.normalize("NFKC", raw)).lower().strip()
        if norm.startswith(prefixes):
            return True
        if slugify(raw).startswith(prefixes):
            return True
    return False


def _session_language(session: str) -> str:
    try:
        from despatch.live.sessions import all_sessions
        cfg = all_sessions().get(session)
        if cfg is not None:
            return cfg.source_language
    except Exception:
        pass
    return "en"


_SPEAKER_RE = re.compile(r"\b(deputy\s+)?speaker\b", re.IGNORECASE)

# Si llega otra pasada del mismo turno (pass:2) con un texto casi igual, no se re-analiza
REANALYSE_BELOW = 0.9


def _is_speaker(turn: dict) -> bool:
    """La presidencia: Mr/Madam Speaker y los Deputy Speakers."""
    name = (turn.get("speaker") or "").strip()
    return turn.get("party") == "Speaker" or (
        bool(_SPEAKER_RE.search(name)) and not name.lower().startswith(("unknown", "unidentified"))
    )


def should_analyse(turn: dict) -> bool:
    """Filtro barato antes de gastar una llamada al LLM."""
    if _is_speaker(turn):
        return False
    text = turn.get("text") or ""
    return token_count(text) >= MIN_WORDS or bool(re.search(r"\d", text)) or bool(parse_numbers(text))


class TurnAnalyzer:
    def __init__(self, session: str, model: str | None = None, backend: str = "chat",
                 lang: str | None = None, briefing: str | None = None,
                 reasoning: str | None = DEFAULT_REASONING,
                 graph_projection: bool | None = None):
        self.session = session
        raw_lang = lang if lang is not None else _session_language(session)
        self.lang = normalize_lang(raw_lang)
        self.model = model if model is not None else model_for_language(self.lang)
        self.backend = backend
        self.reasoning = reasoning
        want_graph = (
            graph_projection
            if graph_projection is not None
            else os.getenv("DESPATCH_GRAPH", "0") == "1"
        )
        self.include_english_projection = bool(want_graph and self.lang != "en")
        self.system = build_system_prompt(
            raw_lang,
            include_english_projection=self.include_english_projection,
        )
        self.briefing = briefing if briefing is not None else briefing_for(session)
        self.topics: dict[str, str] = seed_topics_for(self.lang)
        self.topics_en: dict[str, str] = dict(SEED_TOPICS_EN_LABELS)
        self._turns: list[dict] = []          # todos los turnos vistos, en orden
        self._index: dict[str, int] = {}
        self._analysed: dict[str, tuple[str, list[Claim]]] = {}  # turn_id -> (texto, claims) del último análisis
        self._published: dict[str, list[Claim]] = {}  # turn_id -> claims publicados ahora
        self._locks: dict[str, asyncio.Lock] = {}  # una pasada de cada turno a la vez

    @classmethod
    def from_session(cls, cfg, **kwargs) -> "TurnAnalyzer":
        kwargs.setdefault("lang", cfg.source_language)
        kwargs.setdefault("briefing", cfg.briefing)
        analyzer = cls(session=cfg.id, **kwargs)
        if cfg.topics:
            analyzer.topics = dict(cfg.topics)
        return analyzer

    # -- estado de la sesión ------------------------------------------------
    def observe(self, turn: dict) -> None:
        """Registra el turno (un pass:2 reemplaza al pass:1 con el mismo id)."""
        if turn["id"] in self._index:
            self._turns[self._index[turn["id"]]] = turn
        else:
            self._index[turn["id"]] = len(self._turns)
            self._turns.append(turn)

    def remember(self, turn: dict, claims: list[dict | Claim]) -> None:
        """Registra un turno que ya se analizó en otra ejecución (p. ej. al volver al hub).

        Así, si llega otra pasada, se compara con lo ya publicado: no se duplica nada y
        los ids sobrantes se retiran. También recupera los temas de la sesión.
        """
        self.observe(turn)
        if not claims:
            return
        restored = [c if isinstance(c, Claim) else Claim.model_validate(c) for c in claims]
        self._analysed[turn["id"]] = (turn["text"], restored)
        self._published[turn["id"]] = restored
        for c in restored:
            self.topics.setdefault(c.topic_id, c.topic)
            if c.topic_en:
                self.topics_en.setdefault(c.topic_id, c.topic_en)

    def previous_other(self, turn: dict) -> dict | None:
        """Intervención anterior de OTRO orador (ignorando al Speaker)."""
        pos = self._index.get(turn["id"], len(self._turns))
        for prev in reversed(self._turns[:pos]):
            if _is_speaker(prev) or prev["speaker"] == turn["speaker"]:
                continue
            return prev
        return None

    # -- análisis -----------------------------------------------------------
    async def analyse(self, turn: dict) -> list[Event]:
        """Eventos que hay que publicar para este turno, en orden ([] si no hay nada nuevo).

        Pasadas: se analiza la primera versión que llega. Si después llega otra (pass:2):
        - texto casi igual y mismo orador: devuelve [] (lo publicado sigue valiendo);
        - texto casi igual y otro orador (p. ej. "Unknown (speaker_4)" ya identificado):
          republica los mismos claims con la atribución corregida, sin llamar al LLM;
        - texto distinto: re-analiza. Los claims salen con los MISMOS ids (reemplazan a
          los anteriores).
        En cualquier caso, al final va un `ClaimRetract` por cada id de antes que ya no
        sale (menos ideas, o el turno ya no tiene contenido, p. ej. era la presidencia).
        Dos pasadas del mismo turno no se analizan a la vez: la segunda espera.
        """
        self.observe(turn)
        tid = turn["id"]
        async with self._locks.setdefault(tid, asyncio.Lock()):
            analysed = self._analysed.get(tid)
            if analysed and SequenceMatcher(None, analysed[0], turn["text"]).ratio() >= REANALYSE_BELOW:
                # mismo texto: se reutiliza el análisis, con el orador de esta pasada
                who = {"speaker": turn["speaker"], "member_id": turn.get("member_id"),
                       "party": turn.get("party")}
                claims = [c.model_copy(update=who) for c in analysed[1]] if should_analyse(turn) else []
                if claims == self._published.get(tid, []):
                    return []  # nada ha cambiado
            elif should_analyse(turn):
                claims = await self._claims_for(turn)
                self._analysed[tid] = (turn["text"], claims)  # solo si la llamada fue bien
            else:
                claims = []
            return [*claims, *self._retractions(turn, claims)]

    def _retractions(self, turn: dict, claims: list[Claim]) -> list[ClaimRetract]:
        """Recuerda lo publicado y retira los ids de antes que ya no salen."""
        before = self._published.get(turn["id"], [])
        self._published[turn["id"]] = claims
        keep = {c.id for c in claims}
        session = turn.get("session", self.session)
        return [ClaimRetract(id=c.id, session=session, turn_id=turn["id"])
                for c in before if c.id not in keep]

    async def _claims_for(self, turn: dict) -> list[Claim]:
        """Una llamada al LLM -> claims del turno, ya limpios (ids c_<turno>_<n>)."""
        previous = self.previous_other(turn)
        user = build_user_prompt(turn, previous, self.topics, self.briefing)
        extra_kwargs = {"response_model": ProjectedTurnAnalysis} if self.include_english_projection else {}
        result = await extract(self.system, user, model=self.model, backend=self.backend,
                               reasoning=self.reasoning, **extra_kwargs)

        responds_to = previous["id"] if (previous and result.responds_to_previous) else None
        turn_num = turn["id"].removeprefix("t_")
        claims: list[Claim] = []
        seen_terms: set[str] = context_stoplist_for(self.lang)
        ideas = [i for i in result.claims if not is_ritual_topic(i.topic, i.topic_id, self.lang)]
        for k, idea in enumerate(ideas, start=1):
            context = []
            for note in idea.context:  # un término se explica una sola vez por intervención
                literal = locate_quote(turn["text"], note.term)
                if literal:  # el term siempre literal del turno, para poder subrayarlo
                    note = note.model_copy(update={"term": literal[0]})
                key = _term_key(note.term)
                if key and key not in seen_terms and not note.explanation.lower().startswith("see previous"):
                    seen_terms.add(key)
                    context.append(note)
            located = locate_quote(turn["text"], idea.quote)
            quote, offset = located if located else ("", 0)
            topic_id = slugify(idea.topic_id or idea.topic)
            self.topics.setdefault(topic_id, idea.topic.strip() or topic_id)
            argument_en = None
            topic_en = None
            if self.include_english_projection:
                raw_arg_en = getattr(idea, "argument_en", None)
                if isinstance(raw_arg_en, str) and raw_arg_en.strip():
                    argument_en = neutral_argument(raw_arg_en)
                raw_topic_en = getattr(idea, "topic_en", None)
                if isinstance(raw_topic_en, str) and raw_topic_en.strip():
                    topic_en = self.topics_en.setdefault(topic_id, raw_topic_en.strip())
                elif topic_id in self.topics_en:
                    topic_en = self.topics_en[topic_id]
            claims.append(Claim(
                id=f"c_{turn_num}_{k}",  # determinista: re-analizar el turno reemplaza sus claims
                turn_id=turn["id"],
                session=turn.get("session", self.session),
                speaker=turn["speaker"],
                member_id=turn.get("member_id"),
                party=turn.get("party"),
                topic=self.topics[topic_id],
                topic_id=topic_id,
                argument=neutral_argument(idea.argument),
                quote=quote,
                stance=idea.stance,
                numbers=idea.numbers,
                checkable=idea.checkable,
                responds_to_turn=responds_to,
                t_audio=estimate_t_audio(turn, offset),
                context=context,
                argument_en=argument_en,
                topic_en=topic_en,
            ))
        return claims


async def analyse_turns(turns: list[dict], session: str | None = None, concurrency: int = 1,
                        on_claims=None, history: list[dict] | None = None, **kwargs) -> list[Event]:
    """Analiza una lista de turnos (p. ej. un fixture) y devuelve TODOS los eventos, en orden.

    Son claims, más un ClaimRetract si un mismo turno llega dos veces y la segunda tiene
    menos ideas. history: turnos anteriores que se registran (para responds_to_turn) pero
    no se analizan. on_claims(turn, events, seconds) se llama al terminar cada turno.
    """
    if not turns:
        return []
    analyzer = TurnAnalyzer(session=session or turns[0].get("session", ""), **kwargs)
    for t in (history or []) + turns:
        analyzer.observe(t)  # todo el historial disponible antes de analizar en paralelo
    sem = asyncio.Semaphore(max(1, concurrency))
    loop = asyncio.get_running_loop()

    async def one(turn: dict) -> list[Event]:
        async with sem:
            t0 = loop.time()
            claims = await analyzer.analyse(turn)
            if on_claims:
                on_claims(turn, claims, loop.time() - t0)
            return claims

    results = await asyncio.gather(*(one(t) for t in turns))
    return [c for claims in results for c in claims]
