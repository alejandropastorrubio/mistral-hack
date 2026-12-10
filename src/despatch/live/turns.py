"""Live turns: Voxtral's words and voices + the official floor feed -> `turn` events.

Identity rules, per word, decided SETTLE seconds after it is heard (so the feed can catch up):
1. A voice from the voice library is trusted, unless the feed says someone else holds the floor and
   has not shown that voice's owner anywhere near: then it is a diarization slip and the feed wins.
2. An unknown voice takes the name of whoever holds the floor in the official feed.
3. With no feed, an unknown voice stays "Unidentified member", keyed by Voxtral's anonymous label
   ("cluster:speaker_2") so two strangers never merge into one turn. Only a closed sitting (everyone
   who speaks is enrolled, e.g. our own mic debates) pairs an anonymous label with an enrolled voice.

A handover needs MIN_WORDS words from the new person, or the feed confirming it, so a stray
word does not split a turn. Long speeches are cut into passages (~70 s, at a sentence end)
so the analysis keeps pace with a monologue.
"""

from __future__ import annotations

import math
import os
import re
from collections import deque
from dataclasses import dataclass, field, replace

from despatch.text import cjk_char_count, ends_sentence, is_cjk, name_key, token_count

from .feeds import FloorEntry, ParliamentLiveLog

SETTLE = 2.5          # seconds to wait for the feed before placing a word
MIN_WORDS = 4         # words/tokens that confirm a handover without the feed
PASSAGE = 70.0        # cut a monologue into passages of about this length
FEED_WINDOW = 15.0    # how close a feed entry must be to vouch for a voice
CHAIR_CONFIRM = 8     # words/tokens in the Speaker's voice before the chair takes over (unless "Order")
CHAIR_MAX_WORDS = 12  # the chair speaks in short bursts; longer runs in "its voice" are someone else
# Voxtral zh realtime output has no punctuation; flush unpunctuated CJK turns after a silence gap
# (default 3.0 s) or once the active turn reaches this many CJK characters (default 180, ~40-50 s).
CJK_SILENCE_GAP = float(os.getenv("DESPATCH_CJK_SILENCE_GAP", "3.0"))
CJK_FLUSH_CHARS = int(os.getenv("DESPATCH_CJK_FLUSH_CHARS", "180"))
# Voxtral's anonymous diarization labels ("speaker_1", "SPEAKER_02", "speaker-0"). Their name_key is
# "speaker", the same as "Mr Speaker": they must never be read as the chair's enrolled voice.
_ANON_VOICE_RE = re.compile(r"^speaker[_-]?\d+$", re.IGNORECASE)


def is_unknown_speaker_key(key: str | None) -> bool:
    """An unidentified speaker: no one to credit with a position, a history or a side."""
    return not key or key == "unknown" or key.startswith("cluster:")


@dataclass
class Segment:
    t: float
    voice: str | None
    text: str
    chair_run: int = 0     # words in the Speaker's voice in a row, up to and including this one


@dataclass
class Identity:
    name: str
    kind: str                    # member | chair | unknown
    source: str                  # annunciator | voice | voice_paired | broadcast_cue | script | none
    role: str | None = None
    constituency: str | None = None
    party: str | None = None
    member_id: int | None = None
    cluster_id: str | None = None   # unknown speakers: Voxtral's anonymous voice label, if any

    @property
    def key(self) -> str:
        if self.kind != "unknown":
            return name_key(self.name)
        return f"cluster:{self.cluster_id}" if self.cluster_id else "unknown"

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
        self.words += token_count(seg.text)
        self.segments.append(seg)


