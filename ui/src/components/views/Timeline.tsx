// The floor of the House, newest first: government speeches on the left, the opposition on the right,
// a curve joining each reply to what it answers. A speech lands as a card when the speaker finishes;
// until then a live card shows who is talking, and it stays "working out what they said" after they stop.
import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Claim, Insight, Turn } from "../../types";
import { checkable, verdictOf } from "../../lib/derive";
import {
  clipUrl, cleanTitle, config, hhmm, lane, LABEL, MEANING, partyColour, pointText, profileFrom,
  stance, surname, trim, type Profile,
} from "../../lib/format";
import { player, usePlayer } from "../../lib/player";
import { store, useLive, type TurnEntry } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { Verdict, When, Who } from "../common";

const SHOWN_POINTS = 4;

function Working() {
  return <>
    <p className="status" role="status" aria-label="Working out what they said"><span className="dots"><i></i><i></i><i></i></span></p>
    <div className="shimmer"></div><div className="shimmer short"></div>
  </>;
}

function Proof({ c }: { c: Claim }) {
  const v = verdictOf(store, c);
  const k = store.checks.get(c.id);
  const took = store.took.get(c.id);
  const n = k?.sources?.length || 0;
  return (
    <div className={`proof v-${v && v !== "checking" ? v : "none"}`}>
      {v && v !== "checking" ? <>
        <p className="concl">{LABEL[v]}. {k?.conclusion || MEANING[v]}</p>
        {took != null && <p className="took">Checked live in {took} s, against {n} official source{n === 1 ? "" : "s"}.</p>}
        {k?.summary && k.summary !== k.conclusion && <p className="summ">{k.summary}</p>}
        {n > 0 && <>
          <h4>Source</h4>
          {k!.sources!.slice(0, 2).map((s) => (
            <div key={s.url}>
              <p className="src"><a href={s.url} target="_blank" rel="noopener">{s.label || s.url}</a>{s.publisher ? `, ${s.publisher}` : ""}{s.date ? ` (${s.date})` : ""}</p>
              {s.quote && <blockquote>“{s.quote}”</blockquote>}
            </div>
          ))}
        </>}
      </> : v === "checking" ? <>
        <p className="concl">Checking against official sources…</p>
        <p className="summ">Official documents and statistics are searched as soon as the point is made. The verdict appears here.</p>
      </> : <p className="summ">An opinion, question or commitment, not a factual claim, so it is not fact-checked.</p>}
      {c.quote && <><h4>What they said</h4><blockquote>“{c.quote}”</blockquote></>}
      {!!c.context?.length && <><h4>Explained</h4><dl>{c.context.map((x) => <div key={x.term}><dt>{x.term}:</dt> <dd>{x.explanation}</dd></div>)}</dl></>}
      <h4>Topic</h4><p className="src">{c.topic}</p>
    </div>
  );
}

function PointItem({ c, open, off, onToggle }: { c: Claim; open: boolean; off: boolean; onToggle: () => void }) {
  return (
    <li className={`pt${open ? " open" : ""}${off ? " off" : ""}`} data-claim={c.id} data-topic={c.topic_id}>
      <button className="pt-row" type="button" aria-expanded={open} onClick={onToggle}>
        <span className="pt-text">{pointText(c, store.points)}</span><Verdict status={verdictOf(store, c)} />
      </button>
      {open && <Proof c={c} />}
    </li>
  );
}

interface CardProps { e: TurnEntry & { turn: Turn }; rev: number; open: Set<string>; more: boolean; speech: boolean; topic: string | null; enter: boolean }

