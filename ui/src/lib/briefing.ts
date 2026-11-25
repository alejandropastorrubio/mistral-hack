// The shareable briefing's fixed sections, shared by the Briefing tab, the share page and "Copy as text".
// Same order and fallbacks as src/despatch/live/briefing_export.py (the Word export), so the three read
// the same. Briefings written before what_it_means / do_first / clips existed still fill every section.
import type { Briefing } from "../types";

export const SECTIONS = ["What happened", "What it means", "What to do first", "Claims that did not hold up",
  "Questions dodged", "Commitments", "Clips ready"] as const;

/** What to do first: the new field, else the older "follow up" list. */
export const doFirst = (b: Briefing): string[] => (b.do_first?.length ? b.do_first : b.watch_next || []);
/** Follow-ups shown on their own only when they are not already standing in for "what to do first". */
export const followUps = (b: Briefing): string[] => (b.do_first?.length ? b.watch_next || [] : []);

/** 'Prime Minister's Questions, House of Commons, 18 November 2026, 12:04–12:14' */
export function kicker(b: Briefing, fallback?: { title?: string; house?: string; date?: string }, span?: string): string {
  const title = b.title || fallback?.title, house = b.house || fallback?.house, day = b.date || fallback?.date;
  const date = day ? new Date(`${day}T12:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }) : "";
  const times = span ?? [b.from_hhmm, b.until_hhmm].filter(Boolean).join("–");
  return [title, house, date, times].filter(Boolean).join(", ");
}

export function briefingText(b: Briefing, head: string, link?: string): string {
  const L = [`# ${head}`, "", b.headline, ""];
  const section = (title: string, lines: string[], empty: string, lead?: string) => {
    L.push(`## ${title}`);
    if (lead) L.push(lead);
    if (lines.length) lines.forEach((x) => L.push(`- ${x}`));
    else if (!lead) L.push(empty);
    L.push("");
  };
  section("What happened", b.key_moments.map((m) => `${m.time} ${m.speaker}: ${m.what}`), "", b.summary);
  section("What it means", b.sides.map((x) => `${x.side}: ${x.case} Best moment: ${x.strongest} Weak spot: ${x.weakest}`), "Nothing recorded.", b.what_it_means);
  section("What to do first", doFirst(b), "Nothing recorded.");
  section("Claims that did not hold up", b.flagged.map((f) => `${f.speaker} (${f.verdict}): "${f.claim}" ${f.why}`), "No claim was found false or misleading.");
  section("Questions dodged", b.unanswered.map((u) => `${u.asked_by} to ${u.asked_to}: ${u.question}`), "No question was left unanswered.");
  section("Commitments", b.commitments.map((c) => `${c.speaker}: ${c.commitment}`), "No commitment was made.");
  section("Clips ready", (b.clips || []).map((c) => `${c.time ? `${c.time} ` : ""}${c.speaker}: ${c.why}${c.url ? ` ${c.url}` : ""}`), "No clips were picked.");
  if (b.quotes.length) section("Lines to quote", b.quotes.map((q) => `${q.speaker}: "${q.quote}"`), "");
  if (followUps(b).length) section("Follow up", followUps(b), "");
  if (link) L.push(`Full briefing: ${link}`);
  return L.join("\n").trim();
}
