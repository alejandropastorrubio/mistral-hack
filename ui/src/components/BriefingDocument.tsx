// The briefing as a document, in its fixed sections. Used by the Briefing tab and by the share page
// (?brief=<session>), which prints as the PDF. Styles: outputs.css (screen and print).
import type { ReactNode } from "react";
import type { Briefing, Verdict } from "../types";
import { doFirst, followUps } from "../lib/briefing";
import "./outputs.css";

const flagOf = (verdict: string): { cls: Verdict; label: string } =>
  /false|contradict/i.test(verdict) ? { cls: "contradicted", label: "False" }
    : /mislead/i.test(verdict) ? { cls: "misleading", label: "Misleading" } : { cls: "context", label: "Needs context" };
const colour = (i: number) => (i === 0 ? "var(--for)" : i === 1 ? "var(--against)" : "var(--muted)");

function Part({ title, empty, children, show }: { title: string; empty: string; children?: ReactNode; show: boolean }) {
  return (
    <section className="bd-part">
      <h3 className="b-h">{title}</h3>
      {show ? children : <p className="bd-none">{empty}</p>}
    </section>
  );
}

export default function BriefingDocument({ b, kicker, extra, footer }: { b: Briefing; kicker: string; extra?: ReactNode; footer?: ReactNode }) {
  const first = doFirst(b), clips = b.clips || [], more = followUps(b);
  return (
    <article className="b-page bd" id="briefing-doc">
      <p className="b-kicker">{kicker}</p>
      <h2>{b.headline}</h2>
      {extra}
      <Part title="What happened" empty="" show>
        <p className="b-sum">{b.summary}</p>
        {b.key_moments.length > 0 && (
          <ol className="b-moments bd-moments">
            {b.key_moments.map((m, i) => <li key={i}><span className="b-time">{m.time}</span><b>{m.speaker}</b> {m.what}</li>)}
          </ol>
        )}
      </Part>
      <Part title="What it means" empty="Nothing recorded." show={!!b.what_it_means || b.sides.length > 0}>
        {b.what_it_means && <p className="bd-lead">{b.what_it_means}</p>}
        {b.sides.length > 0 && (
          <div className="b-sides">
            {b.sides.slice(0, 3).map((x, i) => (
              <section key={i} style={{ "--c": colour(i) } as React.CSSProperties}>
                <h3>{x.side}</h3><p>{x.case}</p>
                <p className="b-sw"><span>Best moment</span>{x.strongest}</p>
                <p className="b-sw"><span>Weak spot</span>{x.weakest}</p>
              </section>
            ))}
          </div>
        )}
      </Part>
      <Part title="What to do first" empty="Nothing recorded." show={first.length > 0}>
        <ol className="bd-todo">{first.map((x, i) => <li key={i}>{x}</li>)}</ol>
      </Part>
      <Part title="Claims that did not hold up" empty="No claim was found false or misleading." show={b.flagged.length > 0}>
        <ul className="b-facts">
          {b.flagged.map((f, i) => {
            const v = flagOf(f.verdict);
            return <li key={i}><span className={`verdict v-${v.cls}`}>{v.label}</span><div><b>{f.speaker}</b> “{f.claim}”<span>{f.why}</span></div></li>;
          })}
        </ul>
      </Part>
      <Part title="Questions dodged" empty="No question was left unanswered." show={b.unanswered.length > 0}>
        <ul className="bd-list">{b.unanswered.map((u, i) => <li key={i}><b>{u.asked_by}</b> to <b>{u.asked_to}</b>: {u.question}</li>)}</ul>
      </Part>
      <Part title="Commitments" empty="No commitment was made." show={b.commitments.length > 0}>
        <ul className="bd-list">{b.commitments.map((c, i) => <li key={i}><b>{c.speaker}</b>: {c.commitment}</li>)}</ul>
      </Part>
      <Part title="Clips ready" empty="No clips were picked." show={clips.length > 0}>
        <ul className="bd-list bd-clips">
          {clips.map((c, i) => (
            <li key={i}>
              {c.time && <span className="b-time">{c.time}</span>}<b>{c.speaker}</b> {c.why}
              {c.url && <> <a href={c.url} target="_blank" rel="noreferrer">Watch on parliamentlive.tv</a></>}
            </li>
          ))}
        </ul>
      </Part>
      {b.quotes.length > 0 && (
        <section className="bd-part">
          <h3 className="b-h">Lines to quote</h3>
          <div className="b-quotes">{b.quotes.slice(0, 3).map((q, i) => <blockquote key={i}>“{q.quote}”<cite>{q.speaker}</cite></blockquote>)}</div>
        </section>
      )}
      {more.length > 0 && (
        <section className="bd-part">
          <h3 className="b-h">Follow up</h3>
          <ul className="bd-list">{more.map((w, i) => <li key={i}>{w}</li>)}</ul>
        </section>
      )}
      {footer}
    </article>
  );
}
