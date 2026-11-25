// Sentences of a speech, with an estimated time for each, and citations in the style of Hansard.
//
// The speech recogniser gives a time for the whole turn only, not for each word, so a sentence's time is
// estimated by spreading the turn's [t_start, t_end] across its text in proportion to character length.
import type { SessionConfig, Turn } from "../types";

/** How far a passage of the transcript can be trusted. "official" is for when Hansard's text replaces ours. */
export type RecordStatus = "provisional" | "automatic" | "official";
export const RECORD: Record<RecordStatus, string> = {
  provisional: "Provisional, still being spoken",
  automatic: "Automatic transcript, not the official record",
  official: "Official report (Hansard)",
};

export interface Piece { text: string; start: number; end: number }
export interface Sentence extends Piece { t0: number; t1: number }

// a full stop after these does not end a sentence
const ABBR = /(?:^|[\s(])(?:Mr|Mrs|Ms|Dr|St|No|Rt|Hon|Prof|Gen|Col|Lt|vs|etc|e\.g|i\.e)\.$/i;

/**
 * The text cut into sentences. Each piece keeps its trailing spaces, so joining the pieces gives back the
 * text exactly (the guided tours search the rendered text for their quote).
 */
export function splitSentences(text: string): Piece[] {
  const out: Piece[] = [];
  const end = /[.!?…]+["'”’)\]]*\s+/g;
  let from = 0;
  for (let m = end.exec(text); m; m = end.exec(text)) {
    if (m[0][0] === "." && ABBR.test(text.slice(Math.max(from, m.index - 6), m.index + 1))) continue;
    const to = m.index + m[0].length;
    out.push({ text: text.slice(from, to), start: from, end: to });
    from = to;
  }
  if (from < text.length) out.push({ text: text.slice(from), start: from, end: text.length });
  return out;
}

type Timed = Pick<Turn, "text" | "t_start" | "t_end">;

/** The time at a character of the turn's text (proportional to its position in the text). */
export function timeAtChar(t: Timed, i: number): number {
  const n = t.text.length, d = Math.max(0, (t.t_end || t.t_start) - t.t_start);
  if (!n) return t.t_start;
  return t.t_start + (Math.min(n, Math.max(0, i)) / n) * d;
}

const cache = new WeakMap<object, Sentence[]>();
/** The turn's sentences with their estimated times. Cached per turn object (a revised turn is a new object). */
export function sentencesOf(t: Timed): Sentence[] {
  let s = cache.get(t);
  if (!s) {
    s = splitSentences(t.text).map((p) => ({ ...p, t0: timeAtChar(t, p.start), t1: timeAtChar(t, p.end) }));
    cache.set(t, s);
  }
  return s;
}

/** Which sentence is being spoken at `t`: the index into sentencesOf(turn), or -1 outside the turn. */
export function sentenceAt(t: Timed, at: number): number {
  if (!(at >= t.t_start && at < Math.max(t.t_end, t.t_start + 0.01))) return -1;
  const s = sentencesOf(t);
  let i = 0;
  while (i + 1 < s.length && s[i + 1].t0 <= at) i++;
  return s.length ? i : -1;
}

/** The turn being spoken at `at`, and its sentence. `turns` sorted by t_start. */
export function locate<T extends Timed & { id: string }>(turns: T[], at: number): { id: string; i: number } | null {
  let lo = 0, hi = turns.length - 1, hit = -1;
  while (lo <= hi) {   // the last turn starting at or before `at`
    const mid = (lo + hi) >> 1;
    if (turns[mid].t_start <= at) { hit = mid; lo = mid + 1; } else hi = mid - 1;
  }
  // overlapping turns (an interjection inside a speech): look back a little for one that contains `at`
  for (let k = hit; k >= 0 && k >= hit - 3; k--) {
    const i = sentenceAt(turns[k], at);
    if (i >= 0) return { id: turns[k].id, i };
  }
  return null;
}

/** Where `words` first occur in `text` (any case), as [start, end), or null. */
export function markRange(text: string, words: string | undefined | null): [number, number] | null {
  if (!words) return null;
  const at = text.toLowerCase().indexOf(words.toLowerCase());
  return at < 0 ? null : [at, at + words.length];
}

// -- citations --------------------------------------------------------------------------------
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-11-25" → "25 Nov 2026" (the date as written, no time zone involved). */
export function citeDate(iso: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
  if (!m) return iso || "";
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1] || m[2]} ${m[1]}`;
}

type CiteConfig = Pick<SessionConfig, "house" | "title" | "date"> | null | undefined;

/** "HC Deb 25 Nov 2026" for the Commons, "HL Deb …" for the Lords, otherwise "<sitting title>, 25 Nov 2026". */
export function citeSource(cfg: CiteConfig): string {
  const date = citeDate(cfg?.date);
  const house = cfg?.house || "";
  if (/lords/i.test(house)) return `HL Deb ${date}`.trim();
  if (/commons/i.test(house)) return `HC Deb ${date}`.trim();
  return [cfg?.title || house, date].filter(Boolean).join(", ");
}

export interface CiteInput {
  cfg: CiteConfig;
  speaker: string;
  party?: string | null;
  /** the time of day, as shown on the page (e.g. "12:14") */
  time: string;
  quote: string;
  status?: RecordStatus;
}

/** `HC Deb 25 Nov 2026, Andy Burnham (Labour), 12:14, provisional: "…"` */
export function citation({ cfg, speaker, party, time, quote, status = "automatic" }: CiteInput): string {
  const who = party ? `${speaker} (${party})` : speaker;
  const words = quote.replace(/\s+/g, " ").trim().replace(/^["“”]+|["“”]+$/g, "");
  const when = status === "official" ? time : `${time}, provisional`;
  return `${[citeSource(cfg), who, when].filter(Boolean).join(", ")}: "${words}"`;
}
