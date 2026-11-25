// The end-of-sitting briefing: one page for a team that could not watch, written on request or by
// itself when the sitting ends. Every briefing is kept on the server, so it can be shared as a link
// (?brief=<session>), printed as a PDF from that page, or downloaded as Word.
import { useState } from "react";
import type { Verdict } from "../../types";
import { briefingDocxUrl, briefingShareUrl, writeBriefing } from "../../lib/api";
import { briefingText, kicker } from "../../lib/briefing";
import { verdictOf } from "../../lib/derive";
import { config, hhmm, LABEL } from "../../lib/format";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";
import BriefingDocument from "../BriefingDocument";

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
          <p>One page for the team: what happened, what it means, what to do first, the claims that did not hold up, the questions dodged, the commitments and clips ready to share. It is written by itself when the sitting ends.</p>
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
  const from = b.from ?? Math.min(...[...s.turns.values()].map((e) => e.turn?.t_start ?? Infinity), b.until);
  const head = kicker(b, cfg ?? undefined, `${hhmm(from)}–${hhmm(b.until)}`);
  const share = briefingShareUrl(b.session || session, b.version);

  const copy = async (text: string, done: string) => {
    try { await navigator.clipboard.writeText(text); setStatus(done); }
    catch { setStatus("Copy is blocked here; select the text instead."); }
  };
  // the share page, printed: the browser's "Save as PDF" turns it into the document
  const pdf = () => { window.open(briefingShareUrl(b.session || session, b.version, true), "_blank", "noopener"); };

  const tallies = sides.length > 0 && (
    <div className="b-tallies">
      {sides.map((k) => (
        <div className="b-tally" key={k}>
          <span>{sideName(k)}</span>
          {TALLIED.filter((v) => tally[k]![v]).map((v) => <b key={v} className={`v-${v}`}>{tally[k]![v]} {LABEL[v].toLowerCase()}</b>)}
        </div>
      ))}
    </div>
  );
  const written = b.auto ? `Written automatically when the sitting ended, in ${b.seconds} s from ${b.turns} speeches.`
    : `Written live in ${b.seconds} s from ${b.turns} speeches.`;

  return (
    <div className="briefing" id="briefing">
      <BriefingDocument b={b} kicker={head} extra={tallies} footer={
        <div className="b-actions">
          <button type="button" id="brief-share" onClick={() => copy(share, "Link copied. Anyone who can reach this server can open it.")} title={share}>Copy share link</button>
          <button type="button" id="brief-pdf" onClick={pdf}>Download PDF</button>
          <a className="b-button" id="brief-docx" href={briefingDocxUrl(b.session || session, b.version)} download>Download Word</a>
          <button type="button" id="brief-copy" onClick={() => copy(briefingText(b, head, share), "Copied.")}>Copy as text</button>
          <button type="button" id="brief-again" disabled={busy} onClick={write}>Write it again</button>
          <span className="hint" id="brief-status">{status ?? written}</span>
        </div>
      } />
    </div>
  );
}
