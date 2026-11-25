import { describe, expect, it } from "vitest";
import type { Claim, Insight, Qa, Turn } from "../types";
import { answers, scoreboard, speakerStats, verdictOf } from "./derive";
import { LiveStore } from "./store";

const turn = (id: string, speaker: string, key: string, side: string, t: number, extra: Partial<Turn> = {}): Turn =>
  ({ type: "turn", id, speaker, speaker_key: key, side, t_start: t, t_end: t + 30, text: "words ".repeat(20), ...extra });
const claim = (id: string, turnId: string, checkable = true): Claim =>
  ({ type: "claim", id, turn_id: turnId, speaker: "", speaker_key: "", topic: "Welfare", topic_id: "welfare", argument: "Said that x", t_audio: 0, checkable });

function sitting() {
  const s = new LiveStore();
  s.apply(turn("t_1", "Kemi Badenoch", "kemi", "opposition", 100));
  s.apply(turn("t_2", "Andy Burnham", "andy", "government", 140));
  s.apply(turn("t_3", "Andy Burnham", "andy", "government", 175, { continues: true }));   // resumed after a heckle
  s.apply(turn("t_4", "Kemi Badenoch", "kemi", "opposition", 210));
  s.apply(turn("t_5", "Andy Burnham", "andy", "government", 250));
  return s;
}

describe("answers", () => {
  it("prefers the CLARITY pair and falls back to the Reader's rating for other replies", () => {
    const s = sitting();
    s.apply({ type: "qa", id: "qa_1", question_turn_id: "t_1", answer_turn_id: "t_2", answer_quality: "ambivalent", evasion_type: "General" } as Qa);
    s.apply({ type: "insight", turn_id: "t_2", responds_to: "t_1", answer: "direct" } as Insight & { type: "insight" });
    s.apply({ type: "insight", turn_id: "t_5", responds_to: "t_4", answer: "not_addressed" } as Insight & { type: "insight" });
    const a = answers(s);
    expect(a.map((x) => [x.at.id, x.quality])).toEqual([["t_2", "ambivalent"], ["t_5", "clear_non_reply"]]);
  });

  it("drops a pair when the server retracts it", () => {
    const s = sitting();
    s.apply({ type: "qa", id: "qa_1", question_turn_id: "t_1", answer_turn_id: "t_2", answer_quality: "clear_reply" } as Qa);
    s.apply({ type: "qa.retract", id: "qa_1" });
    expect(answers(s)).toEqual([]);
  });
});

describe("speaker counts agree everywhere", () => {
  it("counts a resumed speech once, in the scoreboard and on the speaker card", () => {
    const s = sitting();
    s.apply({ type: "insight", turn_id: "t_5", responds_to: "t_4", answer: "not_addressed" } as Insight & { type: "insight" });
    const andy = scoreboard(s).find((r) => r.key === "andy")!;
    expect(andy.speeches).toBe(2);
    expect(speakerStats(s, "andy").speeches).toBe(2);
    expect(andy.gave.clear_non_reply).toBe(1);
    expect(speakerStats(s, "andy").unanswered).toBe(1);
    expect(scoreboard(s).find((r) => r.key === "kemi")!.asked.clear_non_reply).toBe(1);
  });
});

describe("verdicts", () => {
  it("is checking until a final check arrives, and nothing for opinions", () => {
    const s = sitting();
    s.apply(claim("c_1", "t_2"));
    s.apply(claim("c_2", "t_2", false));
    expect(verdictOf(s, s.claims.get("c_1")!)).toBe("checking");
    expect(verdictOf(s, s.claims.get("c_2")!)).toBeNull();
    s.apply({ type: "check", claim_id: "c_1", status: "contradicted", final: true });
    expect(verdictOf(s, s.claims.get("c_1")!)).toBe("contradicted");
  });

  it("bumps the card's revision when its claim is checked", () => {
    const s = sitting();
    s.apply(claim("c_1", "t_2"));
    const before = s.rev("t_2");
    s.apply({ type: "check", claim_id: "c_1", status: "supported", final: true });
    expect(s.rev("t_2")).toBeGreaterThan(before);
    expect(s.rev("t_4")).toBe(1);
  });
});
