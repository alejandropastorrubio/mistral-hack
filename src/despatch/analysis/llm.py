"""Llamada a Mistral con structured output.

Dos backends, mismo resultado (`TurnAnalysis`):
- "chat":   client.chat.complete_async con response_format = esquema JSON del modelo
            Pydantic. Directo y rápido.
- "agents": Agents SDK de Mistral (`mistralai.agents.Agent`), el que pide el README
            para el bonus de agentes.

Modelo por defecto: mistral-medium-latest. Medido con el tramo de welfare (18/11):
  - mistral-medium-latest  ~3-6 s/intervención, la que mejor trocea y contextualiza
  - mistral-small-latest   ~1-4 s, se deja ideas (p. ej. las 25.000 prácticas)
  - ministral-8b / 14b     7-10 s y se inventa datos en el contexto ("Sir Stephen Milburn")
  - mistral-large-4        ~100 s: es de razonamiento ("piensa" antes, ThinkChunk);
                           solo admite reasoning_effort low|medium|high
"""

from __future__ import annotations

import asyncio
import os
from typing import TypeVar

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel

from .models import TurnAnalysis

DEFAULT_MODEL = "mistral-medium-latest"  # alternativa más rápida: mistral-small-latest
DEFAULT_REASONING: str | None = None    # solo si el modelo razona: low | medium | high

_client = None


def _chat_client():
    global _client
    if _client is None:
        from mistralai.client import Mistral

        key = os.environ.get("MISTRAL_API_KEY")
        if not key:
            raise RuntimeError("Falta MISTRAL_API_KEY (ponla en .env)")
        _client = Mistral(api_key=key, timeout_ms=180_000)
    return _client


def _text_of(content) -> str:
    """El contenido puede ser str o una lista de chunks (ThinkChunk + TextChunk)."""
    if isinstance(content, str):
        return content
    parts = []
    for chunk in content or []:
        if type(chunk).__name__ == "ThinkChunk":
            continue  # el razonamiento no es la respuesta
        text = getattr(chunk, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


M = TypeVar("M", bound=BaseModel)


async def _chat_structured(system: str, user: str, schema: type[M], model: str, reasoning: str | None,
                           temperature: float = 0.2, max_tokens: int = 6000) -> M:
    kwargs = {"reasoning_effort": reasoning} if reasoning else {}
    res = await _chat_client().chat.complete_async(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        response_format=response_format_from_pydantic_model(schema),
        temperature=temperature,
        max_tokens=max_tokens,
        **kwargs,
    )
    choice = res.choices[0]
    text = _text_of(choice.message.content)
    if not text.strip():
        raise ValueError(f"Mistral no devolvió respuesta (finish_reason={choice.finish_reason})")
    return schema.model_validate_json(text)


async def _extract_chat(system: str, user: str, model: str, reasoning: str | None) -> TurnAnalysis:
    return await _chat_structured(system, user, TurnAnalysis, model, reasoning)


REASONING_MODELS = ("mistral-large", "magistral")


def token_budget(model: str, max_tokens: int) -> int:
    """Los modelos que razonan antes de contestar (mistral-large-latest, magistral) gastan miles de
    tokens pensando: con el presupuesto de un modelo normal se cortan (finish_reason=length)."""
    return max(max_tokens, 20000) if model.startswith(REASONING_MODELS) else max_tokens


async def structured(system: str, user: str, schema: type[M], model: str = DEFAULT_MODEL,
                     reasoning: str | None = DEFAULT_REASONING, temperature: float = 0.1,
                     max_tokens: int = 4000, retries: int = 2) -> M:
    """Una llamada con structured output a cualquier esquema Pydantic (qa, compromisos, capítulos)."""
    max_tokens = token_budget(model, max_tokens)
    for attempt in range(retries + 1):
        try:
            return await _chat_structured(system, user, schema, model, reasoning, temperature, max_tokens)
        except Exception:
            if attempt == retries:
                raise
            await asyncio.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


async def _extract_agents(system: str, user: str, model: str, reasoning: str | None) -> TurnAnalysis:
    from mistralai import agents

    agent = agents.Agent(
        model=model,
        name="despatch_extractor",
        instructions=system,
        temperature=0.2,
        reasoning_effort=reasoning,
        builtins=agents.Builtins(skills=False, subagents=False, programmatic_tool_calling=False),
    )
    res = await agent.run(user, output_type=TurnAnalysis)
    out = getattr(res, "output", None)
    if not isinstance(out, TurnAnalysis):
        raise ValueError(f"El agente no terminó bien: {type(res).__name__}")
    return out


async def extract(system: str, user: str, model: str = DEFAULT_MODEL, backend: str = "chat",
                  reasoning: str | None = DEFAULT_REASONING, retries: int = 2) -> TurnAnalysis:
    fn = _extract_agents if backend == "agents" else _extract_chat
    for attempt in range(retries + 1):
        try:
            return await fn(system, user, model, reasoning)
        except Exception:
            if attempt == retries:
                raise
            await asyncio.sleep(2 * (attempt + 1))  # rate limit / fallo puntual
    raise AssertionError("unreachable")
