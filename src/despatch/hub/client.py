"""Cliente del hub para los bloques: publicar eventos y escuchar el stream sin perder nada."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable

import httpx

BACKOFF = (1.0, 30.0)  # primera espera y tope al reconectar (s)


def _why(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"GET /state → {exc.response.status_code}; ¿es el hub de Despatch?"
    if isinstance(exc, ValueError):
        return f"respuesta que no es del hub: {exc}"
    return type(exc).__name__


class HubClient:
    def __init__(self, base_url: str, log: Callable[[str], None] = print):
        self.base_url = base_url.rstrip("/")
        self.log = log
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(10.0, read=None))

    async def close(self) -> None:
        await self._http.aclose()

    async def publish(self, events: dict | list[dict], retries: int = 3) -> list[int]:
        """POST /events. Una lista se publica entera y en orden."""
        for attempt in range(1, retries + 1):
            try:
                r = await self._http.post("/events", json=events)
                if r.status_code == 400:
                    raise ValueError(r.json().get("error", r.text))
                r.raise_for_status()
                return r.json()["seq"]
            except httpx.HTTPError as exc:
                if attempt == retries:
                    raise
                self.log(f"POST /events falló ({exc}); reintento {attempt}/{retries - 1}")
                await asyncio.sleep(0.5 * attempt)
        return []

    async def state(self, session: str | None = None, wait: bool = False) -> dict:
        """GET /state. Con wait=True espera a que el hub responda, así da igual el orden de arranque."""
        backoff = BACKOFF[0]
        while True:
            try:
                r = await self._http.get("/state", params={"session": session} if session else None)
                r.raise_for_status()
                data = r.json()
                if not isinstance(data, dict) or "seq" not in data:
                    raise ValueError("/state sin 'seq'")
                return data
            except (httpx.HTTPError, OSError, ValueError) as exc:
                if not wait:
                    raise
                self.log(f"esperando al hub en {self.base_url} ({_why(exc)}); reintento en {backoff:g}s")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF[1])

    async def stream(self, types: list[str] | None = None, session: str | None = None,
                     since: int | None = None) -> AsyncIterator[tuple[int, dict]]:
        """Eventos (seq, evento) en orden. Si se corta, reconecta y sigue donde iba."""
        last, backoff = since, BACKOFF[0]
        while True:
            params = {k: v for k, v in {"types": ",".join(types or []), "session": session,
                                         "since": last}.items() if v not in (None, "")}
            try:
                async with self._http.stream("GET", "/stream", params=params) as r:
                    r.raise_for_status()
                    backoff = BACKOFF[0]
                    seq, data = None, []
                    async for line in r.aiter_lines():
                        if line.startswith(": connected") and last is None:
                            last = int(line.split()[-1])  # cursor desde el que reconectar
                        elif line.startswith("id:"):
                            seq = int(line[3:].strip())
                        elif line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif line == "" and data:
                            event = json.loads("\n".join(data))
                            data = []
                            if seq is not None:
                                last = seq
                            yield seq, event
            except (httpx.HTTPError, OSError) as exc:
                self.log(f"stream del hub cortado ({type(exc).__name__}); reconecto en {backoff:g}s")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF[1])
