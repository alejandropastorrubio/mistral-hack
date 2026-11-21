"""Live turns: Voxtral's words and voices + the official floor feed -> `turn` events.

Identity rules, per word, decided SETTLE seconds after it is heard (so the feed can catch up):
1. A voice from the voice library is trusted, unless the feed says someone else holds the floor and
   has not shown that voice's owner anywhere near: then it is a diarization slip and the feed wins.
2. An unknown voice takes the name of whoever holds the floor in the official feed.
3. With no feed, an unknown voice stays "Unidentified member".

A handover needs MIN_WORDS words from the new person, or the feed confirming it, so a stray
word does not split a turn. Long speeches are cut into passages (~70 s, at a sentence end)
so the analysis keeps pace with a monologue.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .feeds import FloorEntry, ParliamentLiveLog, key

SETTLE = 2.5          # seconds to wait for the feed before placing a word
MIN_WORDS = 4         # words that confirm a handover without the feed
PASSAGE = 70.0        # cut a monologue into passages of about this length
FEED_WINDOW = 15.0    # how close a feed entry must be to vouch for a voice


@dataclass
class Segment:
    t: float
    voice: str | None
    text: str


@dataclass
class Identity:
    name: str
    kind: str                    # member | chair | unknown
    source: str                  # annunciator | voice | none
    role: str | None = None
    constituency: str | None = None
    party: str | None = None
    member_id: int | None = None

    @property
    def key(self) -> str:
        return key(self.name) if self.kind != "unknown" else "unknown"

    @classmethod
    def from_entry(cls, e: FloorEntry) -> "Identity":
        return cls(name=e.name or e.label, kind=e.kind, source="annunciator", role=e.role,
                   constituency=e.constituency, party=e.party, member_id=e.member_id)


@dataclass
class Turn:
    id: str
    who: Identity
    t_start: float
    t_end: float
    text: str = ""
    continues: bool = False
    words: int = 0
    segments: list[Segment] = field(default_factory=list)

    def add(self, seg: Segment):
        self.text += seg.text
        self.t_end = max(self.t_end, seg.t)
        self.words += len(seg.text.split())
        self.segments.append(seg)


class TurnBuilder:
    def __init__(self, session, feed: ParliamentLiveLog | None, voices: set[str], next_id, side_of,
                 on_open, on_close, *, participant_parties=None, moderator=None, speaker_cues=()):
        self.session = session
        self.participant_parties = participant_parties or {}
        self.moderator = moderator
        self.speaker_cues = speaker_cues
        self.feed = feed
        self.voices = {key(v): v for v in voices}
        self.next_id = next_id
        self.side_of = side_of
        self.on_open = on_open
        self.on_close = on_close
        self.buffer: deque[Segment] = deque()
        self.active: Turn | None = None
        self.pending: list[tuple[Identity, Segment]] = []

    # -- identity ----------------------------------------------------------------
    def voice_identity(self, voice_key: str) -> Identity:
        name = self.voices[voice_key]
        if name == self.moderator:
            return Identity(name=name, kind="chair", source="voice", role="Moderator")
        if name in self.participant_parties:
            return Identity(name=name, kind="member", source="voice", role="Candidate", party=self.participant_parties[name])
        if self.feed:   # borrow role/constituency/party from the feed's last entry for that person
            for e in reversed(self.feed.entries):
                if e.kind in ("member", "chair") and key(e.name) == voice_key:
                    return Identity(name=e.name, kind=e.kind, source="voice", role=e.role,
                                    constituency=e.constituency, party=e.party)
        return Identity(name=name, kind="chair" if "speaker" in voice_key else "member", source="voice")

    def chair(self) -> Identity:
        return Identity(name="Mr Speaker", kind="chair", source="annunciator")

    def resolve(self, seg: Segment, now: float) -> Identity:
        for start, end, name in self.speaker_cues:
            if start <= seg.t < end:
                moderator = name == self.moderator
                return Identity(name=name, kind="chair" if moderator else "member", source="broadcast_cue",
                                role="Moderator" if moderator else "Candidate", party=self.participant_parties.get(name))
        official = self.feed.holder_at(seg.t, now) if self.feed else None
        vk = key(seg.voice) if seg.voice else ""
        if self.feed and official is None:
            # Nobody holds the floor: a division, its result or a point of order. The chair speaks.
            last = next((e for e in reversed(self.feed.revealed(min(seg.t, now))) if e.kind != "item"), None)
            if last is not None and last.kind == "procedure":
                return self.chair()
        if vk in self.voices:
            if official and key(official.name) != vk and not self.feed.mentioned_near(vk, seg.t, now, FEED_WINDOW):
                return Identity.from_entry(official)
            if self.feed and not official and not self.feed.mentioned_near(vk, seg.t, now, 900):
                return Identity(name="Unidentified member", kind="unknown", source="none")
            return self.voice_identity(vk)
        if official:
            return Identity.from_entry(official)
        return Identity(name="Unidentified member", kind="unknown", source="none")

    def guess(self, voice: str | None, t: float) -> Identity:
        """Immediate best guess for captions (before SETTLE)."""
        return self.resolve(Segment(t, voice, ""), t)

    # -- assembly ----------------------------------------------------------------
    def add(self, voice: str | None, text: str, t: float):
        self.buffer.append(Segment(t, voice, text))

    async def advance(self, now: float, settle: float = SETTLE):
        while self.buffer and self.buffer[0].t <= now - settle:
            await self._place(self.buffer.popleft(), now)

    def _confirmed(self, who: Identity, now: float) -> bool:
        words = sum(len(s.text.split()) for w, s in self.pending if w.key == who.key)
        if words >= MIN_WORDS:
            return True
        if self.feed and who.kind != "unknown":
            first = next(s for w, s in self.pending if w.key == who.key)
            return self.feed.mentioned_near(who.key, first.t, now, 6.0)
        return False

    async def _place(self, seg: Segment, now: float):
        who = self.resolve(seg, now)
        if self.active is None:
            await self._open(who, seg.t)
            self.active.add(seg)
            return
        if who.key == self.active.who.key:
            for _, held in self.pending:       # the "other voice" was a slip: keep it in this turn
                self.active.add(held)
            self.pending.clear()
            self.active.add(seg)
            if self.active.t_end - self.active.t_start >= PASSAGE and seg.text.rstrip().endswith((".", "?", "!")):
                await self.close("passage")
                await self._open(who, seg.t, continues=True)
            return
        self.pending = [(w, s) for w, s in self.pending if w.key == who.key] + [(who, seg)]
        if self._confirmed(who, now):
            held = [s for _, s in self.pending]
            self.pending.clear()
            await self.close("handover")
            await self._open(who, held[0].t)
            for s in held:
                self.active.add(s)

    async def _open(self, who: Identity, t: float, continues: bool = False):
        self.active = Turn(id=self.next_id(), who=who, t_start=t, t_end=t, continues=continues)
        await self.on_open(self.active)

    async def close(self, reason: str):
        turn, self.active = self.active, None
        if turn is None:
            return
        for _, held in self.pending:
            turn.add(held)
        self.pending.clear()
        if not turn.text.strip():
            return
        await self.on_close(self.event(turn, reason), turn)

    async def flush(self, now: float, reason: str):
        await self.advance(float("inf"))
        await self.close(reason)

    def event(self, turn: Turn, reason: str = "") -> dict:
        who = turn.who
        return {"type": "turn", "id": turn.id, "session": self.session, "speaker": who.name,
                "party": "Speaker" if who.kind == "chair" and not self.moderator else who.party, "member_id": who.member_id,
                "name_source": {"annunciator": "annunciator", "voice": "voice_reference", "broadcast_cue": "broadcast_cue"}.get(who.source, "unknown"),
                "t_start": round(turn.t_start, 1), "t_end": round(turn.t_end, 1), "text": turn.text.strip(),
                "pass": 1, "role": who.role, "constituency": who.constituency, "side": self.side_of(who),
                "speaker_key": who.key, "continues": turn.continues, "closed_by": reason}