class TurnBuilder:
    def __init__(self, session, feed: ParliamentLiveLog | None, voices: set[str], next_id, side_of,
                 on_open, on_close, *, participant_parties=None, moderator=None, speaker_cues=(),
                 cjk_silence_gap: float | None = None, cjk_flush_chars: int | None = None,
                 voice_policy: str = "open", participant_roles: dict[str, str] | None = None,
                 unknown_label: str = "Unidentified member", voice_numbers: dict[str, int] | None = None):
        if voice_policy not in ("open", "closed"):
            raise ValueError(f"voice_policy must be 'open' or 'closed', not {voice_policy!r}")
        self.session = session
        self.voice_policy = voice_policy
        self.participant_parties = participant_parties or {}
        self.participant_roles = participant_roles or {}
        self.unknown_label = unknown_label
        self.voice_numbers = voice_numbers
        self.moderator = moderator
        self.speaker_cues = speaker_cues
        self.feed = feed
        self.cjk_silence_gap = CJK_SILENCE_GAP if cjk_silence_gap is None else cjk_silence_gap
        self.cjk_flush_chars = CJK_FLUSH_CHARS if cjk_flush_chars is None else cjk_flush_chars

        self.voices = {name_key(v): v for v in voices}
        self._voice_names = set(voices)
        self.next_id = next_id
        self.side_of = side_of
        self.on_open = on_open
        self.on_close = on_close
        self.buffer: deque[Segment] = deque()
        self.active: Turn | None = None
        self.pending: list[tuple[Identity, Segment]] = []
        self.last_key: str | None = None
        self.chair_run = 0               # consecutive words heard in the Speaker's voice
        self.voice_map: dict[str, str] = {}   # mic debates: Voxtral's anonymous voice label -> participant
        self.heard: dict[str, float] = {}     # participant key -> last time heard
        self.last_seg_t = float("-inf")
        # rehearsed debates: who speaks follows the script; a new voice after a pause moves it on
        self.script: list[str] = []
        self.assign: list[tuple[float, str]] = []      # (from time, participant name)
        self.script_idx = -1
        self.cur_label: str | None = None
        self.run: list | None = None
        self.last_add_t = float("-inf")

    # -- identity ----------------------------------------------------------------
    def _voice_key(self, voice: str | None) -> str:
        """The voice-library key for a Voxtral voice label; "" for no voice or an anonymous label
        ("speaker_1"), unless someone was actually enrolled under that exact label."""
        if not voice:
            return ""
        if _ANON_VOICE_RE.fullmatch(voice.strip()) and voice not in self._voice_names:
            return ""
        return name_key(voice)

    def voice_identity(self, voice_key: str) -> Identity:
        name = self.voices[voice_key]
        if name == self.moderator:
            return Identity(name=name, kind="chair", source="voice", role="moderator")
        if name in self.participant_parties or name in self.participant_roles:
            return Identity(name=name, kind="member", source="voice", role=self.participant_roles.get(name),
                            party=self.participant_parties.get(name))
        if self.feed:   # borrow role/constituency/party from the feed's last entry for that person
            for e in reversed(self.feed.entries):
                if e.kind in ("member", "chair") and name_key(e.name) == voice_key:
                    return Identity(name=e.name, kind=e.kind, source="voice", role=e.role,
                                    constituency=e.constituency, party=e.party)
        return Identity(name=name, kind="chair" if "speaker" in voice_key else "member", source="voice")

    def unidentified(self, seg: Segment) -> Identity:
        if self.voice_numbers is not None and seg.voice:
            cluster = seg.voice
            if seg.voice in self._voice_names:
                cluster = f"ref_{sorted(self._voice_names).index(seg.voice)}"
            number = self.voice_numbers.get(cluster)
            if number is None:
                number = max(self.voice_numbers.values(), default=0) + 1
                self.voice_numbers[cluster] = number
            return Identity(name=f"Speaker {number}", kind="unknown", source="none", cluster_id=cluster)
        return Identity(name=self.unknown_label, kind="unknown", source="none", cluster_id=seg.voice)

    def chair(self) -> Identity:
        name = "Lord Speaker" if getattr(self.feed, "lords", False) else "Mr Speaker"
        return Identity(name=name, kind="chair", source="annunciator")

    def resolve(self, seg: Segment, now: float, commit: bool = True) -> Identity:
        if self.script and self.assign:
            return self.scripted_identity(seg)
        for start, end, name in self.speaker_cues:
            if start <= seg.t < end:
                moderator = name == self.moderator
                return Identity(name=name, kind="chair" if moderator else "member", source="broadcast_cue",
                                role="moderator" if moderator else self.participant_roles.get(name),
                                party=self.participant_parties.get(name))
        official = self.feed.holder_at(seg.t, now) if self.feed else None
        if self.voice_numbers is not None and not official:
            return self.unidentified(seg)
        vk = self._voice_key(seg.voice)
        if self.feed and official is None:
            # Nobody holds the floor: a division, its result or a point of order. The chair speaks.
            last = next((e for e in reversed(self.feed.revealed(min(seg.t, now))) if e.kind != "item"), None)
            if last is not None and last.kind == "procedure":
                return self.chair()
        if vk in self.voices:
            if vk == "speaker":
                # The chair speaks in short bursts (calls, "Order!") that the log never records. A long run
                # in the "Speaker's voice" while a member holds the floor is an unknown voice that Voxtral
                # matched to the closest reference: the member speaking.
                if seg.chair_run > CHAIR_MAX_WORDS and official and official.kind == "member":
                    return Identity.from_entry(official)
                return self.chair()
            if official and name_key(official.name) != vk and not self.feed.mentioned_near(vk, seg.t, now, FEED_WINDOW):
                return Identity.from_entry(official)
            if self.feed and not official and not self.feed.mentioned_near(vk, seg.t, now, 900):
                return self.unidentified(seg)
            return self.voice_identity(vk)
        if official:
            return Identity.from_entry(official)
        if not self.feed and self.voice_policy == "closed" and self.voices and seg.voice:
            return self.debate_identity(seg, commit)
        return self.unidentified(seg)

    def debate_identity(self, seg: Segment, commit: bool = True) -> Identity:
        """A closed sitting (no official log, everyone who speaks is enrolled). Voxtral names a voice when it
        matches an enrolled sample; otherwise it gives an anonymous label. A new label means Voxtral heard a
        *different* voice, so it is paired with the participant heard least recently (never the one speaking
        now). The pairing sticks. With fewer than two non-chair participants there is no real choice to make,
        so the voice stays unidentified rather than collapsing onto the only enrolled person."""
        non_chair = [k for k, name in self.voices.items()
                     if k != "speaker" and "speaker" not in k and name != self.moderator]
        if len(non_chair) < 2:
            return self.unidentified(seg)
        if seg.voice not in self.voice_map:
            current = self.active.who.key if self.active and self.active.who.kind != "unknown" else self.last_key
            taken = set(self.voice_map.values())
            options = [k for k in non_chair if k != current] or list(non_chair)
            # prefer people Voxtral has not already paired with another label, then the least recently heard
            options.sort(key=lambda k: (k in taken, self.heard.get(k, -1)))
            if not options:
                return self.unidentified(seg)
            choice = options[0]
            if not commit:
                return replace(self.voice_identity(choice), source="voice_paired")
            self.voice_map[seg.voice] = choice
        return replace(self.voice_identity(self.voice_map[seg.voice]), source="voice_paired")

    def guess(self, voice: str | None, t: float) -> Identity:
        """Immediate best guess for captions (before SETTLE)."""
        return self.resolve(Segment(t, voice, "", self.chair_run), t, commit=False)

    # -- assembly ----------------------------------------------------------------
    def follow_script(self, voice: str | None, text: str, t: float):
        words = token_count(text)
        gap = t - self.last_add_t
        self.last_add_t = t
        if not self.assign:
            self.script_idx = 0
            self.assign.append((t - 0.1, self.script[0]))
            self.cur_label = voice
            return
        if self.cur_label is None:
            self.cur_label = voice
            return
        if voice == self.cur_label or voice is None:
            self.run = None
            return
        if self.run and self.run[0] == voice:
            self.run[2] += words
        elif gap >= 0.6 or self.run is None:
            self.run = [voice, t, words]
        if self.run and self.run[2] >= MIN_WORDS and self.script_idx + 1 < len(self.script):
            self.script_idx += 1
            self.assign.append((self.run[1] - 0.05, self.script[self.script_idx]))
            self.cur_label, self.run = voice, None

    def force(self, name: str, t: float):
        """The operator says who is speaking now (rehearsed debates)."""
        if name in self.script:
            self.script_idx = self.script.index(name, max(0, self.script_idx)) if name in self.script[max(0, self.script_idx):] else self.script.index(name)
        self.assign.append((t, name))
        self.cur_label, self.run = None, None

    def scripted_identity(self, seg: Segment) -> Identity:
        name = self.assign[0][1]
        for t, who in self.assign:
            if t <= seg.t:
                name = who
        return Identity(name=name, kind="member", source="script")

    def add(self, voice: str | None, text: str, t: float):
        if self.script:
            self.follow_script(voice, text, t)
        self.chair_run = self.chair_run + token_count(text) if self._voice_key(voice) == "speaker" else 0
        self.buffer.append(Segment(t, voice, text, self.chair_run))

    def _should_silence_flush(self, t_ref: float) -> bool:
        return (
            self.active is not None
            and self.cjk_silence_gap > 0
            and is_cjk(self.active.text)
            and t_ref - self.active.t_end >= self.cjk_silence_gap
        )

    async def advance(self, now: float, settle: float = SETTLE):
        while self.buffer and self.buffer[0].t <= now - settle:
            await self._place(self.buffer.popleft(), now)
        if math.isfinite(now) and not self.buffer and self._should_silence_flush(now - settle):
            await self.close("silence", now)

    def _confirmed(self, who: Identity, now: float) -> bool:
        held = [s for w, s in self.pending if w.key == who.key]
        words = sum(token_count(s.text) for s in held)
        if who.source == "broadcast_cue":
            return True
        if who.kind == "chair":
            # Voxtral often files a few words of the speaker under the Speaker's voice. Cutting a speech
            # is worse than missing a two-word call, so the chair needs "Order" or a real run of words.
            return words >= CHAIR_CONFIRM or any(re.search(r"\border\b", s.text, re.I) for s in held)
        if words >= MIN_WORDS:
            return True
        if self.feed and who.kind != "unknown":
            first = next(s for w, s in self.pending if w.key == who.key)
            return self.feed.mentioned_near(who.key, first.t, now, 6.0)
        return False

    async def _place(self, seg: Segment, now: float):
        who = self.resolve(seg, now)
        if who.kind != "unknown":
            self.heard[who.key] = seg.t
        self.last_seg_t = seg.t
        if self.active is None:
            await self._open(who, seg.t)
            self.active.add(seg)
            if self.cjk_flush_chars > 0 and cjk_char_count(self.active.text) >= self.cjk_flush_chars:
                await self.close("cjk_cap", now)
            return
        if who.key == self.active.who.key:
            for _, held in self.pending:       # the "other voice" was a slip: keep it in this turn
                self.active.add(held)
            self.pending.clear()
            if self._should_silence_flush(seg.t):
                await self.close("silence", now)
                await self._open(who, seg.t)
            self.active.add(seg)
            if self.active.t_end - self.active.t_start >= PASSAGE and ends_sentence(seg.text):
                await self.close("passage", now)
                await self._open(who, seg.t, continues=True)
            elif self.cjk_flush_chars > 0 and cjk_char_count(self.active.text) >= self.cjk_flush_chars:
                await self.close("cjk_cap", now)
            return
        self.pending = [(w, s) for w, s in self.pending if w.key == who.key] + [(who, seg)]
        if self._confirmed(who, now):
            held = [s for _, s in self.pending]
            self.pending.clear()
            carried = await self.close("handover", now, continue_as=who)
            await self._open(who, (carried or held)[0].t)
            for s in carried + held:
                self.active.add(s)

    async def _open(self, who: Identity, t: float, continues: bool = False):
        # an unidentified voice never "continues": two strangers in a row are not one speech
        continues = who.kind != "unknown" and (continues or (self.last_key == who.key and who.kind != "chair"))
        self.active = Turn(id=self.next_id(), who=who, t_start=t, t_end=t, continues=continues)
        await self.on_open(self.active)

    async def close(self, reason: str, now: float = float("inf"), continue_as: Identity | None = None) -> list[Segment]:
        """Emit the active turn. If its repair ends with words of `continue_as` (the person taking over),
        those words are handed back so they open that person's turn instead of a separate fragment."""
        turn, self.active = self.active, None
        if turn is None:
            return []
        for _, held in self.pending:
            turn.add(held)
        self.pending.clear()
        if not turn.text.strip():
            return []
        was_chair = turn.who.kind == "chair"
        parts = self._repair(turn, now)
        carried: list[Segment] = []
        if continue_as and was_chair and parts and parts[-1].who.key == continue_as.key:
            carried = parts.pop().segments
        for part in parts:
            if not part.text.strip():
                continue
            if part.who.kind == "unknown":
                part.continues = False
            else:
                part.continues = part.continues or (self.last_key == part.who.key and part.who.kind != "chair")
            self.last_key = part.who.key
            await self.on_close(self.event(part, reason), part)
        return carried

    def _repair(self, turn: Turn, now: float = float("inf")) -> list[Turn]:
        """A long 'chair' turn is usually the chair calling someone, then that member speaking with a
        voice Voxtral filed under the Speaker. Split it where the official log gives the member the floor;
        if the log shows nobody new, give it to whoever held the floor in the middle of it."""
        if turn.who.kind != "chair" or not self.feed or turn.words <= 6:
            return [turn]
        # the log usually lags the speech by a few seconds; never look past what was published by `now`
        entry = next((e for e in self.feed.entries
                      if e.kind == "member" and turn.t_start < e.t + 2 and e.t <= min(turn.t_end + 6, now)), None)
        if entry:
            cut = min(entry.t, turn.t_end) + 0.5
            head = [x for x in turn.segments if x.t < cut and not self._lagged(x, entry)]
            tail = [x for x in turn.segments if x not in head]
            if sum(token_count(x.text) for x in tail) >= 4:
                parts = [self._turn(turn.id, turn.who, head)] if head else []
                parts.append(self._turn(self.next_id() if head else turn.id, Identity.from_entry(entry), tail))
                return parts
        if turn.words < CHAIR_CONFIRM:
            return [turn]
        if re.match(r"^\W*(order|the ayes|the noes|division|i call|mr speaker)", turn.text.strip(), re.I) \
                and turn.words <= 3 * CHAIR_MAX_WORDS:
            return [turn]
        holder = self.feed.holder_at((turn.t_start + turn.t_end) / 2, turn.t_end + SETTLE)
        if holder and holder.kind == "member":
            turn.who = Identity.from_entry(holder)
        return [turn]

    @staticmethod
    def _lagged(seg: Segment, entry) -> bool:
        """Words said before the log entry but clearly not a call: the log was late."""
        return entry.t - seg.t < 6 and token_count(seg.text) > 0 and seg.t > entry.t - 6 and seg.chair_run > 4

    @staticmethod
    def _turn(turn_id: str, who: Identity, segments: list[Segment]) -> Turn:
        out = Turn(id=turn_id, who=who, t_start=segments[0].t, t_end=segments[0].t)
        for x in segments:
            out.add(x)
        return out

    async def flush(self, now: float, reason: str):
        await self.advance(float("inf"))
        await self.close(reason, now + SETTLE)

    def event(self, turn: Turn, reason: str = "") -> dict:
        who = turn.who
        suggestions = []
        if self.voice_numbers is not None and who.kind == "unknown":
            for name in dict.fromkeys(s.voice for s in turn.segments if s.voice in self._voice_names):
                suggestions.append({"name": name, "source": "voice_reference"})
        return {"type": "turn", "id": turn.id, "session": self.session, "speaker": who.name,
                **({"identity_suggestions": suggestions} if suggestions else {}),
                "party": "Speaker" if who.kind == "chair" and not self.moderator else who.party, "member_id": who.member_id,
                "name_source": {
                    "annunciator": "annunciator",
                    "voice": "voice_reference",
                    "voice_paired": "voice_paired",
                    "broadcast_cue": "broadcast_cue",
                    "script": "script",
                }.get(who.source, "unknown"),
                "t_start": round(turn.t_start, 1), "t_end": round(turn.t_end, 1), "text": turn.text.strip(),
                "pass": 1, "role": who.role, "constituency": who.constituency, "side": self.side_of(who),
                "speaker_key": who.key, "continues": turn.continues, "closed_by": reason}
