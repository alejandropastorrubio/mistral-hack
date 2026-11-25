// Under the speaker card. A sitting that debates a motion shows where each speaker stands on it (read
// live from what they say, not from their party) and, once the House divides, whether the reading held.
// Other sittings (PMQs, statements) show a scorecard: who spoke, how they answered, whose facts held up.
import { Fragment } from "react";
import type { Division } from "../types";
import { answers, positions, verdictOf, type Position } from "../lib/derive";
import { config, LABEL, plural, profileFrom, surname, stance, type Stance } from "../lib/format";
import { useLive, type LiveStore } from "../lib/store";
import { Avatar } from "./common";

const SHOWN = ["supported", "contradicted", "misleading", "context"] as const;

function Scorecard({ s }: { s: LiveStore }) {
  type Row = { key: string; name: string; speeches: number; words: number; ans: Record<string, number>; v: Record<string, number> };
  const by = new Map<string, Row & { turn: Parameters<typeof profileFrom>[2] }>();
  for (const e of s.turns.values()) {
    const t = e.turn;
    if (!t || t.side === "chair" || t.speaker_key === "unknown") continue;
    const r = by.get(t.speaker_key) || { key: t.speaker_key, name: t.speaker, turn: t, speeches: 0, words: 0, ans: {} as Record<string, number>, v: {} as Record<string, number> };
    if (!t.continues) r.speeches++;   // a speech resumed after an interruption is the same speech
    r.words += (t.text || "").split(/\s+/).length;
    e.claims.map((c) => s.claims.get(c)).forEach((c) => {
      const v = c && verdictOf(s, c);
      if (v && v !== "checking" && v !== "unverified") r.v[v] = (r.v[v] || 0) + 1;
    });
    by.set(t.speaker_key, r);
  }
  for (const x of answers(s)) {
    const r = by.get(x.at.speaker_key);
    if (r) r.ans[x.quality] = (r.ans[x.quality] || 0) + 1;
  }
  const rows = [...by.values()].sort((a, b) => b.words - a.words).slice(0, 6);
  return (
    <section className="question" id="question">
      <h2 id="q-text">Scorecard</h2>
      <div className="groups" id="groups">
        {rows.length ? (
          <ul className="score">{rows.map((r) => {
            const p = profileFrom(s.speakers, r.key, r.turn);
            const rated = (r.ans.clear_reply || 0) + (r.ans.ambivalent || 0) + (r.ans.clear_non_reply || 0);
            const vs = SHOWN.filter((k) => r.v[k]);
            return (
              <li key={r.key}><Avatar p={p} size="sm" /><div>
                <b>{p?.name || r.name}</b> <span className="muted">{plural(r.speeches, "speech", "speeches")}</span>
                {rated > 0 && <span>Answers: <b className="ok">{r.ans.clear_reply || 0} direct</b>, <b className="part">{r.ans.ambivalent || 0} partial</b>, <b className="no">{r.ans.clear_non_reply || 0} not answered</b></span>}
                {vs.length > 0 && <span>Fact-checks: {vs.map((k, i) => <Fragment key={k}>{i > 0 && " "}<span className={`mini v-${k}`}>{r.v[k]} {LABEL[k].toLowerCase()}</span></Fragment>)}</span>}
              </div></li>
            );
          })}</ul>
        ) : <p className="q-note">Who spoke, how they answered and whose facts held up appears here as the sitting goes on.</p>}
      </div>
    </section>
  );
}

