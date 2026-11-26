// Memory across sittings: search everything Marx has followed (G1), ask it with citations (G2), and the
// evasion leaderboard (G5). Every result and every citation opens the sitting at that moment.
import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import type { VerdictShown } from "../../types";
import * as mem from "../../lib/memory";
import { at } from "../../lib/memoryUrl";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { Verdict } from "../common";
import "../memory.css";

type Pane = "search" | "ask" | "evasion";

const KIND: Record<mem.DocKind, string> = { turn: "Speech", claim: "Point", qa: "Question", commitment: "Promise" };
const QUALITY: Record<string, { label: string; cls: string }> = {
  clear_reply: { label: "Answered", cls: "q-yes" }, ambivalent: { label: "Partly answered", cls: "q-part" },
  clear_non_reply: { label: "Not answered", cls: "q-no" },
};

const day = (d: string) => (d ? new Date(d).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "");

export function MomentLink({ session, t, children, className = "link-btn" }: { session: string; t: number | null | undefined; children: ReactNode; className?: string }) {
  return <a className={className} href={mem.momentHref(session, t)} onClick={(e) => mem.openMoment(session, t, e)}>{children}</a>;
}

export function ProfileLink({ who, name, from }: { who: string; name: string; from?: string }) {
  if (!who || who === "unknown") return <>{name}</>;
  return <a className="who-link" href={mem.profileHref(who, from)} title={`Everything Marx has on ${name}`}>{name}</a>;
}

function Snippet({ parts }: { parts: mem.SnippetPart[] }) {
  return <>{parts.map((p, i) => (p.hit ? <mark key={i}>{p.text}</mark> : <span key={i}>{p.text}</span>))}</>;
}

