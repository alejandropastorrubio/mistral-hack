// The rhythm strip under the video (D3): who held the floor, what they were talking about, and the
// moments worth going back to (false or misleading claims, dodged questions, commitments, interjections).
// Pure functions over the store; rhythmOf() caches the result per store version.
import type { Claim } from "../types";
import { timeAtChar } from "./citation";
import { answers, evasionWords, QUALITY, verdictOf } from "./derive";
import { displayName, partyColour, pointText, profileFrom, surname, trim } from "./format";
import type { LiveStore } from "./store";

export interface Segment { t0: number; t1: number; key: string; label: string; colour: string }
export type MarkKind = "false" | "misleading" | "dodge" | "commitment" | "interjection";
export const MARK: Record<MarkKind, { glyph: string; name: string }> = {
  false: { glyph: "✗", name: "False" },
  misleading: { glyph: "!", name: "Misleading" },
  dodge: { glyph: "◇", name: "Question not answered" },
  commitment: { glyph: "⚑", name: "Commitment" },
  interjection: { glyph: "✕", name: "Interjection" },
};
export interface Marker {
  id: string;
  kind: MarkKind;
  t: number;
  /** who it is about, short ("Burnham") */
  who: string;
  /** what happened, in a few words ("Dodged the question") */
  what: string;
  /** the kind in words ("Partly answered", "False") */
  name: string;
  turnId?: string;
}
export interface Rhythm {
  speakers: Segment[];
  topics: Segment[];
  markers: Marker[];
  /** the part of the recording analysed so far, or null when nothing is */
  span: [number, number] | null;
}

const CHAIR_COLOUR = "#384049";
// seconds: the same speaker (or topic) either side of a gap this short is one segment
const SPEAKER_GAP = 2, TOPIC_GAP = 6;

// Distinct, mid-tone hues that read on white and are not the main party colours.
const TOPIC_COLOURS = ["#7a5195", "#2a9d8f", "#e76f51", "#8ab17d", "#457b9d", "#c8553d", "#b5838d", "#6d597a",
  "#e9a03b", "#3d8361", "#9c6644", "#5e60ce"];
/** A colour for a topic that stays the same across reloads and sittings (a hash of its id). */
export function topicColour(id: string): string {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0;
  return TOPIC_COLOURS[h % TOPIC_COLOURS.length];
}

function push(out: Segment[], seg: Segment, gap: number) {
  const last = out[out.length - 1];
  if (last && last.key === seg.key && seg.t0 - last.t1 < gap) last.t1 = Math.max(last.t1, seg.t1);
  else out.push(seg);
}

/** When a claim was said: where its quote sits in the speech, else the time the extractor gave. */
export function claimTime(s: LiveStore, c: Claim): number {
  const t = s.turnOf(c.turn_id);
  if (t && c.quote) {
    const at = t.text.toLowerCase().indexOf(c.quote.toLowerCase());
    if (at >= 0) return timeAtChar(t, at);
  }
  return Number.isFinite(c.t_audio) && c.t_audio > 0 ? c.t_audio : t?.t_start ?? 0;
}

const shortName = (name?: string | null) => surname(name) || name || "Unknown";

