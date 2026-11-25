// Fact-checks: every checkable claim with its verdict, the most serious first, filterable by verdict.
import { useState } from "react";
import type { VerdictShown } from "../../types";
import { checkable, verdictOf } from "../../lib/derive";
import { hhmm, LABEL, MEANING, ORDER, pointText, trim } from "../../lib/format";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { Verdict } from "../common";
import { ConfidenceMeter, Corrections, Disagreement, SourceMarks, type CheckedSource } from "../CheckDetail";
import HowMarxDecidesLink from "../HowMarxDecides";

export default function Checks() {
  const s = useLive();
  const { revealClaim } = useUi();
  const [filter, setFilter] = useState<VerdictShown | null>(null);

  const items = [...s.claims.values()].filter(checkable).map((c) => ({ c, v: (verdictOf(s, c) || "checking") as VerdictShown }));
  const counts = Object.fromEntries(ORDER.map((v) => [v, 0])) as Record<VerdictShown, number>;
  items.forEach((i) => { counts[i.v]++; });
  const shown = items.filter((i) => !filter || i.v === filter)
    .sort((a, b) => ORDER.indexOf(a.v) - ORDER.indexOf(b.v) || b.c.t_audio - a.c.t_audio);

  return <>
    <div className="check-summary" id="check-summary">
      {items.length > 0 && ORDER.filter((v) => counts[v]).map((v) => (
        <button key={v} type="button" data-filter={v} aria-pressed={filter === v} className={`v-${v}`}
          onClick={() => setFilter((f) => (f === v ? null : v))}><i></i>{counts[v]} {LABEL[v]}</button>
      ))}
      <HowMarxDecidesLink />
    </div>
    <div className="checks" id="checks">
      {shown.map(({ c, v }) => {
        const k = s.checks.get(c.id);
        const concl = v === "checking" ? "Searching official sources…"
          : (k?.conclusion || MEANING[v]) + (k?.summary && k.summary !== k.conclusion ? ` ${k.summary}` : "");
        return (
          <article className="fc" key={c.id}>
            <Verdict status={v} />
            <div>
              <p className="fc-who">{c.speaker}, {hhmm(c.t_audio)}</p>
              <p className="fc-claim">{pointText(c, s.points)}</p>
              <p className="fc-concl">{concl}</p>
              {v !== "checking" && <ConfidenceMeter value={k?.confidence} />}
              {v !== "checking" && <Disagreement d={k?.disagreement} />}
              {c.quote && <p className="fc-said">“{trim(c.quote, 220)}”</p>}
              {v !== "checking" && ((k?.sources || []) as CheckedSource[]).slice(0, 2).map((src) => (
                <div className="fc-src" key={src.url}>
                  Source: <a href={src.url} target="_blank" rel="noopener">{src.label || src.url}</a>
                  {src.quote && <blockquote>“{src.quote}”</blockquote>}
                  <SourceMarks s={src} />
                </div>
              ))}
              <Corrections history={k?.history} />
              <button className="fc-go" type="button" data-claim={c.id} onClick={() => revealClaim(c.id, c.turn_id)}>See it in the timeline</button>
            </div>
          </article>
        );
      })}
    </div>
    <p className="empty center" id="checks-empty" hidden={items.length > 0}>Every factual claim is checked against official sources as soon as it is made. Results appear here.</p>
  </>;
}
