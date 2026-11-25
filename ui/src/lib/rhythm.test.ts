import { describe, expect, it } from "vitest";
import type { Claim, Commitment, Insight, Interjection, LiveState, Qa, Turn } from "../types";
import { timeAtChar } from "./citation";
import { rhythm, rhythmOf, segmentAt, topicColour, viewRange } from "./rhythm";
import { LiveStore } from "./store";

// A slice of PMQs, 18 Nov 2026, as /live/state?session=2026-11-18-pmqs returns it (texts shortened).
const turn = (id: string, speaker: string, key: string, party: string, side: string, t_start: number, t_end: number, text: string): Turn =>
  ({ type: "turn", id, speaker, speaker_key: key, party, side, t_start, t_end, text });
const claim = (id: string, turnId: string, speaker: string, topic: string, quote: string, extra: Partial<Claim> = {}): Claim =>
  ({ type: "claim", id, turn_id: turnId, speaker, speaker_key: "", topic: topic[0].toUpperCase() + topic.slice(1), topic_id: topic,
    argument: `Said that ${quote}`, quote, t_audio: 0, checkable: true, ...extra });

const JERMY = "Being increasingly unprofitable and alternative uses for land being proposed. Will my honourable friend commit to domestic UK food production?";
const BURNHAM_1 = "Mr Speaker, I do have an idea of how difficult this year has been for our farmers. I will be fighting in Brussels on Friday for a new arrangement.";
const BADENOCH = "Mr Speaker, may I also start by paying tribute to Sir David. Will the Prime Minister cut welfare this Parliament?";
const BURNHAM_2 = "Mr Speaker, I will do everything that I can to get the welfare bill down. Under the Tories the deficit doubled.";

const STATE: LiveState = {
  turns: [
    turn("t_00300800", "Terry Jermy", "terryjermy", "Labour", "government", 300.8, 327.3, JERMY),
    turn("t_00329800", "Andy Burnham", "andyburnham", "Labour (Co-op)", "government", 329.8, 370.3, BURNHAM_1),
    turn("t_00371400", "Lindsay Hoyle", "lindsayhoyle", "Speaker", "chair", 371.4, 373.1, "The leader of the opposition."),
    turn("t_00376800", "Kemi Badenoch", "kemibadenoch", "Conservative", "opposition", 376.8, 407.5, BADENOCH),
    turn("t_00410700", "Andy Burnham", "andyburnham", "Labour (Co-op)", "government", 410.7, 463.9, BURNHAM_2),
  ],
  claims: [
    claim("c_00300800_1", "t_00300800", "Terry Jermy", "agriculture", "Being increasingly unprofitable", { checkable: false }),
    claim("c_00329800_1", "t_00329800", "Andy Burnham", "agriculture", "how difficult this year has been for our farmers", { checkable: false }),
    claim("c_00329800_2", "t_00329800", "Andy Burnham", "europe", "fighting in Brussels on Friday"),
    claim("c_00376800_1", "t_00376800", "Kemi Badenoch", "welfare", "cut welfare this Parliament", { checkable: false }),
    claim("c_00410700_1", "t_00410700", "Andy Burnham", "welfare", "get the welfare bill down", { checkable: false }),
    claim("c_00410700_2", "t_00410700", "Andy Burnham", "economy", "Under the Tories the deficit doubled"),
  ],
  checks: [
    { type: "check", claim_id: "c_00329800_2", status: "misleading", final: true },
    { type: "check", claim_id: "c_00410700_2", status: "contradicted", final: true },
  ],
  speakers: [
    { id: "andyburnham", name: "Andy Burnham", party: "Labour (Co-op)", party_colour: "#d50000" },
    { id: "kemibadenoch", name: "Kemi Badenoch", party: "Conservative" },
  ],
  insights: [],
  floor: [],
  divisions: [],
  topics: [{ id: "welfare", label: "Welfare reform" }],
  qas: [{ type: "qa", id: "qa_00376800_00410700", question_turn_id: "t_00376800", answer_turn_id: "t_00410700", asker: "Kemi Badenoch",
    answerer: "Andy Burnham", answer_quality: "ambivalent", evasion_type: "Dodging", t: 411.5 } as Qa],
  commitments: [{ type: "commitment", id: "cm_00329800_1", turn_id: "t_00329800", speaker: "Andy Burnham",
    summary: "PM will seek new Brexit arrangement for farmers in Brussels on Friday", t: 350.4 } as Commitment],
  interjections: [],
  coverage: [[298.8, 1322.2]],
};

