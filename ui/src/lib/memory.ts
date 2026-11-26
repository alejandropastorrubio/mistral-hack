// Memory across sittings (server: src/despatch/memory/api.py): search, ask with citations, MP profiles,
// "said this before", the consistency record of a point, and evasion rates.
import { useEffect, useSyncExternalStore } from "react";
import type { VerdictShown } from "../types";
import { player } from "./player";
import { momentHref, searchQuery, type SearchFilters } from "./memoryUrl";

export { momentHref, pct, profileHref, searchQuery, type SearchFilters } from "./memoryUrl";

export type DocKind = "turn" | "claim" | "qa" | "commitment";

export interface SnippetPart { text: string; hit: boolean }
export interface SearchHit {
  doc_id: string; session: string; kind: DocKind; ref: string; date: string; title: string;
  speaker: string; speaker_key: string; party?: string | null; role?: string | null; department?: string | null;
  t: number; text: string; quote?: string; topic?: string | null; topic_id?: string | null;
  verdict?: VerdictShown | null; quality?: string | null; evasion?: boolean; evasion_type?: string | null;
  commitment?: boolean; asker?: string | null; asker_key?: string | null; chapter_id?: string | null;
  snippet: SnippetPart[]; link: string; score: number;
}
export interface SearchResult { query: string; mode: "fulltext" | "hybrid"; total: number; results: SearchHit[] }


export interface Facets {
  speakers: { key: string; name: string; party?: string | null; n: number }[];
  topics: { id: string; label: string; n: number }[];
  verdicts: Record<string, number>;
  kinds: Record<string, number>;
  sittings: { session: string; date: string; title: string; n: number }[];
  dates: { from: string | null; to: string | null };
  stats: { sittings: number; docs: number; people: number; by_kind: Record<string, number> };
}

export interface AskScope { kind: "session" | "chapter" | "speaker" | "all"; session?: string; chapter?: string; speaker?: string }
export interface AskSource {
  n: number; cited: boolean; doc_id: string; session: string; title: string; date: string; t: number; kind: DocKind;
  speaker: string; speaker_key: string; party?: string | null; verdict?: string | null; quality?: string | null;
  quote: string; text: string; link: string;
}
export interface AskAnswer {
  question: string; scope: AskScope; model: string; sentences: { text: string; cites: number[] }[];
  sources: AskSource[]; abstained: boolean; reason: string; dropped: { text: string; why: string }[];
  usage: { prompt_tokens?: number; completion_tokens?: number }; cost_usd: number; seconds?: number;
}

export interface Rate { answers: number; evasive: number; non_reply: number; rate: number | null; non_reply_rate: number | null }
export interface RatePoint extends Rate { date: string; session: string; title: string }
export interface EvasionRow extends Rate { key: string; name: string; party?: string | null; role?: string | null; department?: string | null; series: RatePoint[]; ranked: boolean }
export interface EvasionBoard {
  min_answers: number; people: EvasionRow[];
  departments: (Rate & { department: string; series: RatePoint[]; people: string[] })[];
  overall: Rate & { series: RatePoint[] };
}

export interface Moment { doc_id: string; session: string; title: string; date: string; t: number; link: string }
export interface Vote {
  division_id: number; date: string; title: string; vote: "Aye" | "No"; url: string; ayes?: number; noes?: number;
  party?: string; party_line?: "Aye" | "No" | null; party_ayes?: number; party_noes?: number; rebel?: boolean;
}
export interface Profile {
  key: string; name: string; member_id: number | null; party: string | null; party_colour?: string | null; photo?: string | null;
  constituency?: string | null; house?: string | null; role?: string | null; posts: { name: string; kind: string; since?: string }[];
  mp_since?: string | null;
  totals: { sittings: number; speeches: number; claims: number; checked: number; promises: number; questions_asked: number };
  verdicts: Record<string, number>;
  verdict_history: (Moment & { verdict: VerdictShown; point: string; quote?: string; conclusion?: string | null; topic?: string | null })[];
  evasion: Rate & { series: RatePoint[] };
  answers: (Moment & { asker?: string; asked?: string; given?: string; quality?: string; evasion_type?: string | null; explanation?: string | null })[];
  questions: (Moment & { answerer: string; asked?: string; quality?: string })[];
  commitments: (Moment & { summary?: string; quote?: string; kind_of?: string; due?: string | null; firmness?: string })[];
  topics: { id: string; label: string; n: number }[];
  sittings: { session: string; date: string; title: string; link: string; claims: number; answers: Rate;
    speeches: (Moment & { text: string; role?: string | null })[] }[];
  votes: Vote[]; votes_error: string | null; rebellions: number;
}