function Result({ d, s, pos }: { d: Division; s: LiveStore; pos: Map<string, Position> }) {
  const ayes = d.ayes || 0, noes = d.noes || 0, total = ayes + noes || 1;
  let matched = 0, compared = 0;
  const rows = Object.entries(d.votes || {}).filter(([k]) => pos.has(k)).map(([k, vote]) => {
    const position = pos.get(k)!.position;
    const expected = position.endsWith("for") ? "Aye" : position.endsWith("against") ? "No" : null;
    const counted = !!expected && vote !== "Did not vote";
    if (counted) { compared++; if (expected === vote) matched++; }
    const p = profileFrom(s.speakers, k);
    return (
      <li key={k}><Avatar p={p} size="sm" /><span>{p?.name || k}</span>
        <span className={`vote ${vote === "Aye" ? "aye" : vote === "No" ? "no" : "dnv"}`}>{vote}</span>
        {counted && (expected === vote ? <span className="ok">as read live</span> : <span className="miss">not as read</span>)}
      </li>
    );
  });
  return (
    <div className="result" id="result">
      <p className="r-head">{ayes > noes ? "Approved" : "Rejected"} by {Math.abs(ayes - noes)} votes</p>
      <div className="r-bar"><i className="ay" style={{ width: `${(ayes / total) * 100}%` }} /><i className="no" style={{ width: `${(noes / total) * 100}%` }} /></div>
      <p className="r-nums"><span>Ayes {ayes}</span><span>Noes {noes}</span></p>
      {compared > 0 && <><p className="r-match">The live reading matched {matched} of {compared} speakers' votes.</p><ul className="r-list">{rows}</ul></>}
      {d.source && <p className="r-src"><a href={d.source} target="_blank" rel="noopener">Division {d.number} on Commons Votes</a></p>}
    </div>
  );
}

export default function Question() {
  const s = useLive();
  const cfg = config();
  if (!cfg) return null;
  if (!cfg.question) return <Scorecard s={s} />;

  const pos = positions(s);
  const speakers = new Map<string, NonNullable<ReturnType<LiveStore["turnOf"]>>>();
  for (const e of s.turns.values()) {
    const t = e.turn;
    if (t && t.side !== "chair" && t.speaker_key !== "unknown") speakers.set(t.speaker_key, t);
  }
  type Face = { k: string; name: string; p: ReturnType<typeof profileFrom>; pos?: Position; st: Stance | null };
  const groups: Record<"for" | "against" | "unclear", Face[]> = { for: [], against: [], unclear: [] };
  for (const [k, t] of speakers) {
    const ps = pos.get(k), st = ps ? stance(ps.position) : null;
    groups[st ? st.group : "unclear"].push({ k, name: t.speaker, p: profileFrom(s.speakers, k, t), pos: ps, st });
  }
  const [fl, al] = (cfg.stance_labels as string[]) || ["For", "Against"];
  const face = (f: Face) => {
    const tip = f.pos ? `${f.pos.reason}${f.pos.quote ? ` “${f.pos.quote}”` : ""}` : "Has not said enough to tell yet";
    return (
      <span key={f.k} className={`face${f.st?.lean ? " lean" : ""}`} title={tip}>
        <Avatar p={f.p} size="sm" />{surname(f.p?.name || f.name)}{f.st?.lean && <> <em>leaning</em></>}
      </span>
    );
  };
  const block = (cls: string, label: string, list: Face[]) => (
    <div className={`group ${cls}`}><span className="g-label">{label}</span>
      <div className="faces">{list.length ? list.map(face) : <span className="none">Nobody yet</span>}</div></div>
  );
  const results = [...s.divisions.values()].filter((d) => d.status === "result");
  const main = results.filter((d) => /main motion/i.test(d.title || "")).pop() || (results.length === 1 ? results[0] : null);
  return (
    <section className="question" id="question">
      <h2 id="q-text">{cfg.question}</h2>
      <div className="groups" id="groups">
        {block("for", fl, groups.for)}
        {block("against", al, groups.against)}
        {groups.unclear.length > 0 && block("unclear", "Not clear yet", groups.unclear)}
        <p className="q-note">Worked out live from what each speaker says, not from their party. Hover a name to see why.</p>
      </div>
      {main && <Result d={main} s={s} pos={pos} />}
    </section>
  );
}
