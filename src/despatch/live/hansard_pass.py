"""B4 + C1 · Hansard correction pass: once the official record of a sitting is out, line our turns up with it.

For every turn we find the Hansard contribution(s) its words belong to (unique 5-word phrases, as in
`despatch.eval.attribution`, then a monotone chain so a stray match cannot pull a turn elsewhere), and emit:

- `turn.update` for each aligned turn: the official text alongside ours (`official_text`, a link to the
  contribution, `differences` = word-level edits between the two), and the official speaker when ours was
  wrong or not yet confirmed (`speaker_status: "official"`, `speaker_source: "hansard"`, `previous_speaker`).
- re-published `claim`, `qa`, `commitment` and `insight` events whose speaker fields came from a turn whose
  speaker changed (`speaker_source: "hansard"`; the fact-checker ignores these, the verdict does not depend on it).
- one `hansard` event for the sitting: "Official Hansard text · N differences" in the transcript.

The pass is pure (`plan`) and publishes through the hub API only. Run it for one sitting against a running
server, or measure it read-only on a hub log:

    uv run --no-sync python -m despatch.live.hansard_pass --session 2026-11-25-... [--server http://127.0.0.1:8125]
    uv run --no-sync python -m despatch.live.hansard_pass --hub _local/live/hub-8080.sqlite3 --session X --dry-run

`Poller` (started by the live server unless DESPATCH_HANSARD_POLL=0) runs it for sittings of the last 3 days
whose Hansard is published and not yet applied.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

import httpx

from despatch.eval.attribution import API, CHAIR, N, PARTY, day_debates, house_of, load_turns, person, same_person, words
from despatch.live.feeds import key

log = logging.getLogger("despatch.live.hansard")
UA = {"User-Agent": "Marx-hansard-pass/0.1"}
MIN_ANCHORS = 3          # unique 5-word phrases needed before we trust where a turn sits in Hansard
MIN_SHARE = 0.6          # the official speaker must hold this share of the turn's anchored words to replace ours
PARTIES = {"lab": "Labour", "lab/co-op": "Labour (Co-op)", "labco-op": "Labour (Co-op)", "con": "Conservative",
           "ld": "Liberal Democrat", "snp": "Scottish National Party", "dup": "Democratic Unionist Party",
           "green": "Green Party", "reform": "Reform UK", "ruk": "Reform UK", "pc": "Plaid Cymru", "ind": "Independent",
           "sdlp": "Social Democratic & Labour Party", "alliance": "Alliance", "uup": "Ulster Unionist Party",
           "tuv": "Traditional Unionist Voice", "cb": "Crossbench", "sf": "Sinn Féin", "ukip": "UKIP", "bishops": "Bishops"}


# ------------------------------------------------------------------------------------ the official record
@dataclass
class Piece:
    """One Hansard contribution, with its text and where each normalised word sits in it."""
    member_id: int | None
    attributed: str
    text: str
    url: str
    debate: str = ""
    who: str = ""
    chair: bool = False
    words: list[str] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)
    word_token: list[int] = field(default_factory=list)   # word index -> token index

    def __post_init__(self):
        self.who, self.chair = person(self.attributed)
        self.tokens = self.text.split()
        self.words, self.word_token = [], []
        for i, token in enumerate(self.tokens):
            for w in words(token):
                self.words.append(w)
                self.word_token.append(i)

    def span_text(self, a: int, b: int) -> str:
        """The original text of words a..b-1 (whole tokens)."""
        if not self.words or a >= b:
            return ""
        return " ".join(self.tokens[self.word_token[a]:self.word_token[min(b, len(self.words)) - 1] + 1])


def plain(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


def display(attributed: str) -> tuple[str, str | None, str | None]:
    """'The Prime Minister (Andy Burnham)' -> ('Andy Burnham', 'The Prime Minister', None);
    'Mrs Kemi Badenoch (North West Essex) (Con)' -> ('Kemi Badenoch', None, 'Conservative')."""
    a = re.sub(r"\s+", " ", attributed or "").strip()
    groups = [g.strip() for g in re.findall(r"\(([^()]+)\)", a)]
    party = next((PARTIES.get(g.lower(), g) for g in groups if g.lower() in PARTY), None)
    others = [g for g in groups if g.lower() not in PARTY and g.lower() != "in the chair"]
    head = re.sub(r"\s*\([^()]*\)", "", a).strip()
    role = None
    if head.startswith("The ") and others:
        role, name = head, others[0]
    elif CHAIR.search(head):
        role, name = head, (others[0] if others else head)
    else:
        name = head
    name = re.sub(r"^(Mr|Mrs|Ms|Miss|Dr)\s+", "", name).strip()
    return name, role, party


async def fetch_record(day: str, house: str, cache: Path, max_age_s: float = 6 * 3600) -> list[Piece]:
    """The day's contributions with their text. Cached; a recent day is re-fetched after `max_age_s`
    because Hansard is revised in the days after a sitting."""
    path = cache / f"hansard-{day}-{house.lower()}.json"
    fresh = path.exists() and (time.time() - path.stat().st_mtime < max_age_s or day < (date.today() - timedelta(days=7)).isoformat())
    if fresh:
        raw = json.loads(path.read_text())
    else:
        raw = []
        async with httpx.AsyncClient(headers=UA, follow_redirects=True) as client:
            ids = await day_debates(client, day, house)
            sem = asyncio.Semaphore(4)

            async def one(ext):
                async with sem:
                    res = await client.get(f"{API}/debates/debate/{ext}.json", timeout=30)
                    return res.json() if res.status_code == 200 else {}

            for debate in await asyncio.gather(*(one(d) for d in ids)):
                ov = debate.get("Overview") or {}
                slug = re.sub(r"[^A-Za-z0-9]+", "", ov.get("Title") or "") or "debate"
                base = f"https://hansard.parliament.uk/{house}/{day}/debates/{ov.get('ExtId')}/{slug}"
                for item in debate.get("Items") or []:
                    if item.get("ItemType") == "Contribution" and item.get("AttributedTo"):
                        mid = item.get("MemberId")
                        raw.append({"member_id": int(mid) if str(mid or "").isdigit() else None, "attributed": item["AttributedTo"],
                                    "text": plain(item.get("Value")), "debate": ov.get("Title") or "",
                                    "url": base + (f"#contribution-{item['ExternalId']}" if item.get("ExternalId") else "")})
        if raw:
            cache.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw, ensure_ascii=False))
    return [Piece(r["member_id"], r["attributed"], r["text"], r["url"], r.get("debate", "")) for r in raw]


async def published(client: httpx.AsyncClient, day: str, house: str = "Commons") -> bool:
    """Is any of the day's record out yet (the rolling Hansard appears about three hours after speech)?"""
    try:
        res = await client.get(f"{API}/overview/sectionsforday.json", params={"date": day, "house": house}, timeout=20)
        return res.status_code == 200 and bool(res.json())
    except (httpx.HTTPError, ValueError):
        return False


