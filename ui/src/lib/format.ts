// Formatting and naming helpers shared by every view. The sitting's config is fixed for the life of the
// page (choosing another sitting reloads it), so it is held here once, at boot.
import type { Claim, SessionConfig, Side, Speaker, Turn, Verdict, VerdictShown } from "../types";

let CFG: SessionConfig | null = null;
export const setConfig = (cfg: SessionConfig | null) => { CFG = cfg; };
export const config = () => CFG;

const UK = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
export const ukFormat = (d: Date) => UK.format(d);

export const LABEL: Record<VerdictShown, string> = {
  supported: "True", contradicted: "False", misleading: "Misleading", context: "Needs context",
  unverified: "Can't verify", checking: "Checking",
};
export const MEANING: Record<Verdict, string> = {
  supported: "Official sources back this up.",
  contradicted: "Official sources say otherwise.",
  misleading: "Partly true, but leaves a false impression.",
  context: "True as far as it goes, but the full picture is different.",
  unverified: "No official source found that settles it yet.",
};
export const ORDER: VerdictShown[] = ["contradicted", "misleading", "supported", "context", "unverified", "checking"];

const PARTY: Record<string, string> = {
  conservative: "#0063ba", labour: "#d50032", "liberal democrat": "#faa61a", "scottish national": "#e8c400",
  "democratic unionist": "#d46a4c", "plaid cymru": "#005b54", green: "#6ab023", "uk independence": "#70147a",
  "social democratic": "#2aa82c", independent: "#909090", speaker: "#384049",
};
type PartyLike = { party?: string | null; party_colour?: string } | null | undefined;
export function partyColour(p: PartyLike): string {
  if (p?.party_colour && p.party_colour !== "#000000") return p.party_colour;
  const name = (p?.party || "").toLowerCase();
  if (name === "psoe") return "#da2330";
  if (name === "pp") return "#1970aa";
  for (const [k, v] of Object.entries(PARTY)) if (name.includes(k)) return v;
  return "#9aa3ab";
}

/** A speaker as far as we know them: the profile the server sent, or what the turn itself says. */
export interface Profile extends Partial<Speaker> { name: string }
type Fallback = { speaker?: string; name?: string; party?: string | null; role?: string | null; constituency?: string | null; side?: Side | null };

export function shortParty(p: Partial<Speaker> | null | undefined): string {
  if (!p?.party || p.party === "Speaker") return "";
  if (p.party.length > 18 && p.party_abbr) return p.party_abbr;
  return p.party.replace(" (Co-op)", "");
}
export function roleOf(p: Partial<Speaker> | null | undefined, turn?: { role?: string | null; side?: Side | null } | null): string {
  if (CFG?.uk_commons === false && (p?.role || turn?.role)) return (p?.role || turn?.role) as string;
  if (p?.kind === "chair" || turn?.side === "chair") return p?.holder ? `Speaker of the House, ${p.holder}` : "Speaker of the House";
  const feedRole = (p?.role || turn?.role || "").replace(/^The /, "");
  if (feedRole) return feedRole;
  const lead = (p?.posts || [])[0];
  if (lead) return lead.name.split(",")[0];
  return p?.member_id ? "Backbench MP" : "";
}
export function roleLine(p: Partial<Speaker> | null | undefined, turn?: { role?: string | null; side?: Side | null } | null): string {
  const role = roleOf(p, turn), party = shortParty(p);
  if (!party || role.includes(party) || (p?.party_abbr && role.includes(p.party_abbr))) return role;
  return role ? `${party}, ${role}` : party;
}
export function profileFrom(speakers: Map<string, Speaker>, key: string | null | undefined, fallback?: Fallback | null): Profile | null {
  const known = key ? speakers.get(key) : undefined;
  if (known) return known;
  if (!fallback) return null;
  return { name: fallback.speaker || fallback.name || "", party: fallback.party, role: fallback.role,
    constituency: fallback.constituency, kind: fallback.side === "chair" ? "chair" : "member" };
}
export const displayName = (p: { name?: string } | null | undefined, key?: string | null) =>
  key === "unknown" ? "Unidentified member" : p?.name || "Unknown";