export function rhythm(s: LiveStore): Rhythm {
  const rows = s.orderedTurns();
  const speakers: Segment[] = [], topics: Segment[] = [], markers: Marker[] = [];

  for (const { turn: t, claims } of rows) {
    const t1 = Math.max(t.t_end || t.t_start, t.t_start + 0.5);
    const p = profileFrom(s.speakers, t.speaker_key, t);
    push(speakers, {
      t0: t.t_start, t1, key: t.speaker_key || "unknown", label: displayName(p, t.speaker_key),
      colour: t.side === "chair" || p?.kind === "chair" ? CHAIR_COLOUR : partyColour(p ?? t),
    }, SPEAKER_GAP);
    // topics: each claim's topic runs from where it was said to where the next claim starts
    const said = claims.map((id) => s.claims.get(id)).filter((c): c is Claim => !!c && !!c.topic_id)
      .map((c) => ({ c, at: claimTime(s, c) })).sort((a, b) => a.at - b.at);
    said.forEach(({ c }, i) => {
      const topic = s.topics.get(c.topic_id);
      push(topics, {
        t0: i === 0 ? t.t_start : said[i].at, t1: i + 1 < said.length ? said[i + 1].at : t1, key: c.topic_id,
        label: topic?.label || topic?.title || c.topic || c.topic_id, colour: topicColour(c.topic_id),
      }, TOPIC_GAP);
    });
    for (const { c, at } of said) {
      const v = verdictOf(s, c);
      if (v !== "contradicted" && v !== "misleading") continue;
      const kind: MarkKind = v === "contradicted" ? "false" : "misleading";
      markers.push({ id: `v_${c.id}`, kind, t: at, who: shortName(c.speaker || t.speaker), name: MARK[kind].name,
        what: `${MARK[kind].name}: ${trim(pointText(c, s.points), 90)}`, turnId: t.id });
    }
  }
  // claims whose speech has not arrived yet carry no topic segment, and no verdict marker either: their time is a guess

  for (const a of answers(s)) {
    if (a.quality === "clear_reply") continue;
    const t = s.qas.get(a.id)?.t;
    const label = QUALITY[a.quality].label, how = evasionWords(a.type);
    // CLARITY's "Answered by implication" on a reply rated partial reads as answered: say both
    const what = !how ? label : /^Answered/.test(how) ? `${label} (${how.toLowerCase()})` : how;
    markers.push({ id: `a_${a.id}`, kind: "dodge", t: Number.isFinite(t) ? (t as number) : a.at.t_start,
      who: shortName(a.answerer || a.at.speaker), name: label, what, turnId: a.at.id });
  }
  for (const c of s.commitments.values()) {
    const turn = s.turnOf(c.turn_id);
    const t = Number.isFinite(c.t) ? (c.t as number) : turn?.t_start;
    if (t == null) continue;
    markers.push({ id: `c_${c.id}`, kind: "commitment", t, who: shortName(c.speaker || turn?.speaker), name: MARK.commitment.name,
      what: `Commitment: ${trim(c.summary || c.quote, 90)}`, turnId: c.turn_id });
  }
  for (const j of s.interjections.values()) {
    if (!Number.isFinite(j.t)) continue;
    markers.push({ id: `j_${j.id}`, kind: "interjection", t: j.t as number, who: j.by ? shortName(j.by) : "A member",
      name: MARK.interjection.name, what: j.target ? `Interrupted ${j.target}` : "Interjection" });
  }
  markers.sort((a, b) => a.t - b.t || a.id.localeCompare(b.id));

  // what has been analysed: the coverage the server reports, widened to every speech we hold
  let lo = Infinity, hi = -Infinity;
  for (const [a, b] of s.coverage) { lo = Math.min(lo, a); hi = Math.max(hi, b); }
  for (const x of speakers) { lo = Math.min(lo, x.t0); hi = Math.max(hi, x.t1); }
  return { speakers, topics, markers, span: lo < hi ? [lo, hi] : null };
}

const memo = new WeakMap<LiveStore, { v: number; r: Rhythm }>();
/** rhythm(s), worked out again only when the store has changed. */
export function rhythmOf(s: LiveStore): Rhythm {
  const v = s.getVersion(), hit = memo.get(s);
  if (hit && hit.v === v) return hit.r;
  const r = rhythm(s);
  memo.set(s, { v, r });
  return r;
}

export interface Range { from: number; to: number; zoomed: boolean; canZoom: boolean }
/**
 * The stretch of time the strip shows. The whole recording, on the same scale as the scrub bar, unless
 * the analysed part is a small share of a long recording: then that part, padded a little, unless the
 * reader asked for the whole sitting.
 */
export function viewRange(span: [number, number] | null, duration: number, whole: boolean): Range {
  if (!span) return { from: 0, to: Math.max(duration, 1), zoomed: false, canZoom: false };
  if (!(duration > 0)) return { from: span[0], to: Math.max(span[1], span[0] + 1), zoomed: true, canZoom: false };
  const canZoom = span[1] - span[0] < 0.75 * duration;
  if (whole || !canZoom) return { from: 0, to: duration, zoomed: false, canZoom };
  const pad = (span[1] - span[0]) * 0.02;
  return { from: Math.max(0, span[0] - pad), to: Math.min(duration, span[1] + pad), zoomed: true, canZoom };
}

/** The segment under time `t`, if any. `segs` sorted by t0. */
export function segmentAt(segs: Segment[], t: number): Segment | null {
  let lo = 0, hi = segs.length - 1, hit = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid].t0 <= t) { hit = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return hit >= 0 && t < segs[hit].t1 ? segs[hit] : null;
}
