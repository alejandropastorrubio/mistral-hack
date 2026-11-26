"""D6 → F2: a verified contradiction is published once as a `consistency` event, and the alert rule fires on it."""
import unittest

from despatch.alerts.rules import Rule, SittingContext, match_event
from despatch.memory.api import contradiction_event, publish_contradiction


def record(relation="contradiction", verified=True):
    return {"claim": {"id": "c_9", "session": "s1", "speaker": "Jane Doe", "speaker_key": "janedoe", "topic": "Welfare",
                      "link": "/?session=s1&t=10"},
            "consistency": {"relation": relation, "verified_quotes": verified, "current_quote": "we will cut it",
                            "earlier_quote": "we will not cut it", "explanation": "Opposite positions on the same cut.",
                            "earlier": {"where": "Marx, PMQs", "date": "2026-11-11"}}}


class FakeHub:
    def __init__(self):
        self.events = []

    def session_events(self, session):
        return [e for e in self.events if e.get("session") == session]

    def publish(self, events):
        self.events.extend(events)


class ConsistencyAlertTest(unittest.TestCase):
    def test_only_verified_contradictions(self):
        self.assertIsNotNone(contradiction_event(record()))
        self.assertIsNone(contradiction_event(record(verified=False)))
        self.assertIsNone(contradiction_event(record(relation="shift")))

    def test_published_once_and_alerts(self):
        hub = FakeHub()
        publish_contradiction(hub, record())
        publish_contradiction(hub, record())              # asked again (cached): not published twice
        self.assertEqual(len(hub.events), 1)
        ev = hub.events[0]
        matches = match_event(Rule(triggers=["contradiction"]), ev, SittingContext("s1"))
        self.assertEqual(len(matches), 1)
        self.assertIn("contradicts their own record", matches[0].text if hasattr(matches[0], "text") else str(matches[0]))


if __name__ == "__main__":
    unittest.main()
