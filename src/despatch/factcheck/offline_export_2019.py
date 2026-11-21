"""Export the 15 January 2019 offline research as contract events (claim + check JSONL) for replay."""

import json

from .offline_brexit import HANSARD_URL, OUTPUT, SESSION

DECISIVE = {"supported", "contradicted", "misleading"}


def main():
    turns = {turn["id"]: turn for turn in map(json.loads, (OUTPUT / "turns.jsonl").read_text(encoding="utf-8").splitlines())}
    order = list(turns)
    extracted = json.loads((OUTPUT / "agent_extraction.json").read_text(encoding="utf-8"))["claims"]
    research = {row["index"]: row for row in json.loads((OUTPUT / "agent_research_draft.json").read_text(encoding="utf-8"))["checks"]}
    claims, checks = [], []
    for index, item in enumerate(extracted, 1):
        turn = turns.get(item["turn_id"])
        if not turn or not item["quote_matches_hansard"] or not item["checkable"]:
            continue
        position = turn["text"].find(" ".join(item["quote"].split()))
        share = max(position, 0) / max(len(turn["text"]), 1)
        t_audio = round(turn["t_start"] + share * (turn["t_end"] - turn["t_start"]) + 3.0, 1)
        previous = [turns[tid] for tid in order[:order.index(turn["id"])] if turns[tid]["speaker"] not in (turn["speaker"], "John Bercow")]
        claim_id = f"c_2019_{index:03d}"
        claims.append({"type": "claim", "id": claim_id, "turn_id": turn["id"], "session": SESSION, "speaker": turn["speaker"],
                       "member_id": turn["member_id"], "party": turn["party"], "topic": "Northern Ireland backstop", "topic_id": "ni-backstop",
                       "argument": item["argument"], "quote": item["quote"], "stance": "statement", "numbers": [], "checkable": True,
                       "responds_to_turn": previous[-1]["id"] if previous else None, "t_audio": t_audio})
        row = research.get(index, {"status": "unverified", "summary": "Not researched.", "sources": []})
        status, summary = row["status"], row["summary"]
        independent = [source for source in row["sources"] if source["url"] != HANSARD_URL]
        # Guardrail: Hansard only proves what was said, not that it is true.
        if status in DECISIVE and not independent:
            status, summary = "context", "Only the Hansard record was cited, which confirms the words were said, not that they are true. " + summary
        checks.append({"type": "check", "id": f"k_2019_{index:03d}", "claim_id": claim_id, "session": SESSION, "status": status,
                       "summary": summary, "sources": [{"label": source["label"], "url": source["url"], "quote": source["quote"]} for source in row["sources"]],
                       "t_audio": t_audio})
    write = lambda name, rows: (OUTPUT / name).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    write("claims.jsonl", claims)
    write("checks.jsonl", checks)
    timeline = [(turn["t_start"], 0, turn) for turn in turns.values()] + [(c["t_audio"], 1, c) for c in claims] + [(c["t_audio"], 2, c) for c in checks]
    write("replay.jsonl", [event for _, _, event in sorted(timeline, key=lambda row: (row[0], row[1]))])
    print(f"Exported {len(claims)} claims and {len(checks)} checks:", json.dumps({s: sum(c["status"] == s for c in checks) for s in ("supported", "contradicted", "misleading", "context", "unverified")}))


if __name__ == "__main__":
    main()
