// Links and query strings of the memory features (no DOM, no player: unit-tested on their own).

export interface SearchFilters {
  q?: string; speaker?: string; topic?: string; verdict?: string; kind?: string; evasion?: boolean; commitment?: boolean;
  from?: string; to?: string; session?: string; chapter?: string; offset?: number; limit?: number;
}

/** Query string for /live/search from the filters (empty values left out). */
export function searchQuery(f: SearchFilters, semantic = true): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(f)) {
    if (v === undefined || v === null || v === "" || v === false) continue;
    p.set(k, v === true ? "1" : String(v));
  }
  if (!semantic) p.set("semantic", "0");
  return p.toString();
}

/** A sitting at a moment (seconds into its recording): what every search result and citation opens. */
export const momentHref = (session: string, t: number | null | undefined) =>
  `/?session=${encodeURIComponent(session)}${t != null ? `&t=${Math.max(0, Math.floor(t))}` : ""}`;

/** The profile page of a speaker; `from` is the sitting to come back to. */
export const profileHref = (key: string, from?: string) =>
  `/?profile=${encodeURIComponent(key)}${from ? `&from=${encodeURIComponent(from)}` : ""}`;

/** A rate as a whole percentage ("–" when there is nothing to rate). */
export const pct = (r: number | null | undefined) => (r == null ? "–" : `${Math.round(r * 100)}%`);

/** Seconds into a recording as h:mm:ss (another sitting's clock is not this page's). */
export function at(t: number): string {
  const s = Math.max(0, Math.floor(t));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`;
}
