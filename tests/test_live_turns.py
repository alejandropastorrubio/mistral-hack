"""Executable tests for live speaker attribution & turn-building rules (despatch.live.turns)."""

from __future__ import annotations

import asyncio
import unittest

from despatch.contracts import TurnEvent
from despatch.live.feeds import FloorEntry, ParliamentLiveLog
from despatch.live.turns import CHAIR_MAX_WORDS, MIN_WORDS, SETTLE, Segment, TurnBuilder


def _entry(t: float, kind: str, label: str, name: str | None = None, party: str | None = None) -> FloorEntry:
    return FloorEntry(
        t=t,
        utc="2026-11-18T12:00:00Z",
        kind=kind,
        label=label,
        name=name,
        party=party,
    )


def _feed(entries: list[FloorEntry]) -> ParliamentLiveLog:
    log = ParliamentLiveLog(event_id="test", clip_start_utc="2026-11-18T12:00:00Z")
    log.entries = sorted(entries, key=lambda e: e.t)
    return log


def _builder(feed=None, voices=(), participant_parties=None, moderator=None, voice_policy="open"):
    opened, closed = [], []

    async def on_open(turn):
        opened.append(turn)

    async def on_close(turn, reason):
        closed.append((turn, reason))

    tb = TurnBuilder(
        session="test-session",
        feed=feed,
        voices=set(voices),
        next_id=lambda: f"t_{len(opened) + 1:04d}",
        side_of=lambda who: None,
        on_open=on_open,
        on_close=on_close,
        participant_parties=participant_parties,
        moderator=moderator,
        voice_policy=voice_policy,
    )
    return tb, opened, closed


class TurnBuilderResolutionTests(unittest.TestCase):
    def test_unknown_voice_uses_official_floor_holder(self):
        feed = _feed([_entry(10.0, "member", "Kemi Badenoch", name="Kemi Badenoch", party="Conservative")])
        tb, _, _ = _builder(feed=feed, voices={"Andy Burnham"})
        who = tb.resolve(Segment(t=12.0, voice="speaker_9", text=" hello"), now=15.0)
        self.assertEqual(who.name, "Kemi Badenoch")
        self.assertEqual(who.source, "annunciator")

    def test_voice_library_slip_overridden_when_owner_absent_from_feed(self):
        feed = _feed([_entry(10.0, "member", "Kemi Badenoch", name="Kemi Badenoch", party="Conservative")])
        tb, _, _ = _builder(feed=feed, voices={"Andy Burnham"})
        who = tb.resolve(Segment(t=12.0, voice="Andy Burnham", text=" hello"), now=15.0)
        self.assertEqual(who.name, "Kemi Badenoch")

    def test_voice_library_trusted_when_owner_near_in_feed(self):
        feed = _feed([
            _entry(8.0, "member", "Andy Burnham", name="Andy Burnham", party="Labour"),
            _entry(10.0, "member", "Kemi Badenoch", name="Kemi Badenoch", party="Conservative"),
        ])
        tb, _, _ = _builder(feed=feed, voices={"Andy Burnham"})
        who = tb.resolve(Segment(t=12.0, voice="Andy Burnham", text=" hello"), now=15.0)
        self.assertEqual(who.name, "Andy Burnham")
        self.assertEqual(who.source, "voice")

    def test_long_run_in_speaker_voice_attributed_to_floor_member(self):
        feed = _feed([_entry(10.0, "member", "Tim Farron", name="Tim Farron", party="Lib Dem")])
        tb, _, _ = _builder(feed=feed, voices={"Speaker"})
        short = tb.resolve(Segment(t=12.0, voice="Speaker", text=" Order", chair_run=2), now=15.0)
        self.assertEqual(short.kind, "chair")
        long_run = tb.resolve(
            Segment(t=14.0, voice="Speaker", text=" continuing", chair_run=CHAIR_MAX_WORDS + 1),
            now=16.0,
        )
        self.assertEqual(long_run.name, "Tim Farron")
        self.assertEqual(long_run.kind, "member")

    def test_procedure_entry_attributes_to_chair(self):
        feed = _feed([_entry(10.0, "procedure", "Division", name="Division")])
        tb, _, _ = _builder(feed=feed, voices=set())
        who = tb.resolve(Segment(t=12.0, voice="speaker_1", text=" Unlock"), now=15.0)
        self.assertEqual(who.kind, "chair")
        self.assertEqual(who.name, "Mr Speaker")

    def test_no_feed_no_voices_is_unidentified_member(self):
        tb, _, _ = _builder(feed=None, voices=set())
        who = tb.resolve(Segment(t=5.0, voice="speaker_3", text=" hello"), now=8.0)
        self.assertEqual(who.name, "Unidentified member")
        self.assertEqual(who.kind, "unknown")

    def test_handover_requires_min_words_without_feed_confirmation(self):
        async def run():
            tb, _, closed = _builder(
                feed=None,
                voices={"Alice", "Bob"},
                participant_parties={"Alice": "Side A", "Bob": "Side B"},
            )
            tb.add("Alice", "one two three four five", 1.0)
            await tb.advance(1.0 + SETTLE + 0.1)
            self.assertIsNotNone(tb.active)
            self.assertEqual(tb.active.who.name, "Alice")
            # Fewer than MIN_WORDS from Bob does not close Alice's turn
            tb.add("Bob", " ".join(["word"] * (MIN_WORDS - 1)), 2.0)
            await tb.advance(2.0 + SETTLE + 0.1)
            self.assertEqual(len(closed), 0)
            # Reaching MIN_WORDS from Bob triggers handover
            tb.add("Bob", " extra word now", 3.0)
            await tb.advance(3.0 + SETTLE + 0.1)
            self.assertEqual(len(closed), 1)
            event = TurnEvent.model_validate(closed[0][0])
            self.assertEqual(event.speaker, "Alice")
            self.assertEqual(tb.active.who.name, "Bob")

        asyncio.run(run())

    def test_mic_debate_unknown_voice_pairs_least_recently_heard_and_sticks(self):
        tb, _, _ = _builder(
            feed=None,
            voices={"Alice", "Bob"},
            participant_parties={"Alice": "For", "Bob": "Against"},
            voice_policy="closed",
        )
        first = tb.resolve(Segment(t=1.0, voice="Alice", text=" opening"), now=4.0)
        self.assertEqual(first.name, "Alice")
        tb.heard[first.key] = 1.0
        anon1 = tb.resolve(Segment(t=5.0, voice="anon_7", text=" reply"), now=8.0)
        self.assertEqual(anon1.name, "Bob")
        anon2 = tb.resolve(Segment(t=20.0, voice="anon_7", text=" later"), now=23.0)
        self.assertEqual(anon2.name, "Bob")


if __name__ == "__main__":
    unittest.main()
