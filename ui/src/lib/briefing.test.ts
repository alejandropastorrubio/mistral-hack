import { describe, expect, it } from "vitest";
import type { Briefing } from "../types";
import { briefingText, doFirst, followUps, kicker, SECTIONS } from "./briefing";

const OLD: Briefing = {
  headline: "Clash over welfare", summary: "The PM defended the plan.", until: 900, seconds: 8, turns: 12,
  key_moments: [{ time: "12:05", speaker: "Kemi Badenoch", what: "Asks about welfare" }],
  sides: [{ side: "Government", case: "Invest", strongest: "Youth jobs", weakest: "No timeline" }],
  unanswered: [], flagged: [{ speaker: "Kemi Badenoch", verdict: "Contradicted", claim: "No savings for 10 years", why: "Review says 2029" }],
  commitments: [], quotes: [], watch_next: ["Treasury statement"],
};

describe("briefing sections", () => {
  it("fills every fixed section for a briefing written before the new fields", () => {
    const text = briefingText(OLD, "PMQs, 18 November 2026");
    for (const s of SECTIONS) expect(text).toContain(`## ${s}`);
    expect(doFirst(OLD)).toEqual(["Treasury statement"]);
    expect(followUps(OLD)).toEqual([]);
    expect(text).toContain("No question was left unanswered.");
    expect(text).not.toContain("## Follow up");
  });

  it("uses what it means, what to do first and clips when present", () => {
    const b: Briefing = { ...OLD, what_it_means: "Welfare is the fight.", do_first: ["Call the minister"],
      clips: [{ turn_id: "t_1", speaker: "Andy Burnham", why: "The pledge", time: "12:05", url: "https://videoplayback.parliamentlive.tv/x" }],
      title: "Prime Minister's Questions", house: "House of Commons", date: "2026-11-18", from_hhmm: "12:04", until_hhmm: "12:14" };
    const text = briefingText(b, kicker(b), "http://127.0.0.1/?brief=s");
    expect(text).toContain("Welfare is the fight.");
    expect(text).toContain("- Call the minister");
    expect(text).toContain("## Follow up\n- Treasury statement");
    expect(text).toContain("12:05 Andy Burnham: The pledge https://videoplayback.parliamentlive.tv/x");
    expect(text).toContain("Full briefing: http://127.0.0.1/?brief=s");
    expect(kicker(b)).toBe("Prime Minister's Questions, House of Commons, 18 November 2026, 12:04–12:14");
  });
});
