"""Who said it: score our live speaker names against Hansard (A10, first metric).

Hansard is the official record: every contribution has the member (`MemberId`, `AttributedTo`) and
the words, in order. Its `Timecode` is too sparse to align by time, so we align by *text*: each
word of our transcript is placed in Hansard through the 5-word phrase it starts, when that phrase
is found in exactly one contribution. The member of that contribution is the truth for that word.

    uv run --no-sync python -m despatch.eval.attribution --hub _local/live/hub-8080.jsonl \
        --session 2026-11-18-pmqs

Metrics (by words, so a long speech weighs more than "Order."):
- `aligned`: share of our words that could be placed in Hansard (a rough transcript-quality signal;
  Hansard edits speech lightly, so 100 % is not expected).
- `correct`: of the aligned words we attributed to someone, how many went to the right person.
- `wrong`: aligned words given to the wrong person. This is the one that hurts: a wrong name in a
  briefing is worse than no name.
- `abstained`: aligned words left as "Unidentified".

Per status (`speaker_status` on each turn: confirmed / probable / unconfirmed), `by_status` gives the
aligned words in that status and the precision of the names given (correct / (correct + wrong)).
Turns from before the status existed count as "legacy".

The whole fixture set (DEV and TEST) is scored offline by `python -m despatch.eval.bench`.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from despatch.live.feeds import key

API = "https://hansard-api.parliament.uk"
UA = {"User-Agent": "Marx-eval/0.1"}
N = 5
CHAIR = re.compile(r"\b(Speaker|Deputy Speaker|Chairman of Ways and Means|Chairman|Deputy Chairman|in the Chair|"
                   r"Lord Speaker|Chair)\b")
PARTY = {"lab", "con", "ld", "snp", "dup", "green", "greens", "gp", "reform", "ruk", "pc", "ind", "sdlp", "alliance",
         "uup", "tuv", "co-op", "lab/co-op", "labco-op", "cb", "non-afl", "bp", "bishops", "sf", "lab co-op", "ukip",
         "ind lab", "ind con", "ind ld", "ind uu", "spk", "lord speaker"}


def words(text: str) -> list[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = text.replace("’", "'").replace("—", " ").replace("–", " ")
    return [w for w in re.sub(r"[^a-z0-9' ]", " ", text.lower()).split() if w]


def person(attributed: str) -> tuple[str, bool]:
    """Hansard's `AttributedTo` -> (name key, is the chair).

    'The Prime Minister (Andy Burnham)' -> ('andyburnham', False); 'Mr Speaker' -> ('', True);
    'Mrs Kemi Badenoch (North West Essex) (Con)' -> ('kemibadenoch', False);
    'Baroness Blake of Leeds (Lab)' -> ('blakeofleeds', False);
    'The Minister of State, Department for X (Lord Y of Z) (Con)' -> ('yofz', False);
    'Sir Christopher Chope (in the Chair)' -> ('christopherchope', True)."""
    a = re.sub(r"\s+", " ", attributed or "").strip()
    chair = bool(CHAIR.search(a))
    groups = [g.strip() for g in re.findall(r"\(([^()]+)\)", a)]
    groups = [g for g in groups if g.lower() not in PARTY and g.lower() != "in the chair"]
    head = re.sub(r"\s*\([^()]*\)", "", a).strip()
    if head.startswith("The ") or CHAIR.search(head) or re.match(r"^(Mr|Madam) ", head) and CHAIR.search(head):
        name = groups[0] if groups else ("" if CHAIR.search(head) else head)
    else:
        name = head
    return key(name), chair


@dataclass
class Contribution:
    member_id: int | None
    attributed: str
    words: list[str]
    who: str = ""
    chair: bool = False

    def __post_init__(self):
        self.who, self.chair = person(self.attributed)


STATUSES = ("confirmed", "probable", "unconfirmed", "legacy")


@dataclass
class Score:
    words: int = 0
    aligned: int = 0
    correct: int = 0
    wrong: int = 0
    abstained: int = 0
    confusions: Counter = field(default_factory=Counter)
    # status -> [aligned, correct, wrong] (unconfirmed turns are scored on their top candidate)
    status: dict = field(default_factory=lambda: {s: [0, 0, 0] for s in STATUSES})

    def add(self, other: "Score"):
        for k in ("words", "aligned", "correct", "wrong", "abstained"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        self.confusions.update(other.confusions)
        for s, v in other.status.items():
            self.status[s] = [a + b for a, b in zip(self.status[s], v)]

    def by_status(self) -> dict:
        out = {}
        for s, (aligned, correct, wrong) in self.status.items():
            if aligned:
                out[s] = {"aligned": aligned, "share": round(aligned / self.aligned, 3) if self.aligned else None,
                          "precision": round(correct / (correct + wrong), 3) if correct + wrong else None}
        return out

    def report(self) -> dict:
        named = self.correct + self.wrong
        return {"words": self.words,
                "aligned": round(self.aligned / self.words, 3) if self.words else None,
                "correct": round(self.correct / named, 3) if named else None,
                "right": round(self.correct / self.aligned, 3) if self.aligned else None,
                "wrong": round(self.wrong / self.aligned, 3) if self.aligned else None,
                "abstained": round(self.abstained / self.aligned, 3) if self.aligned else None,
                "by_status": self.by_status(),
                "top_confusions": [f"{a} → {b}: {n}" for (a, b), n in self.confusions.most_common(8)]}


# ------------------------------------------------------------------------------------ Hansard
async def day_debates(client: httpx.AsyncClient, day: str, house: str = "Commons") -> list[str]:
    res = await client.get(f"{API}/overview/sectionsforday.json", params={"date": day, "house": house}, timeout=30)
    res.raise_for_status()
    ids: list[str] = []
    for section in res.json():
        tree = await client.get(f"{API}/overview/sectiontrees.json",
                                params={"date": day, "house": house, "section": section}, timeout=30)
        if tree.status_code != 200:
            continue
        stack = list(tree.json())
        while stack:
            node = stack.pop(0)
            items = node.get("SectionTreeItems") if isinstance(node, dict) else None
            for item in items or []:
                if item.get("ExternalId"):
                    ids.append(item["ExternalId"])
    return list(dict.fromkeys(ids))


async def contributions(client: httpx.AsyncClient, debate_ids: list[str]) -> list[Contribution]:
    out: list[Contribution] = []
    sem = asyncio.Semaphore(4)

    async def one(ext):
        async with sem:
            res = await client.get(f"{API}/debates/debate/{ext}.json", timeout=30)
            return res.json() if res.status_code == 200 else {}

    for debate in await asyncio.gather(*(one(d) for d in debate_ids)):
        for item in debate.get("Items") or []:
            if item.get("ItemType") == "Contribution" and item.get("AttributedTo"):
                out.append(Contribution(item.get("MemberId"), item["AttributedTo"], words(item.get("Value"))))
    return out


async def hansard_for(day: str, debate_ids: list[str] | None, cache: Path, house: str = "Commons") -> list[Contribution]:
    """The day's record of one House (Westminster Hall is part of the Commons record)."""
    path = cache / (f"hansard-{day}.json" if house == "Commons" else f"hansard-{day}-{house.lower()}.json")
    if path.exists() and not debate_ids:
        raw = json.loads(path.read_text())
    else:
        async with httpx.AsyncClient(headers=UA, follow_redirects=True) as client:
            ids = debate_ids or await day_debates(client, day, house)
            got = await contributions(client, ids)
        raw = [{"member_id": c.member_id, "attributed": c.attributed, "words": c.words} for c in got]
        cache.mkdir(parents=True, exist_ok=True)
        if not debate_ids:
            path.write_text(json.dumps(raw))
    return [Contribution(r["member_id"], r["attributed"], r["words"]) for r in raw]


