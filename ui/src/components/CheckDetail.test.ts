import { describe, expect, it } from "vitest";
import { changedAt, confidenceWord, priorBadge, sourceMarks, verdictLabel } from "./CheckDetail";

describe("confidenceWord", () => {
  it("uses the thresholds explained in How Marx decides", () => {
    expect(confidenceWord(0.9)).toBe("High confidence");
    expect(confidenceWord(0.75)).toBe("High confidence");
    expect(confidenceWord(0.6)).toBe("Medium confidence");
    expect(confidenceWord(0.3)).toBe("Low confidence");
  });
  it("says nothing for older checks without a confidence", () => {
    expect(confidenceWord(undefined)).toBeNull();
    expect(confidenceWord(Number.NaN)).toBeNull();
  });
});

describe("sourceMarks", () => {
  it("marks found and missing quotes and figures", () => {
    expect(sourceMarks({ url: "u", quote_found: true }).map((m) => m.text)).toEqual(["✓ Quote found in the source"]);
    expect(sourceMarks({ url: "u", quote_found: false, figure_found: false }).map((m) => m.ok)).toEqual([false, false]);
  });
  it("stays silent for events that predate the marks", () => {
    expect(sourceMarks({ url: "u", quote: "x" })).toEqual([]);
  });
});

describe("history helpers", () => {
  it("labels verdicts in plain words and shows UK clock time", () => {
    expect(verdictLabel("supported")).toBe("True");
    expect(verdictLabel("odd")).toBe("odd");
    expect(changedAt("2026-07-01T13:05:00Z")).toBe("14:05");
    expect(changedAt("not a date")).toBe("");
  });
});

describe("E3 earlier fact-checks", () => {
  it("says corrected, with the date, when the earlier verdict found it wrong", () => {
    expect(priorBadge({ publisher: "Full Fact", url: "https://fullfact.org/x", date: "2024-05-09", corrected: true })).toBe("Already corrected on 9 May 2024");
    expect(priorBadge({ publisher: "Full Fact", url: "https://fullfact.org/x", corrected: false })).toBe("Already checked");
  });
});