export const surname = (n?: string | null) => (n || "").replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms|Lord)\s+/, "").split(/\s+/).pop() || "";
export function initials(name?: string | null): string {
  if (!name || /^Unidentified|^Unknown/.test(name)) return "?";
  return name.replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms) /, "").split(/\s+/).map((w) => w[0]).slice(0, 2).join("");
}
export function keyOf(name?: string | null): string {
  return (name || "").replace(/\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?/g, " ").toLowerCase().replace(/[^a-z]/g, "");
}

export function ukTime(t: number): string {
  if (!CFG) return "--:--:--";
  if (!CFG.uk_commons) return new Date(Math.max(0, t) * 1000).toISOString().slice(11, 19);
  return UK.format(new Date(Date.parse(CFG.clip_start_utc) + Math.max(0, t) * 1000));
}
export const hhmm = (t: number) => (CFG?.uk_commons === false ? ukTime(t).replace(/^00:/, "") : ukTime(t).slice(0, 5));
export const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

/** Shorten on a word boundary, with an ellipsis. */
export const trim = (s: string | null | undefined, n: number) => {
  const x = (s || "").trim();
  return x.length > n ? x.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : x;
};
export const head = (s: string, n = 260) => (s.length <= n ? s : s.slice(0, n).replace(/\s+\S*$/, "") + "…");
export const tail = (s: string, n = 260) => (s.length <= n ? s : "…" + s.slice(-n).replace(/^\S*\s+/, ""));
export const cleanTitle = (t?: string | null) =>
  (t || "").replace(/\(Section 13\(1\)\(b\) of the European Union \(Withdrawal\) Act 2018\)/, "").replace(/\s+/g, " ").trim();

export const lane = (side?: Side | null) => (side === "government" ? "gov" : "opp");
export const turnIndex = (id: string) => Number(String(id).split("_").pop()) || 0;

export interface Stance { group: "for" | "against" | "unclear"; label: string; lean: boolean }
export function stance(pos?: string | null): Stance | null {
  const [f, a] = (CFG?.stance_labels as string[] | undefined) || ["For", "Against"];
  switch (pos) {
    case "for": return { group: "for", label: f, lean: false };
    case "against": return { group: "against", label: a, lean: false };
    case "lean_for": return { group: "for", label: `${f} (leaning)`, lean: true };
    case "lean_against": return { group: "against", label: `${a} (leaning)`, lean: true };
    case "undecided": return { group: "unclear", label: "Undecided", lean: false };
    default: return null;
  }
}

const ATTRIB = /^(stated|said|asked|argued|claimed|noted|described|warned|announced|cited|expressed|highlighted|suggested|emphasi[sz]ed|referred to|acknowledged|thanked|called|urged|asserted|confirmed|criticised|criticized|questioned|pointed out|insisted|explained|reiterated|committed|accused|praised|welcomed|rejected|defended|mentioned|added|observed|recalled|indicated)\s+(that\s+|whether\s+|if\s+|for\s+)?/i;
/** The point as a plain sentence: the Reader's rewording, or the extractor's argument without "Said that…". */
export function pointText(c: Claim, points: Map<string, { point: string }>): string {
  const p = points.get(c.id)?.point;
  if (p) return p;
  const s = (c.argument || "").replace(ATTRIB, "");
  return s ? s[0].toUpperCase() + s.slice(1) : c.argument;
}

/** The official parliamentlive.tv player, cut to a speech (no video leaves Parliament's site). */
export function clipUrl(t: Pick<Turn, "t_start" | "t_end">): string | null {
  if (!CFG?.parliamentlive_event) return null;
  const base = Date.parse(CFG.clip_start_utc);
  const iso = (s: number) => new Date(base + Math.max(0, s) * 1000).toISOString().replace(/\.\d{3}Z$/, "+00:00");
  return `https://videoplayback.parliamentlive.tv/Player/Index/${CFG.parliamentlive_event}?in=${encodeURIComponent(iso(t.t_start - 2))}&out=${encodeURIComponent(iso(t.t_end + 2))}`;
}

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
