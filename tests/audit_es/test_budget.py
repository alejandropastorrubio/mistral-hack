"""The cumulative budget (§5.2): durable reservations committed before every model call, settlement after it,
fail-closed behaviour when a call is interrupted, and finite caps and rates. Default install only, no network."""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pydantic import BaseModel

from despatch.audit.es import agents, ledger

RUN = "mvp-20991201"
MODEL = "fixture-sim/reader"
PRICES = {"fixture-sim/": (1.0, 2.0)}     # USD per million tokens


class Tiny(BaseModel):
    ok: bool


class _Interrupting:
    """An adapter whose call never returns: the process dies (Ctrl-C, OOM, kill) between provider and ledger."""

    def __init__(self):
        self.calls = 0

    def complete(self, request):
        self.calls += 1
        raise KeyboardInterrupt


def triaged(conn, *items, run=RUN):
    for item in items:
        ledger.record_event(conn, run_id=run, lane="statute", stage=2, item_id=item, outcome="survived")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "audit.sqlite3"
        self.a = ledger.connect(self.path)
        self.b = ledger.connect(self.path)
        triaged(self.a, "x", "y", "z")

    def tearDown(self):
        self.a.close()
        self.b.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reserve(self, conn, item, usd, cap=1.0, **kw):
        return ledger.reserve(conn, run_id=RUN, lane="statute", stage=3, item_id=item, model=MODEL,
                              estimate_usd=usd, cap_usd=cap, purpose="read", **kw)

    def row(self, conn, item, attempt=1):
        return conn.execute("SELECT outcome, reason, cost_usd, input_tokens, output_tokens FROM stage_event "
                            "WHERE run_id=? AND stage=3 AND item_id=? AND attempt=?", (RUN, item, attempt)).fetchone()

    def caller(self, conn, adapter, cap=1.0):
        guard = agents.BudgetGuard(conn, cap)
        return agents.ModelCaller({"fixture": adapter}, {3: MODEL}, guard, prices=PRICES)

    def call(self, caller, conn, item):
        spend = agents.Spend.for_item(conn, RUN, "statute", 3, item)
        return caller.call(3, system="s", user="u" * 700, schema=Tiny, item_id=item, purpose="read", spend=spend), spend


