import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Briefing } from "../types";
import { SECTIONS } from "../lib/briefing";
import BriefingDocument from "./BriefingDocument";

const B: Briefing = {
  headline: "Clash over welfare", summary: "The PM defended the plan.", until: 900, seconds: 8, turns: 12,
  key_moments: [{ time: "12:05", speaker: "Kemi Badenoch", what: "Asks about welfare" }],
  sides: [{ side: "Government", case: "Invest", strongest: "Youth jobs", weakest: "No timeline" }],
  unanswered: [], flagged: [], commitments: [], quotes: [], watch_next: [],
  clips: [{ turn_id: "t_1", speaker: "Andy Burnham", why: "The pledge", time: "12:05", url: "https://videoplayback.parliamentlive.tv/Player/Index/e?in=a&out=b" }],
};

describe("BriefingDocument", () => {
  it("renders every fixed section, with the clip link", () => {
    const html = renderToStaticMarkup(<BriefingDocument b={B} kicker="PMQs" />);
    for (const s of SECTIONS) expect(html).toContain(`>${s}</h3>`);
    expect(html).toContain('href="https://videoplayback.parliamentlive.tv/Player/Index/e?in=a&amp;out=b"');
    expect(html).toContain("No commitment was made.");
  });
});
