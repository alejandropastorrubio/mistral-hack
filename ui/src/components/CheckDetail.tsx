// The verdict detail under a point (E4-E7): verdict, confidence, disagreement between checkers, sources with
// "quote found" marks, the correction history, and a link to "How Marx decides".
import type { Check, Claim, PriorCheck, Source, VerdictShown } from "../types";
import { verdictOf } from "../lib/derive";
import { LABEL, MEANING, ukFormat } from "../lib/format";
import { store } from "../lib/store";
import HowMarxDecidesLink from "./HowMarxDecides";
import ReviewBox from "./ReviewBox";
import "./verify.css";

/** Sources as the fact-checker sends them; the two marks are optional (older events lack them). */
export type CheckedSource = Source & { quote_found?: boolean; figure_found?: boolean };

export const verdictLabel = (status: string) => LABEL[status as VerdictShown] || status;

/** Plain wording for a 0..1 confidence; the thresholds match "How Marx decides". */
export function confidenceWord(x: number | null | undefined): string | null {
  if (x == null || !Number.isFinite(x)) return null;
  return x >= 0.75 ? "High confidence" : x >= 0.5 ? "Medium confidence" : "Low confidence";
}

/** What to say about a source's quote and figure, or nothing for events without the marks. */
export function sourceMarks(s: CheckedSource): { ok: boolean; text: string }[] {
  const marks: { ok: boolean; text: string }[] = [];
  if (s.quote_found === true) marks.push({ ok: true, text: "✓ Quote found in the source" });
  if (s.quote_found === false) marks.push({ ok: false, text: "Quote not found in the source" });
  if (s.figure_found === true) marks.push({ ok: true, text: "✓ The claim's figure appears in the source" });
  if (s.figure_found === false) marks.push({ ok: false, text: "The claim's figure is not in this source" });
  return marks;
}

/** "14:03" in UK time, or "" when the stamp cannot be read. */
export function changedAt(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : ukFormat(d).slice(0, 5);
}

export function ConfidenceMeter({ value }: { value?: number | null }) {
  const word = confidenceWord(value);
  if (!word) return null;
  const pct = Math.round(Math.min(1, Math.max(0, value as number)) * 100);
  const level = pct >= 75 ? "high" : pct >= 50 ? "medium" : "low";
  return (
    <p className={`cd-conf ${level}`}>
      <span className="cd-meter" role="meter" aria-label="Confidence" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-valuetext={word}>
        <span style={{ width: `${pct}%` }}></span>
      </span>
      {word}
    </p>
  );
}

export function Disagreement({ d }: { d: Check["disagreement"] }) {
  if (!d) return null;
  return (
    <p className="cd-disagree">
      <b>The two checkers disagreed.</b> One said {verdictLabel(String(d.a))}, the other {verdictLabel(String(d.b))}.
      {d.judge_reason ? <> A judge decided: {d.judge_reason}</> : null}
    </p>
  );
}

export function SourceMarks({ s }: { s: CheckedSource }) {
  const marks = sourceMarks(s);
  if (!marks.length) return null;
  return <p className="cd-marks">{marks.map((m) => <span key={m.text} className={m.ok ? "ok" : "no"}>{m.text}</span>)}</p>;
}

export function Corrections({ history }: { history?: Check["history"] }) {
  if (!history?.length) return null;
  return <>
    <h4>Corrections</h4>
    <ul className="cd-history">
      {[...history].reverse().map((h, i) => (
        <li key={`${h.at}-${i}`}>
          <s><span className="cd-sr">Earlier verdict: </span>{verdictLabel(String(h.status))}{h.conclusion ? `. ${h.conclusion}` : ""}</s>
          <span className="cd-why">{changedAt(h.at) ? `Changed at ${changedAt(h.at)}` : "Changed"}{h.reason ? `: ${h.reason}` : ""}</span>
        </li>
      ))}
    </ul>
  </>;
}

/** E3: "Already corrected on 9 May 2024" when an earlier fact-check found the claim wrong, else "Already checked on …". */
export function priorBadge(p: PriorCheck): string {
  const d = p.date ? new Date(`${p.date}T12:00:00Z`) : null;
  const when = d && !Number.isNaN(d.getTime()) ? ` on ${d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" })}` : "";
  return `${p.corrected ? "Already corrected" : "Already checked"}${when}`;
}

export function PriorChecks({ items }: { items?: PriorCheck[] }) {
  if (!items?.length) return null;
  return <>
    <h4>Checked before</h4>
    <ul className="cd-prior">
      {items.map((p) => (
        <li key={p.url}>
          <span className={`cd-prior-badge${p.corrected ? " corrected" : ""}`}>{priorBadge(p)}</span>{" "}
          by <a href={p.url} target="_blank" rel="noopener">{p.publisher}</a>{p.rating ? `: ${p.rating}` : ""}
        </li>
      ))}
    </ul>
  </>;
}

export default function CheckDetail({ c }: { c: Claim }) {
  const v = verdictOf(store, c);
  const k = store.checks.get(c.id);
  const took = store.took.get(c.id);
  const sources = (k?.sources || []) as CheckedSource[];
  const n = sources.length;
  const decided = !!v && v !== "checking";
  return (
    <div className={`proof v-${decided ? v : "none"}`}>
      {decided ? <>
        <p className="concl">{LABEL[v]}. {k?.conclusion || MEANING[v as Exclude<VerdictShown, "checking">]}</p>
        <ConfidenceMeter value={k?.confidence} />
        {took != null && <p className="took">Checked live in {took} s, against {n} official source{n === 1 ? "" : "s"}.</p>}
        {k?.summary && k.summary !== k.conclusion && <p className="summ">{k.summary}</p>}
        <Disagreement d={k?.disagreement} />
        {n > 0 && <>
          <h4>Source</h4>
          {sources.slice(0, 2).map((s) => (
            <div key={s.url}>
              <p className="src"><a href={s.url} target="_blank" rel="noopener">{s.label || s.url}</a>{s.publisher ? `, ${s.publisher}` : ""}{s.date ? ` (${s.date})` : ""}</p>
              {s.quote && <blockquote>“{s.quote}”</blockquote>}
              <SourceMarks s={s} />
            </div>
          ))}
        </>}
      </> : v === "checking" ? <>
        <p className="concl">Checking against official sources…</p>
        <p className="summ">Official documents and statistics are searched as soon as the point is made. The verdict appears here.</p>
      </> : <p className="summ">An opinion, question or commitment, not a factual claim, so it is not fact-checked.</p>}
      {decided && <ReviewBox c={c} />}
      <PriorChecks items={k?.already_checked} />
      <Corrections history={k?.history} />
      {c.quote && <><h4>What they said</h4><blockquote>“{c.quote}”</blockquote></>}
      {!!c.context?.length && <><h4>Explained</h4><dl>{c.context.map((x) => <div key={x.term}><dt>{x.term}:</dt> <dd>{x.explanation}</dd></div>)}</dl></>}
      <h4>Topic</h4><p className="src">{c.topic}</p>
      {v && <p className="cd-how"><HowMarxDecidesLink /></p>}
    </div>
  );
}
