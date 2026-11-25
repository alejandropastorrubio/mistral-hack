"""Score speaker names on every recorded fixture against Hansard, offline (no API calls).

    uv run --no-sync python -m despatch.eval.bench                 # DEV and TEST tables
    uv run --no-sync python -m despatch.eval.bench --split dev --rows 2026-11-19-oral
    uv run --no-sync python -m despatch.eval.bench --out _local/eval/bench.json

Fixtures are recorded by the live server (see despatch.eval.fixtures) into _local/eval/fixtures/.
Hansard is fetched once per day and House, then cached in _local/eval/.

DEV sittings are the ones identity logic may be tuned on. TEST sittings were chosen for variety
(another government, the Lords, Westminster Hall, a statement, an urgent question) and must not be
used for tuning: look at their numbers, never at their turns.

Columns (by words aligned with Hansard):
  right / wrong / abst.  share of aligned words with the right name / a wrong name / no name
  prec.                  right / (right + wrong): how much to trust a name we show
  conf. / conf.prec.     share of aligned words marked "confirmed", and how often those are right
  prob. / prob.prec.     the same for "probable"
  cand.                  for unconfirmed words, how often the top suggested candidate was right
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from despatch.eval.attribution import Score, hansard_for, house_of, score
from despatch.eval.fixtures import FIXTURES, all_fixtures, replay
from despatch.live.sessions import ROOT

DEV = ("2016-02-22-european-council", "2019-01-15-meaningful-vote", "2026-11-18-pmqs",
       "2026-11-19-oral-questions-cabinet-office-0934")
TEST = ("2023-03-14-oral-questions-foreign-office-1134-live", "2023-03-14-urgent-question-transport-1134-live",
        "2023-03-14-house-of-lords-1434-live", "2026-11-17-statement-milburn-review-1134-live",
        "2026-11-17-westminster-hall-0930-live")


def split_of(session: str) -> str:
    return "dev" if session in DEV else "test" if session in TEST else "other"


def pct(x) -> str:
    return "   -  " if x is None else f"{100 * x:5.1f}%"


def line(label: str, s: Score, turns: int) -> str:
    r, st = s.report(), s.by_status()
    conf, prob, unc = st.get("confirmed", {}), st.get("probable", {}), s.status["unconfirmed"]
    cand = unc[1] / (unc[1] + unc[2]) if unc[1] + unc[2] else None
    return (f"{label[:46]:46} {turns:5d} {s.aligned:6d} {pct(r['right'])} {pct(r['wrong'])} {pct(r['abstained'])} "
            f"{pct(r['correct'])} {pct(conf.get('share'))} {pct(conf.get('precision'))} "
            f"{pct(prob.get('share'))} {pct(prob.get('precision'))} {pct(cand)}")


HEAD = (f"{'sitting':46} {'turns':>5} {'words':>6} {'right':>6} {'wrong':>6} {'abst.':>6} {'prec.':>6} "
        f"{'conf.':>6} {'c.prec':>6} {'prob.':>6} {'p.prec':>6} {'cand.':>6}")


def ablate(fx, how: str | None):
    """Degrade a fixture to test a harder mode on DEV: 'nolog' keeps the log's business items but drops
    every speaker entry (like Westminster Hall); 'nofeed' drops the log and call list altogether."""
    from despatch.live.feeds import parse_label
    if how == "nolog":
        fx.floor = [e for e in fx.floor if parse_label(e["label"])["kind"] not in ("member", "chair")]
    elif how == "nofeed":
        fx.floor, fx.call_list, fx.has_feed = [], [], False
    return fx


async def run(split: str, rows_for: str | None, folder: Path, how: str | None = None, **builder_kw) -> dict:
    results = {}
    tables: dict[str, list] = {"dev": [], "test": [], "other": []}
    for fx in all_fixtures(folder):
        which = split_of(fx.session)
        if split != "all" and which != split:
            continue
        turns = await replay(ablate(fx, how), **builder_kw)
        record = await hansard_for(fx.cfg.date, None, ROOT / "_local/eval", house_of(fx.cfg.house))
        total, rows = score(turns, record)
        tables[which].append((fx, total, len(turns)))
        results[fx.name] = {"split": which, "turns": len(turns), **total.report()}
        if rows_for and rows_for in fx.name:
            for r, t in zip(rows, turns):
                mark = "✓" if r["wrong"] == 0 and r["correct"] else ("✗" if r["wrong"] else "·")
                print(f"{mark} {r['t']:7.1f}s {str(r['ours'])[:26]:26} {str(t.get('speaker_status', ''))[:5]:5} "
                      f"{t.get('speaker_confidence') or 0:4.2f} {str(t.get('speaker_reason') or '')[:22]:22} | "
                      f"{str(r['hansard'])[:42]:42} {r['correct']}/{r['aligned']}/{r['words']}")
    for which in ("dev", "test", "other"):
        if not tables[which]:
            continue
        print(f"\n{which.upper()}\n{HEAD}")
        overall, n = Score(), 0
        for fx, total, count in tables[which]:
            print(line(fx.name, total, count))
            overall.add(total)
            n += count
        print(line(f"ALL {which.upper()}", overall, n))
        results[f"ALL {which.upper()}"] = {"turns": n, **overall.report()}
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--split", default="all", choices=("all", "dev", "test", "other"))
    p.add_argument("--rows", help="print every turn of fixtures whose name contains this")
    p.add_argument("--fixtures", type=Path, default=FIXTURES)
    p.add_argument("--out", type=Path, help="write the results as JSON")
    p.add_argument("--ablate", choices=("nolog", "nofeed"), help="degrade the fixtures (DEV studies of harder modes)")
    args = p.parse_args()
    results = asyncio.run(run(args.split, args.rows, args.fixtures, args.ablate))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