class ReservationTest(Base):
    def test_a_reservation_on_one_connection_binds_the_other(self):
        self.reserve(self.a, "x", 0.6)
        self.assertAlmostEqual(ledger.spent_usd(self.b), 0.6)               # committed, not in memory
        with self.assertRaises(ledger.BudgetCapReached) as ctx:
            self.reserve(self.b, "y", 0.5)
        self.assertAlmostEqual(ctx.exception.spent, 0.6)
        self.assertIsNone(self.row(self.b, "y"))                            # refused: nothing written
        self.reserve(self.b, "y", 0.4)                                      # exactly at the cap is allowed
        with self.assertRaises(ledger.BudgetCapReached):
            self.reserve(self.a, "z", 0.01)
        ledger.settle(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, reserved_usd=0.6,
                      actual_usd=0.1, input_tokens=100, output_tokens=20, model=MODEL)
        self.assertAlmostEqual(ledger.spent_usd(self.b), 0.5)               # the settled call frees its margin
        self.reserve(self.b, "z", 0.5)

    def test_reservations_serialize_on_the_write_lock(self):
        self.b.execute("PRAGMA busy_timeout = 0")
        self.a.execute("BEGIN IMMEDIATE")                                    # another writer mid-reservation
        with self.assertRaises(sqlite3.OperationalError):
            self.reserve(self.b, "y", 0.1)                                   # cannot read a stale total
        self.a.rollback()
        self.reserve(self.b, "y", 0.1)
        self.a.execute("BEGIN")
        with self.assertRaises(ledger.LedgerError):
            self.reserve(self.a, "z", 0.1)                                   # never inside a caller's transaction
        self.a.rollback()

    def test_settle_finalize_and_mark_open(self):
        self.reserve(self.a, "x", 0.3)
        with self.assertRaises(ledger.LedgerError):                          # still in flight: no outcome yet
            ledger.finalize(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, outcome="survived")
        self.reserve(self.a, "x", 0.2, attempt=1)                            # a retry adds to the same row
        self.assertAlmostEqual(self.row(self.a, "x")[2], 0.5)
        ledger.settle(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, reserved_usd=0.3,
                      actual_usd=0.05, input_tokens=10, output_tokens=5, model=MODEL)
        ledger.settle(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, reserved_usd=0.2,
                      actual_usd=0.04, input_tokens=7, output_tokens=3, model=MODEL)
        outcome, reason, cost, tin, tout = self.row(self.a, "x")
        self.assertEqual((outcome, reason, tin, tout), ("discarded", "incomplete:called", 17, 8))
        self.assertAlmostEqual(cost, 0.09)
        with self.assertRaises(ledger.LedgerError):
            ledger.finalize(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, outcome="discarded")
        ledger.finalize(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, outcome="survived")
        self.assertEqual(self.row(self.a, "x")[:3], ("survived", None, 0.09))
        with self.assertRaises(ledger.LedgerError):                          # an outcome is not reopened
            ledger.mark_open(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, detail="infra")
        with self.assertRaises(ledger.LedgerError):
            ledger.settle(self.a, run_id=RUN, lane="statute", stage=3, item_id="x", attempt=1, reserved_usd=0,
                          actual_usd=0, input_tokens=0, output_tokens=0, model=MODEL)
        with self.assertRaises(ledger.LedgerError):
            self.reserve(self.a, "y", 0.1, attempt=4)                        # no open row to add to
        with self.assertRaises(ledger.LedgerError):
            ledger.reserve(self.a, run_id=RUN, lane="statute", stage=7, item_id="x", model=MODEL,
                           estimate_usd=0, cap_usd=1)

    def test_reservations_need_the_item_to_be_open(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.reserve(self.a, run_id=RUN, lane="statute", stage=4, item_id="x", model=MODEL,
                           estimate_usd=0.1, cap_usd=1)
        self.assertAlmostEqual(ledger.spent_usd(self.a), 0.0)

    def test_budget_scope_is_cumulative_across_runs(self):
        triaged(self.a, "x", run="mvp-20991101")
        ledger.reserve(self.a, run_id="mvp-20991101", lane="statute", stage=3, item_id="x", model=MODEL,
                       estimate_usd=0.9, cap_usd=1.0)
        with self.assertRaises(ledger.BudgetCapReached):
            self.reserve(self.b, "x", 0.2)                                   # default run_like '%'
        self.reserve(self.b, "x", 0.2, run_like="mvp-20991201")             # a scoped cap only counts its runs


class CallerTest(Base):
    def test_interrupted_call_stays_reserved_and_pending(self):
        adapter = _Interrupting()
        caller = self.caller(self.a, adapter)
        with self.assertRaises(KeyboardInterrupt):
            self.call(caller, self.a, "x")
        self.assertEqual(adapter.calls, 1)
        outcome, reason, worst, tin, tout = self.row(self.b, "x")
        self.assertEqual((outcome, reason, tin, tout), ("discarded", "incomplete:in_flight:read", 0, 0))
        self.assertGreater(worst, 0)                                         # worst case stays counted
        self.assertAlmostEqual(agents.BudgetGuard(self.b, 1.0).spent(), worst)
        self.assertEqual([(p.item_id, p.status) for p in ledger.pending(self.b, RUN, 3)],
                         [("x", "incomplete"), ("y", "pending"), ("z", "pending")])
        self.assertIn("open: x (statute) is incomplete at stage 3", ledger.check_invariants(self.b, RUN))
        f = ledger.funnel(self.b, RUN)
        self.assertNotIn("discarded", f["lanes"]["statute"]["3"])            # an interruption is not a discard
        # The rerun opens a new attempt; the interrupted reservation is never released.
        replay = agents.FixtureAdapter({"3:x": {"ok": True, "_usage": {"input_tokens": 1000, "output_tokens": 100}}})
        result, spend = self.call(self.caller(self.b, replay), self.b, "x")
        self.assertEqual(spend.attempt, 2)
        self.assertAlmostEqual(result.cost_usd, 0.0012)
        self.assertAlmostEqual(ledger.spent_usd(self.a), worst + 0.0012)

    def test_provider_failure_keeps_the_worst_case(self):
        adapter = agents.FixtureAdapter({"3:x": {"_raise": "timeout"}})
        with self.assertRaises(agents.InfraError) as ctx:
            self.call(self.caller(self.a, adapter), self.a, "x")
        outcome, reason, worst, *_ = self.row(self.a, "x")
        self.assertEqual((outcome, reason), ("discarded", "incomplete:infra:read"))
        self.assertAlmostEqual(ctx.exception.spend.cost_usd, worst)
        self.assertEqual([p.status for p in ledger.pending(self.a, RUN, 3)][:1], ["incomplete"])

    def test_bad_reply_is_paid_for_and_left_open(self):
        adapter = agents.FixtureAdapter({"3:x": {"nope": 1, "_usage": {"input_tokens": 500, "output_tokens": 50}}})
        with self.assertRaises(agents.ModelOutputError):
            self.call(self.caller(self.a, adapter), self.a, "x")
        outcome, reason, cost, tin, tout = self.row(self.a, "x")
        self.assertEqual((reason, tin, tout), ("incomplete:called:read", 500, 50))
        self.assertAlmostEqual(cost, 0.0006)

    def test_cap_refuses_before_any_provider_call(self):
        adapter = agents.FixtureAdapter({"3:*": {"ok": True}})
        with self.assertRaises(agents.BudgetExceeded):
            self.call(self.caller(self.a, adapter, cap=0.0001), self.a, "x")
        self.assertEqual(adapter.calls, [])
        self.assertIsNone(self.row(self.a, "x"))

    def test_two_callers_cannot_jointly_overrun(self):
        one = agents.FixtureAdapter({"3:*": {"ok": True}})
        probe = self.caller(self.a, one, cap=1.0)
        worst = agents.cost_usd(MODEL, agents.input_token_reservation("s", "u" * 700, Tiny.model_json_schema()),
                                probe.max_tokens[3], PRICES)
        cap = worst * 1.5                                                    # room for one worst case, not two
        self.reserve(self.a, "z", 0.0, cap=cap)                              # an unrelated open row costs nothing
        stuck = self.caller(self.a, _Interrupting(), cap=cap)
        with self.assertRaises(KeyboardInterrupt):
            self.call(stuck, self.a, "x")
        other = agents.FixtureAdapter({"3:*": {"ok": True}})
        with self.assertRaises(agents.BudgetExceeded):
            self.call(self.caller(self.b, other, cap=cap), self.b, "y")
        self.assertEqual(other.calls, [])


class FiniteTest(unittest.TestCase):
    def setUp(self):
        self.conn = ledger.connect(":memory:")
        triaged(self.conn, "x")

    def test_amounts_must_be_finite_and_non_negative(self):
        for bad in (math.nan, math.inf, -math.inf, -0.01, "x", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ledger.LedgerError):
                    ledger.finite_amount(bad, "v")
        self.assertEqual(ledger.finite_amount("1.5", "v"), 1.5)
        for cap, est in ((math.nan, 0.1), (math.inf, 0.1), (1.0, math.nan), (1.0, -1.0)):
            with self.subTest(cap=cap, est=est):
                with self.assertRaises(ledger.LedgerError):
                    ledger.reserve(self.conn, run_id=RUN, lane="statute", stage=3, item_id="x", model=MODEL,
                                   estimate_usd=est, cap_usd=cap)
        self.assertEqual(ledger.spent_usd(self.conn), 0.0)
        for bad in (math.nan, math.inf, -1):
            with self.assertRaises(ledger.LedgerError):
                agents.BudgetGuard(self.conn, bad)

    def test_rates_must_be_finite_and_known(self):
        for raw in ('{"m": [NaN, 1]}', '{"m": [1, Infinity]}', '{"m": [-1, 1]}'):
            with self.subTest(raw=raw):
                with self.assertRaises(ledger.LedgerError):
                    agents.load_prices({agents.PRICES_ENV: raw})
        with self.assertRaises(ledger.LedgerError):
            agents.load_prices({}, {"m": (1.0, math.nan)})
        prices = agents.load_prices({agents.PRICES_ENV: '{"mistral-medium-2508": [0.5, 2.5]}'})
        self.assertEqual(agents.price_for("mistral-medium-2508", prices), (0.5, 2.5))   # longest prefix wins
        self.assertEqual(agents.price_for("mistral-medium-2505", prices), (0.40, 2.00))
        self.assertAlmostEqual(agents.cost_usd("claude-opus-5-5", 1_000_000, 100_000, prices), 7.5)
        with self.assertRaises(agents.PriceUnknownError):
            agents.price_for("gpt-x", prices)
        with self.assertRaises(ValueError):
            agents.cost_usd("claude-opus-5-5", -1, 0, prices)
        with self.assertRaises(agents.PriceUnknownError):                    # refused at construction, not mid-run
            agents.ModelCaller({"fixture": agents.FixtureAdapter({})}, {3: MODEL}, agents.BudgetGuard(self.conn, 1),
                               prices={"other/": (1, 1)})

    def test_caps_from_the_environment(self):
        self.assertEqual(agents.budget_guard(self.conn, env={}).cap_usd, 200.0)
        self.assertEqual(agents.budget_guard(self.conn, env={"AUDIT_BUDGET_USD": "12.5"}).cap_usd, 12.5)
        self.assertEqual(agents.budget_guard(self.conn, phase="week2", env={}).cap_usd, 50.0)
        for env in ({"AUDIT_BUDGET_USD": "nan"}, {"AUDIT_BUDGET_USD": "inf"}, {"AUDIT_BUDGET_USD": "-1"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                agents.budget_guard(self.conn, env=env)
        for raw in ("nan", "inf", "-5"):
            with self.subTest(week2=raw), self.assertRaises(ValueError):
                agents.budget_guard(self.conn, phase="week2", env={agents.WEEK2_BUDGET_ENV: raw})
        with self.assertRaises(ValueError):
            agents.budget_guard(self.conn, phase="later", env={})

    def test_override_needs_a_recorded_signoff(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "signoff.jsonl"
        with self.assertRaises(ValueError):
            agents.budget_guard(self.conn, override=True, signoff_log=log, env={"AUDIT_BUDGET_USD": "10"})
        with self.assertRaises(ValueError):
            agents.budget_guard(self.conn, override=True, signoff={"by": "AQ", "reason": "rerun"},
                                env={"AUDIT_BUDGET_USD": "10"})
        self.assertFalse(log.exists())
        guard = agents.budget_guard(self.conn, override=True, signoff={"by": "AQ", "reason": "rerun"},
                                    signoff_log=log, env={"AUDIT_BUDGET_USD": "10"})
        self.assertEqual((guard.cap_usd, guard.base_cap_usd), (15.0, 10.0))
        entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((entry["by"], entry["cap_usd"], entry["phase"]), ("AQ", 15.0, "mvp"))


if __name__ == "__main__":
    unittest.main()
