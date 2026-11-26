// Everything worked out from the store, in one place, so that every view counts the same way
// (the scorecard, the speaker card and the Speakers tab once disagreed because each counted on its own).
import type { Claim, Turn, VerdictShown } from "../types";
import { LABEL } from "./format";
import { pending, type LiveStore } from "./store";

export const checkable = (c: Claim) => !!(c.checkable || c.prechecked);

export function verdictOf(s: LiveStore, c: Claim): VerdictShown | null {
  if (!checkable(c)) return null;
  const k = s.checks.get(c.id);
  if (!k || pending(k)) return "checking";
  const r = s.reviews.get(c.id);
  // E8: the editor's decision replaces the verdict shown, while it is about the verdict now published
  const status = r && r.original_status === k.status && r.status ? r.status : k.status;
  return (status in LABEL ? status : "unverified") as VerdictShown;
}

// -- answers (D1) ------------------------------------------------------------------------------
export type Quality = "clear_reply" | "ambivalent" | "clear_non_reply";
export const QUALITY: Record<Quality, { label: string; cls: string }> = {
  clear_reply: { label: "Answered", cls: "q-yes" },
  ambivalent: { label: "Partly answered", cls: "q-part" },
  clear_non_reply: { label: "Not answered", cls: "q-no" },
};
const isQuality = (q: unknown): q is Quality => typeof q === "string" && q in QUALITY;

// CLARITY's nine labels, as the analysis emits them ("Partial/half-answer", "Declining to answer"…)
const EVASION_WORDS: Record<string, string> = {
  explicit: "Answered directly", implicit: "Answered by implication", general: "Too general to answer it",
  partial: "Answered only part of it", dodging: "Dodged the question", deflection: "Turned to another subject",
  declining: "Declined to answer", claims_ignorance: "Said they did not know", clarification: "Asked what was meant",
};
export function evasionWords(t?: string | null): string | null {
  const k = String(t || "").toLowerCase().replace(/\/.*$/, "").replace(/ to answer$/, "").trim().replace(/\s+/g, "_");
  return EVASION_WORDS[k] || null;
}

const FROM_READER: Record<string, Quality> = { direct: "clear_reply", partial: "ambivalent", not_addressed: "clear_non_reply" };

export interface Answer {
  id: string;
  quality: Quality;
  type: string | null;
  why?: string;
  q?: string | null;
  a?: string | null;
  qt?: Turn;
  at: Turn;
  asker?: string;
  answerer?: string;
}

/** Question → answer pairs: the CLARITY pairs, plus the Reader's per-turn rating for older sittings. */
export function answers(s: LiveStore): Answer[] {
  const out: Answer[] = [];
  for (const q of s.qas.values()) {
    const at = s.turnOf(q.answer_turn_id);
    if (!at || !isQuality(q.answer_quality)) continue;
    out.push({ id: q.id, quality: q.answer_quality, type: q.evasion_type || null, why: q.evasion_explanation,
      q: q.question_quote, a: q.answer_quote, qt: s.turnOf(q.question_turn_id), at, asker: q.asker, answerer: q.answerer });
  }
  const covered = new Set([...s.qas.values()].map((q) => q.answer_turn_id));
  for (const [id, e] of s.turns) {
    const ins = e.insight;
    if (!e.turn || !ins || covered.has(id) || !ins.answer || !FROM_READER[ins.answer] || !ins.responds_to) continue;
    const qt = s.turnOf(ins.responds_to);
    if (!qt || qt.side === "chair") continue;
    out.push({ id: `r_${id}`, quality: FROM_READER[ins.answer], type: null, why: ins.answer_note, qt, at: e.turn });
  }
  return out.sort((a, b) => a.at.t_start - b.at.t_start);
}

// -- per speaker (D2) --------------------------------------------------------------------------
type Tally = Record<Quality, number>;
const tally = (): Tally => ({ clear_reply: 0, ambivalent: 0, clear_non_reply: 0 });
export const total = (o: Record<string, number>) => Object.values(o).reduce((n, v) => n + v, 0);

export interface SpeakerRow {
  key: string;
  turn: Turn;
  secs: number;
  speeches: number;
  words: number;
  longest: number;
  claims: number;
  verdicts: Record<"supported" | "contradicted" | "misleading" | "context", number>;
  asked: Tally;
  gave: Tally;
  promises: number;
  interrupts: number;
  interrupted: number;
  first: number;
}