# ------------------------------------------------------------------------------------ alignment
@dataclass
class Placement:
    turn_id: str
    anchors: int
    pieces: list[tuple[int, int, int]]      # (piece index, first word, end word) covered, in order
    share: dict[int, float]                 # piece index -> share of anchored words
    official_text: str
    official_words: list[str]
    url: str
    boundaries: list[tuple[int, int]] = field(default_factory=list)   # (char offset in our text, piece index) where Hansard's speaker changes


def word_chars(text: str) -> list[int]:
    """Char offset in `text` of each normalised word (as `words` splits it)."""
    out = []
    for m in re.finditer(r"\S+", text or ""):
        out += [m.start()] * len(words(m.group()))
    return out


def _stream(record: list[Piece]) -> tuple[list[tuple[int, int]], dict[tuple, int]]:
    """All words of the day in order as (piece, word index), and each 5-gram that occurs once -> its position."""
    stream = [(p, j) for p, piece in enumerate(record) for j in range(len(piece.words))]
    flat = [record[p].words[j] for p, j in stream]
    seen: Counter = Counter(tuple(flat[i:i + N]) for i in range(len(flat) - N + 1))
    unique = {}
    for i in range(len(flat) - N + 1):
        gram = tuple(flat[i:i + N])
        if seen[gram] == 1:
            unique[gram] = i
    return stream, unique


