"""Who is speaking: several weak signals fused into one name, a confidence and a status.

Signals (all generic: nothing here knows a sitting, a government or a date):
- **Official floor log** (parliamentlive.tv): who holds the floor from when. Its clock is not ours:
  a downloaded clip can start seconds away from its stated UTC time and the broadcast team logs a
  speaker a few seconds early or late. So the log is *aligned* first: one offset for the sitting,
  estimated online from the moments Voxtral hears a new voice and from the chair calling the
  logged member by name; then each logged handover is snapped to the nearest real change of voice.
- **Voice labels**: Voxtral's diarization gives each voice a label (a name when it matches the
  voice library, else "speaker_N"). The same label is the same person within a sitting, so each
  label learns who it is from the stretches where the log is unambiguous.
- **The chair**: the label that keeps calling members ("Paul Davies.", "Order.", "Minister.") is
  the chair's, even with no reference recording of the Speaker.
- **Calls**: a short burst naming someone on the call list / log is evidence that the next voice is
  that person.
- **Call list** (`GetShareVideo.stacks`) and the log: the candidate set, so a guess is only ever
  among the 10-30 people plausible at that moment.

Each word gets a score per candidate (log-linear: evidence adds up, a softmax gives p). A turn's
posterior is the word-weighted mean over its words, recomputed when the turn closes (with everything
known by then), and it decides the turn's status:
- `confirmed`: the aligned log names them for most of the turn and nothing contradicts it;
- `probable`: the best guess is clearly ahead but rests on weaker or conflicting evidence;
- `unconfirmed`: no name is shown ("Unidentified member"), but up to 3 candidates are.
"""

from __future__ import annotations

import bisect
import difflib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .feeds import FloorEntry, key, parse_label

# --- weights (log-odds units), tuned on the DEV fixtures only (despatch.eval.bench) ---------------
W_LOG = 4.0           # the aligned log says this person holds the floor here
W_LOG_EDGE = 2.0      # ...but we are within EDGE seconds of a logged handover (both sides get some)
W_LIBRARY = 3.0       # Voxtral matched the voice to this person's reference recording
W_ASSOC = 3.0         # this voice label has been this person before (scaled by how sure)
W_AGAINST = 1.5       # the label is clearly someone else's: the log holder loses this much
W_CHAIR_VOICE = 3.0   # the label is the chair's
W_CHAIR_LONG = 2.5    # a long run in the chair's voice while a member holds the floor is the member
W_CALLED = 2.0        # the chair has just called this person
W_RECENT = 1.0        # a library voice whose owner the log showed nearby
ASSOC_WINDOW = 600.0  # seconds: Voxtral reuses an anonymous label for someone else after a while
W_CALL_LIST = 0.5     # next on the call list (never enough alone: W_UNKNOWN is higher)
W_UNKNOWN = 1.0       # nobody: the floor is empty or nothing points anywhere
EDGE = 3.0            # seconds around an aligned handover where the log is not trusted alone
SNAP = 4.0            # a logged handover moves to a real change of voice this close
STRONG = 4            # words that make a change of voice real (not a stray word)
CHAIR_BURST = 8       # the chair speaks in short bursts: a call is at most this many words
CHAIR_LONG = 14       # a run in the chair's voice longer than this, with a member on the floor, is the member
P_CONFIRMED = 0.90    # turn posterior for "confirmed" (with the log behind it)
P_PROBABLE = 0.55     # below this, the turn is "unconfirmed"
LOG_SHARE = 0.7       # share of a confirmed turn's words that the aligned log must give to that person
DELTA_RANGE = 40.0    # seconds: how far the log's clock may be from ours
DELTA_MIN_ENTRIES = 3

CALL_WORDS = re.compile(r"\b(order|i call|minister|secretary|prime minister|chancellor|attorney|solicitor|"
                        r"leader of the|front bench|statement)\b", re.I)
MINISTERIAL = re.compile(r"\b(Prime Minister|Secretary of State|Minister|Parliamentary Secretary|Under-Secretary|"
                         r"Chancellor|Leader of the House|Solicitor General|Attorney General|Whip|Lord Privy Seal|"
                         r"Paymaster|Advocate General|in Waiting|Deputy Prime Minister|First Secretary)\b")
SHADOW = re.compile(r"\b(Shadow|Opposition)\b", re.I)
ANONYMOUS = re.compile(r"^speaker_\d+$", re.I)
TITLES = {"rt", "hon", "sir", "dame", "dr", "mr", "mrs", "ms", "miss", "mp", "kc", "qc", "lord", "baroness",
          "viscount", "earl", "lady", "the", "bishop", "of", "countess", "duke", "marquess"}


