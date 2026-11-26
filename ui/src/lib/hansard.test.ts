import { describe, expect, it } from "vitest";
import type { LiveEvent, Turn } from "../types";
import { hansardLabel } from "../components/OfficialText";
import { LiveStore } from "./store";

const turn: Turn = { type: "turn", id: "t_1", speaker: "Paul Davies", speaker_key: "pauldavies", side: "government",
  t_start: 10, t_end: 40, text: "we are exploring how greater public control" };

describe("Hansard correction pass (B4/C1)", () => {
  it("merges a turn.update into the speech and keeps its own fields", () => {
    const s = new LiveStore();
    s.apply(turn);
    const before = s.rev("t_1");
    s.apply({ type: "turn.update", id: "t_1", speaker: "Louise Haigh", speaker_key: "louisehaigh", speaker_source: "hansard",
      previous_speaker: "Paul Davies", official_text: "We are exploring how greater public control can ensure", differences: 3 } as LiveEvent);
    const t = s.turnOf("t_1")!;
    expect(t.type).toBe("turn");
    expect(t.speaker).toBe("Louise Haigh");
    expect(t.text).toBe(turn.text);
    expect(t.official_text).toContain("We are exploring");
    expect(s.rev("t_1")).toBeGreaterThan(before);
  });

  it("ignores an update for a speech it does not have", () => {
    const s = new LiveStore();
    s.apply({ type: "turn.update", id: "t_9", speaker: "Nobody" } as LiveEvent);
    expect(s.turnOf("t_9")).toBeUndefined();
  });

  it("labels the sitting's transcript once Hansard is applied", () => {
    const s = new LiveStore();
    s.apply({ type: "hansard", record: "official", differences: 12, turns_aligned: 30, turns: 33, speakers_changed: 2 } as LiveEvent);
    expect(s.hansard && hansardLabel(s.hansard)).toBe("Official Hansard text · 12 differences");
    expect(hansardLabel({ record: "official", differences: 1, turns_aligned: 1, turns: 1, speakers_changed: 0 })).toBe("Official Hansard text · 1 difference");
  });
});