const Card = memo(function Card({ e, open, more, speech, topic, enter }: CardProps) {
  const { toggle } = useUi();
  const [entering, setEntering] = useState(enter);
  const [copied, setCopied] = useState(false);
  const t = e.turn, ins: Partial<Insight> = e.insight || {}, cfg = config();
  const p = profileFrom(store.speakers, t.speaker_key, t);
  const claims = e.claims.map((id) => store.claims.get(id)).filter((c): c is Claim => !!c);
  const all = more || !!topic || claims.length <= SHOWN_POINTS;
  const keep = new Set(all ? claims.map((c) => c.id)
    : [...claims].sort((a, b) => Number(checkable(b)) - Number(checkable(a))).slice(0, SHOWN_POINTS).map((c) => c.id));
  const hidden = claims.length - keep.size;
  const visible = claims.filter((c) => !topic || c.topic_id === topic).length;
  const reply = ins.responds_to ? store.turnOf(ins.responds_to) : undefined;
  const st = stance(ins.position);
  const url = clipUrl(t);

  const copyClip = async () => {
    if (!url) return;
    try { await navigator.clipboard.writeText(url); setCopied(true); setTimeout(() => setCopied(false), 2500); }
    catch { window.prompt("Copy the clip link", url); }
  };
  const cls = ["card", lane(t.side), entering ? "enter" : "", !claims.length && !ins.headline && ins.analysis === "done" ? "quiet" : "",
    topic && visible === 0 ? "dim" : ""].filter(Boolean).join(" ");

  return (
    <article className={cls} data-turn={t.id} style={{ "--ring": partyColour(p) } as React.CSSProperties} onAnimationEnd={() => setEntering(false)}>
      {t.continues ? <Who p={p} speakerKey={t.speaker_key} sub="continues" size="sm" /> : <Who p={p} speakerKey={t.speaker_key} turn={t} />}
      {ins.headline && <p className="headline">{ins.headline}</p>}
      {reply && reply.side !== "chair" && (() => {
        const who = surname(reply.speaker);
        if (ins.answer === "direct") return <p className="context-line">Answering {who}: <span className="ans direct">answered the question.</span></p>;
        if (ins.answer === "partial") return <p className="context-line">Answering {who}: <span className="ans partial">partly answered.</span> {ins.answer_note}</p>;
        if (ins.answer === "not_addressed") return <p className="context-line">Answering {who}: <span className="ans none">did not answer.</span> {ins.answer_note}</p>;
        return <p className="context-line">Replying to {who}.</p>;
      })()}
      {st && cfg?.question && <p className="context-line"><span className={`stance ${st.group}${st.lean ? " lean" : ""}`}>{st.label}</span> {ins.position_reason || ""}</p>}
      {claims.length > 0 ? (
        <ul className="points">
          {claims.filter((c) => keep.has(c.id) || open.has(c.id)).map((c) => (
            <PointItem key={c.id} c={c} open={open.has(c.id)} off={!!topic && c.topic_id !== topic} onToggle={() => toggle("open", c.id)} />
          ))}
        </ul>
      ) : ins.analysis === "done" || ins.analysis === "failed" ? (
        !ins.headline && <p className="status">{ins.analysis === "failed" ? "Could not analyse this speech." : "Nothing to note (a tribute or procedure)."}</p>
      ) : <Working />}
      <div className="card-foot">
        {hidden > 0 && <button className="more" type="button" onClick={() => toggle("more", t.id)}>Show {hidden} more point{hidden > 1 ? "s" : ""}</button>}
        {hidden <= 0 && more && claims.length > SHOWN_POINTS && <button className="more" type="button" onClick={() => toggle("more", t.id)}>Show fewer</button>}
        <button className="speech-toggle" type="button" onClick={() => toggle("speech", t.id)}>{speech ? "Hide the full speech" : "Read the full speech"}</button>
        {url && <button className="speech-toggle" type="button" onClick={copyClip}>{copied ? "Clip link copied" : "Copy official clip link"}</button>}
      </div>
      {speech && <p className="speech">{t.text}</p>}
    </article>
  );
}, (a, b) => a.rev === b.rev && a.open === b.open && a.more === b.more && a.speech === b.speech && a.topic === b.topic);

/** Government on the left of the aisle, the opposition on the right, the time in between. */
function Row({ side, t, children, timeLabel, className = "row" }: { side: string | null; t: number; children: React.ReactNode; timeLabel?: string; className?: string }) {
  const when = timeLabel ? <span className="when">{timeLabel}</span> : <When t={t} />;
  return side === "government"
    ? <div className={className}>{children}{when}<span></span></div>
    : <div className={className}><span></span>{when}{children}</div>;
}

function LiveCard({ waiting }: { waiting?: { key: string; name: string; side: string; started: number } }) {
  const s = useLive();
  const c = waiting || s.caption;
  const p: Profile | null = profileFrom(s.speakers, c.key, { speaker: (waiting ? waiting.name : s.caption.name), side: c.side });
  const secs = waiting ? 0 : Math.max(0, Math.round(s.caption.t - s.caption.started));
  const clock = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  return (
    <article className={`card ${lane(c.side)}${waiting ? "" : " speaking"}`} style={{ "--ring": partyColour(p) } as React.CSSProperties}>
      <Who p={p} speakerKey={c.key} turn={{ side: c.side || undefined }} />
      {waiting ? <Working /> : (
        <p className="status"><span className="wave"><i></i><i></i><i></i><i></i></span>
          <span>Speaking for <span className="live-clock">{clock}</span>. Their points appear as soon as they finish.</span></p>
      )}
    </article>
  );
}

/** Reply links across the aisle, drawn from where the cards actually are (straight into the SVG: they
 *  follow the layout, so drawing them through React state would re-render in a loop). */
