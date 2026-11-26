"""Hansard correction pass (B4/C1): alignment, corrections and re-derived events, offline.

    uv run --no-sync python -m unittest src/despatch/live/test_hansard_pass.py
"""

import asyncio
import unittest
from datetime import date
from types import SimpleNamespace

from despatch.live import hansard_pass as h

HAIGH = ("We are exploring how greater public control can ensure our essential services work for the public, drawing on "
         "expertise across central regional and local government, business, civil society and academia, and its work will "
         "inform the ten year plan that will be published next month.")
DAVIES = ("Thousands of my constituents in Colne Valley rely on the water company that has poured sewage into our rivers "
          "for years, so will the Minister meet me and the Ilkley Clean River Group to discuss what public control would mean.")
SPEAKER = "Order. Order. I call the Leader of the Opposition to ask her question now please."


def record():
    url = "https://hansard.parliament.uk/Commons/2026-11-19/debates/X/CabinetOffice"
    return [
        h.Piece(4, "The Chancellor of the Duchy of Lancaster (Louise Haigh) (Lab)", HAIGH, url + "#contribution-A"),
        h.Piece(5, "Paul Davies (Colne Valley) (Lab)", DAVIES, url + "#contribution-B"),
        h.Piece(9, "Mr Speaker", SPEAKER, url + "#contribution-C"),
        h.Piece(4, "Louise Haigh", "I am grateful to my hon. Friend and of course I will meet him and the river group.", url + "#contribution-D"),
    ]


def turn(id, speaker, text, **kw):
    return {"type": "turn", "id": id, "session": "s", "speaker": speaker, "speaker_key": h.key(speaker) or "unknown",
            "side": "government", "t_start": float(id[2:]), "t_end": float(id[2:]) + 20, "text": text, **kw}


class Display(unittest.TestCase):
    def test_names_roles_parties(self):
        self.assertEqual(h.display("The Prime Minister (Andy Burnham)"), ("Andy Burnham", "The Prime Minister", None))
        self.assertEqual(h.display("Mrs Kemi Badenoch (North West Essex) (Con)"), ("Kemi Badenoch", None, "Conservative"))
        self.assertEqual(h.display("Mr Speaker")[1], "Mr Speaker")


