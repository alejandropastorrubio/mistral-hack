"""Memory across sittings: indexing, search, filters, chat citations, consistency, profiles, evasion.

    uv run --no-sync python -m unittest src/despatch/memory/test_memory.py

No network and no model calls: the model, the embeddings and Parliament's APIs are replaced by fakes.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from despatch.hub.store import Hub
from despatch.memory import chat, consistency, people
from despatch.memory.embed import Embedder
from despatch.memory.index import Filters, SqliteIndex, to_fts
from despatch.memory.records import department_of, final_verdict, sitting_docs
from despatch.memory.service import Memory
from despatch.memory.sources import HubSource, LogSource


def sitting(session: str, speaker: str, member_id: int, role: str, words: dict, claims: list[tuple],
            qas: list[tuple] = (), promise: str | None = None) -> list[dict]:
    """A small sitting: one speech by `speaker` with its claims, a question from 'Kemi Badenoch' and the answer."""
    key = speaker.lower().replace(" ", "")
    ev = [
        {"type": "speaker", "id": key, "session": session, "name": speaker, "member_id": member_id, "party": "Labour",
         "posts": [{"name": role, "kind": "government"}], "photo": "p.jpg"},
        {"type": "speaker", "id": "kemibadenoch", "session": session, "name": "Kemi Badenoch", "member_id": 4597,
         "party": "Conservative", "posts": [{"name": "Leader of the Opposition", "kind": "opposition"}]},
        {"type": "turn", "id": "t_q", "session": session, "speaker": "Kemi Badenoch", "speaker_key": "kemibadenoch",
         "side": "opposition", "t_start": 100.0, "t_end": 130.0, "text": words["question"]},
        {"type": "turn", "id": "t_a", "session": session, "speaker": speaker, "speaker_key": key, "side": "government",
         "t_start": 131.0, "t_end": 190.0, "text": words["answer"]},
        {"type": "turn", "id": "t_chair", "session": session, "speaker": "Mr Speaker", "speaker_key": "mrspeaker",
         "side": "chair", "t_start": 99.0, "t_end": 100.0, "text": "Order. Kemi Badenoch."},
        {"type": "chapter", "id": "ch_1", "session": session, "title": "Welfare", "t_start": 90.0, "turn_ids": ["t_q", "t_a"]},
    ]
    for i, (point, quote, topic, status, final) in enumerate(claims, start=1):
        cid = f"c_a_{i}"
        ev.append({"type": "claim", "id": cid, "turn_id": "t_a", "session": session, "speaker": speaker, "speaker_key": key,
                   "topic": topic.title(), "topic_id": topic, "argument": point, "quote": quote, "checkable": True,
                   "t_audio": 140.0 + i})
        if status:
            ev.append({"type": "check", "claim_id": cid, "session": session, "status": status, "final": final,
                       "summary": "sources read", "conclusion": f"conclusion {i}"})
    for j, (asked, given, quality, etype) in enumerate(qas, start=1):
        ev.append({"type": "qa", "id": f"qa_{j}", "session": session, "question_turn_id": "t_q", "answer_turn_id": "t_a",
                   "asker": "Kemi Badenoch", "answerer": speaker, "asked": asked, "given": given,
                   "question_quote": words["question"][:80], "answer_quote": words["answer"][:80],
                   "answer_quality": quality, "evasion_type": etype, "evasion_explanation": "explained",
                   "t": 131.0, "t_question": 100.0})
    if promise:
        ev.append({"type": "commitment", "id": "cm_1", "session": session, "turn_id": "t_a", "speaker": speaker,
                   "quote": promise, "summary": "a promise", "kind": "fund", "firmness": "firm", "t": 150.0})
    return ev


PMQS_1 = sitting("2026-11-18-pmqs", "Andy Burnham", 1427, "Prime Minister and First Lord of the Treasury",
                 {"question": "Will the Prime Minister cut welfare this Parliament? Yes or no.",
                  "answer": "We will get the welfare bill down by getting young people into work, with 25,000 placements."},
                 [("We will reduce the welfare bill by getting young people into work.",
                   "We will get the welfare bill down by getting young people into work", "welfare", "supported", True),
                  ("Unemployment among young people has doubled.", "youth unemployment has doubled", "economy", "contradicted", True),
                  ("Farmers will get a new Brexit deal.", "a new deal for farmers", "europe", "unverified", False)],
                 qas=[("Will the PM cut welfare?", "Talked about work placements", "ambivalent", "Dodging")],
                 promise="We will deliver 25,000 work placements")

PMQS_2 = sitting("2026-11-25-pmqs", "Andy Burnham", 1427, "Prime Minister and First Lord of the Treasury",
                 {"question": "Will the Prime Minister now admit welfare spending is rising?",
                  "answer": "We will not reduce the welfare bill this Parliament because we are protecting young people."},
                 [("We will not reduce the welfare bill this Parliament.",
                   "We will not reduce the welfare bill this Parliament", "welfare", "context", True)],
                 qas=[("Is welfare spending rising?", "Yes, explained why", "clear_reply", None),
                      ("Will you apologise?", "Ignored", "clear_non_reply", "Declining")])

QUESTIONS_DHSC = sitting("2026-11-20-oral-questions-health", "Wes Streeting", 4504, "Secretary of State for Health and Social Care",
                         {"question": "What is the waiting list?", "answer": "The waiting list has fallen for six months in a row."},
                         [("The waiting list has fallen for six months.", "The waiting list has fallen", "health", "supported", True)],
                         qas=[("What is the waiting list?", "Fallen", "clear_reply", None)])


class FakeSource:
    def __init__(self, sittings: dict[str, list[dict]]):
        self.data = sittings
        self.reads = 0

    def sessions(self):
        return list(self.data)

    def events(self, session):
        self.reads += 1
        return self.data[session]

    def signature(self, session):
        return str(len(self.data[session]))


def memory_of(*sittings, embedder=None) -> Memory:
    data = {}
    for ev in sittings:
        data[ev[0]["session"]] = ev
    return Memory([FakeSource(data)], SqliteIndex(":memory:"), embedder, min_interval=0, embed_in_background=False)


def run(coro):
    return asyncio.run(coro)


class Records(unittest.TestCase):
    def test_kinds_flags_and_moments(self):
        docs = sitting_docs("2026-11-18-pmqs", PMQS_1, {"title": "PMQs", "date": "2026-11-18"})
        kinds = sorted(d.kind for d in docs)
        self.assertEqual(kinds, ["claim", "claim", "claim", "commitment", "qa", "turn", "turn"])   # no chair turn
        by = {d.ref: d for d in docs}
        self.assertEqual(by["c_a_1"].verdict, "supported")
        self.assertEqual(by["c_a_2"].verdict, "contradicted")
        self.assertIsNone(by["c_a_3"].verdict)                 # not final yet
        self.assertTrue(by["qa_1"].evasion)
        self.assertEqual(by["qa_1"].speaker_key, "andyburnham")   # the one who answered
        self.assertEqual(by["qa_1"].asker_key, "kemibadenoch")
        self.assertEqual(by["qa_1"].t, 100.0)                   # opens at the question
        self.assertTrue(by["t_a"].commitment)
        self.assertEqual(by["t_a"].chapter_id, "ch_1")
        self.assertEqual(by["t_a"].topic_id, "welfare")         # a speech takes its claims' first topic
        self.assertEqual(by["c_a_1"].member_id, 1427)
        self.assertEqual(by["c_a_1"].department, "Prime Minister's Office")
        self.assertEqual(by["c_a_1"].link(), "/?session=2026-11-18-pmqs&t=141")

    def test_reset_drops_what_came_before(self):
        events = PMQS_1 + [{"type": "session.reset", "session": "2026-11-18-pmqs"}] + PMQS_1[:4]
        docs = sitting_docs("2026-11-18-pmqs", events)
        self.assertEqual(sorted(d.ref for d in docs), ["t_a", "t_q"])

    def test_retracted_claims_and_qas_are_gone(self):
        events = PMQS_1 + [{"type": "claim.retract", "id": "c_a_2", "session": "x"}, {"type": "qa.retract", "id": "qa_1", "session": "x"}]
        refs = {d.ref for d in sitting_docs("2026-11-18-pmqs", events)}
        self.assertNotIn("c_a_2", refs)
        self.assertNotIn("qa_1", refs)

    def test_departments(self):
        self.assertEqual(department_of("Secretary of State for Health and Social Care"), "Health and Social Care")
        self.assertEqual(department_of("Chancellor of the Exchequer"), "Treasury")
        self.assertEqual(department_of("Minister of State (Home Office)"), "Home Office")
        self.assertEqual(department_of("Parliamentary Secretary", "Oral questions: Cabinet Office"), "Cabinet Office")
        self.assertIsNone(department_of(None))

    def test_final_verdict(self):
        self.assertIsNone(final_verdict({"status": "unverified", "summary": "Checking sources."}))
        self.assertEqual(final_verdict({"status": "weird", "final": True}), "unverified")


class Search(unittest.TestCase):
    def setUp(self):
        self.m = memory_of(PMQS_1, PMQS_2, QUESTIONS_DHSC)
        self.m.refresh(force=True)

    def search(self, q="", **f):
        return run(self.m.search(q, Filters.from_params(f), limit=50))

    def test_counts(self):
        st = self.m.index.stats()
        self.assertEqual(st["sittings"], 3)
        self.assertEqual(st["by_kind"]["qa"], 4)

    def test_fulltext_with_stemming_and_snippet(self):
        res = self.search("placement")                 # stems to placements
        self.assertGreater(res["total"], 0)
        self.assertTrue(any(p["hit"] for r in res["results"] for p in r["snippet"]))
        self.assertTrue(all(r["link"].startswith("/?session=") and "&t=" in r["link"] for r in res["results"]))

    def test_and_then_or(self):
        self.assertGreater(self.search("welfare zebra")["total"], 0)      # no doc has both: falls back to any
        both = self.search("welfare bill")["results"]
        self.assertTrue(all("welfare" in r["text"].lower() for r in both))

    def test_hostile_queries_do_not_break(self):
        for q in ['"', 'NEAR(a b)', "welfare OR", "a* AND -b", "'", "(((", "Ünïcode café"]:
            self.search(q)
        self.assertIn('"near"', to_fts("NEAR(a b)"))

    def test_filters(self):
        self.assertEqual({r["speaker_key"] for r in self.search("", speaker="Wes Streeting")["results"]}, {"wesstreeting"})
        self.assertEqual({r["verdict"] for r in self.search("", verdict="contradicted")["results"]}, {"contradicted"})
        ev = self.search("", evasion="1")["results"]
        self.assertEqual({r["quality"] for r in ev}, {"ambivalent", "clear_non_reply"})
        self.assertEqual({r["kind"] for r in self.search("", commitment="1")["results"]}, {"commitment", "turn"})
        self.assertEqual({r["date"] for r in self.search("", **{"from": "2026-11-19", "to": "2026-11-21"})["results"]}, {"2026-11-20"})
        self.assertEqual({r["session"] for r in self.search("welfare", session="2026-11-25-pmqs")["results"]}, {"2026-11-25-pmqs"})
        self.assertEqual({r["topic_id"] for r in self.search("", topic="Health", kind="claim")["results"]}, {"health"})
        self.assertEqual(self.search("", chapter="ch_1", session="2026-11-18-pmqs")["total"], 7)
        # a question asked by someone counts for them too
        self.assertIn("qa", {r["kind"] for r in self.search("", speaker="kemibadenoch")["results"]})

    def test_facets(self):
        f = self.m.index.facets()
        self.assertEqual(f["dates"], {"from": "2026-11-18", "to": "2026-11-25"})
        self.assertIn("andyburnham", {s["key"] for s in f["speakers"]})
        self.assertEqual(f["verdicts"]["contradicted"], 1)

    def test_only_changed_sittings_are_reindexed(self):
        src = self.m.sources[0]
        before = src.reads
        self.assertEqual(self.m.refresh(force=False)["indexed"], 0)
        self.assertEqual(src.reads, before)
        src.data["2026-11-25-pmqs"] = PMQS_2 + [{"type": "turn", "id": "t_new", "session": "2026-11-25-pmqs", "speaker": "Andy Burnham",
                                                "side": "government", "t_start": 300, "t_end": 310, "text": "A new speech on zebras."}]
        self.assertEqual(self.m.refresh()["indexed"], 1)
        self.assertEqual(self.search("zebras")["total"], 1)

    def test_hybrid_with_fake_vectors(self):
        async def fake(texts):     # two dimensions: about welfare or not
            return [[1.0, 0.0] if "welfare" in t.lower() else [0.0, 1.0] for t in texts], 10 * len(texts)
        with tempfile.TemporaryDirectory() as tmp:
            m = memory_of(PMQS_1, PMQS_2, embedder=Embedder(Path(tmp) / "e.sqlite3", embed=fake))
            m.refresh(force=True)
            self.assertGreater(run(m.embed_pending()), 0)
            self.assertEqual(run(m.embed_pending()), 0)          # cached: nothing sent twice
            res = run(m.search("benefits for claimants of welfare", Filters(), semantic=True, min_similarity=0.5))
            self.assertEqual(res["mode"], "hybrid")
            self.assertIn("welfare", res["results"][0]["text"].lower())
            # the cache survives a restart
            again = Embedder(Path(tmp) / "e.sqlite3", embed=fake)
            self.assertEqual(len(again.cached(["Andy Burnham: x"])), 0)

    def test_hub_source_uses_the_public_api(self):
        hub = Hub()
        hub.publish(PMQS_1)
        m = Memory([HubSource(hub)], SqliteIndex(":memory:"), None, min_interval=0, embed_in_background=False)
        self.assertEqual(m.refresh()["indexed"], 1)
        hub.publish([{"type": "turn", "id": "t_more", "session": "2026-11-18-pmqs", "speaker": "Andy Burnham",
                      "side": "government", "t_start": 400, "t_end": 410, "text": "More about apprenticeships."}])
        self.assertEqual(m.refresh()["indexed"], 1)
        self.assertEqual(run(m.search("apprenticeships", Filters()))["total"], 1)

    def test_log_source_keeps_the_fullest_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            thin, full = Path(tmp) / "a.jsonl", Path(tmp) / "b.sqlite3"
            import json
            thin.write_text("\n".join(json.dumps(e) for e in PMQS_1[:4]))
            hub = Hub(full)
            hub.publish(PMQS_1)
            hub.close()
            src = LogSource([full, thin])
            self.assertEqual(len(src.events("2026-11-18-pmqs")), len(PMQS_1))


class Chat(unittest.TestCase):
    def setUp(self):
        self.m = memory_of(PMQS_1, PMQS_2, QUESTIONS_DHSC)
        self.m.refresh(force=True)

    def test_validate_keeps_only_supported_sentences(self):
        docs = self.m.index.docs(Filters(session=["2026-11-18-pmqs"], kind=["commitment"]))
        kept, dropped = chat.validate({"sentences": [
            {"text": "He promised 25,000 work placements.", "sources": [1]},
            {"text": "He promised 40,000 placements.", "sources": [1]},       # figure not in the source
            {"text": "Uncited sentence.", "sources": []},
            {"text": "Cites a source it was not given.", "sources": [7]},
        ]}, docs)
        self.assertEqual(kept, [{"text": "He promised 25,000 work placements.", "cites": [1]}])
        self.assertEqual(len(dropped), 3)

    def test_ask_links_every_citation_to_its_moment(self):
        seen = {}

        async def llm(system, user):
            seen["user"] = user
            return {"abstain": False, "reason": "", "sentences": [{"text": "The PM dodged the welfare question.", "sources": [1]}]}, \
                   {"prompt_tokens": 1000, "completion_tokens": 100}
        out = run(chat.ask(self.m, "Which questions were dodged?", chat.Scope("all"), llm=llm))
        self.assertFalse(out["abstained"])
        first = out["sources"][0]
        self.assertEqual(first["kind"], "qa")                        # the intent pulled the evasive answers first
        self.assertTrue(first["cited"])
        self.assertRegex(first["link"], r"^/\?session=.+&t=\d+$")
        self.assertIn("[1]", seen["user"])
        self.assertAlmostEqual(out["cost_usd"], 1000 * 0.4e-6 + 100 * 2e-6, places=6)

    def test_ask_abstains_without_support(self):
        async def llm(system, user):
            return {"abstain": False, "sentences": [{"text": "Inflation will be 2% in 2027.", "sources": [1]}]}, {}
        out = run(chat.ask(self.m, "What is the inflation forecast for 2027?", chat.Scope("all"), llm=llm))
        self.assertTrue(out["abstained"])
        self.assertEqual(out["sentences"], [])

    def test_scope_limits_sources(self):
        async def llm(system, user):
            return {"abstain": True, "reason": "nothing", "sentences": []}, {}
        out = run(chat.ask(self.m, "welfare", chat.Scope("session", session="2026-11-25-pmqs"), llm=llm))
        self.assertEqual({s["session"] for s in out["sources"]}, {"2026-11-25-pmqs"})
        out = run(chat.ask(self.m, "waiting list", chat.Scope("speaker", speaker="wesstreeting"), llm=llm))
        self.assertEqual({s["speaker_key"] for s in out["sources"]}, {"wesstreeting"})
        out = run(chat.ask(self.m, "anything", chat.Scope("chapter", session="2026-11-18-pmqs", chapter="nope"), llm=llm))
        self.assertTrue(out["abstained"])
        self.assertEqual(out["sources"], [])


class Consistency(unittest.TestCase):
    def setUp(self):
        self.m = memory_of(PMQS_1, PMQS_2)
        self.m.refresh(force=True)

    def test_said_before_finds_the_earlier_statement(self):
        out = consistency.said_before(self.m, "2026-11-25-pmqs")
        self.assertIn("c_a_1", out["claims"])
        earlier = out["claims"]["c_a_1"]["earlier"][0]
        self.assertEqual(earlier["date"], "2026-11-18")
        self.assertRegex(earlier["link"], r"session=2026-11-18-pmqs&t=\d+")
        self.assertEqual(consistency.said_before(self.m, "2026-11-18-pmqs")["claims"], {})   # nothing before the first

    def test_quote_in(self):
        text = "We will not reduce the welfare bill this Parliament, because we are protecting young people."
        self.assertTrue(consistency.quote_in("we will not reduce the welfare bill this parliament", text))
        self.assertTrue(consistency.quote_in("We will not reduce the welfare bil this Parliament", text))   # a slip
        self.assertFalse(consistency.quote_in("We will cut the welfare bill this Parliament", text))
        self.assertFalse(consistency.quote_in("short", text))

    def test_contradiction_needs_both_quotes(self):
        calls = []

        async def llm(system, user):
            calls.append(user)
            return {"relation": "contradiction", "earlier": 1, "current_quote": "We will not reduce the welfare bill this Parliament",
                    "earlier_quote": "We will get the welfare bill down by getting young people into work",
                    "explanation": "Opposite positions on the welfare bill."}, {"prompt_tokens": 500, "completion_tokens": 80}

        async def invented(system, user):
            return {"relation": "contradiction", "earlier": 1, "current_quote": "We will never cut anything at all",
                    "earlier_quote": "We will get the welfare bill down", "explanation": "x"}, {}

        with tempfile.TemporaryDirectory() as tmp:
            out = run(consistency.record(self.m, "2026-11-25-pmqs", "c_a_1", None, llm=llm, cache_dir=Path(tmp)))
            c = out["consistency"]
            self.assertEqual(c["relation"], "contradiction")
            self.assertTrue(c["flag"] and c["verified_quotes"])
            self.assertEqual(c["earlier"]["link"], "/?session=2026-11-18-pmqs&t=141")
            again = run(consistency.record(self.m, "2026-11-25-pmqs", "c_a_1", None, llm=llm, cache_dir=Path(tmp)))
            self.assertTrue(again["consistency"]["cached"])
            self.assertEqual(len(calls), 1)                          # cached: one model call
        with tempfile.TemporaryDirectory() as tmp:
            out = run(consistency.record(self.m, "2026-11-25-pmqs", "c_a_1", None, llm=invented, cache_dir=Path(tmp)))
            self.assertEqual(out["consistency"]["relation"], "unsure")    # a quote not in the text: no flag
            self.assertFalse(out["consistency"]["flag"])

    def test_no_check_without_an_earlier_statement(self):
        async def llm(system, user):
            raise AssertionError("must not be called")
        out = run(consistency.record(self.m, "2026-11-18-pmqs", "c_a_1", None, llm=llm))
        self.assertIsNone(out["consistency"])


class People(unittest.TestCase):
    def setUp(self):
        self.m = memory_of(PMQS_1, PMQS_2, QUESTIONS_DHSC)
        self.m.refresh(force=True)

    def test_evasion_board(self):
        board = people.evasion_board(self.m.index, min_answers=2)
        top = board["people"][0]
        self.assertEqual(top["key"], "andyburnham")
        self.assertEqual((top["answers"], top["evasive"], top["non_reply"]), (3, 2, 1))
        self.assertAlmostEqual(top["rate"], 0.667, places=3)
        self.assertEqual([s["date"] for s in top["series"]], ["2026-11-18", "2026-11-25"])
        streeting = next(r for r in board["people"] if r["key"] == "wesstreeting")
        self.assertFalse(streeting["ranked"])                        # one answer: listed, not ranked
        depts = {d["department"]: d for d in board["departments"]}
        self.assertEqual(depts["Health and Social Care"]["rate"], 0.0)

    def test_profile(self):
        class FakeParliament:
            async def votes_with_party(self, member_id, take=12):
                return [{"date": "2026-11-10", "title": "Welfare Bill", "vote": "No", "party_line": "Aye", "rebel": True}]
        p = run(people.profile(self.m, "Andy Burnham", FakeParliament()))
        self.assertEqual(p["member_id"], 1427)
        self.assertEqual(p["totals"]["sittings"], 2)
        self.assertEqual(p["verdicts"]["contradicted"], 1)
        self.assertEqual(p["evasion"]["answers"], 3)
        self.assertEqual(p["rebellions"], 1)
        self.assertEqual(len(p["commitments"]), 1)
        self.assertTrue(all(s["link"].startswith("/?session=") for s in p["sittings"]))
        self.assertIsNone(run(people.profile(self.m, "nobodyatall")))


if __name__ == "__main__":
    unittest.main()
