"""Live turns: Voxtral's words and voices + the official floor feed -> `turn` events.

Identity, per word, is decided SETTLE seconds after it is heard (so the feed can catch up):
- With an official floor log, `identity.Evidence` fuses the aligned log, the voice labels, the
  chair's calls and the call list into a posterior over the people plausible at that moment.
  When a turn closes, its name is decided again over all its words with everything known by then,
  and it gets a status (confirmed / probable / unconfirmed), a confidence, a reason and up to three
  candidates. Unconfirmed turns are shown as "Unidentified member" (speaker_key "unknown").
- Without a log (our own debates, the Spanish demo): the voice library, rehearsed scripts and
  broadcast cues, as before; a voice nobody can name stays "Unidentified member".

A handover needs MIN_WORDS words from the new person, or the feed confirming it, so a stray
word does not split a turn. Long speeches are cut into passages (~70 s, at a sentence end)
so the analysis keeps pace with a monologue.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from . import identity as ident
from .feeds import FloorEntry, ParliamentLiveLog, key

SETTLE = 2.5          # seconds to wait for the feed before placing a word
MIN_WORDS = 4         # words that confirm a handover without the feed
PASSAGE = 70.0        # cut a monologue into passages of about this length
FEED_WINDOW = 15.0    # how close a feed entry must be to vouch for a voice
CHAIR_CONFIRM = 8     # words in the Speaker's voice before the chair takes over (unless "Order")
CHAIR_MAX_WORDS = 12  # the chair speaks in short bursts; longer runs in "its voice" are someone else


def chair_title(house: str | None) -> str:
    """How the chair is shown in that House."""
    h = (house or "").lower()
    if "lords" in h:
        return "Lord Speaker"
    if "westminster hall" in h or "committee" in h:
        return "The Chair"
    return "Mr Speaker"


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

    status: str | None = None          # confirmed | probable | unconfirmed (set when the turn closes)
    confidence: float | None = None
    reason: str | None = None
    candidates: list = field(default_factory=list)

    def add(self, seg: Segment):
        self.text += seg.text
        self.t_end = max(self.t_end, seg.t)
        self.words += len(seg.text.split())
        self.segments.append(seg)


class TurnBuilder:
    def __init__(self, session, feed: ParliamentLiveLog | None, voices: set[str], next_id, side_of,
                 on_open, on_close, *, participant_parties=None, moderator=None, speaker_cues=(),
                 roster: dict | None = None, chair_name: str = "Mr Speaker", chair_title: str = "Mr Speaker"):
        self.session = session
        self.participant_parties = participant_parties or {}
        self.moderator = moderator
        self.speaker_cues = speaker_cues
        self.feed = feed
        self.chair_name = chair_name
        self.chair_label = chair_title
        # person key -> {"member_id", "role", "party", ...} from the Members API, filled by the server
        self.roster = roster if roster is not None else {}

        self.voices = {key(v): v for v in voices}
        self.evidence = ident.Evidence(feed, self.voices, chair_name) if feed is not None else None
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
        return Identity(name=self.chair_label, kind="chair", source="annunciator")

    def identity_for(self, person: str, source: str = "annunciator") -> Identity:
        """The Identity of a posterior key ('chair', 'unknown' or a person key)."""
        if person == "unknown":
            return Identity(name="Unidentified member", kind="unknown", source="none")
        if person == "chair":
            return self.chair()
        p = self.evidence.person(person) if self.evidence else None
        if p is not None and p.entry is not None:
            who = Identity.from_entry(p.entry)
            who.source = source
        elif person in self.voices:
            who = self.voice_identity(person)
        else:
            who = Identity(name=p.name if p else person, kind="member", source=source)
        extra = self.roster.get(who.key) or {}
        who.member_id = who.member_id or extra.get("member_id")
        who.role = who.role or extra.get("role")
        who.party = who.party or extra.get("party")
        who.constituency = who.constituency or extra.get("constituency")
        return who

    def resolve(self, seg: Segment, now: float, commit: bool = True) -> Identity:
        if self.script and self.assign:
            return self.scripted_identity(seg)
        for start, end, name in self.speaker_cues:
            if start <= seg.t < end:
                moderator = name == self.moderator
                return Identity(name=name, kind="chair" if moderator else "member", source="broadcast_cue",
                                role="Moderator" if moderator else "Candidate", party=self.participant_parties.get(name))
        if self.evidence is not None:
            k, _ = self.evidence.posterior(seg.t, seg.voice, now, seg.chair_run).best()
            return self.identity_for(k)
        official = self.feed.holder_at(seg.t, now) if self.feed else None
        vk = key(seg.voice) if seg.voice else ""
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
            if official and key(official.name) != vk and not self.feed.mentioned_near(vk, seg.t, now, FEED_WINDOW):
                return Identity.from_entry(official)
            if self.feed and not official and not self.feed.mentioned_near(vk, seg.t, now, 900):
                return Identity(name="Unidentified member", kind="unknown", source="none")
            return self.voice_identity(vk)
        if official:
            return Identity.from_entry(official)
        if not self.feed and self.voices and seg.voice:
            return self.debate_identity(seg, commit)
        return Identity(name="Unidentified member", kind="unknown", source="none")

    def debate_identity(self, seg: Segment, commit: bool = True) -> Identity:
        """Our own debate (no official log). Voxtral names a voice when it matches an enrolled sample;
        otherwise it gives an anonymous label. A new label means Voxtral heard a *different* voice, so it is
        paired with the participant heard least recently (never the one speaking now). The pairing sticks."""
        if seg.voice not in self.voice_map:
            current = self.active.who.key if self.active and self.active.who.kind != "unknown" else self.last_key
            taken = set(self.voice_map.values())
            options = [k for k in self.voices if k != current and k != "speaker"] or [k for k in self.voices]
            # prefer people Voxtral has not already paired with another label, then the least recently heard
            options.sort(key=lambda k: (k in taken, self.heard.get(k, -1)))
            if not options:
                return Identity(name="Unidentified member", kind="unknown", source="none")
            choice = options[0]
            if not commit:
                return self.voice_identity(choice)
            self.voice_map[seg.voice] = choice
        return self.voice_identity(self.voice_map[seg.voice])

    def guess(self, voice: str | None, t: float) -> Identity:
        """Immediate best guess for captions (before SETTLE)."""
        return self.resolve(Segment(t, voice, "", self.chair_run), t, commit=False)

    # -- assembly ----------------------------------------------------------------
    def follow_script(self, voice: str | None, text: str, t: float):
        words = len(text.split())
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
        if self.evidence is not None:
            self.evidence.observe(t, voice, text)
            chair_voice = self.evidence.is_chair_label(voice)
        else:
            chair_voice = key(voice or "") == "speaker"
        self.chair_run = self.chair_run + len(text.split()) if chair_voice else 0
        self.buffer.append(Segment(t, voice, text, self.chair_run))

    async def advance(self, now: float, settle: float = SETTLE):
        while self.buffer and self.buffer[0].t <= now - settle:
            await self._place(self.buffer.popleft(), now)

    def _confirmed(self, who: Identity, now: float) -> bool:
        held = [s for w, s in self.pending if w.key == who.key]
        words = sum(len(s.text.split()) for s in held)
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
        ev = self.evidence
        if ev is not None and seg.voice and not ev.is_chair_label(seg.voice):
            # a voice label learns who it is where the aligned log is unambiguous
            held, dist, _, _ = ev.holder(seg.t, now)
            if held is not None and held.kind == "member" and dist >= ident.EDGE + 1:
                ev.learn(seg.voice, key(held.name), len(seg.text.split()), seg.t)

        if who.kind != "unknown":
            self.heard[who.key] = seg.t
        self.last_seg_t = seg.t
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
                await self.close("passage", now)
                await self._open(who, seg.t, continues=True)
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
        continues = continues or (self.last_key == who.key and who.kind != "chair")
        self.active = Turn(id=self.next_id(t), who=who, t_start=t, t_end=t, continues=continues)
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
        parts = [x for part in self._repair(turn, now) for x in self._resplit(part, now)]
        carried: list[Segment] = []
        if continue_as and was_chair and parts and parts[-1].who.key == continue_as.key:
            carried = parts.pop().segments
        for part in parts:
            if not part.text.strip():
                continue
            self._decide(part, now)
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
        # the log is on our clock (aligned); never look past what was published by `now`
        line = self.evidence.timeline(now) if self.evidence else [(e.t, e) for e in self.feed.entries if e.t <= now]
        found = next(((tau, e) for tau, e in line
                      if e.kind == "member" and turn.t_start < tau + 2 and tau <= turn.t_end + 6), None)
        entry = found[1] if found else None
        if entry:
            cut = min(found[0], turn.t_end) + 0.5
            head = [x for x in turn.segments if x.t < cut and not self._lagged(x, entry)]
            tail = [x for x in turn.segments if x not in head]
            if sum(len(x.text.split()) for x in tail) >= 4:
                parts = [self._turn(turn.id, turn.who, head)] if head else []
                parts.append(self._turn(self.next_id(tail[0].t) if head else turn.id, Identity.from_entry(entry), tail))
                return parts
        if turn.words < CHAIR_CONFIRM:
            return [turn]
        if re.match(r"^\W*(order|the ayes|the noes|division|i call|mr speaker)", turn.text.strip(), re.I) \
                and turn.words <= 3 * CHAIR_MAX_WORDS:
            return [turn]
        mid = (turn.t_start + turn.t_end) / 2
        holder = self.evidence.holder(mid, turn.t_end + SETTLE)[0] if self.evidence else \
            self.feed.holder_at(mid, turn.t_end + SETTLE)
        if holder and holder.kind == "member":
            turn.who = Identity.from_entry(holder)
        return [turn]

    def _resplit(self, turn: Turn, now: float) -> list[Turn]:
        """Words were placed a few seconds after they were heard; by the time the turn closes more is
        known (the log's clock offset, what each voice is). Where the best name now changes inside the
        turn, for at least MIN_WORDS words on each side, it becomes two turns."""
        if self.evidence is None or len(turn.segments) < 2:
            return [turn]
        horizon = now if now != float("inf") else turn.t_end + SETTLE
        blocks: list[list] = []
        for seg in turn.segments:
            k, _ = self.evidence.posterior(seg.t, seg.voice, horizon, seg.chair_run).best()
            if blocks and blocks[-1][0] == k:
                blocks[-1][1].append(seg)
            else:
                blocks.append([k, [seg]])
        words = lambda segs: sum(len(x.text.split()) for x in segs)
        merged: list[list] = []
        for k, segs in blocks:        # short blocks are noise: they join the block before them
            if merged and (words(segs) < MIN_WORDS or merged[-1][0] == k):
                merged[-1][1].extend(segs)
            else:
                merged.append([k, list(segs)])
        if len(merged) > 1 and words(merged[0][1]) < MIN_WORDS:
            merged[1][1][:0] = merged[0][1]
            merged.pop(0)
        if len(merged) <= 1:
            return [turn]
        out = []
        for i, (k, segs) in enumerate(merged):
            part = self._turn(turn.id if i == 0 else self.next_id(segs[0].t), self.identity_for(k), segs)
            part.continues = turn.continues if i == 0 else False
            out.append(part)
        return out

    def _decide(self, turn: Turn, now: float):
        """Name, status, confidence, reason and candidates of a closing turn, over all its words."""
        if self.evidence is None:
            self._decide_without_log(turn)
            return
        horizon = now if now != float("inf") else turn.t_end + SETTLE
        post, logged = self.evidence.turn_posterior(turn.segments, horizon)
        best, p = post.best()
        named = sorted(((k, v) for k, v in post.p.items() if k != "unknown"), key=lambda kv: -kv[1])
        turn.candidates = [self._candidate(k, v) for k, v in named[:3] if v >= 0.02]
        reasons = post.reasons.get(best, [])
        if best == "unknown" or p < ident.P_PROBABLE:
            if turn.who.kind != "unknown":
                turn.who = self.identity_for("unknown")
            turn.status, turn.confidence = "unconfirmed", round(p if best != "unknown" else (named[0][1] if named else 0.0), 2)
            turn.reason = "no reliable signal" if not named else f"unsure: {' + '.join(post.reasons.get(named[0][0], [])[:2]) or 'weak evidence'}"
            return
        if best != (turn.who.key if turn.who.kind != "chair" else "chair"):
            turn.who = self.identity_for(best, "annunciator" if "official log" in reasons else "fusion")
        elif "official log" not in reasons and turn.who.source == "annunciator":
            turn.who.source = "fusion"
        confirmed = p >= ident.P_CONFIRMED and (logged >= ident.LOG_SHARE or (best == "chair" and "chair voice" in reasons))
        turn.status = "confirmed" if confirmed else "probable"
        turn.confidence = round(p, 2)
        turn.reason = " + ".join(reasons[:2]) or "best guess"

    def _decide_without_log(self, turn: Turn):
        who = turn.who
        if who.kind == "unknown":
            turn.status, turn.confidence, turn.reason = "unconfirmed", 0.0, "no reliable signal"
        elif who.source == "broadcast_cue":
            turn.status, turn.confidence, turn.reason = "confirmed", 0.95, "broadcast cue"
        elif who.source == "script":
            turn.status, turn.confidence, turn.reason = "probable", 0.7, "debate script"
        elif who.source == "voice":
            turn.status, turn.confidence, turn.reason = "probable", 0.75, "voice only"
        else:
            turn.status, turn.confidence, turn.reason = "probable", 0.6, "best guess"
        if who.kind != "unknown":
            turn.candidates = [{"name": who.name, "member_id": who.member_id, "p": turn.confidence}]

    def _candidate(self, k: str, p: float) -> dict:
        who = self.identity_for(k)
        return {"name": self.chair_name if who.kind == "chair" else who.name, "member_id": who.member_id,
                "p": round(p, 2), **({"kind": "chair"} if who.kind == "chair" else {})}

    @staticmethod
    def _lagged(seg: Segment, entry) -> bool:
        """Words said before the log entry but clearly not a call: the log was late."""
        return entry.t - seg.t < 6 and len(seg.text.split()) > 0 and seg.t > entry.t - 6 and seg.chair_run > 4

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
        if turn.status is None:
            self._decide(turn, float("inf"))
        who = turn.who
        return {"type": "turn", "id": turn.id, "session": self.session, "speaker": who.name,
                "party": "Speaker" if who.kind == "chair" and not self.moderator else who.party, "member_id": who.member_id,
                "name_source": {"annunciator": "annunciator", "voice": "voice_reference", "broadcast_cue": "broadcast_cue",
                                "fusion": "fusion", "script": "script"}.get(who.source, "unknown"),
                "t_start": round(turn.t_start, 1), "t_end": round(turn.t_end, 1), "text": turn.text.strip(),
                "pass": 1, "role": who.role or (self.roster.get(who.key) or {}).get("role"),
                "constituency": who.constituency, "side": self.side_of(who),
                "speaker_key": who.key, "continues": turn.continues, "closed_by": reason,
                "speaker_status": turn.status, "speaker_confidence": turn.confidence,
                "speaker_reason": turn.reason, "speaker_candidates": turn.candidates}
