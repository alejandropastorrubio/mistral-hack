"""D8 check-worthiness and the priority gate.

    uv run --no-sync python -m unittest src/despatch/factcheck/test_priority.py
"""

import asyncio
import unittest

from despatch.factcheck.priority import PriorityGate, hold, infer_type, worthiness


class Worthiness(unittest.TestCase):
    def test_types_from_wording(self):
        self.assertEqual(infer_type({"argument": "NHS waiting lists fell by 200,000 last year.", "numbers": ["200,000"]}), "number")
        self.assertEqual(infer_type({"argument": "Child poverty is higher than at any time since 1998."}), "comparison")
        self.assertEqual(infer_type({"argument": "The cuts led to longer queues.", "quote": "the cuts led to longer queues"}), "causal")
        self.assertEqual(infer_type({"argument": "The Government will build 1.5m homes", "quote": "we will build them"}), "number")
        self.assertEqual(infer_type({"argument": "He promised to meet the campaigners.", "quote": "I will meet them"}), "promise")
        self.assertEqual(infer_type({"argument": "The deal puts the Union first."}), "other")
        self.assertEqual(infer_type({"argument": "x", "claim_type": "prediction"}), "prediction")

    def test_figures_and_harm_outrank_rhetoric(self):
        figure = worthiness({"argument": "NHS waiting lists rose to 7.6 million.", "numbers": ["7.6 million"], "checkable": True})
        promise = worthiness({"argument": "We will look at it.", "quote": "I will look at it", "checkable": True})
        opinion = worthiness({"argument": "The deal puts the Union first.", "checkable": True})
        self.assertGreater(figure.score, promise.score)
        self.assertGreater(promise.score, 0)
        self.assertGreater(figure.score, opinion.score)
        self.assertIn("figure", figure.reasons)
        self.assertIn("health", figure.reasons)

    def test_reach_and_analysis_priority(self):
        claim = {"argument": "Crime fell.", "priority": 0.9, "claim_type": "record"}
        self.assertGreater(worthiness(claim, "The Prime Minister").score, worthiness(claim).score)
        self.assertIn("said by a minister or party leader", worthiness(claim, "The Prime Minister").reasons)
        self.assertGreater(worthiness(claim).score, worthiness({**claim, "priority": 0.2}).score)

    def test_uncheckable_is_halved(self):
        claim = {"argument": "Inflation is 3.6%.", "numbers": ["3.6%"]}
        self.assertAlmostEqual(worthiness({**claim, "checkable": False}).score, round(worthiness(claim).score * 0.5, 3), places=2)

    def test_event_fields(self):
        fields = worthiness({"argument": "Inflation is 3.6%.", "numbers": ["3.6%"]}).event_fields()
        self.assertEqual(set(fields), {"priority", "priority_reasons"})


class Gate(unittest.IsolatedAsyncioTestCase):
    async def test_highest_priority_goes_first_under_load(self):
        gate, order = PriorityGate(1), []
        release = asyncio.Event()

        async def job(name, p, wait=False):
            async with gate.slot(p):
                order.append(name)
                if wait:
                    await release.wait()

        first = asyncio.create_task(job("busy", 0.0, wait=True))
        await asyncio.sleep(0)
        waiting = [asyncio.create_task(job(n, p)) for n, p in (("low", 0.1), ("high", 0.9), ("mid", 0.5), ("high2", 0.9))]
        await asyncio.sleep(0)
        self.assertEqual(gate.waiting, 4)
        release.set()
        await asyncio.gather(first, *waiting)
        self.assertEqual(order, ["busy", "high", "high2", "mid", "low"])
        self.assertEqual(gate.free, 1)

    async def test_cancelled_waiter_does_not_leak_a_slot(self):
        gate = PriorityGate(1)
        release = asyncio.Event()

        async def hold_it():
            async with gate.slot(0):
                await release.wait()

        busy = asyncio.create_task(hold_it())
        await asyncio.sleep(0)
        waiter = asyncio.create_task(hold_it())
        await asyncio.sleep(0)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        release.set()
        await busy
        self.assertEqual(gate.free, 1)
        async with gate.slot(1):
            self.assertEqual(gate.free, 0)

    async def test_hold_passes_a_plain_semaphore_through(self):
        sem = asyncio.Semaphore(1)
        async with hold(sem, 0.7):
            self.assertTrue(sem.locked())


if __name__ == "__main__":
    unittest.main()