export interface Earlier {
  doc_id: string; session: string; title: string; date: string; t: number; kind: DocKind; point: string; quote?: string;
  verdict?: string | null; topic?: string | null; similarity: number; matched_by: "meaning" | "words"; link: string;
}
export interface SaidBefore { session: string; claims: Record<string, { n: number; earlier: Earlier[] }> }
export interface Consistency {
  relation: "contradiction" | "shift" | "consistent" | "unrelated" | "unsure"; flag: boolean; verified_quotes: boolean;
  current_quote: string | null; earlier_quote: string | null; explanation: string;
  earlier: { text: string; date: string; where: string; source: "marx" | "hansard"; link: string } | null;
  cost_usd: number; cached: boolean;
}
export interface PointRecord {
  claim: { id: string; session: string; speaker: string; point: string; quote: string; topic?: string | null; date: string; link: string };
  earlier: Earlier[];
  hansard: { date: string; debate?: string; text: string; url: string }[];
  votes: Vote[];
  consistency: Consistency | null;
  notes: string[];
}

async function json<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { error?: string }).error || res.statusText);
  return data as T;
}


export const search = async (f: SearchFilters) => json<SearchResult>(await fetch(`/live/search?${searchQuery(f)}`));
export const facets = async (session?: string) =>
  json<Facets>(await fetch(`/live/search/facets${session ? `?session=${encodeURIComponent(session)}` : ""}`));
export const ask = async (question: string, scope: AskScope) =>
  json<AskAnswer>(await fetch("/live/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, scope }) }));
export const quickPrompts = async () => (await json<{ prompts: { id: string; label: string }[] }>(await fetch("/live/ask/quick"))).prompts;
export const profile = async (speaker: string) => json<Profile>(await fetch(`/live/profile?speaker=${encodeURIComponent(speaker)}`));
export const saidBefore = async (session: string) => json<SaidBefore>(await fetch(`/live/said-before?session=${encodeURIComponent(session)}`));
export const pointRecord = async (session: string, claim: string) =>
  json<PointRecord>(await fetch(`/live/record?session=${encodeURIComponent(session)}&claim=${encodeURIComponent(claim)}`));
export const evasion = async (min = 2) => json<EvasionBoard>(await fetch(`/live/evasion?min=${min}`));

/** The current sitting (from the page URL). */
const currentSession = () => new URLSearchParams(location.search).get("session") || "";

/** Open a moment: in this sitting, play from there; in another, load that sitting at that moment. */
export function openMoment(session: string, t: number | null | undefined, ev?: { preventDefault: () => void; metaKey?: boolean; ctrlKey?: boolean }) {
  if (ev?.metaKey || ev?.ctrlKey) return;          // let the browser open a new tab
  ev?.preventDefault();
  if (session === currentSession() && t != null && player.video) { player.seekTo(t); return; }
  location.href = momentHref(session, t);
}



// -- "said this before": one map per page, fetched by the timeline, read by each point -------------
let said: SaidBefore["claims"] = {};
let saidKey = "";
const saidListeners = new Set<() => void>();
const subscribeSaid = (fn: () => void) => { saidListeners.add(fn); return () => { saidListeners.delete(fn); }; };

/** Fetch the sitting's map again when its number of points has moved on (every few points, not every one). */
export function useSyncSaidBefore(session: string, points: number) {
  const bucket = Math.floor(points / 4);
  useEffect(() => {
    const k = `${session}|${bucket}`;
    if (!session || !points || k === saidKey) return;
    saidKey = k;
    const t = setTimeout(() => {
      saidBefore(session).then((r) => { said = r.claims || {}; saidListeners.forEach((fn) => fn()); }).catch(() => {});
    }, 600);
    return () => clearTimeout(t);
  }, [session, bucket, points]);
}

/** What the speaker said before on the subject of this point (undefined: nothing found). */
export function useSaidBeforeOf(claimId: string) {
  return useSyncExternalStore(subscribeSaid, () => said[claimId]);
}