def house_of(label: str) -> str:
    """Which Hansard a sitting is in: the Lords (and its Grand Committee) or the Commons (incl. Westminster Hall)."""
    return "Lords" if "lords" in (label or "").lower() else "Commons"


# ------------------------------------------------------------------------------------ our turns
def load_turns(hub: Path, session: str) -> list[dict]:
    if hub.suffix == ".jsonl":
        events = [json.loads(line) for line in hub.read_text().splitlines() if line.strip()]
    else:
        db = sqlite3.connect(hub)
        events = [json.loads(b) for (b,) in db.execute("SELECT body FROM events WHERE session=? ORDER BY seq", (session,))]
    turns: dict[str, dict] = {}
    for ev in events:
        if ev.get("session") != session:
            continue
        if ev["type"] == "session.reset":
            turns.clear()
        elif ev["type"] == "turn":
            turns[ev["id"]] = ev       # the last pass wins
    return sorted(turns.values(), key=lambda t: t["t_start"])


def resolve_names(record: list[Contribution]) -> None:
    """Hansard names a member in full once ('Mrs Kemi Badenoch (North West Essex) (Con)', 'The Prime
    Minister (Andy Burnham)') and then briefly ('Mrs Badenoch', 'The Prime Minister'). Give every
    contribution of the same MemberId the full name."""
    full: dict[int, str] = {}
    for c in record:
        if c.member_id and "(" in c.attributed and c.who and not c.chair:
            full.setdefault(c.member_id, c.who)
    for c in record:
        if c.member_id in full:
            c.who = full[c.member_id]


