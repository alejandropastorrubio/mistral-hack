// An MP's profile across every sitting Marx has followed (?profile=<speaker key>[&from=<sitting>]): every
// intervention linked to its moment, verdict history, evasion rate over time, promises, recent votes with
// the ones against their party, and the topics they speak on (G3, G5).
import { useEffect, useState } from "react";
import type { VerdictShown } from "../types";
import * as mem from "../lib/memory";
import { initials } from "../lib/format";
import { Verdict } from "./common";
import { MomentLink } from "./views/Memory";
import { at } from "../lib/memoryUrl";
import "./memory.css";

const day = (d: string) => (d ? new Date(d).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "");
const QUALITY: Record<string, { label: string; cls: string }> = {
  clear_reply: { label: "Answered", cls: "q-yes" }, ambivalent: { label: "Partly answered", cls: "q-part" },
  clear_non_reply: { label: "Not answered", cls: "q-no" },
};

/** Evasion rate by sitting: a line over time, with the numbers in a table for screen readers. */
export function EvasionChart({ series }: { series: mem.RatePoint[] }) {
  if (!series.length) return <p className="hint">No questions put to them have been rated yet.</p>;
  const w = 460, h = 150, l = 34, r = 10, t = 10, b = 26;
  const x = (i: number) => (series.length === 1 ? (l + w - r) / 2 : l + (i / (series.length - 1)) * (w - l - r));
  const y = (v: number) => t + (1 - v) * (h - t - b);
  return (
    <figure style={{ margin: 0 }}>
      <svg className="chart" viewBox={`0 0 ${w} ${h}`} role="img" aria-labelledby="ev-cap">
        {[0, 0.5, 1].map((v) => (
          <g key={v}><line className="axis" x1={l} x2={w - r} y1={y(v)} y2={y(v)} /><text x={l - 6} y={y(v) + 4} textAnchor="end">{v * 100}%</text></g>
        ))}
        {series.length > 1 && <polyline className="line" points={series.map((p, i) => `${x(i)},${y(p.rate ?? 0)}`).join(" ")} />}
        {series.map((p, i) => (
          <g key={p.session}>
            <circle className="ev-dot" cx={x(i)} cy={y(p.rate ?? 0)} r={3.5 + Math.min(4, p.answers / 3)}><title>{`${day(p.date)}, ${p.title}: ${mem.pct(p.rate)} of ${p.answers}`}</title></circle>
            <text x={x(i)} y={h - 8} textAnchor="middle">{new Date(p.date).toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</text>
          </g>
        ))}
      </svg>
      <figcaption id="ev-cap" className="sr">Share of answers that were not clear replies, by sitting: {series.map((p) => `${day(p.date)} ${mem.pct(p.rate)} of ${p.answers}`).join("; ")}</figcaption>
    </figure>
  );
}

export default function ProfilePage({ speaker, from }: { speaker: string; from?: string }) {
  const [p, setP] = useState<mem.Profile | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    document.body.classList.add("profile-page");
    return () => document.body.classList.remove("profile-page");
  }, []);
  useEffect(() => {
    mem.profile(speaker).then((x) => { setP(x); document.title = `Marx · ${x.name}`; })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [speaker]);

  const back = from ? <a href={mem.momentHref(from, null)}>← Back to the sitting</a> : <a href="/">← Marx</a>;
  if (error) return <main className="pf"><div className="pf-bar">{back}</div><h1>No profile</h1><p className="hint">{error}</p></main>;
  if (!p) return <main className="pf"><div className="pf-bar">{back}</div><p className="hint">Loading…</p></main>;

  const line = [p.party, p.constituency].filter(Boolean).join(" · ");
  const checked = p.totals.checked;
  return (
    <main className="pf">
      <div className="pf-bar">{back}<span className="hint">Everything Marx has recorded, across {p.totals.sittings} sitting{p.totals.sittings === 1 ? "" : "s"}</span></div>
      <header className="pf-head" style={{ "--ring": p.party_colour || undefined } as React.CSSProperties}>
        {p.photo ? <img src={p.photo} alt="" /> : <span className="ini">{initials(p.name)}</span>}
        <div>
          <h1>{p.name}</h1>
          {line && <p>{line}</p>}
          {p.role && <p>{p.role}</p>}
          {p.mp_since && <p className="hint">In the {p.house || "Commons"} since {day(p.mp_since)}</p>}
        </div>
      </header>

      <div className="pf-totals">
        <div><b>{p.totals.speeches}</b><span>speeches</span></div>
        <div><b>{p.totals.claims}</b><span>points made, {checked} fact-checked</span></div>
        <div><b>{mem.pct(p.evasion.rate)}</b><span>of {p.evasion.answers} answers not clear replies</span></div>
        <div><b>{p.totals.promises}</b><span>promises</span></div>
        <div><b>{p.totals.questions_asked}</b><span>questions asked</span></div>
        <div><b>{p.votes.length ? p.rebellions : "–"}</b><span>{p.votes.length ? `votes against their party, of the last ${p.votes.length}` : "votes (no record)"}</span></div>
      </div>

      <div className="pf-grid">
        <section className="pf-card">
          <h2>Evasion over time</h2>
          <EvasionChart series={p.evasion.series} />
          <p className="hint">Share of the questions put to them that got a partial answer or none, by sitting (Marx's rating of each answer).</p>
        </section>

        <section className="pf-card">
          <h2>Fact-checks</h2>
          <p className="meta" style={{ marginBottom: 8 }}>
            {(["supported", "contradicted", "misleading", "context", "unverified"] as VerdictShown[]).map((v) => p.verdicts[v] ? <Verdict key={v} status={v} label={`${p.verdicts[v]}`} /> : null)}
          </p>
          {p.verdict_history.length ? (
            <ul>
              {p.verdict_history.slice().reverse().slice(0, 12).map((v) => (
                <li key={v.doc_id}>
                  <div className="meta"><Verdict status={v.verdict} /> {day(v.date)} · <MomentLink session={v.session} t={v.t}>{at(v.t)}</MomentLink></div>
                  <p>{v.point}</p>
                  {v.conclusion && <p className="hint">{v.conclusion}</p>}
                </li>
              ))}
            </ul>
          ) : <p className="hint">None of their points has a final verdict yet.</p>}
        </section>

        <section className="pf-card">
          <h2>Questions put to them</h2>
          {p.answers.length ? (
            <ul>
              {p.answers.slice().reverse().slice(0, 12).map((a) => {
                const q = a.quality ? QUALITY[a.quality] : null;
                return (
                  <li key={a.doc_id}>
                    <div className="meta">{q && <span className={`qtag ${q.cls}`}>{q.label}{a.evasion_type ? ` · ${a.evasion_type}` : ""}</span>} {day(a.date)} · <MomentLink session={a.session} t={a.t}>{at(a.t)}</MomentLink></div>
                    <p><b>{a.asker}:</b> {a.asked}</p>
                    {a.given && <p className="hint">Answer: {a.given}</p>}
                  </li>
                );
              })}
            </ul>
          ) : <p className="hint">No rated questions and answers yet.</p>}
        </section>

        <section className="pf-card">
          <h2>Promises</h2>
          {p.commitments.length ? (
            <ul>
              {p.commitments.slice().reverse().map((c) => (
                <li key={c.doc_id}>
                  <div className="meta">{day(c.date)} · <MomentLink session={c.session} t={c.t}>{at(c.t)}</MomentLink>{c.firmness && <span>{c.firmness}</span>}{c.due && <span>due {c.due}</span>}</div>
                  <p>{c.summary}</p>
                  {c.quote && <p className="hint"><q>{c.quote}</q></p>}
                </li>
              ))}
            </ul>
          ) : <p className="hint">No promises recorded.</p>}
        </section>

        <section className="pf-card wide">
          <h2>Recent votes</h2>
          {p.votes.length ? (
            <table className="board">
              <caption>From the Commons Votes API. "Against their party" when most of their party voted the other way.</caption>
              <thead><tr><th scope="col">Date</th><th scope="col">Division</th><th scope="col">Voted</th><th scope="col">Their party</th></tr></thead>
              <tbody>
                {p.votes.map((v) => (
                  <tr key={v.division_id}>
                    <td>{day(v.date)}</td>
                    <td><a href={v.url} target="_blank" rel="noreferrer">{v.title}</a></td>
                    <td className={`vote ${v.vote === "Aye" ? "aye" : "no"}`}>{v.vote}</td>
                    <td>{v.party_line ? <>{v.party_line} ({v.party_ayes}–{v.party_noes}) {v.rebel && <span className="rebel">Against their party</span>}</> : "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p className="hint">{p.votes_error || "No votes found."}</p>}
        </section>

        <section className="pf-card wide">
          <h2>Every intervention</h2>
          {p.topics.length > 0 && <p className="meta" style={{ marginBottom: 10 }}>Speaks most on: {p.topics.map((t) => `${t.label} (${t.n})`).join(", ")}</p>}
          <ul>
            {p.sittings.map((s, i) => (
              <li key={s.session}>
                <details className="pf-sitting" open={i === 0}>
                  <summary>{day(s.date)} · {s.title} <small>· {s.speeches.length} speech{s.speeches.length === 1 ? "" : "es"}, {s.claims} points{s.answers.answers ? `, ${mem.pct(s.answers.rate)} of ${s.answers.answers} answers not clear` : ""}</small></summary>
                  <ol>
                    {s.speeches.map((x) => (
                      <li key={x.doc_id}>
                        <div className="meta"><MomentLink session={x.session} t={x.t}>{at(x.t)}</MomentLink>{x.role && <span>{x.role}</span>}</div>
                        <p className="q">{x.text}</p>
                      </li>
                    ))}
                  </ol>
                </details>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </main>
  );
}