def _chain(anchors: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Longest chain of anchors increasing in both our position and Hansard's (drops stray matches)."""
    if not anchors:
        return []
    best, prev = [1] * len(anchors), [-1] * len(anchors)
    for i in range(len(anchors)):
        for j in range(i):
            ours, theirs = anchors[i][0] - anchors[j][0], anchors[i][1] - anchors[j][1]
            # in order on both sides, and no further apart in Hansard than editing could explain
            if 0 < theirs <= 2 * ours + 30 and ours > 0 and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    i = max(range(len(anchors)), key=best.__getitem__)
    out = []
    while i >= 0:
        out.append(anchors[i])
        i = prev[i]
    return out[::-1]


def place(turns: list[dict], record: list[Piece]) -> dict[str, Placement]:
    stream, unique = _stream(record)
    out = {}
    for t in turns:
        ws = words(t.get("text") or "")
        anchors = [(i, unique[g]) for i in range(len(ws) - N + 1) if (g := tuple(ws[i:i + N])) in unique]
        # anchors are sparse in long turns; keep the chain cheap
        chain = _chain(anchors[:400])
        if len(chain) < MIN_ANCHORS:
            continue
        # the Hansard span: from the first anchor (stretched back by our unanchored lead-in, but never across
        # a contribution boundary we did not reach) to the last anchor's phrase end
        first, last = chain[0][1], chain[-1][1] + N - 1
        lead = min(chain[0][0], 12)
        tail = min(len(ws) - (chain[-1][0] + N), 12)
        p0 = stream[first][0]
        while lead and first - 1 >= 0 and stream[first - 1][0] == p0:
            first, lead = first - 1, lead - 1
        p1 = stream[last][0]
        while tail and last + 1 < len(stream) and stream[last + 1][0] == p1:
            last, tail = last + 1, tail - 1
        pieces: list[tuple[int, int, int]] = []
        for pos in range(first, last + 1):
            p, j = stream[pos]
            if pieces and pieces[-1][0] == p:
                pieces[-1] = (p, pieces[-1][1], j + 1)
            else:
                pieces.append((p, j, j + 1))
        # a whole contribution we cover nearly all of is shown whole (no clipped first or last sentence)
        pieces = [(p, 0 if a <= 6 else a, len(record[p].words) if len(record[p].words) - b <= 6 else b) for p, a, b in pieces]
        # who holds the floor in this stretch of Hansard, by words (a turn of ours often starts with the
        # tail of the previous speech: the boundary lags the handover by a few seconds)
        held = Counter()
        for p, a, b in pieces:
            held[p] += b - a
        total = sum(held.values()) or 1
        parts, official_words = [], []
        for p, a, b in pieces:
            piece = record[p]
            text = piece.span_text(a, b)
            official_words += piece.words[a:b]
            parts.append(text if len(pieces) == 1 else f"{display(piece.attributed)[0]}: {text}")
        main = max(held, key=held.get)
        # where, in our text, the official speaker changes: estimated from the first anchor inside each new contribution
        at, boundaries = word_chars(t.get("text") or ""), []
        for i, pos in chain:
            p, j = stream[pos]
            if boundaries and boundaries[-1][1] == p:
                continue
            start = max(0, i - j) if boundaries else 0     # j words into the contribution at our word i
            boundaries.append((at[min(start, len(at) - 1)] if at else 0, p))
        out[t["id"]] = Placement(t["id"], len(chain), pieces, {p: n / total for p, n in held.items()},
                                 "\n\n".join(parts), official_words, record[main].url, boundaries)
    return out


def differences(ours: str, official: list[str]) -> tuple[int, int]:
    """(edits, words changed) between our words and the official ones."""
    a = words(ours)
    ops = [op for op in SequenceMatcher(None, a, official, autojunk=False).get_opcodes() if op[0] != "equal"]
    return len(ops), sum(max(i2 - i1, j2 - j1) for _, i1, i2, j1, j2 in ops)


# ------------------------------------------------------------------------------------ the corrections
def _full_names(record: list[Piece]) -> dict[int, str]:
    """MemberId -> the attribution that names them in full ('The Prime Minister (Andy Burnham)')."""
    full: dict[int, str] = {}
    for piece in record:
        if piece.member_id and "(" in piece.attributed and not piece.chair:
            full.setdefault(piece.member_id, piece.attributed)
    return full


def is_chair_turn(t: dict) -> bool:
    return t.get("side") == "chair" or t.get("name_source") == "chair"


def plan(state: dict, record: list[Piece], government_parties=(), now: str | None = None) -> tuple[list[dict], dict]:
    """Events that bring a sitting in line with Hansard, and a report. `state` is a /live/state snapshot
    (turns, claims, qas, commitments, insights). Pure: nothing is fetched or published here."""
    session = state.get("session") or next((t.get("session") for t in state.get("turns", []) if t.get("session")), "")
    turns = sorted(state.get("turns", []), key=lambda t: t.get("t_start") or 0)
    full = _full_names(record)
    chair_ids = {p.member_id for p in record if p.chair and p.member_id}
    placed = place(turns, record)
    events, changed = [], {}
    report = Counter()
    report["turns"] = len(turns)
    report["words"] = sum(len(words(t.get("text") or "")) for t in turns)
    for t in turns:
        where = placed.get(t["id"])
        if not where:
            continue
        report["turns_aligned"] += 1
        n_diff, n_words = differences(t.get("text") or "", where.official_words)
        report["differences"] += n_diff
        report["words_differing"] += n_words
        update = {"type": "turn.update", "id": t["id"], "session": session, "official_text": where.official_text,
                  "official_url": where.url, "differences": n_diff, "record": "official"}
        main, share = max(where.share.items(), key=lambda kv: kv[1])
        piece = record[main]
        ours = key(t.get("speaker")) if t.get("speaker_key") not in (None, "unknown") else ""
        if piece.chair or (piece.member_id and piece.member_id in chair_ids):
            right = is_chair_turn(t)
        else:
            who = key(display(full.get(piece.member_id, piece.attributed))[0])
            right = bool(ours) and not is_chair_turn(t) and (same_person(ours, who) or same_person(ours, piece.who)
                                                              or (t.get("member_id") and t.get("member_id") == piece.member_id))
        n_words_turn = len(words(t.get("text") or ""))
        if right:
            if t.get("speaker_status") != "confirmed":
                report["speakers_confirmed"] += 1
            update.update(speaker_status="official", speaker_source="hansard")
        elif share >= MIN_SHARE:
            name, role, party = display(full.get(piece.member_id, piece.attributed))
            chair = piece.chair or bool(piece.member_id and piece.member_id in chair_ids)
            if chair and role is None:
                role = display(piece.attributed)[1] or "Speaker"
            # the party, when Hansard names them by office only, from another of our turns by the same person
            party = party or next((x.get("party") for x in turns if x.get("party") and same_person(key(x.get("speaker")), key(name))), None)
            side = "chair" if chair else ("government" if party and party in government_parties
                                          else "opposition" if party and government_parties else "unknown")
            update.update(speaker=name, speaker_key=key(name) or "unknown", member_id=piece.member_id, party=party,
                          role=role, side=side, speaker_status="official", speaker_source="hansard",
                          previous_speaker=t.get("speaker"), previous_status=t.get("speaker_status"))
            changed[t["id"]] = update
            report["speakers_changed"] += 1
            report["words_reattributed"] += n_words_turn
            if ours:
                report["speakers_wrong_fixed"] += 1
            else:
                report["speakers_unknown_named"] += 1
        else:
            report["speakers_left_ambiguous"] += 1
        mixed = [(record[p], s) for p, s in sorted(where.share.items(), key=lambda kv: -kv[1]) if s >= 0.2]
        if len(mixed) > 1:
            update["official_speakers"] = [{"name": display(full.get(pc.member_id, pc.attributed))[0], "share": round(s, 2)} for pc, s in mixed]
            # for a later re-segmentation: where each official speaker starts in our text
            update["official_boundaries"] = [{"at": c, "speaker": display(full.get(record[p].member_id, record[p].attributed))[0]}
                                             for c, p in where.boundaries]
            report["turns_mixed"] += 1
        events.append(update)
    events += rederive(state, changed, session)
    report["claims_updated"] = sum(e["type"] == "claim" for e in events)
    report["qas_updated"] = sum(e["type"] == "qa" for e in events)
    report["commitments_updated"] = sum(e["type"] == "commitment" for e in events)
    summary = {"type": "hansard", "id": "hansard", "session": session, "record": "official",
               "differences": report["differences"], "turns_aligned": report["turns_aligned"], "turns": report["turns"],
               "speakers_changed": report["speakers_changed"], "speakers_confirmed": report["speakers_confirmed"],
               "words_reattributed": report["words_reattributed"],
               "url": next((p.url.split("#")[0] for p in record), None),
               "applied_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
    if report["turns_aligned"]:
        events.append(summary)
    return events, dict(report)


def rederive(state: dict, changed: dict[str, dict], session: str) -> list[dict]:
    """Claims, Q→A pairs, commitments and insights whose speaker came from a re-attributed turn."""
    out = []
    for c in state.get("claims", []):
        u = changed.get(c.get("turn_id"))
        if u:
            out.append({**c, "speaker": u["speaker"], "member_id": u["member_id"], "party": u["party"],
                        "speaker_key": u["speaker_key"], "speaker_source": "hansard"})
    for q in state.get("qas", []):
        a, b = changed.get(q.get("question_turn_id")), changed.get(q.get("answer_turn_id"))
        if a or b:
            out.append({**q, **({"asker": a["speaker"]} if a else {}), **({"answerer": b["speaker"]} if b else {}),
                        "speaker_source": "hansard"})
    for m in state.get("commitments", []):
        u = changed.get(m.get("turn_id"))
        if u:
            out.append({**m, "speaker": u["speaker"], "speaker_source": "hansard"})
    for i in state.get("insights", []):
        u = changed.get(i.get("turn_id"))
        if u and "speaker_key" in i:
            out.append({**i, "type": "insight", "id": i.get("id") or i["turn_id"], "speaker_key": u["speaker_key"]})
    for e in out:
        e.setdefault("session", session)
    return out


def apply_updates(turns: list[dict], events: list[dict]) -> list[dict]:
    """Turns as a dashboard folds them after the pass (for measuring)."""
    by_id = {t["id"]: dict(t) for t in turns}
    for e in events:
        if e["type"] == "turn.update" and e["id"] in by_id:
            by_id[e["id"]].update({k: v for k, v in e.items() if k != "type"})
    return sorted(by_id.values(), key=lambda t: t.get("t_start") or 0)


# ------------------------------------------------------------------------------------ running it
CACHE = Path(__file__).resolve().parents[3] / "_local/hansard-align"


async def run_pass(session: str, *, get_state, publish, rebrief=None, cfg=None, dry_run: bool = False) -> dict:
    """Fetch Hansard for the sitting, plan the corrections, publish them, regenerate the briefing if speakers changed."""
    from despatch.live.sessions import all_sessions
    cfg = cfg or all_sessions().get(session)
    if cfg is None:
        raise ValueError(f"unknown sitting {session}")
    record = await fetch_record(cfg.date, house_of(cfg.house), CACHE)
    if not record:
        return {"session": session, "published": False}
    state = await get_state(session)
    events, report = plan({**state, "session": session}, record, tuple(cfg.government_parties))
    report.update(session=session, published=True, hansard_contributions=len(record), events=len(events))
    if dry_run or not events:
        return report
    await publish(events)
    if rebrief and report.get("speakers_changed") and state.get("briefing"):
        try:
            await rebrief(session)
            report["briefing_regenerated"] = True
        except Exception as error:      # noqa: BLE001 - the corrections stand without a new briefing
            log.warning("%s: briefing not regenerated after the Hansard pass: %s", session, error)
            report["briefing_regenerated"] = False
    return report


class Poller:
    """Runs the pass for sittings of the last `days` days whose Hansard is out and has not been applied."""

    def __init__(self, *, sessions, get_state, publish, rebrief=None, every_s: float = 1800, days: int = 3):
        self.sessions, self.get_state, self.publish, self.rebrief = sessions, get_state, publish, rebrief
        self.every_s, self.days = every_s, days
        self.done: set[str] = set()

    def due(self, today: date | None = None) -> list:
        today = today or date.today()
        out = []
        for cfg in self.sessions():
            try:
                day = date.fromisoformat(cfg.date)
            except (TypeError, ValueError):
                continue
            if cfg.id not in self.done and 0 <= (today - day).days <= self.days and getattr(cfg, "uk_commons", True):
                out.append(cfg)
        return out

    async def once(self) -> list[dict]:
        reports = []
        async with httpx.AsyncClient(headers=UA, follow_redirects=True) as client:
            for cfg in self.due():
                state = await self.get_state(cfg.id)
                if not state.get("turns"):
                    continue
                if (state.get("hansard") or {}).get("record") == "official":
                    self.done.add(cfg.id)
                    continue
                if not await published(client, cfg.date, house_of(cfg.house)):
                    continue
                try:
                    report = await run_pass(cfg.id, get_state=self.get_state, publish=self.publish, rebrief=self.rebrief, cfg=cfg)
                except Exception as error:      # noqa: BLE001
                    log.warning("%s: Hansard pass failed: %s: %s", cfg.id, type(error).__name__, error)
                    continue
                if report.get("published"):
                    self.done.add(cfg.id)
                    log.info("%s: Hansard pass %s", cfg.id, json.dumps(report))
                    reports.append(report)
        return reports

    async def run(self):
        await asyncio.sleep(30)
        while True:
            try:
                await self.once()
            except Exception as error:      # noqa: BLE001 - never stop the server over this
                log.warning("Hansard poller: %s", error)
            await asyncio.sleep(self.every_s)


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--session", required=True)
    p.add_argument("--server", default=f"http://127.0.0.1:{os.getenv('DESPATCH_PORT', '8080')}",
                   help="a running live server: state from /live/state, events to /hub/events")
    p.add_argument("--hub", type=Path, help="read the turns from this hub log instead (read-only; implies --dry-run)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    async with httpx.AsyncClient(timeout=120) as client:
        async def get_state(session):
            if args.hub:
                return {"turns": load_turns(args.hub, session)}
            res = await client.get(f"{args.server}/live/state", params={"session": session})
            res.raise_for_status()
            return res.json()

        async def publish(events):
            res = await client.post(f"{args.server}/hub/events", json=events)
            res.raise_for_status()

        async def rebrief(session):
            res = await client.post(f"{args.server}/live/briefing", params={"session": session})
            res.raise_for_status()

        report = await run_pass(args.session, get_state=get_state, publish=publish, rebrief=rebrief,
                                dry_run=args.dry_run or bool(args.hub))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
