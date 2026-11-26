"""Build verdicts.jsonl (claim, its turn and the hand label) from labels.py, the 2019 set and hub logs.

    uv run --no-sync python -m despatch.factcheck.eval_set.build --hubs <folder with copies of hub-<port>.sqlite3>

Hub logs are opened read-only. The output is self-contained (claims and turns are public parliamentary speech),
so the evaluation can run without the logs.
"""

import argparse
import json
import sqlite3
from pathlib import Path

from .labels import LABELS

HERE = Path(__file__).parent
DEMO = HERE.parent / "demo_2019"


def from_hub(db: sqlite3.Connection, session: str, claim_id: str, prefix: str) -> tuple[dict, dict | None]:
    turns = {}
    for (body,) in db.execute("SELECT body FROM events WHERE session=? ORDER BY seq", (session,)):
        e = json.loads(body)
        if e["type"] == "session.reset":
            turns.clear()
        elif e["type"] == "turn":
            turns[e["id"]] = e
        elif e["type"] == "claim" and e["id"] == claim_id and e["argument"].startswith(prefix):
            return e, turns.get(e["turn_id"])
    raise KeyError(f"{session} {claim_id} {prefix!r} not found")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--hubs", type=Path, required=True)
    p.add_argument("--out", type=Path, default=HERE / "verdicts.jsonl")
    args = p.parse_args()
    claims19 = {c["id"]: c for c in map(json.loads, (DEMO / "claims.jsonl").read_text().splitlines()) if c}
    turns19 = {t["id"]: t for t in map(json.loads, (DEMO / "turns.jsonl").read_text().splitlines()) if t}
    dbs = {}
    rows = []
    for item in LABELS:
        ref = item["ref"]
        if ref[0] == "2019":
            claim = claims19[ref[1]]
            turn = turns19.get(claim["turn_id"])
            origin = "demo_2019"
        else:
            port, session, cid, prefix = ref
            db = dbs.setdefault(port, sqlite3.connect(f"file:{args.hubs / f'hub-{port}.sqlite3'}?mode=ro", uri=True))
            claim, turn = from_hub(db, session, cid, prefix)
            origin = f"hub-{port}"
        claim = {k: v for k, v in claim.items() if k not in ("priority_reasons",)}
        rows.append({"id": f"{claim['session']}/{claim['id']}/{len(rows)}", "origin": origin, "claim": claim,
                     "turn": {k: turn.get(k) for k in ("id", "speaker", "role", "t_start", "t_end", "text")} if turn else None,
                     "label": item["label"], "uncertain": bool(item.get("uncertain")),
                     "evidence": [{"url": u, "what": w} for u, w in item.get("evidence", [])], "note": item.get("note", "")})
    args.out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    from collections import Counter
    print(len(rows), Counter(r["label"] for r in rows), "uncertain", sum(r["uncertain"] for r in rows))


if __name__ == "__main__":
    main()
