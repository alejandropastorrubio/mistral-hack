import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from despatch.live import catalog, sessions
from despatch.live.feeds import ParliamentLiveLog, parse_label
from despatch.live.turns import Segment
from tests.test_live_turns import _builder


def header(stamp, text):
    return f'<span data-time="2025-12-05T10:00:{stamp:02d}Z"></span><header class="stack-item"><h4>{text}</h4></header>'


class LordsFeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_log_agenda_and_speaker_changes_use_broadcast_time(self):
        body = "".join([
            header(0, "Legislation: Dogs (Protection of Livestock) (Amendment) Bill - third reading"),
            header(4, "Legislation: Bill Do Now Pass.<br /><br />Baroness Coffey (Conservative)"),
            header(16, "Lord Colgrain (Conservative)"),
            header(22, "Deputy Lord Speaker.<br/><br/>Lord Russell of Liverpool (Crossbench)"),
            header(32, "Deputy Chair of Committees."),
        ])
        start = "2025-12-05T10:00:00Z"
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=body))) as http:
            feed = await ParliamentLiveLog("event", start, "Lords").load(http)
            with patch.object(catalog, "video_metadata", AsyncMock(return_value=(datetime.fromisoformat(start),
                                                                                "House of Lords"))):
                agenda = await catalog.agenda(http, "event")
        self.assertEqual(agenda["house"], "House of Lords")
        self.assertEqual(agenda["items"][0]["speakers"], ["Baroness Coffey", "Lord Colgrain"])
        self.assertIsNone(feed.holder_at(8, 3))
        self.assertEqual(feed.holder_at(18, 10).name, "Baroness Coffey")
        self.assertEqual(feed.holder_at(22, 22).role, "Deputy Lord Speaker")
        self.assertEqual(feed.holder_at(32, 32).name, "Deputy Chair of Committees")
        builder, _, closed = _builder(feed=feed, moderator="Lord Speaker")
        for t, words in [(6, "I move that the bill do now pass."), (18, "My Lords, I welcome this bill.")]:
            builder.add("speaker_1", words, t)
            await builder.advance(t + 3)
        await builder.flush(21, "end of recording")
        self.assertEqual([(ev["speaker"], ev["name_source"]) for ev, _ in closed],
                         [("Baroness Coffey", "annunciator"), ("Lord Colgrain", "annunciator")])
        self.assertEqual(builder.resolve(Segment(24, None, ""), 24).kind, "chair")

    def test_peer_titles_roles_and_headings(self):
        for name, party in [("The Lord Bishop of Norwich", "Bishops"), ("Earl Howe", "Conservative"),
                            ("The Earl of Effingham", "Conservative"), ("Baroness O’Loan", "Crossbench")]:
            self.assertEqual(parse_label(f"{name} ({party})", lords=True),
                             {"kind": "member", "name": name, "party": party, "role": None})
        office = "Captain of the King's Bodyguard (HM Household) (Deputy Chief Whip, House of Lords)"
        peer = parse_label(f"Baroness Wheeler, {office} (Labour)", lords=True)
        self.assertEqual((peer["name"], peer["role"], peer["party"]), ("Baroness Wheeler", office, "Labour"))
        for label in ("Lord Chancellor Bill (Amendment)", "Debate on Lord Russell (Crossbench)"):
            self.assertEqual(parse_label(label, lords=True)["kind"], "item")
        self.assertEqual(parse_label("Division", lords=True)["kind"], "procedure")
        commons = parse_label("Sir Edward Leigh MP (Gainsborough, Conservative)")
        self.assertEqual(commons["constituency"], "Gainsborough")

    def test_legacy_catalog_session_drops_only_commons_defaults(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(sessions, "IMPORTED", Path(temp)):
            config = sessions.SessionConfig(
                id="session", title="Debate", house="House of Lords", date="2019-01-16",
                clip_start_utc="2019-01-16T12:00:00Z", video="debate.mp4", parliamentlive_event="event",
                chair="John Bercow", government_parties=("Conservative",), briefing="Debate", imported=True,
                voice_refs={"Mr Speaker": sessions.BERCOW, "Earl Howe": ("example.mp4", 2, 8)},
            )
            config.save()
            loaded = sessions.load_imported()["session"]
            self.assertFalse(loaded.uk_commons)
            self.assertEqual(loaded.chair, "Lord Speaker")
            self.assertEqual(loaded.voice_refs, {"Earl Howe": ("example.mp4", 2, 8)})
            self.assertTrue(json.loads((Path(temp) / "session.json").read_text())["uk_commons"])