function sitting() {
  const s = new LiveStore();
  s.hydrate(structuredClone(STATE));
  return s;
}

describe("speaker lane", () => {
  it("has one segment per spell on the floor, in party colours", () => {
    const r = rhythm(sitting());
    expect(r.speakers.map((x) => [x.label, x.t0, x.t1])).toEqual([
      ["Terry Jermy", 300.8, 327.3], ["Andy Burnham", 329.8, 370.3], ["Lindsay Hoyle", 371.4, 373.1],
      ["Kemi Badenoch", 376.8, 407.5], ["Andy Burnham", 410.7, 463.9],
    ]);
    expect(r.speakers[0].colour).toBe("#d50032");   // Labour, from the turn
    expect(r.speakers[1].colour).toBe("#d50000");   // the profile's own colour wins
    expect(r.speakers[2].colour).toBe("#384049");   // the chair
    expect(r.speakers[3].colour).toBe("#0063ba");
  });

  it("joins a speech resumed after a short pause", () => {
    const s = sitting();
    s.apply(turn("t_00464500", "Andy Burnham", "andyburnham", "Labour (Co-op)", "government", 464.5, 480, "And another thing."));
    const last = rhythm(s).speakers.at(-1)!;
    expect([last.t0, last.t1]).toEqual([410.7, 480]);
  });
});

describe("topic lane", () => {
  it("runs each claim's topic from where it was said, merging the same topic across speeches", () => {
    const r = rhythm(sitting());
    const europeAt = timeAtChar(STATE.turns[1], BURNHAM_1.indexOf("fighting in Brussels"));
    const economyAt = timeAtChar(STATE.turns[4], BURNHAM_2.indexOf("Under the Tories"));
    expect(r.topics.map((x) => x.key)).toEqual(["agriculture", "europe", "welfare", "economy"]);
    expect(r.topics[0]).toMatchObject({ t0: 300.8, t1: europeAt });   // Jermy's and Burnham's farming, one stretch
    expect(r.topics[1]).toMatchObject({ t0: europeAt, t1: 370.3 });
    expect(r.topics[2]).toMatchObject({ t0: 376.8, t1: economyAt, label: "Welfare reform" });
    expect(r.topics[3]).toMatchObject({ t0: economyAt, t1: 463.9, label: "Economy" });
  });

  it("gives each topic the same colour every time", () => {
    expect(topicColour("welfare")).toBe(topicColour("welfare"));
    expect(rhythm(sitting()).topics[2].colour).toBe(topicColour("welfare"));
    expect(new Set(["welfare", "economy", "nhs", "education", "agriculture", "europe"].map(topicColour)).size).toBeGreaterThan(3);
  });
});

