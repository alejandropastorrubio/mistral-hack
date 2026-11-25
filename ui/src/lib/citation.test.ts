import { describe, expect, it } from "vitest";
import type { Turn } from "../types";
import { citation, citeDate, citeSource, locate, markRange, sentenceAt, sentencesOf, splitSentences, timeAtChar } from "./citation";

// from PMQs, 18 Nov 2026 (the live server's transcript)
const BURNHAM = "Mr Speaker, I will do everything that I can as quickly as possible to get the welfare bill down. " +
  "We received a landmark report yesterday from Alan Milburn. And can I say to him a huge thank you?";
const turn = (id: string, t_start: number, t_end: number, text = BURNHAM): Turn =>
  ({ type: "turn", id, speaker: "Andy Burnham", speaker_key: "andyburnham", side: "government", t_start, t_end, text });

describe("sentences", () => {
  it("splits on sentence ends and joins back to the exact text", () => {
    const s = splitSentences(BURNHAM);
    expect(s.map((x) => x.text.trim())).toEqual([
      "Mr Speaker, I will do everything that I can as quickly as possible to get the welfare bill down.",
      "We received a landmark report yesterday from Alan Milburn.",
      "And can I say to him a huge thank you?",
    ]);
    expect(s.map((x) => x.text).join("")).toBe(BURNHAM);
    expect(s[1].start).toBe(s[0].end);
  });

  it("does not end a sentence after a title or inside a number", () => {
    const text = "I thank Mr. Smith for 3.5 billion. Dr. Jones agrees! Yes.";
    expect(splitSentences(text).map((x) => x.text.trim())).toEqual(["I thank Mr. Smith for 3.5 billion.", "Dr. Jones agrees!", "Yes."]);
  });

  it("keeps text without a full stop as one sentence, and empty text as none", () => {
    expect(splitSentences("still talking and")).toEqual([{ text: "still talking and", start: 0, end: 17 }]);
    expect(splitSentences("")).toEqual([]);
  });

  it("spreads the turn's time across sentences by character length", () => {
    const t = turn("t_1", 410.7, 463.9);
    const s = sentencesOf(t);
    expect(s[0].t0).toBe(410.7);
    expect(s[s.length - 1].t1).toBeCloseTo(463.9, 6);
    s.forEach((x, i) => {
      expect(x.t1 - x.t0).toBeCloseTo(((x.end - x.start) / BURNHAM.length) * (463.9 - 410.7), 6);
      if (i) expect(x.t0).toBeCloseTo(s[i - 1].t1, 6);
    });
    expect(sentencesOf(t)).toBe(s);   // cached per turn
    expect(timeAtChar(t, BURNHAM.length / 2)).toBeCloseTo((410.7 + 463.9) / 2, 6);
  });

  it("finds the sentence and the turn being spoken", () => {
    const a = turn("t_a", 100, 130), b = turn("t_b", 140, 170);
    const s = sentencesOf(b);
    expect(sentenceAt(b, s[1].t0 + 0.1)).toBe(1);
    expect(sentenceAt(b, 139)).toBe(-1);
    expect(sentenceAt(b, 170)).toBe(-1);
    expect(locate([a, b], s[2].t0 + 0.1)).toEqual({ id: "t_b", i: 2 });
    expect(locate([a, b], 135)).toBeNull();   // between speeches
    expect(locate([a, b], 50)).toBeNull();
    // an interjection inside a longer speech: the speech still counts after it
    const long = turn("t_l", 0, 100), heckle = turn("t_h", 40, 42, "Rubbish!");
    expect(locate([long, heckle], 41)?.id).toBe("t_h");
    expect(locate([long, heckle], 60)?.id).toBe("t_l");
  });

  it("marks the first occurrence of the quote, in any case", () => {
    expect(markRange(BURNHAM, "LANDMARK report")).toEqual([BURNHAM.indexOf("landmark"), BURNHAM.indexOf("landmark") + 15]);
    expect(markRange(BURNHAM, "not there")).toBeNull();
    expect(markRange(BURNHAM, undefined)).toBeNull();
  });
});

describe("citations", () => {
  const commons = { house: "House of Commons", title: "Prime Minister's Questions", date: "2026-11-25" };

  it("is in Hansard's style for the Commons", () => {
    expect(citation({ cfg: commons, speaker: "Andy Burnham", party: "Labour", time: "12:14", quote: "  We received a landmark\nreport. " }))
      .toBe('HC Deb 25 Nov 2026, Andy Burnham (Labour), 12:14, provisional: "We received a landmark report."');
  });

  it("names the Lords, or the sitting when it is not Parliament", () => {
    expect(citeSource({ ...commons, house: "House of Lords" })).toBe("HL Deb 25 Nov 2026");
    expect(citeSource({ house: "Congreso de los Diputados", title: "Sesión de control", date: "2026-03-04" })).toBe("Sesión de control, 4 Mar 2026");
    expect(citeSource(null)).toBe("");
  });

  it("leaves out an unknown party and 'provisional' once the record is official", () => {
    expect(citation({ cfg: commons, speaker: "Mr Speaker", time: "12:00", quote: "Order.", status: "official" }))
      .toBe('HC Deb 25 Nov 2026, Mr Speaker, 12:00: "Order."');
  });

  it("writes the date as given, with no time zone shift", () => {
    expect(citeDate("2026-01-01")).toBe("1 Jan 2026");
    expect(citeDate("")).toBe("");
  });
});
