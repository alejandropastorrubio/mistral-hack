// Who holds the floor: from Parliament's official speaker log (or, in our own debate, from the voice).
import { Fragment, type ReactNode } from "react";
import { positions, speakerStats } from "../lib/derive";
import { cleanTitle, config, hhmm, LABEL, partyColour, plural, profileFrom, roleOf, shortParty, stance } from "../lib/format";
import { useLive } from "../lib/store";
import { Avatar } from "./common";

export default function Holder() {
  const s = useLive();
  const cfg = config();
  const h = s.holder;
  if (!h) {
    const empty = cfg?.mic ? "Whoever is speaking appears here, recognised by their voice."
      : cfg && !cfg.uk_commons ? "The current speaker appears here as the debate plays."
      : "The person speaking appears here, from Parliament's official speaker log.";
    return <section className="now-speaking" id="holder" aria-live="polite"><p className="empty">{empty}</p></section>;
  }
  const chair = h.kind === "chair";
  const p = profileFrom(s.speakers, h.key, { speaker: h.name, side: chair ? "chair" : null, role: h.role, party: h.party, constituency: h.constituency });
  const pos = positions(s).get(h.key);
  const st = pos && stance(pos.position);
  const years = p?.mp_since ? `MP since ${p.mp_since.slice(0, 4)}` : "";
  const meta = cfg?.mic ? "Recognised by voice"
    : [shortParty(p) || (p?.party !== "Speaker" ? p?.party : ""), p?.constituency, years].filter(Boolean).join(" · ");

  const rows: [string, ReactNode][] = [];
  const e = p?.election;
  if (e && !chair) {
    rows.push(["Seat", <>
      {e.result || ""}{e.title ? `, ${e.title.replace(" General Election", "")}` : ""}. Majority {Number(e.majority).toLocaleString("en-GB")}
      {e.majority_pct ? ` (${e.majority_pct}%)` : ""}{e.majority_pct && e.majority_pct < 10 ? <> <span className="tag">marginal</span></> : null}
    </>]);
  }
  const s2 = speakerStats(s, h.key);
  if (!chair && s2.speeches) {
    const vv = (["supported", "contradicted", "misleading", "context"] as const).filter((k) => s2.verdicts[k]);
    rows.push(["Today", <>
      {plural(s2.speeches, "speech", "speeches")}, {plural(s2.points, "point")}
      {s2.unanswered ? `, ${plural(s2.unanswered, "question")} not answered` : ""}
      {vv.length > 0 && <><br />{vv.map((k, i) => <Fragment key={k}>{i > 0 && " "}<span className={`mini v-${k}`}>{s2.verdicts[k]} {LABEL[k].toLowerCase()}</span></Fragment>)}</>}
    </>]);
  }
  if (st && cfg?.question) rows.push(["Position", <><span className={`stance ${st.group}${st.lean ? " lean" : ""}`}>{st.label}</span> {pos?.reason}</>]);
  if (s2.lastHeadline) rows.push(["Latest", s2.lastHeadline]);
  const hasVotes = (p?.recent_votes || []).length > 0;
  if (s2.topics.length && rows.length < 4) rows.push(["On", s2.topics.join(", ")]);
  const extraPosts = (p?.posts || []).slice(1, 3).map((x) => x.name.split(",")[0]);
  if (extraPosts.length && !chair && !hasVotes && rows.length < 5) rows.push(["Also", extraPosts.join("; ")]);
  if (p?.committees?.length && !chair && !hasVotes && rows.length < 5) rows.push(["Committees", p.committees.slice(0, 2).join("; ")]);
  const votes = (p?.recent_votes || []).slice(0, rows.length > 3 ? 0 : rows.length > 2 ? 2 : 3);

  return (
    <section className="now-speaking" id="holder" aria-live="polite">
      <div className="ns-top">
        <Avatar p={p} size="lg" />
        <div className="ns-id">
          <span className="ns-label">Speaking since {hhmm(h.t)}</span>
          <span className="ns-name">{p?.name || h.name}</span>
          <span className="ns-role">{roleOf(p, { role: h.role, side: chair ? "chair" : null })}</span>
          <span className="ns-meta"><span className="dot" style={{ "--c": partyColour(p) } as React.CSSProperties}></span>{meta}</span>
        </div>
      </div>
      {rows.length > 0 && <dl className="ns-facts">{rows.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl>}
      {votes.length > 0 && <>
        <p className="ns-sub">Recent votes on this subject</p>
        <ul className="ns-votes">{votes.map((v) => (
          <li key={`${v.date}-${v.title}`}>
            <span className="d">{new Date(v.date).toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</span>
            <span className="t" title={v.title}>{cleanTitle(v.title)}</span>
            <span className={`vote ${v.vote === "Aye" ? "aye" : "no"}`}>{v.vote === "Aye" ? "Voted aye" : "Voted no"}</span>
          </li>
        ))}</ul>
      </>}
    </section>
  );
}
