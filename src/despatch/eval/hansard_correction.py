"""Measure the Hansard correction pass (B4) on sittings we already have, offline and read-only.

For each sitting: how many turns line up with Hansard, how many speakers the pass confirms or changes, how many
words it re-attributes, and the word-level attribution score (`despatch.eval.attribution`) before and after.

    uv run --no-sync python -m despatch.eval.hansard_correction --hub <copy of hub-8080.sqlite3> [--hub ...] [--fixtures]

Hub logs are read, never written: pass a copy when a server is using the file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from collections import Counter
from pathlib import Path

from despatch.eval.attribution import hansard_for, house_of, load_turns, score
from despatch.live import hansard_pass
from despatch.live.sessions import ROOT, all_sessions


def sessions_in(hub: Path) -> list[str]:
    db = sqlite3.connect(f"file:{hub}?mode=ro", uri=True)
    return [s for (s,) in db.execute("SELECT DISTINCT session FROM events WHERE type='turn'")]


def derived_in(hub: Path, session: str) -> dict:
    """Claims, Q→A pairs and commitments of a sitting as the log last left them (so the re-derivation is counted)."""
    db = sqlite3.connect(f"file:{hub}?mode=ro", uri=True)
    out = {"claims": {}, "qas": {}, "commitments": {}}
    kinds = {"claim": "claims", "qa": "qas", "commitment": "commitments"}
    for (body,) in db.execute("SELECT body FROM events WHERE session=? ORDER BY seq", (session,)):
        e = json.loads(body)
        if e["type"] == "session.reset":
            out = {k: {} for k in out}
        elif e["type"] in kinds:
            out[kinds[e["type"]]][e["id"]] = e
        elif e["type"].endswith(".retract") and e["type"][:-8] in kinds:
            out[kinds[e["type"][:-8]]].pop(e.get("id"), None)
    return {k: list(v.values()) for k, v in out.items()}


async def measure(turns: list[dict], cfg, derived: dict | None = None) -> dict:
    record = await hansard_pass.fetch_record(cfg.date, house_of(cfg.house), hansard_pass.CACHE)
    if not record:
        return {"published": False}
    events, report = hansard_pass.plan({"turns": turns, "session": cfg.id, **(derived or {})}, record, tuple(cfg.government_parties))
    words_record = await hansard_for(cfg.date, None, ROOT / "_local/eval", house_of(cfg.house))
    before, _ = score(turns, words_record)
    fixed = [{**t, "speaker_status": "confirmed" if t.get("speaker_status") == "official" else t.get("speaker_status")}
             for t in hansard_pass.apply_updates(turns, events)]
    after, _ = score(fixed, words_record)
    b, a = before.report(), after.report()
    return {**report, "attribution_before": {k: b[k] for k in ("aligned", "right", "wrong", "abstained")},
            "attribution_after": {k: a[k] for k in ("aligned", "right", "wrong", "abstained")},
            "changes": [{"turn": e["id"], "from": e.get("previous_speaker"), "to": e["speaker"]} for e in events
                        if e["type"] == "turn.update" and "previous_speaker" in e]}


async def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--hub", type=Path, action="append", default=[])
    p.add_argument("--fixtures", action="store_true", help="also the replayed ASR fixtures (despatch.eval.bench)")
    p.add_argument("--out", type=Path, default=ROOT / "_local/hansard-align/measure.json")
    args = p.parse_args()
    configs = all_sessions()
    results = {}
    for hub in args.hub:
        for session in sessions_in(hub):
            cfg = configs.get(session)
            turns = load_turns(hub, session)
            if not cfg or not turns or not cfg.uk_commons and "lords" not in cfg.house.lower():
                continue
            results[f"{hub.stem}:{session}"] = await measure(turns, cfg, derived_in(hub, session))
    if args.fixtures:
        from despatch.eval.fixtures import all_fixtures, replay
        for fx in all_fixtures():
            results[f"fixture:{fx.name}"] = await measure(await replay(fx), fx.cfg)
    total = Counter()
    for r in results.values():
        for k, v in r.items():
            if isinstance(v, int) and not isinstance(v, bool):
                total[k] += v
    for name, r in results.items():
        if r.get("published") is False:
            print(f"{name[:70]:70} Hansard not published")
            continue
        b, a = r["attribution_before"], r["attribution_after"]
        print(f"{name[:70]:70} turns {r['turns']:3d} aligned {r['turns_aligned']:3d} changed {r.get('speakers_changed', 0):2d} "
              f"confirmed {r.get('speakers_confirmed', 0):3d} words re-attr {r.get('words_reattributed', 0):4d} "
              f"diffs {r['differences']:4d} | wrong {b['wrong']} -> {a['wrong']}  abst {b['abstained']} -> {a['abstained']}")
    print(json.dumps(dict(total), indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"total": dict(total), "sittings": results}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