def is_government_role(role: str | None) -> bool:
    return bool(role and MINISTERIAL.search(role) and not SHADOW.search(role))


def name_tokens(name: str) -> list[str]:
    """Words that someone calling this person would say: 'Baroness Blake of Leeds' -> ['blake', 'leeds']."""
    toks = re.sub(r"[^a-z' -]", " ", (name or "").lower().replace("-", " ")).split()
    return [t for t in toks if t not in TITLES and len(t) > 1]


def similar(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True                     # Greg / Gregory
    return len(a) >= 4 and len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8   # Davis / Davies


@dataclass
class Person:
    key: str
    name: str
    kind: str = "member"                 # member | chair
    entry: FloorEntry | None = None      # the latest log entry for them (role, party, constituency)
    tokens: list[str] = field(default_factory=list)
    surname: str = ""

    @classmethod
    def of(cls, name: str, kind: str = "member", entry: FloorEntry | None = None) -> "Person":
        toks = name_tokens(name)
        if entry is not None and re.match(r"^(Lord|Baroness|Viscount|Earl|Lady|Countess|Duke|Marquess|The Lord Bishop)\b", name):
            surname = toks[0] if toks else ""     # Lords: 'Blake' of 'Blake of Leeds'
        else:
            surname = toks[-1] if toks else ""
        return cls(key=key(name), name=name, kind=kind, entry=entry, tokens=toks, surname=surname)


@dataclass
class Run:
    """Consecutive words with the same voice label."""
    label: str | None
    t0: float
    t1: float
    words: int = 0
    text: str = ""


@dataclass
class Posterior:
    p: dict[str, float]                  # person key ('unknown' for nobody) -> probability
    reasons: dict[str, list[str]]        # person key -> signals behind it

    def best(self) -> tuple[str, float]:
        k = max(self.p, key=self.p.get)
        return k, self.p[k]


class Evidence:
    """Everything known about who speaks in one sitting, updated as words and log entries arrive."""

    def __init__(self, feed, library: dict[str, str] | None = None, chair_name: str = "Mr Speaker"):
        self.feed = feed
        self.library = dict(library or {})            # voice key -> name (Voxtral reference recordings)
        self.chair_name = chair_name
        self.runs: list[Run] = []
        self.assoc: dict[str, list] = defaultdict(list)   # voice label -> [(t, person key, words)]
        self.chair_calls: Counter = Counter()                    # voice label -> call-like bursts
        self.label_runs: Counter = Counter()                     # voice label -> runs heard
        self.called_seen: set[str] = set()                       # people the chair has called so far
        self.delta = 0.0
        self.delta_support = 0
        self._delta_n = None
        self._timeline_key = None
        self._timeline: list[tuple[float, FloorEntry]] = []
        self._changes: list[float] = []
        self.people: dict[str, Person] = {}
        self._people_n = -1
        self.call_list: list[Person] = []
        for raw in getattr(feed, "call_list", None) or []:
            parsed = parse_label(raw)
            if parsed.get("kind") == "member" and parsed.get("name"):
                self.call_list.append(Person.of(parsed["name"]))

    # -- what was heard -----------------------------------------------------------------
    def observe(self, t: float, label: str | None, text: str):
        n = len(text.split())
        last = self.runs[-1] if self.runs else None
        if last and (label is None or label == last.label):
            last.t1, last.words, last.text = t, last.words + n, last.text + text
            return
        if last:
            self._judge(last)
        self.runs.append(Run(label, t, t, n, text))

    def _judge(self, run: Run):
        """A finished run that looks like the chair at work (a call, "Order") marks its label."""
        if run.label is None:
            return
        self.label_runs[run.label] += 1
        called = self.called(run.text) if run.words <= CHAIR_BURST else None
        if called is not None:
            self.called_seen.add(called.key)
        if run.words <= CHAIR_BURST and (CALL_WORDS.search(run.text) or called):
            self.chair_calls[run.label] += 1

    def library_key(self, label: str | None) -> str:
        """The voice library entry a label names ('' for Voxtral's anonymous 'speaker_3')."""
        if not label or ANONYMOUS.match(label):
            return ""
        k = key(label)
        return k if k in self.library else ""

    def is_chair_label(self, label: str | None) -> bool:
        if not label:
            return False
        lk = self.library_key(label)
        if lk:
            return lk == "speaker"
        calls = self.chair_calls[label]
        return calls >= 2 and calls >= 0.4 * max(1, self.label_runs[label])

    def run_index(self, t: float) -> int:
        """Index of the run that word at `t` belongs to (-1 before the first)."""
        lo, hi = 0, len(self.runs)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.runs[mid].t0 <= t:
                lo = mid + 1
            else:
                hi = mid
        return lo - 1

    def learn(self, label: str | None, person: str, words: int, t: float = 0.0):
        if label and person and person != "unknown":
            self.assoc[label].append((t, person, words))

    def voice_of(self, label: str, t: float) -> Counter:
        """Who this label has been, in words, over the last ASSOC_WINDOW seconds before t."""
        out: Counter = Counter()
        for when, person, words in reversed(self.assoc.get(label, ())):
            if when < t - ASSOC_WINDOW:
                break
            if when <= t + 30:
                out[person] += words
        return out

    # -- who could it be ------------------------------------------------------------------
    def _refresh_people(self, now: float):
        entries = self.feed.entries if self.feed else []
        n = sum(1 for e in entries if e.t <= now)
        if n == self._people_n:
            return
        self._people_n = n
        for p in self.call_list:
            self.people.setdefault(p.key, p)
        for e in entries:
            if e.t > now:
                break
            if e.kind == "member" and e.name:
                p = Person.of(e.name, "member", e)
                self.people[p.key] = p
        for vk, name in self.library.items():
            if "speaker" not in vk:
                self.people.setdefault(vk, Person.of(name))

    def called(self, text: str) -> Person | None:
        """The person a short burst names, if it names exactly one plausible person."""
        words = [w for w in re.sub(r"[^a-z' ]", " ", text.lower()).split() if w not in TITLES]
        if not words or len(words) > CHAIR_BURST:
            return None
        def first(w: str, t: str) -> bool:
            return w == t or (len(w) >= 3 and t.startswith(w))

        hits = [p for p in self.people.values() if p.kind == "member" and p.surname and
                any(similar(w, p.surname) for w in words)]
        if len(hits) > 1:      # similar surnames: the first name decides
            hits = [p for p in hits if any(first(w, t) for w in words for t in p.tokens if t != p.surname)] or hits
        if not hits and len(words) <= 2:      # "Greg." — the chair sometimes uses a first name
            hits = [p for p in self.people.values() if p.kind == "member" and p.tokens and p.tokens[0] != p.surname
                    and any(first(w, p.tokens[0]) for w in words if len(w) >= 3)]
        return hits[0] if len(hits) == 1 else None

    # -- the log, on our clock --------------------------------------------------------------
    def estimate_delta(self, now: float) -> float:
        """Offset between the log's clock and ours (our time = log time + delta), from logged
        handovers that line up with a real change of voice or with the chair calling that member."""
        if not self.feed or not self.runs:
            return self.delta
        now = min(now, self.runs[-1].t1 + 3)      # nothing is known past the last word heard
        entries = [e for e in self.feed.entries if e.kind == "member" and e.t <= now][-40:]
        stamp = (len(entries), int(now // 5))     # again with each new entry, and every 5 s as words come in
        if stamp == self._delta_n:
            return self.delta
        self._delta_n = stamp
        changes = [r.t0 for r in self.runs if r.words >= STRONG and r.label is not None]
        calls = [(r.t0, self.called(r.text)) for r in self.runs if r.words <= CHAIR_BURST]
        calls = [(t, p.key) for t, p in calls if p]
        if len(entries) < 2 or not changes:
            return self.delta

        def fit(d: float) -> tuple[float, int, int]:
            s, matched, named = 0.0, 0, 0
            for e in entries:
                tau = e.t + d
                if tau + 3 > now:
                    continue
                i = bisect.bisect_left(changes, tau - 3)
                near = [abs(c - tau) for c in changes[i:i + 4] if abs(c - tau) <= 3]
                hit = False
                if near:
                    s += 1 - min(near) / 6
                    hit = True
                ek = key(e.name)
                if any(k == ek and tau - 8 <= t <= tau + 1 for t, k in calls):
                    s += 1.0
                    hit = True
                    named += 1
                matched += hit
            return s - 0.01 * abs(d), matched, named

        grid = [x / 2 for x in range(int(-2 * DELTA_RANGE), int(2 * DELTA_RANGE) + 1)]
        scored = [(fit(d), d) for d in grid]
        (best, matched, named), d = max(scored, key=lambda x: x[0][0])
        base = fit(0.0)[0]
        enough = matched >= DELTA_MIN_ENTRIES or (matched >= 2 and named >= 1)
        if self.delta and fit(self.delta)[0] >= best - 0.5:
            return self.delta                     # the current offset is as good: keep it steady
        if enough and best - base >= 1.5:
            self.delta, self.delta_support = d, matched
        elif abs(self.delta) > 0 and fit(self.delta)[0] < base:
            self.delta, self.delta_support = 0.0, 0
        return self.delta

    def timeline(self, now: float) -> list[tuple[float, FloorEntry]]:
        """Revealed log entries on our clock: shifted by delta, handovers snapped to changes of voice."""
        if not self.feed:
            return []
        delta = self.estimate_delta(now)
        n = sum(1 for e in self.feed.entries if e.t <= now)
        cache = (n, len(self.runs), self.runs[-1].words if self.runs else 0, delta)
        if cache == self._timeline_key:
            return self._timeline
        self._timeline_key = cache
        changes = [r.t0 for r in self.runs if r.words >= STRONG and r.label is not None
                   and not self.is_chair_label(r.label)]
        out: list[tuple[float, FloorEntry]] = []
        last = float("-inf")
        for e in self.feed.entries:
            if e.t > now:
                break
            tau = e.t + delta
            if e.kind == "member" and changes:
                i = bisect.bisect_left(changes, tau - SNAP)
                near = [c for c in changes[i:i + 6] if abs(c - tau) <= SNAP]
                if near:
                    tau = min(near, key=lambda c: abs(c - tau))
            tau = max(tau, last)
            last = tau
            out.append((tau, e))
        self._timeline = out
        return out

    def holder(self, t: float, now: float) -> tuple[FloorEntry | None, float, FloorEntry | None, FloorEntry | None]:
        """(who holds the floor at t, seconds to the nearest handover, previous holder, next holder),
        on our clock and using only what the log had published by `now`."""
        def who(e: FloorEntry) -> str | None:
            return None if e.kind == "procedure" else ("chair" if e.kind == "chair" else key(e.name))

        held, prev, nxt = None, None, None
        since, until = float("-inf"), float("inf")
        for tau, e in self.timeline(now):
            if e.kind not in ("member", "chair") and not (e.kind == "procedure" and e.label == "Division"):
                continue
            current = who(held) if held is not None else None
            if tau <= t:
                if who(e) != current or (held is None and e.kind == "procedure"):
                    prev, held, since = held, (e if e.kind != "procedure" else None), tau
            elif who(e) != current:
                nxt, until = (e if e.kind != "procedure" else None), tau
                break
        return held, min(t - since, until - t), prev, nxt

    def procedure_now(self, t: float, now: float) -> bool:
        """Nobody holds the floor because the House is dividing or has just divided: the chair speaks.
        (A point of order, statement or urgent question is a member speaking, not the chair.)"""
        last, at = None, float("-inf")
        for tau, e in self.timeline(now):
            if tau > t:
                break
            if e.kind != "item":
                last, at = e, tau
        return last is not None and last.kind == "procedure" and last.label.startswith("Division") and t - at <= 120

    def speaker_log(self, now: float) -> bool:
        """Does this log name speakers at all? (Westminster Hall and committee logs often list only business.)"""
        return bool(self.feed) and any(e.kind in ("member", "chair") for e in self.feed.entries if e.t <= now)

    def seen_near(self, person: str, t: float, now: float, window: float) -> bool:
        return any(e.kind in ("member", "chair") and key(e.name) == person and abs(tau - t) <= window
                   for tau, e in self.timeline(now))

    # -- the fusion -----------------------------------------------------------------------
    def posterior(self, t: float, label: str | None, now: float, chair_run: int = 0) -> Posterior:
        self._refresh_people(now)
        score: dict[str, float] = defaultdict(float)
        why: dict[str, list[str]] = defaultdict(list)
        score["unknown"] = W_UNKNOWN

        def add(who: str, w: float, reason: str):
            score[who] += w
            if w > 0 and reason not in why[who]:
                why[who].append(reason)

        i = self.run_index(t)
        run = self.runs[i] if i >= 0 else None
        held, dist, prev, nxt = self.holder(t, now) if self.feed else (None, float("inf"), None, None)
        hk = key(held.name) if held else None
        if held is not None:
            if held.kind == "chair":
                hk = "chair"
            if dist >= EDGE:
                add(hk, W_LOG, "official log")
            else:
                share = 0.5 + 0.5 * dist / EDGE
                add(hk, W_LOG_EDGE * 2 * share, "official log")
                other = prev if prev is not None else nxt
                if other is not None:
                    add("chair" if other.kind == "chair" else key(other.name), W_LOG_EDGE * 2 * (1 - share), "official log (handover)")
        elif self.feed and self.procedure_now(t, now):
            add("chair", W_LOG_EDGE, "procedure")

        vk = self.library_key(label)
        chair_voice = self.is_chair_label(label)
        if chair_voice:
            if chair_run > CHAIR_LONG and held is not None and held.kind == "member":
                add(hk, W_CHAIR_LONG, "official log")
            else:
                add("chair", W_CHAIR_VOICE, "chair voice")
        elif vk and vk in self.library:
            name_key = key(self.library[vk])
            add(name_key, W_LIBRARY, "voice library")
            if self.feed and self.seen_near(name_key, t, now, 15.0):
                add(name_key, W_RECENT, "voice library")
            elif self.speaker_log(now) and held is None and not self.seen_near(name_key, t, now, 900):
                score[name_key] -= W_LIBRARY    # a library voice nobody logged anywhere near: a slip
        elif label:
            counts = self.voice_of(label, t)
            total = sum(counts.values())
            if total:
                sure = min(1.0, total / 60)
                for person, n in counts.most_common(3):
                    share = n / total
                    add(person, W_ASSOC * sure * share, "voice")
                top, n = counts.most_common(1)[0]
                if hk and hk != top and n / total >= 0.8 and total >= 30 and hk not in counts:
                    score[hk] -= W_AGAINST

        # call list order: the next people down to speak are plausible (too weak to name anyone alone)
        if self.call_list and not chair_voice and held is None:
            heard = {key(e.name) for _, e in self.timeline(now) if e.kind == "member"} | self.called_seen
            upcoming = [p for p in self.call_list if p.key not in heard][:2]
            for p, w in zip(upcoming, (W_CALL_LIST, W_CALL_LIST / 2)):
                add(p.key, w, "call list")

        # the chair has just called someone: the next voice is probably them
        if run is not None and not chair_voice:
            for prior in reversed(self.runs[max(0, i - 3):i]):
                if prior.words <= CHAIR_BURST and run.t0 - prior.t1 <= 12:
                    p = self.called(prior.text)
                    if p is not None:
                        add(p.key, W_CALLED, "called by the chair")
                        break
        return self._normalise(score, why)

    @staticmethod
    def _normalise(score: dict[str, float], why: dict[str, list[str]]) -> Posterior:
        top = max(score.values())
        exp = {k: math.exp(v - top) for k, v in score.items()}
        z = sum(exp.values())
        return Posterior({k: v / z for k, v in exp.items()}, dict(why))

    # -- a whole turn -------------------------------------------------------------------------
    def turn_posterior(self, segments, now: float) -> tuple[Posterior, float]:
        """Word-weighted mean of the posteriors of a turn's words, and the share of its words that the
        aligned log gives (solidly) to the best candidate."""
        acc: dict[str, float] = defaultdict(float)
        reasons: dict[str, Counter] = defaultdict(Counter)
        total, logged = 0, defaultdict(int)
        for seg in segments:
            w = max(1, len(seg.text.split()))
            post = self.posterior(seg.t, seg.voice, now, seg.chair_run)
            for k, p in post.p.items():
                acc[k] += w * p
            for k, rs in post.reasons.items():
                for r in rs:
                    reasons[k][r] += w
            if self.feed:
                held, dist, _, _ = self.holder(seg.t, now)
                if held is not None and dist >= EDGE / 2:
                    logged["chair" if held.kind == "chair" else key(held.name)] += w
            total += w
        if not total:
            return Posterior({"unknown": 1.0}, {}), 0.0
        p = {k: v / total for k, v in acc.items()}
        why = {k: [r for r, _ in c.most_common()] for k, c in reasons.items()}
        best = max(p, key=p.get)
        return Posterior(p, why), logged.get(best, 0) / total

    def person(self, k: str) -> Person | None:
        return self.people.get(k)


def party_family(party: str | None) -> str:
    """'Labour (Co-op)' and 'Labour/Co-op' sit with 'Labour'."""
    return re.sub(r"\s*(\(Co-op\)|/Co-op)$", "", party or "").strip()


def government_from_log(entries) -> set[str]:
    """Parties in government that day, from who the official log shows holding a ministerial post.
    A party counts when at least two of its members hold one (one odd label is not a government)."""
    seen: dict[str, set[str]] = defaultdict(set)
    for e in entries or []:
        if e.kind == "member" and e.party and e.name and is_government_role(e.role):
            seen[party_family(e.party)].add(key(e.name))
    out = set()
    for fam, people in seen.items():
        if len(people) >= 2 or len(seen) == 1:
            out |= {fam, f"{fam} (Co-op)"} if fam == "Labour" else {fam}
    return out
