"""The API counts like the dashboard: Python derive.py == ui/src/lib/derive.ts on the same events.

Both languages compute the same snapshot from fixtures/api/*.jsonl and compare it with one golden file,
fixtures/api/derive_expected.json (ui/src/lib/derive.parity.test.ts does the TypeScript side). After a
deliberate rule change in both: `UPDATE_GOLDEN=1 python -m unittest src/despatch/api/test_derive.py`.

    uv run --no-sync python -m unittest src/despatch/api/test_derive.py
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from despatch.api import derive
from despatch.api.derive import Sitting

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures/api"
GOLDEN = FIXTURES / "derive_expected.json"
CASES = {"pmqs": "pmqs_2026-11-18.jsonl", "edge": "derive_edge.jsonl"}


def load(name: str) -> list[dict]:
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line.strip()]


def snapshots() -> dict:
    return {case: derive.parity_snapshot(Sitting.from_events(load(f))) for case, f in CASES.items()}


class ParityTest(unittest.TestCase):
    def test_matches_golden_shared_with_typescript(self):
        got = json.loads(json.dumps(snapshots()))
        if os.getenv("UPDATE_GOLDEN") == "1":
            GOLDEN.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n")
        self.assertEqual(got, json.loads(GOLDEN.read_text()))


class RulesTest(unittest.TestCase):
    """The cases derive.test.ts pins down, plus the edge fixture's."""

    def setUp(self):
        self.s = Sitting.from_events(load("derive_edge.jsonl"))

    def test_reset_drops_everything_before(self):
        self.assertNotIn("t_old", self.s.turns)
        self.assertNotIn("c_old", self.s.claims)

    def test_verdicts(self):
        v = {c: derive.verdict_of(self.s, self.s.claims[c]) for c in self.s.claims}
        self.assertEqual(v["c_1"], "contradicted")
        self.assertIsNone(v["c_2"])                       # an opinion: nothing to check
        self.assertEqual(v["c_3"], "checking")            # "Checking sources."
        self.assertEqual(v["c_4"], "supported")           # prechecked, no `final`, summary says done
        self.assertEqual(v["c_5"], "checking")            # final: false
        self.assertEqual(v["c_6"], "unverified")          # a status the dashboard does not know
        self.assertEqual(v["c_7"], "checking")            # "in progress"
        self.assertNotIn("c_9", v)                        # retracted

    def test_answers_prefer_clarity_and_fall_back_to_the_reader(self):
        got = [(a.id, a.at["id"], a.quality) for a in derive.answers(self.s)]
        self.assertEqual(got, [("qa_1", "t_2", "ambivalent"), ("qa_6", "t_3", "clear_reply"),
                               ("r_t_5", "t_5", "clear_non_reply"), ("qa_2", "t_8", "clear_non_reply")])

    def test_scoreboard(self):
        rows = {r.key: r for r in derive.scoreboard(self.s)}
        self.assertNotIn("lindsayhoyle", rows)
        andy = rows["andy"]
        self.assertEqual(andy.speeches, 4)                # t_2, t_5, t_8, t_11: t_3 continues t_2
        self.assertEqual(andy.promises, 1)
        self.assertEqual(andy.interrupted, 1)
        self.assertEqual(rows["kemi"].interrupts, 1)
        self.assertEqual(rows["kemi"].interrupted, 1)
        self.assertEqual(rows["eddavey"].interrupts, 1)
        self.assertEqual(andy.gave, {"clear_reply": 1, "ambivalent": 1, "clear_non_reply": 2})
        self.assertNotIn("unknown", rows)                 # no key and no time (t_end 0): filtered out, as in TS

    def test_positions_keep_the_latest(self):
        pos = derive.positions(self.s)
        self.assertEqual(pos["kemi"]["position"], "lean_against")
        self.assertEqual(pos["andy"]["position"], "lean_for")
        self.assertNotIn("eddavey", pos)                  # not_stated

    def test_evasion_words(self):
        self.assertEqual(derive.evasion_words("Partial/half-answer"), "Answered only part of it")
        self.assertEqual(derive.evasion_words("Declining to answer"), "Declined to answer")
        self.assertEqual(derive.evasion_words("Claims ignorance"), "Said they did not know")
        self.assertIsNone(derive.evasion_words(None))


if __name__ == "__main__":
    unittest.main()
