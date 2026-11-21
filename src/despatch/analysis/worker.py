"""Bloque 2 conectado al hub: escucha `turn` y publica `claim` y `claim.retract`.

    uv run python -m despatch.analysis --hub                 # $DESPATCH_HUB_URL o http://127.0.0.1:8000

Al arrancar lee `GET /state`: recuerda los turnos ya analizados (para no duplicar ni
dejar ids huérfanos en las correcciones), analiza los que llegaron mientras no estaba
y engancha el stream desde ese punto, sin huecos.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable

from pydantic import ValidationError

from despatch.hub.client import HubClient

from .analyzer import TurnAnalyzer, should_analyse
from .models import ClaimRetract


async def run(hub_url: str, concurrency: int = 3, backfill: bool = True,
              log: Callable[[str], None] = print, **analyzer_kwargs) -> None:
    client = HubClient(hub_url, log=log)
    analyzers: dict[str, TurnAnalyzer] = {}
    sem = asyncio.Semaphore(max(1, concurrency))
    tasks: set[asyncio.Task] = set()
    loop = asyncio.get_running_loop()

    def analyzer_for(session: str) -> TurnAnalyzer:
        if session not in analyzers:
            analyzers[session] = TurnAnalyzer(session=session, **analyzer_kwargs)
        return analyzers[session]

    async def handle(analyzer: TurnAnalyzer, turn: dict) -> None:
        async with sem:
            t0 = loop.time()
            try:
                events = await analyzer.analyse(turn)
                if events:
                    await client.publish([e.model_dump() for e in events])
            except Exception as exc:  # noqa: BLE001 - un turno fallido no tumba el worker
                log(f"  {turn['id']}: falló ({type(exc).__name__}: {exc}); se reintenta si vuelve a llegar")
                return
            n_retract = sum(isinstance(e, ClaimRetract) for e in events)
            extra = f" · {n_retract} retract" if n_retract else ""
            if events or should_analyse(turn):
                log(f"  {turn['id']} {str(turn.get('speaker'))[:22]:22} {loop.time() - t0:4.1f}s → "
                    f"{len(events) - n_retract} claims{extra}")

    def schedule(analyzer: TurnAnalyzer, turn: dict) -> None:
        task = asyncio.create_task(handle(analyzer, turn))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    try:
        state = await client.state(wait=True)  # si el hub aún no está, lo espera
        pending = 0
        for session, snap in state.get("sessions", {}).items():
            analyzer = analyzer_for(session)
            claims_by_turn: dict[str, list[dict]] = defaultdict(list)
            for c in snap.get("claims", []):
                claims_by_turn[c.get("turn_id")].append(c)
            for turn in snap.get("turns", []):
                try:
                    analyzer.remember(turn, claims_by_turn.get(turn["id"], []))
                except ValidationError:
                    analyzer.observe(turn)  # claims de otro formato: solo como historial
                if backfill and turn["id"] not in claims_by_turn and should_analyse(turn):
                    schedule(analyzer, turn)
                    pending += 1
        log(f"bloque 2 conectado a {hub_url} · seq {state['seq']} · "
            f"{sum(len(s.get('turns', [])) for s in state.get('sessions', {}).values())} turnos ya en el hub"
            f"{f' · {pending} por analizar' if pending else ''}")
        async for _, turn in client.stream(types=["turn"], since=state["seq"]):
            analyzer = analyzer_for(turn["session"])
            analyzer.observe(turn)  # en orden de llegada, antes de analizar en paralelo
            schedule(analyzer, turn)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.close()
