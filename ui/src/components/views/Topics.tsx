// Topics: every issue argued so far, with what it is, what is in dispute and who says what.
import type { Claim, Speaker } from "../../types";
import { verdictOf } from "../../lib/derive";
import { config, pointText, surname } from "../../lib/format";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { Avatar } from "../common";

interface Group { id: string; label: string; claims: Claim[] }

export default function Topics() {
  const s = useLive();
  const { setTopic, showView } = useUi();
  const cfg = config();

  const byTopic = new Map<string, Group>();
  for (const c of s.claims.values()) {
    const t = byTopic.get(c.topic_id) || { id: c.topic_id, label: c.topic, claims: [] };
    t.claims.push(c);
    byTopic.set(c.topic_id, t);
  }
  const list = [...byTopic.values()].sort((a, b) => b.claims.length - a.claims.length);
  const show = (id: string) => { setTopic(id); showView("timeline"); };

  return <>
    <div className="topics" id="topics">
      {list.map((t) => {
        const brief = s.topics.get(t.id);
        const flagged = t.claims.filter((c) => { const v = verdictOf(s, c); return v === "contradicted" || v === "misleading"; }).length;
        const foot = (
          <footer>
            <span>{t.claims.length} point{t.claims.length > 1 ? "s" : ""}{flagged ? `, ${flagged} flagged by the fact-check` : ""}</span>
            <button type="button" data-topic={t.id} onClick={() => show(t.id)}>Show in timeline</button>
          </footer>
        );
        if (brief) {
          return (
            <article className="topic" key={t.id}>
              <h3>{brief.title || t.label}</h3>
              <p className="what">{brief.what_it_is}</p>
              <p className="arg">{brief.the_argument}</p>
              <ul className="sides">
                {(brief.sides || []).map((x, i) => {
                  const known = [...s.speakers.values()].find((p) => surname(p.name) === surname(x.speaker));
                  const p: Partial<Speaker> = known || { name: x.speaker };
                  const label = x.stance === "for" ? cfg?.stance_labels?.[0] : x.stance === "against" ? cfg?.stance_labels?.[1] : x.stance === "asking" ? "Asking" : "";
                  const cls = x.stance === "for" ? "for" : x.stance === "against" ? "against" : "undecided";
                  return (
                    <li key={i}>
                      <Avatar p={p} size="sm" />
                      <div>
                        <span className="nm">{x.speaker}{label && <> <span className={`stance ${cls}`}>{label}</span></>}</span>
                        <p>{x.says}</p>
                      </div>
                    </li>
                  );
                })}
              </ul>
              {brief.where_it_stands && <p className="stand"><b>Where it stands:</b> {brief.where_it_stands}</p>}
              {foot}
            </article>
          );
        }
        const bySpeaker = new Map<string, Claim[]>();
        for (const c of t.claims) { const l = bySpeaker.get(c.speaker) || []; l.push(c); bySpeaker.set(c.speaker, l); }
        return (
          <article className="topic pending" key={t.id}>
            <h3>{t.label}</h3>
            <p className="what">The summary of this topic is written once a second point is made on it.</p>
            <ul className="sides">
              {[...bySpeaker].map(([name, cs]) => {
                const p: Partial<Speaker> = s.speakers.get(cs[0].speaker_key) || { name };
                return (
                  <li key={name}>
                    <Avatar p={p} size="sm" />
                    <div><span className="nm">{name}</span><p>{pointText(cs[cs.length - 1], s.points)}</p></div>
                  </li>
                );
              })}
            </ul>
            {foot}
          </article>
        );
      })}
    </div>
    <p className="empty center" id="topics-empty" hidden={list.length > 0}>Topics appear once people start arguing about them. Each one explains the issue, what is in dispute and who says what.</p>
  </>;
}