// -- search -----------------------------------------------------------------------------------------
function SearchPane() {
  const { session } = useUi();
  const [scope, setScope] = useState<"all" | "here">("all");
  const [f, setF] = useState<mem.SearchFilters>({});
  const [q, setQ] = useState("");
  const [facets, setFacets] = useState<mem.Facets | null>(null);
  const [res, setRes] = useState<mem.SearchResult | null>(null);
  const [more, setMore] = useState<mem.SearchHit[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => { mem.facets().then(setFacets).catch(() => {}); }, []);
  useEffect(() => { input.current?.focus(); }, []);

  const filters = useMemo<mem.SearchFilters>(() => ({ ...f, q: q.trim(), session: scope === "here" ? session : f.session }), [f, q, scope, session]);
  useEffect(() => {
    let gone = false;
    const t = setTimeout(() => {
      setBusy(true);
      mem.search({ ...filters, limit: 20 })
        .then((r) => { if (!gone) { setRes(r); setMore([]); setError(""); } })
        .catch((e) => { if (!gone) setError(String(e.message || e)); })
        .finally(() => { if (!gone) setBusy(false); });
    }, 250);
    return () => { gone = true; clearTimeout(t); };
  }, [filters]);

  const set = (patch: Partial<mem.SearchFilters>) => setF((x) => ({ ...x, ...patch }));
  const shown = [...(res?.results || []), ...more];
  const loadMore = async () => {
    const r = await mem.search({ ...filters, limit: 20, offset: shown.length });
    setMore((m) => [...m, ...r.results]);
  };
  const active = Object.entries(f).filter(([, v]) => v !== undefined && v !== "" && v !== false).length;

  return (
    <div className="mem-pane">
      <form className="mem-search" role="search" onSubmit={(e) => e.preventDefault()}>
        <label className="sr" htmlFor="mem-q">Search all sittings</label>
        <input id="mem-q" ref={input} type="search" value={q} onChange={(e) => setQ(e.target.value)}
          placeholder="Search speeches, points, questions and promises, e.g. “welfare bill” or youth jobs" autoComplete="off" />
        <div className="seg" role="radiogroup" aria-label="Where to search">
          <button type="button" role="radio" aria-checked={scope === "all"} onClick={() => setScope("all")}>All sittings</button>
          <button type="button" role="radio" aria-checked={scope === "here"} onClick={() => setScope("here")}>This sitting</button>
        </div>
      </form>
      <fieldset className="mem-filters">
        <legend className="sr">Filters</legend>
        <label>Speaker
          <select value={f.speaker || ""} onChange={(e) => set({ speaker: e.target.value || undefined })}>
            <option value="">Anyone</option>
            {facets?.speakers.map((s) => <option key={s.key} value={s.key}>{s.name}{s.party ? ` (${s.party})` : ""}</option>)}
          </select>
        </label>
        <label>Topic
          <select value={f.topic || ""} onChange={(e) => set({ topic: e.target.value || undefined })}>
            <option value="">Any</option>
            {facets?.topics.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
          </select>
        </label>
        <label>Kind
          <select value={f.kind || ""} onChange={(e) => set({ kind: e.target.value || undefined })}>
            <option value="">Everything</option>
            <option value="turn">Speeches</option><option value="claim">Points</option>
            <option value="qa">Questions and answers</option><option value="commitment">Promises</option>
          </select>
        </label>
        <label>Fact-check
          <select value={f.verdict || ""} onChange={(e) => set({ verdict: e.target.value || undefined })}>
            <option value="">Any</option>
            <option value="contradicted,misleading">Failed (false or misleading)</option>
            <option value="supported">True</option><option value="contradicted">False</option>
            <option value="misleading">Misleading</option><option value="context">Needs context</option>
            <option value="unverified">Could not verify</option>
          </select>
        </label>
        {scope === "all" && (
          <label>Sitting
            <select value={f.session || ""} onChange={(e) => set({ session: e.target.value || undefined })}>
              <option value="">Any</option>
              {facets?.sittings.map((s) => <option key={s.session} value={s.session}>{day(s.date)} · {s.title}</option>)}
            </select>
          </label>
        )}
        <label>From <input type="date" value={f.from || ""} min={facets?.dates.from || undefined} onChange={(e) => set({ from: e.target.value || undefined })} /></label>
        <label>To <input type="date" value={f.to || ""} max={facets?.dates.to || undefined} onChange={(e) => set({ to: e.target.value || undefined })} /></label>
        <label className="check"><input type="checkbox" checked={!!f.evasion} onChange={(e) => set({ evasion: e.target.checked || undefined })} /> Dodged answers</label>
        <label className="check"><input type="checkbox" checked={!!f.commitment} onChange={(e) => set({ commitment: e.target.checked || undefined })} /> Promises</label>
        {active > 0 && <button type="button" className="link-btn" onClick={() => setF({})}>Clear filters</button>}
      </fieldset>

      <p className="mem-count" role="status" aria-live="polite">
        {error ? <span className="err">Search failed: {error}</span>
          : busy && !res ? "Searching…"
          : res ? <>{res.total === 0 ? "Nothing found" : `${res.total} result${res.total === 1 ? "" : "s"}`}
            {res.mode === "hybrid" && <span className="hint-inline"> · by words and by meaning</span>}
            {facets && <span className="hint-inline"> · {facets.stats.sittings} sittings, {facets.stats.docs} items indexed</span>}</> : null}
      </p>
      <ol className="mres">
        {shown.map((r) => <ResultItem key={r.doc_id} r={r} here={session} />)}
      </ol>
      {res && shown.length < res.total && <button type="button" className="more" onClick={loadMore}>Show more</button>}
    </div>
  );
}

function ResultItem({ r, here }: { r: mem.SearchHit; here: string }) {
  const q = r.quality ? QUALITY[r.quality] : null;
  return (
    <li className={`mres-item k-${r.kind}`}>
      <div className="mres-meta">
        <span className="kind">{KIND[r.kind]}</span>
        <span>{day(r.date)} · {r.session === here ? "this sitting" : r.title}</span>
        {r.topic && <span className="mtopic">{r.topic}</span>}
      </div>
      <p className="mres-who">
        <ProfileLink who={r.speaker_key} name={r.speaker} from={here} />
        {r.party && <small> · {r.party}</small>}
        {r.kind === "qa" && r.asker && <small> · asked by <ProfileLink who={r.asker_key || ""} name={r.asker} from={here} /></small>}
      </p>
      <p className="mres-text"><Snippet parts={r.snippet} /></p>
      <div className="mres-foot">
        {r.verdict && <Verdict status={r.verdict as VerdictShown} />}
        {q && <span className={`qtag ${q.cls}`}>{q.label}{r.evasion_type ? ` · ${r.evasion_type}` : ""}</span>}
        <MomentLink session={r.session} t={r.t}>Go to the moment · {at(r.t)}</MomentLink>
      </div>
    </li>
  );
}

// -- ask ---------------------------------------------------------------------------------------------
interface Asked { q: string; scope: mem.AskScope; a?: mem.AskAnswer; error?: string }

function AskPane() {
  const { session } = useUi();
  const s = useLive();
  const [kind, setKind] = useState<mem.AskScope["kind"]>("session");
  const [chapter, setChapter] = useState("");
  const [speaker, setSpeaker] = useState("");
  const [q, setQ] = useState("");
  const [log, setLog] = useState<Asked[]>([]);
  const [prompts, setPrompts] = useState<{ id: string; label: string }[]>([]);
  const [facets, setFacets] = useState<mem.Facets | null>(null);
  useEffect(() => {
    mem.quickPrompts().then(setPrompts).catch(() => {});
    mem.facets().then(setFacets).catch(() => {});
  }, []);
  const chapters = [...s.chapters.values()].sort((a, b) => (a.t_start || 0) - (b.t_start || 0));
  const busy = log.length > 0 && !log[0].a && !log[0].error;

  const scope = (): mem.AskScope => kind === "chapter" ? { kind, session, chapter }
    : kind === "speaker" ? { kind, speaker } : kind === "session" ? { kind, session } : { kind };
  const send = async (question: string) => {
    const text = question.trim();
    if (!text || busy) return;
    const sc = scope();
    setLog((l) => [{ q: text, scope: sc }, ...l]);
    setQ("");
    try {
      const a = await mem.ask(text, sc);
      setLog((l) => l.map((x, i) => (i === 0 ? { ...x, a } : x)));
    } catch (e) {
      setLog((l) => l.map((x, i) => (i === 0 ? { ...x, error: e instanceof Error ? e.message : String(e) } : x)));
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); send(q); };

  return (
    <div className="mem-pane">
      <form className="ask-form" onSubmit={submit}>
        <div className="ask-scope">
          <label htmlFor="ask-scope">Asking about</label>
          <select id="ask-scope" value={kind} onChange={(e) => setKind(e.target.value as mem.AskScope["kind"])}>
            <option value="session">this sitting</option>
            <option value="chapter" disabled={!chapters.length}>a chapter of this sitting</option>
            <option value="speaker">one speaker, every sitting</option>
            <option value="all">every sitting</option>
          </select>
          {kind === "chapter" && (
            <select aria-label="Chapter" value={chapter} onChange={(e) => setChapter(e.target.value)}>
              <option value="">Choose a chapter</option>
              {chapters.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
            </select>
          )}
          {kind === "speaker" && (
            <select aria-label="Speaker" value={speaker} onChange={(e) => setSpeaker(e.target.value)}>
              <option value="">Choose a speaker</option>
              {facets?.speakers.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}
            </select>
          )}
        </div>
        <div className="chips" aria-label="Quick questions">
          {prompts.map((p) => <button key={p.id} type="button" className="chip" disabled={busy} onClick={() => send(p.label)}>{p.label}</button>)}
        </div>
        <div className="ask-row">
          <label className="sr" htmlFor="ask-q">Your question</label>
          <input id="ask-q" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about what was said, e.g. What did the Prime Minister promise on youth jobs?" autoComplete="off" />
          <button type="submit" className="b-button" disabled={busy || !q.trim() || (kind === "chapter" && !chapter) || (kind === "speaker" && !speaker)}>Ask</button>
        </div>
        <p className="hint">Answers only use what Marx recorded. Every sentence links to the moment it comes from; when the record does not say, Marx says so.</p>
      </form>
      <div className="ask-log" aria-live="polite">
        {log.map((x, i) => <AnswerCard key={log.length - i} x={x} here={session} />)}
      </div>
    </div>
  );
}

const SCOPE_LABEL = (s: mem.AskScope) => s.kind === "all" ? "every sitting" : s.kind === "speaker" ? "one speaker" : s.kind === "chapter" ? "one chapter" : "this sitting";

function AnswerCard({ x, here }: { x: Asked; here: string }) {
  const a = x.a;
  const byN = new Map((a?.sources || []).map((s) => [s.n, s]));
  return (
    <article className="answer">
      <h3>{x.q} <small>· {SCOPE_LABEL(x.scope)}</small></h3>
      {!a && !x.error && <p className="status"><span className="dots"><i></i><i></i><i></i></span> Reading the record…</p>}
      {x.error && <p className="err">Could not answer: {x.error}</p>}
      {a && a.abstained && (
        <div className="abstain">
          <b>Marx cannot answer this from the record.</b>
          <p>{a.reason}</p>
        </div>
      )}
      {a && !a.abstained && (
        <ol className="answer-lines">
          {a.sentences.map((s, i) => (
            <li key={i}>{s.text}{" "}
              {s.cites.map((n) => {
                const src = byN.get(n);
                if (!src) return null;
                return <MomentLink key={n} className="cite" session={src.session} t={src.t}>
                  <span aria-hidden="true">{n}</span><span className="sr">Source {n}: {src.speaker}, {day(src.date)}, at {at(src.t)}</span>
                </MomentLink>;
              })}
            </li>
          ))}
        </ol>
      )}
      {a && a.sources.length > 0 && (
        <details className="sources">
          <summary>{a.sources.filter((s) => s.cited).length || "No"} source{a.sources.filter((s) => s.cited).length === 1 ? "" : "s"} cited, {a.sources.length} read</summary>
          <ol>
            {a.sources.map((s) => (
              <li key={s.n} className={s.cited ? "cited" : ""} value={s.n}>
                <MomentLink session={s.session} t={s.t} className="src-link">
                  <b>{s.speaker}</b> · {KIND[s.kind]} · {s.session === here ? "this sitting" : `${day(s.date)}, ${s.title}`} · {at(s.t)}
                </MomentLink>
                <p>{s.quote ? `“${s.quote}”` : s.text}</p>
              </li>
            ))}
          </ol>
        </details>
      )}
      {a && a.dropped.length > 0 && (
        <p className="hint">{a.dropped.length} sentence{a.dropped.length > 1 ? "s were" : " was"} left out because the sources did not support {a.dropped.length > 1 ? "them" : "it"}.</p>
      )}
      {a && <p className="cost">{a.model} · {(a.usage.prompt_tokens || 0).toLocaleString()} + {(a.usage.completion_tokens || 0).toLocaleString()} tokens · ${a.cost_usd.toFixed(4)}{a.seconds ? ` · ${a.seconds} s` : ""}</p>}
    </article>
  );
}

// -- evasion leaderboard -----------------------------------------------------------------------------
export function Spark({ series, label }: { series: mem.RatePoint[]; label: string }) {
  if (series.length < 2) return <span className="spark-none">{series.length ? "one sitting" : ""}</span>;
  const w = 90, h = 22, n = series.length;
  const pts = series.map((p, i) => `${(i / (n - 1)) * (w - 4) + 2},${h - 2 - (p.rate ?? 0) * (h - 4)}`).join(" ");
  return (
    <svg className="spark" viewBox={`0 0 ${w} ${h}`} width={w} height={h} role="img" aria-label={`${label}: ${series.map((p) => `${day(p.date)} ${mem.pct(p.rate)}`).join(", ")}`}>
      <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="1.6" />
    </svg>
  );
}

function RateBar({ r }: { r: mem.Rate }) {
  return (
    <span className="ratebar" title={`${r.evasive} of ${r.answers} answers were not clear replies (${r.non_reply} not answered at all)`}>
      <span className="rb-track" aria-hidden="true"><span style={{ width: `${(r.rate ?? 0) * 100}%` }}></span></span>
      <b>{mem.pct(r.rate)}</b>
    </span>
  );
}

function EvasionPane() {
  const { session } = useUi();
  const [board, setBoard] = useState<mem.EvasionBoard | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { mem.evasion(2).then(setBoard).catch((e) => setError(String(e.message || e))); }, []);
  if (error) return <p className="err">{error}</p>;
  if (!board) return <p className="hint">Loading…</p>;
  const ranked = board.people.filter((p) => p.ranked);
  const few = board.people.filter((p) => !p.ranked);
  return (
    <div className="mem-pane">
      <p className="hint">Share of the questions put to each person that got a partial answer or none (Marx's CLARITY rating of each answer), across every sitting followed. {board.overall.answers} answers rated in all, {mem.pct(board.overall.rate)} not clear replies.</p>
      {ranked.length > 0 ? (
        <table className="board evasion">
          <caption>People with at least {board.min_answers} answers rated</caption>
          <thead><tr><th scope="col">Who</th><th scope="col">Department</th><th scope="col" className="num">Answers</th><th scope="col">Not clear replies</th><th scope="col" className="num">Not answered</th><th scope="col">Over time</th></tr></thead>
          <tbody>
            {ranked.map((p) => (
              <tr key={p.key}>
                <th scope="row"><ProfileLink who={p.key} name={p.name} from={session} /><small>{p.role || p.party || ""}</small></th>
                <td>{p.department || "–"}</td>
                <td className="num">{p.answers}</td>
                <td><RateBar r={p} /></td>
                <td className="num">{p.non_reply}</td>
                <td><Spark series={p.series} label={`${p.name}, not clear replies by sitting`} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="empty">No one has answered {board.min_answers} or more rated questions yet.</p>}
      {board.departments.length > 0 && (
        <table className="board evasion">
          <caption>By department (from the post of whoever answered)</caption>
          <thead><tr><th scope="col">Department</th><th scope="col" className="num">Answers</th><th scope="col">Not clear replies</th><th scope="col">Who answered</th><th scope="col">Over time</th></tr></thead>
          <tbody>
            {board.departments.map((d) => (
              <tr key={d.department}>
                <th scope="row">{d.department}</th><td className="num">{d.answers}</td><td><RateBar r={d} /></td>
                <td>{d.people.join(", ")}</td><td><Spark series={d.series} label={`${d.department}, by sitting`} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {few.length > 0 && <p className="hint">Too few answers to rank: {few.map((p) => `${p.name} (${p.answers})`).join(", ")}.</p>}
    </div>
  );
}

export default function Memory() {
  const [pane, setPane] = useState<Pane>("search");
  const tabs: { id: Pane; label: string }[] = [
    { id: "search", label: "Search" }, { id: "ask", label: "Ask" }, { id: "evasion", label: "Evasion rates" },
  ];
  return (
    <div className="memory">
      <div className="seg big" role="tablist" aria-label="Memory across sittings">
        {tabs.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={pane === t.id} id={`mem-${t.id}`} onClick={() => setPane(t.id)}>{t.label}</button>
        ))}
      </div>
      {pane === "search" && <SearchPane />}
      {pane === "ask" && <AskPane />}
      {pane === "evasion" && <EvasionPane />}
    </div>
  );
}