describe("markers", () => {
  it("marks false and misleading claims, dodged questions and commitments, in time order", () => {
    const r = rhythm(sitting());
    expect(r.markers.map((m) => [m.kind, m.who, m.what])).toEqual([
      ["commitment", "Burnham", "Commitment: PM will seek new Brexit arrangement for farmers in Brussels on Friday"],
      ["misleading", "Burnham", "Misleading: Fighting in Brussels on Friday"],
      ["dodge", "Burnham", "Dodged the question"],
      ["false", "Burnham", "False: Under the Tories the deficit doubled"],
    ]);
    expect(r.markers[2]).toMatchObject({ t: 411.5, name: "Partly answered", turnId: "t_00410700" });
  });

  it("leaves out answered questions and checks still running, and adds interjections", () => {
    const s = sitting();
    s.apply({ ...STATE.qas![0], answer_quality: "clear_reply" } as Qa);
    s.apply({ type: "check", claim_id: "c_00410700_2", status: "contradicted", final: false });
    s.apply({ type: "interjection", id: "ij_1", by: "Kemi Badenoch", target: "Andy Burnham", t: 420 } as Interjection);
    expect(rhythm(s).markers.map((m) => [m.kind, m.what])).toEqual([
      ["commitment", "Commitment: PM will seek new Brexit arrangement for farmers in Brussels on Friday"],
      ["misleading", "Misleading: Fighting in Brussels on Friday"],
      ["interjection", "Interrupted Andy Burnham"],
    ]);
  });

  it("falls back to the Reader's rating for older sittings", () => {
    const s = sitting();
    s.apply({ type: "qa.retract", id: "qa_00376800_00410700" });
    s.apply({ type: "insight", turn_id: "t_00410700", responds_to: "t_00376800", answer: "not_addressed" } as Insight & { type: "insight" });
    const m = rhythm(s).markers.find((x) => x.kind === "dodge")!;
    expect(m).toMatchObject({ t: 410.7, who: "Burnham", what: "Not answered", name: "Not answered" });
  });

  it("stays quick with hundreds of marks", () => {
    const s = new LiveStore();
    const turns: Turn[] = [], claims: Claim[] = [];
    for (let i = 0; i < 600; i++) {
      turns.push(turn(`t_${i}`, `Member ${i % 40}`, `m${i % 40}`, i % 2 ? "Labour" : "Conservative", i % 2 ? "government" : "opposition", i * 20, i * 20 + 18, BURNHAM_2));
      claims.push(claim(`c_${i}`, `t_${i}`, `Member ${i % 40}`, ["welfare", "nhs", "economy"][i % 3], "Under the Tories the deficit doubled"));
    }
    s.hydrate({ ...STATE, turns, claims, qas: [], commitments: [], speakers: [],
      checks: claims.map((c) => ({ type: "check", claim_id: c.id, status: "contradicted", final: true })) });
    const t0 = performance.now();
    const r = rhythm(s);
    expect(r.markers).toHaveLength(600);
    expect(performance.now() - t0).toBeLessThan(200);
    expect(rhythmOf(s)).toBe(rhythmOf(s));   // cached until the store changes
    const before = rhythmOf(s);
    s.apply({ type: "check", claim_id: "c_0", status: "supported", final: true });
    expect(rhythmOf(s)).not.toBe(before);
    expect(rhythmOf(s).markers).toHaveLength(599);
  });
});

describe("the shown range", () => {
  it("is the analysed span widened to every speech", () => {
    expect(rhythm(sitting()).span).toEqual([298.8, 1322.2]);
    expect(rhythm(new LiveStore()).span).toBeNull();
  });

  it("zooms to the analysed part of a long recording, unless asked for the whole sitting", () => {
    const span: [number, number] = [298.8, 1322.2];
    const z = viewRange(span, 3 * 3600, false);
    expect(z.zoomed && z.canZoom).toBe(true);
    expect(z.from).toBeLessThan(298.8);
    expect(z.to).toBeGreaterThan(1322.2);
    expect(viewRange(span, 3 * 3600, true)).toEqual({ from: 0, to: 3 * 3600, zoomed: false, canZoom: true });
    expect(viewRange(span, 1340, false)).toEqual({ from: 0, to: 1340, zoomed: false, canZoom: false });   // most of it is covered
    expect(viewRange(span, 0, false)).toMatchObject({ from: 298.8, to: 1322.2 });   // video not loaded yet
  });

  it("finds the segment under a moment", () => {
    const segs = rhythm(sitting()).speakers;
    expect(segmentAt(segs, 380)?.label).toBe("Kemi Badenoch");
    expect(segmentAt(segs, 375)).toBeNull();
    expect(segmentAt(segs, 10)).toBeNull();
  });
});

describe("answer wording", () => {
  it("says a partial reply 'answered by implication' is only partly answered", () => {
    const s = sitting();
    s.apply({ ...STATE.qas![0], evasion_type: "Implicit" } as Qa);
    expect(rhythm(s).markers.find((m) => m.kind === "dodge")!.what).toBe("Partly answered (answered by implication)");
  });
});