class Plan(unittest.TestCase):
    def setUp(self):
        # what ASR heard: lower case, no punctuation, a word wrong; our speaker names are wrong for t_2
        self.turns = [
            turn("t_1", "Louise Haigh", HAIGH.lower().replace("ten year", "10-year").replace("essential", "essentials"),
                 speaker_status="probable"),
            turn("t_2", "Louise Haigh", DAVIES.replace(",", ""), speaker_status="probable"),
            turn("t_3", "Unidentified member", "hello there", speaker_key="unknown"),
        ]
        self.state = {"session": "s", "turns": self.turns,
                      "claims": [{"type": "claim", "id": "c_2", "turn_id": "t_2", "session": "s", "speaker": "Louise Haigh",
                                  "member_id": 4, "party": "Labour", "checkable": True}],
                      "qas": [{"type": "qa", "id": "q_1", "question_turn_id": "t_2", "answer_turn_id": "t_1",
                               "asker": "Louise Haigh", "answerer": "Louise Haigh", "session": "s"}],
                      "commitments": [], "insights": [{"turn_id": "t_2", "speaker_key": "louisehaigh", "id": "t_2"}]}
        self.events, self.report = h.plan(self.state, record(), ("Labour",), now="2026-11-20T10:00:00Z")
        self.by = {(e["type"], e["id"]): e for e in self.events}

    def test_confirms_a_right_speaker_and_shows_the_official_text(self):
        u = self.by[("turn.update", "t_1")]
        self.assertEqual(u["speaker_status"], "official")
        self.assertNotIn("previous_speaker", u)
        self.assertIn("ten year plan", u["official_text"])
        self.assertTrue(u["official_url"].endswith("#contribution-A"))
        self.assertGreaterEqual(u["differences"], 2)       # "10-year" and "essentials"

    def test_replaces_a_wrong_speaker(self):
        u = self.by[("turn.update", "t_2")]
        self.assertEqual((u["speaker"], u["member_id"], u["party"], u["side"]), ("Paul Davies", 5, "Labour", "government"))
        self.assertEqual(u["previous_speaker"], "Louise Haigh")
        self.assertEqual(self.report["speakers_changed"], 1)
        self.assertEqual(self.report["words_reattributed"], len(h.words(self.turns[1]["text"])))

    def test_leaves_a_turn_it_cannot_place(self):
        self.assertNotIn(("turn.update", "t_3"), self.by)
        self.assertEqual(self.report["turns_aligned"], 2)

    def test_rederives_claims_qas_and_insights(self):
        c = self.by[("claim", "c_2")]
        self.assertEqual((c["speaker"], c["member_id"], c["speaker_source"]), ("Paul Davies", 5, "hansard"))
        q = self.by[("qa", "q_1")]
        self.assertEqual((q["asker"], q["answerer"]), ("Paul Davies", "Louise Haigh"))
        self.assertEqual(self.by[("insight", "t_2")]["speaker_key"], "pauldavies")

    def test_summary_event(self):
        s = self.by[("hansard", "hansard")]
        self.assertEqual((s["record"], s["turns_aligned"], s["speakers_changed"]), ("official", 2, 1))
        self.assertEqual(s["differences"], self.report["differences"])
        self.assertTrue(s["url"].startswith("https://hansard.parliament.uk/"))

    def test_fold_after_pass(self):
        turns = h.apply_updates(self.turns, self.events)
        self.assertEqual([t["speaker"] for t in turns], ["Louise Haigh", "Paul Davies", "Unidentified member"])
        self.assertEqual(turns[1]["type"], "turn")


class MixedTurn(unittest.TestCase):
    def test_a_turn_spanning_two_speeches_keeps_the_majority_and_marks_where_each_starts(self):
        tail = " ".join(HAIGH.split()[-12:])
        t = turn("t_5", "Paul Davies", tail + " " + DAVIES)
        events, report = h.plan({"session": "s", "turns": [t]}, record(), ("Labour",))
        u = events[0]
        self.assertEqual(u["speaker_status"], "official")      # Davies holds most of it: confirmed, not replaced
        self.assertEqual([s["name"] for s in u["official_speakers"]], ["Paul Davies", "Louise Haigh"])
        starts = [b["at"] for b in u["official_boundaries"]]
        self.assertEqual(starts[0], 0)
        self.assertTrue(t["text"][starts[1]:].startswith("Thousands"))


class PollerTest(unittest.TestCase):
    def test_due_only_recent_commons_sittings_not_done(self):
        cfgs = [SimpleNamespace(id="a", date="2026-11-25", uk_commons=True, house="Commons"),
                SimpleNamespace(id="b", date="2026-11-10", uk_commons=True, house="Commons"),
                SimpleNamespace(id="c", date="2026-11-24", uk_commons=False, house="Congreso"),
                SimpleNamespace(id="d", date="2026-11-24", uk_commons=True, house="Commons")]
        p = h.Poller(sessions=lambda: cfgs, get_state=None, publish=None)
        p.done.add("d")
        self.assertEqual([c.id for c in p.due(date(2026, 11, 26))], ["a"])

    def test_skips_a_sitting_already_corrected(self):
        cfg = SimpleNamespace(id="a", date=date.today().isoformat(), uk_commons=True, house="Commons")
        published = []

        async def get_state(_):
            return {"turns": [{"id": "t"}], "hansard": {"record": "official"}}

        async def publish(events):
            published.append(events)

        p = h.Poller(sessions=lambda: [cfg], get_state=get_state, publish=publish)
        self.assertEqual(asyncio.run(p.once()), [])
        self.assertIn("a", p.done)
        self.assertEqual(published, [])


if __name__ == "__main__":
    unittest.main()
