"""Publica un JSONL en el hub respetando los tiempos del audio, para simular el directo.

    uv run python scripts/replay_fixture.py fixtures/turns_pmqs_2026-11-18.jsonl
    uv run python scripts/replay_fixture.py fixtures/turns_pmqs_2026-11-18.jsonl --from 380 --to 560 --speed 4
    uv run python scripts/replay_fixture.py fixtures/claims_example.jsonl --speed 0     # todo de golpe

Cada turno se publica cuando termina (`t_end`), como lo haría el bloque 1 en directo;
el resto de eventos, en su `t_audio`. --from / --to filtran por `t_start` (o `t_audio`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

from despatch.hub.client import HubClient


def publish_at(event: dict) -> float:
    if event.get("type") == "turn":
        return float(event.get("t_end") or event.get("t_start") or 0)
    return float(event.get("t_audio") or event.get("t_start") or 0)


def starts_at(event: dict) -> float:
    return float(event.get("t_start") if event.get("t_start") is not None else publish_at(event))


async def replay(path: Path, hub: str, speed: float, t_from: float | None, t_to: float | None) -> None:
    events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    events = [e for e in events if (t_from is None or starts_at(e) >= t_from)
              and (t_to is None or starts_at(e) <= t_to)]
    events.sort(key=publish_at)
    if not events:
        raise SystemExit("no hay eventos en ese rango")
    client = HubClient(hub)
    audio0, wall0 = publish_at(events[0]), time.monotonic()
    print(f"{len(events)} eventos → {hub} · velocidad {'máxima' if speed <= 0 else f'x{speed:g}'}")
    try:
        for event in events:
            if speed > 0:
                wait = (publish_at(event) - audio0) / speed - (time.monotonic() - wall0)
                if wait > 0:
                    await asyncio.sleep(wait)
            seq = (await client.publish(event))[0]
            who = event.get("speaker") or event.get("claim_id") or ""
            print(f"  {publish_at(event):7.1f}s  {event['type']:12} {event.get('id', ''):10} "
                  f"{str(who)[:28]:28} seq {seq}", flush=True)
    finally:
        await client.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("events", type=Path, help="JSONL de eventos (turn, claim, check…)")
    p.add_argument("--hub", default=os.getenv("DESPATCH_HUB_URL", "http://127.0.0.1:8000"))
    p.add_argument("--speed", type=float, default=1.0, help="1 = tiempo real; 0 = sin esperas")
    p.add_argument("--from", dest="t_from", type=float, default=None)
    p.add_argument("--to", dest="t_to", type=float, default=None)
    args = p.parse_args()
    asyncio.run(replay(args.events, args.hub, args.speed, args.t_from, args.t_to))


if __name__ == "__main__":
    main()
