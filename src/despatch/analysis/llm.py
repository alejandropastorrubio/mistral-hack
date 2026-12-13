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

import httpx
from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel

from .models import TurnAnalysis
from .prompt import normalize_lang

DEFAULT_MODEL = "mistral-medium-latest"  # alternativa más rápida: mistral-small-latest
NATIVE_PINNED_MODEL = "mistral-medium-2604"  # Phase 0 pin for ru/zh native generation
DEFAULT_REASONING: str | None = None    # solo si el modelo razona: low | medium | high


def model_for_language(lang: str | None) -> str:
    """Default model for a source language: en/es stay on DEFAULT_MODEL; ru/zh pin mistral-medium-2604."""
    code = normalize_lang(lang)
    if code in ("ru", "zh"):
        return (
            os.getenv(f"DESPATCH_ANALYSIS_MODEL_{code.upper()}")
            or os.getenv("DESPATCH_NATIVE_MODEL")
            or os.getenv("DESPATCH_ANALYSIS_MODEL")
            or NATIVE_PINNED_MODEL
        )
    return DEFAULT_MODEL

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


async def _extract_chat(system: str, user: str, model: str, reasoning: str | None,
                        response_model: type[BaseModel] = TurnAnalysis):
    kwargs = {"reasoning_effort": reasoning} if reasoning else {}
    res = await _chat_client().chat.complete_async(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        response_format=response_format_from_pydantic_model(response_model),
        temperature=0.2,
        max_tokens=6000,
        **kwargs,
    )
    choice = res.choices[0]
    text = _text_of(choice.message.content)
    if not text.strip():
        raise ValueError(f"Mistral no devolvió respuesta (finish_reason={choice.finish_reason})")
    return response_model.model_validate_json(text)


async def _extract_agents(system: str, user: str, model: str, reasoning: str | None,
                          response_model: type[BaseModel] = TurnAnalysis):
    from mistralai import agents

    agent = agents.Agent(
        model=model,
        name="despatch_extractor",
        instructions=system,
        temperature=0.2,
        reasoning_effort=reasoning,
        builtins=agents.Builtins(skills=False, subagents=False, programmatic_tool_calling=False),
    )
    res = await agent.run(user, output_type=response_model)
    out = getattr(res, "output", None)
    if not isinstance(out, response_model):
        raise ValueError(f"El agente no terminó bien: {type(res).__name__}")
    return out


def recoverable(error: Exception) -> bool:
    """Retry transport outages, throttling and transient service errors only."""
    code = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    if code is not None:
        return code in (408, 429, 500, 502, 503, 504)
    return isinstance(error, (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.NetworkError,
                              httpx.RemoteProtocolError))


async def extract(system: str, user: str, model: str = DEFAULT_MODEL, backend: str = "chat",
                  reasoning: str | None = DEFAULT_REASONING, retries: int = 2,
                  response_model: type[BaseModel] = TurnAnalysis):
    fn = _extract_agents if backend == "agents" else _extract_chat
    for attempt in range(retries + 1):
        try:
            return await fn(system, user, model, reasoning, response_model)
        except Exception as error:
            if attempt == retries or not recoverable(error):
                raise
            await asyncio.sleep(min(30, 2 ** (attempt + 1)))
    raise AssertionError("unreachable")