def same_person(ours: str, truth: str) -> bool:
    return bool(ours and truth) and (ours == truth or ours.endswith(truth) or truth.endswith(ours))


def score(turns: list[dict], record: list[Contribution]) -> tuple[Score, list[dict]]:
    resolve_names(record)
    index: dict[tuple, set[int]] = defaultdict(set)
    for i, c in enumerate(record):
        for j in range(len(c.words) - N + 1):
            index[tuple(c.words[j:j + N])].add(i)
    chair_ids = {c.member_id for c in record if c.chair and c.member_id}
    total, rows = Score(), []
    for t in turns:
        ws = words(t["text"])
        ours_chair = t.get("side") == "chair" or t.get("name_source") == "chair"
        ours = key(t.get("speaker")) if t.get("speaker_key") not in (None, "unknown") else ""
        unknown = not ours and not ours_chair
        status = t.get("speaker_status") or "legacy"
        top = (t.get("speaker_candidates") or [{}])[0] if unknown else {}
        votes: Counter = Counter()
        row = Score(words=len(ws))

        def right(name: str, mid, is_chair: bool, truth: Contribution) -> bool:
            if is_chair:
                return truth.chair or bool(truth.member_id and truth.member_id in chair_ids)
            return same_person(key(name), truth.who) or bool(mid and mid == truth.member_id)

        for j in range(len(ws)):
            gram = tuple(ws[max(0, min(j, len(ws) - N)):][:N])
            hits = index.get(gram) if len(gram) == N else None
            if not hits or len(hits) != 1:
                continue
            truth = record[next(iter(hits))]
            row.aligned += 1
            row.status[status][0] += 1
            votes[truth.attributed] += 1
            if unknown:
                row.abstained += 1
                if top.get("name"):       # how good the suggestion would have been
                    ok = right(top["name"], top.get("member_id"), top.get("kind") == "chair", truth)
                    row.status[status][1 if ok else 2] += 1
            elif right(t.get("speaker") or "", t.get("member_id"), ours_chair, truth):
                row.correct += 1
                row.status[status][1] += 1
            else:
                row.wrong += 1
                row.status[status][2] += 1
                row.confusions[(t.get("speaker") or "?", truth.attributed)] += 1
        total.add(row)
        rows.append({"id": t["id"], "t": t["t_start"], "ours": t.get("speaker"), "status": status,
                     "confidence": t.get("speaker_confidence"), "reason": t.get("speaker_reason"),
                     "hansard": votes.most_common(1)[0][0] if votes else None,
                     "words": row.words, "aligned": row.aligned, "correct": row.correct, "wrong": row.wrong})
    return total, rows


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--hub", type=Path, required=True, help="hub log (.jsonl or .sqlite3)")
    p.add_argument("--session", required=True)
    p.add_argument("--date", help="sitting date (default: from the session config)")
    p.add_argument("--house", help="Commons or Lords (default: from the session config)")
    p.add_argument("--debate", action="append", help="Hansard debate ExternalId (default: the whole day)")
    p.add_argument("--rows", action="store_true", help="print every turn")
    p.add_argument("--out", type=Path, help="write the report as JSON")
    args = p.parse_args()
    day, house = args.date, args.house
    from despatch.live.sessions import ROOT, all_sessions
    cfg = all_sessions().get(args.session)
    day = day or cfg.date
    house = house or house_of(cfg.house if cfg else "")
    record = await hansard_for(day, args.debate, ROOT / "_local/eval", house)
    turns = load_turns(args.hub, args.session)
    total, rows = score(turns, record)
    report = {"session": args.session, "date": day, "turns": len(turns),
              "hansard_contributions": len(record), **total.report()}
    if args.rows:
        for r in rows:
            mark = "✓" if r["wrong"] == 0 and r["correct"] else ("✗" if r["wrong"] else "·")
            print(f"{mark} {r['t']:7.1f}s {str(r['ours'])[:28]:28} | {str(r['hansard'])[:40]:40} "
                  f"{r['correct']}/{r['aligned']}/{r['words']}")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({**report, "rows": rows}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