function Links({ floor }: { floor: React.RefObject<HTMLDivElement | null> }) {
  const { view } = useUi();
  const svg = useRef<SVGSVGElement>(null);
  useLayoutEffect(() => {
    let raf = 0;
    const draw = () => {
      const el = floor.current, out = svg.current;
      if (!el || !out || view !== "timeline") return;
      const r = el.getBoundingClientRect(), mid = r.width / 2, paths: string[] = [];
      for (const [id, e] of store.turns) {
        const to = e.insight?.responds_to;
        if (!to) continue;
        const a = el.querySelector<HTMLElement>(`.card[data-turn="${CSS.escape(id)}"]`);
        const b = el.querySelector<HTMLElement>(`.card[data-turn="${CSS.escape(to)}"]`);
        if (!a || !b || a.classList.contains("dim")) continue;
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        if (!ra.height || !rb.height) continue;
        const ax = a.classList.contains("gov") ? ra.right - r.left : ra.left - r.left;
        const bx = b.classList.contains("gov") ? rb.right - r.left : rb.left - r.left;
        const ay = ra.top - r.top + 26, by = rb.top - r.top + 26;
        paths.push(`<path d="M${ax},${ay} C${mid},${ay} ${mid},${by} ${bx},${by}"/>`);
      }
      out.setAttribute("viewBox", `0 0 ${r.width} ${el.scrollHeight}`);
      out.innerHTML = paths.join("");
    };
    raf = requestAnimationFrame(draw);
    const resize = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(draw); };
    window.addEventListener("resize", resize);
    return () => { cancelAnimationFrame(raf); window.removeEventListener("resize", resize); };
  });   // after every render: cards move whenever anything above them changes
  return <svg className="links" id="links" aria-hidden="true" ref={svg} />;
}

/** While replaying, the card being heard is outlined and kept in view. */
function useHere(floor: React.RefObject<HTMLDivElement | null>) {
  const pv = usePlayer();
  const { view } = useUi();
  const last = useRef<string | null>(null);
  useEffect(() => {
    const el = floor.current;
    if (!el) return;
    let here: string | null = null;
    if (!player.capturing && pv.playing) {
      for (const [id, e] of store.turns) if (e.turn && e.turn.side !== "chair" && e.turn.t_start <= pv.t && pv.t <= e.turn.t_end + 1) here = id;
    }
    if (here === last.current) return;
    el.querySelectorAll(".card.here").forEach((c) => c.classList.remove("here"));
    last.current = here;
    if (!here) return;
    const card = el.querySelector(`.card[data-turn="${CSS.escape(here)}"]`);
    card?.classList.add("here");
    if (view === "timeline") card?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [pv.t, pv.playing, view, floor]);
}

export default function Timeline() {
  const s = useLive();
  const { open, more, speech, topic } = useUi();
  const floor = useRef<HTMLDivElement>(null);
  const cfg = config();
  useHere(floor);

  const rows: { t: number; key: string; node: React.ReactNode }[] = [];
  for (const e of s.orderedTurns()) {
    const t = e.turn;
    if (t.side === "chair") {
      rows.push({ t: t.t_start, key: t.id, node: <div className="row" key={t.id}><p className="note"><b>{hhmm(t.t_start)} {t.speaker}</b>“{trim(t.text, 150)}”</p></div> });
      continue;
    }
    rows.push({ t: t.t_start, key: t.id, node: (
      <Row key={t.id} side={t.side} t={t.t_start}>
        <Card e={e} rev={s.rev(t.id)} open={open} more={more.has(t.id)} speech={speech.has(t.id)} topic={topic} enter={s.fresh.has(t.id)} />
      </Row>
    ) });
  }
  for (const h of s.handoffs.values()) {
    if (s.turns.get(h.id)?.turn) continue;
    rows.push({ t: h.started, key: `wait-${h.id}`, node: <Row key={`wait-${h.id}`} side={h.side} t={h.started}><LiveCard waiting={h} /></Row> });
  }
  for (const d of s.divisions.values()) {
    rows.push({ t: d.t + 0.01, key: `${d.id}-${d.status}`, node: (
      <div className="row" key={`${d.id}-${d.status}`}>
        {d.status === "voting"
          ? <p className="note division">{hhmm(d.t)} Division: the House is voting</p>
          : <p className="note division result">{hhmm(d.t)} Result: {trim(cleanTitle(d.title), 90)}. Ayes {d.ayes}, Noes {d.noes}</p>}
      </div>
    ) });
  }
  rows.sort((a, b) => b.t - a.t);
  const live = s.speaking;

  // new speeches arrive at the top: keep the view there unless the reader has scrolled away
  const count = rows.length;
  useLayoutEffect(() => {
    const view = floor.current?.closest(".view");
    if (view && view.scrollTop < 140) view.scrollTop = 0;
  }, [count]);

  const gov = (cfg?.government_parties || []).join(" / ");
  return <>
    <div className="benches">
      <span>{cfg && !cfg.uk_commons ? (gov ? `Government (${gov})` : "Government") : "Government benches"}</span>
      <span>{cfg && !cfg.uk_commons ? "Opposition" : "Opposition benches"}</span>
    </div>
    <div className="floor" id="floor" ref={floor}>
      <Links floor={floor} />
      {live && (
        <Row side={s.caption.side} t={s.caption.started} timeLabel="now" className="row live-row">
          <LiveCard />
        </Row>
      )}
      {rows.map((r) => r.node)}
    </div>
    {!rows.length && !live && (
      <p className="empty center" id="floor-empty">Each speech lands here when the speaker finishes: who they answered, the points they made, and what the sources say.</p>
    )}
  </>;
}