/** One row per speaker (the chair excluded): time, speeches, claims and checks, answers, promises. */
export function scoreboard(s: LiveStore): SpeakerRow[] {
  const rows = new Map<string, SpeakerRow>();
  const row = (t: Turn) => {
    const k = t.speaker_key || "unknown";
    let r = rows.get(k);
    if (!r) {
      r = { key: k, turn: t, secs: 0, speeches: 0, words: 0, longest: 0, claims: 0,
        verdicts: { supported: 0, contradicted: 0, misleading: 0, context: 0 }, asked: tally(), gave: tally(),
        promises: 0, interrupts: 0, interrupted: 0, first: t.t_start };
      rows.set(k, r);
    }
    return r;
  };
  for (const e of s.turns.values()) {
    const t = e.turn;
    if (!t || t.side === "chair") continue;
    const r = row(t), d = Math.max(0, (t.t_end || t.t_start) - t.t_start);
    r.secs += d; r.longest = Math.max(r.longest, d);
    r.words += (t.text || "").split(/\s+/).length;
    if (!t.continues) r.speeches += 1;   // a speech resumed after an interruption is the same speech
    for (const id of e.claims) {
      const c = s.claims.get(id);
      if (!c) continue;
      r.claims += 1;
      const v = verdictOf(s, c);
      if (v && v in r.verdicts) r.verdicts[v as keyof SpeakerRow["verdicts"]] += 1;
    }
  }
  for (const x of answers(s)) {
    if (x.qt && x.qt.side !== "chair") row(x.qt).asked[x.quality] += 1;
    row(x.at).gave[x.quality] += 1;
  }
  for (const c of s.commitments.values()) { const t = s.turnOf(c.turn_id); if (t) row(t).promises += 1; }
  for (const j of s.interjections.values()) {
    for (const [who, field] of [[j.by, "interrupts"], [j.target, "interrupted"]] as const) {
      const hit = [...rows.values()].find((r) => r.turn.speaker === who || r.key === who);
      if (hit) hit[field] += 1;
    }
  }
  return [...rows.values()].filter((r) => r.secs > 0 || total(r.asked) || total(r.gave)).sort((a, b) => b.secs - a.secs);
}

export interface SpeakerStats {
  speeches: number;
  points: number;
  verdicts: Partial<Record<VerdictShown, number>>;
  lastHeadline: string | null;
  unanswered: number;
  topics: string[];
}
/** For the card of whoever holds the floor. */
export function speakerStats(s: LiveStore, key: string): SpeakerStats {
  const turns = [...s.turns.values()].filter((e) => e.turn?.speaker_key === key);
  const claims = turns.flatMap((e) => e.claims.map((c) => s.claims.get(c)).filter((c): c is Claim => !!c));
  const verdicts: SpeakerStats["verdicts"] = {};
  claims.forEach((c) => { const v = verdictOf(s, c); if (v) verdicts[v] = (verdicts[v] || 0) + 1; });
  const last = turns.filter((e) => e.insight?.headline).sort((a, b) => (b.turn?.t_start || 0) - (a.turn?.t_start || 0))[0];
  return {
    speeches: turns.filter((e) => e.turn && !e.turn.continues).length,
    points: claims.length,
    verdicts,
    lastHeadline: last?.insight?.headline || null,
    unanswered: answers(s).filter((x) => x.at.speaker_key === key && x.quality === "clear_non_reply").length,
    topics: [...new Set(claims.map((c) => c.topic))].slice(0, 3),
  };
}

export interface Position { position: string; reason: string; quote: string }
/** The latest stance each speaker has taken on the question before the House. */
export function positions(s: LiveStore): Map<string, Position> {
  const out = new Map<string, Position>();
  const ordered = [...s.turns.values()].filter((e) => e.insight && e.turn)
    .sort((a, b) => (a.turn as Turn).t_start - (b.turn as Turn).t_start);
  for (const e of ordered) {
    const ins = e.insight!;
    if (ins.position && !["unclear", "not_stated"].includes(ins.position)) {
      out.set((e.turn as Turn).speaker_key, { position: ins.position, reason: ins.position_reason || "", quote: ins.position_quote || "" });
    }
  }
  return out;
}
