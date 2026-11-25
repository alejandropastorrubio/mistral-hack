// The end-of-sitting briefing: one page for a team that could not watch, written on request.
import { useState } from "react";
import type { Briefing as BriefingData, Verdict } from "../../types";
import { writeBriefing } from "../../lib/api";
import { verdictOf } from "../../lib/derive";
import { config, hhmm, LABEL } from "../../lib/format";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";

function briefingText(b: BriefingData): string {
  const cfg = config();
  const L = [`# ${cfg?.title}, ${cfg?.date}`, "", b.headline, "", b.summary, "", "## Key moments"];
  b.key_moments.forEach((m) => L.push(`- ${m.time} ${m.speaker}: ${m.what}`));
  L.push("", "## Each side's case");
  b.sides.forEach((x) => L.push(`- ${x.side}: ${x.case} Strongest: ${x.strongest} Weakest: ${x.weakest}`));
  if (b.unanswered.length) { L.push("", "## Questions not answered"); b.unanswered.forEach((u) => L.push(`- ${u.asked_by} to ${u.asked_to}: ${u.question}`)); }
  if (b.flagged.length) { L.push("", "## Claims that did not stand up"); b.flagged.forEach((f) => L.push(`- ${f.speaker} (${f.verdict}): ${f.claim} ${f.why}`)); }
  if (b.commitments.length) { L.push("", "## Commitments"); b.commitments.forEach((c) => L.push(`- ${c.speaker}: ${c.commitment}`)); }
  if (b.quotes.length) { L.push("", "## Lines to quote"); b.quotes.forEach((q) => L.push(`- ${q.speaker}: "${q.quote}"`)); }
  if (b.watch_next.length) { L.push("", "## Follow up"); b.watch_next.forEach((w) => L.push(`- ${w}`)); }
  return L.join("\n");
}

const flagOf = (verdict: string): { cls: Verdict; label: string } =>
  /false|contradict/i.test(verdict) ? { cls: "contradicted", label: "False" }
    : /mislead/i.test(verdict) ? { cls: "misleading", label: "Misleading" } : { cls: "context", label: "Needs context" };
const colour = (i: number) => (i === 0 ? "var(--for)" : i === 1 ? "var(--against)" : "var(--muted)");
const TALLIED = ["supported", "contradicted", "misleading", "context"] as const;

export default function Briefing() {
  const s = useLive();
  const { session } = useUi();
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const cfg = config();
  const b = s.briefing;

  const write = async () => {
    setBusy(true);
    setStatus("Writing the briefing from everything analysed so far…");
    try {
      await writeBriefing(session);
      setStatus(null);
    } catch (err) {
      setStatus(err instanceof Error ? err.message : String(err));
    }
    setBusy(false);
  };

  if (!b) {
    return (
      <div className="briefing" id="briefing">
        <div className="b-empty">
          <h2>The briefing</h2>
          <p>One page for the team: what happened, each side's case, the facts that did not hold up and the lines worth quoting.</p>
          <button type="button" className="primary" id="brief-btn" disabled={busy} onClick={write}>Write the briefing</button>
          <p className="hint" id="brief-status">{status}</p>
        </div>
      </div>
    );
  }

  // fact tally per side, straight from the live checks
  const tally: Partial<Record<"gov" | "opp", Partial<Record<Verdict, number>>>> = {};
  for (const c of s.claims.values()) {
    const v = verdictOf(s, c);
    if (!v || v === "checking" || v === "unverified") continue;
    const side = c.side === "government" ? "gov" : "opp";
    const t = (tally[side] = tally[side] || {});
    t[v] = (t[v] || 0) + 1;
  }
  const labels = (cfg?.stance_labels || []) as string[];
  const sideName = (k: "gov" | "opp") => (cfg?.mic ? (k === "gov" ? labels[0] : labels[1]) : (k === "gov" ? "Government" : "Opposition"));
  const sides = (["gov", "opp"] as const).filter((k) => tally[k]);
  const from = Math.min(...[...s.turns.values()].map((e) => e.turn?.t_start ?? Infinity), b.until);

  const copy = async () => {
    try { await navigator.clipboard.writeText(briefingText(b)); setStatus("Copied."); }
    catch { setStatus("Copy is blocked here; select the text instead."); }
  };

  return (
    <div className="briefing" id="briefing">
      <article className="b-page">
        <p className="b-kicker">{cfg?.title}, {hhmm(from)}–{hhmm(b.until)}</p>
        <h2>{b.headline}</h2>
        <p className="b-sum">{b.summary}</p>
        {sides.length > 0 && (
          <div className="b-tallies">
            {sides.map((k) => (
              <div className="b-tally" key={k}>
                <span>{sideName(k)}</span>
                {TALLIED.filter((v) => tally[k]![v]).map((v) => <b key={v} className={`v-${v}`}>{tally[k]![v]} {LABEL[v].toLowerCase()}</b>)}
              </div>
            ))}
          </div>
        )}
        <div className="b-sides">
          {b.sides.slice(0, 2).map((x, i) => (
            <section key={i} style={{ "--c": colour(i) } as React.CSSProperties}>
              <h3>{x.side}</h3><p>{x.case}</p>
              <p className="b-sw"><span>Best moment</span>{x.strongest}</p>
              <p className="b-sw"><span>Weak spot</span>{x.weakest}</p>
            </section>
          ))}
        </div>
        {b.flagged.length > 0 && <>
          <h3 className="b-h">Facts that did not hold up</h3>
          <ul className="b-facts">
            {b.flagged.map((f, i) => {
              const v = flagOf(f.verdict);
              return <li key={i}><span className={`verdict v-${v.cls}`}>{v.label}</span><div><b>{f.speaker}</b> “{f.claim}”<span>{f.why}</span></div></li>;
            })}
          </ul>
        </>}
        {b.quotes.length > 0 && <>
          <h3 className="b-h">Lines of the day</h3>
          <div className="b-quotes">
            {b.quotes.slice(0, 3).map((q, i) => <blockquote key={i}>“{q.quote}”<cite>{q.speaker}</cite></blockquote>)}
          </div>
        </>}
        <details className="b-more">
          <summary>More detail: key moments, questions dodged, commitments, follow-ups</summary>
          <ol className="b-moments">
            {b.key_moments.map((m, i) => <li key={i}><span className="b-time">{m.time}</span><b>{m.speaker}</b> {m.what}</li>)}
          </ol>
          {b.unanswered.length > 0 && <><p className="b-h2">Questions not answered</p><ul>{b.unanswered.map((u, i) => <li key={i}>{u.asked_by} to {u.asked_to}: {u.question}</li>)}</ul></>}
          {b.commitments.length > 0 && <><p className="b-h2">Commitments</p><ul>{b.commitments.map((c, i) => <li key={i}>{c.speaker}: {c.commitment}</li>)}</ul></>}
          {b.watch_next.length > 0 && <><p className="b-h2">Follow up</p><ul>{b.watch_next.map((w, i) => <li key={i}>{w}</li>)}</ul></>}
        </details>
        <div className="b-actions">
          <button type="button" id="brief-copy" onClick={copy}>Copy as text</button>
          <button type="button" id="brief-again" onClick={write}>Write it again</button>
          <span className="hint" id="brief-status">{status ?? `Written live in ${b.seconds} s from ${b.turns} speeches.`}</span>
        </div>
      </article>
    </div>
  );
}
