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
import re
from difflib import SequenceMatcher

from .briefing import briefing_for
from .llm import DEFAULT_MODEL, DEFAULT_REASONING, extract
from .models import Claim, ClaimRetract, Event
from .postprocess import estimate_t_audio, locate_quote, neutral_argument, slugify
from .prompt import SYSTEM_PROMPT, build_user_prompt

MIN_WORDS = 8  # por debajo (y sin cifras) es protocolo: "Prime Minister.", "Order."

# Red de seguridad por si el modelo no hace caso al prompt
RITUAL_TOPICS = ("ritual", "tribute", "condolence", "thanks", "greeting", "procedure")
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


def is_ritual_topic(topic: str, topic_id: str) -> bool:
    """Return True for parliamentary ceremony topics without false-matching words like 'distributed'."""
    primary = slugify(topic_id or topic)
    if primary.startswith(RITUAL_TOPICS):
        return True
    for raw in (topic, topic_id):
        if not raw:
            continue
        slug = slugify(raw)
        if slug in CEREMONIAL_TOPICS or _CEREMONIAL_WORD.search(slug):
            return True
    return False
CONTEXT_STOPLIST = {
    "welfare", "dispatchbox", "mrspeaker", "speaker", "primeminister", "thehouse", "house",
    "nhs", "honourablemember", "righthonourablelady", "righthonourablegentleman", "parliament",
}


def _term_key(term: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", term.lower())
    return key.removeprefix("the").removesuffix("s")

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


_SPEAKER_RE = re.compile(r"\b(deputy\s+)?speaker\b", re.IGNORECASE)

# Si llega otra pasada del mismo turno (pass:2) con un texto casi igual, no se re-analiza
REANALYSE_BELOW = 0.9


def _is_speaker(turn: dict) -> bool:
    """La presidencia: Mr/Madam Speaker y los Deputy Speakers."""
    name = (turn.get("speaker") or "").strip()
    return turn.get("party") == "Speaker" or (
        bool(_SPEAKER_RE.search(name)) and not name.lower().startswith("unknown")
    )


def should_analyse(turn: dict) -> bool:
    """Filtro barato antes de gastar una llamada al LLM."""
    if _is_speaker(turn):
        return False
    text = turn.get("text") or ""
    return len(text.split()) >= MIN_WORDS or bool(re.search(r"\d", text))


class TurnAnalyzer:
    def __init__(self, session: str, model: str = DEFAULT_MODEL, backend: str = "chat",
                 lang: str = "English", briefing: str | None = None,
                 reasoning: str | None = DEFAULT_REASONING):
        self.session = session
        self.model = model
        self.backend = backend
        self.reasoning = reasoning
        self.system = SYSTEM_PROMPT.format(lang=lang)
        self.briefing = briefing if briefing is not None else briefing_for(session)
        self.topics: dict[str, str] = dict(SEED_TOPICS)
        self._turns: list[dict] = []          # todos los turnos vistos, en orden
        self._index: dict[str, int] = {}
        self._analysed: dict[str, tuple[str, list[Claim]]] = {}  # turn_id -> (texto, claims) del último análisis
        self._published: dict[str, list[Claim]] = {}  # turn_id -> claims publicados ahora
        self._locks: dict[str, asyncio.Lock] = {}  # una pasada de cada turno a la vez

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
        result = await extract(self.system, user, model=self.model, backend=self.backend,
                               reasoning=self.reasoning)

        responds_to = previous["id"] if (previous and result.responds_to_previous) else None
        turn_num = turn["id"].removeprefix("t_")
        claims: list[Claim] = []
        seen_terms: set[str] = set(CONTEXT_STOPLIST)
        ideas = [i for i in result.claims if not is_ritual_topic(i.topic, i.topic_id)]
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
