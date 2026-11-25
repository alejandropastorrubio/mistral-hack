// Answers: every question put in the sitting, paired with the reply it got and how well it was answered.
import { useState } from "react";
import type { Turn } from "../../types";
import { answers, evasionWords, QUALITY, type Quality } from "../../lib/derive";
import { displayName, head, hhmm, profileFrom, tail } from "../../lib/format";
import { store, useLive } from "../../lib/store";
import { GoTo } from "../common";

type Filter = "all" | Quality;

const nameOf = (t?: Turn) => (t ? displayName(profileFrom(store.speakers, t.speaker_key, t), t.speaker_key) : "Someone");

export default function Answers() {
  const s = useLive();
  const [filter, setFilter] = useState<Filter>("all");
  const all = answers(s);
  const counts: Record<Filter, number> = { all: all.length, clear_non_reply: 0, ambivalent: 0, clear_reply: 0 };
  all.forEach((x) => { counts[x.quality] += 1; });
  const shown = filter === "all" ? all : all.filter((x) => x.quality === filter);

  const chip = (k: Filter, label: string) => (
    <button type="button" className="chip" data-afilter={k} aria-pressed={filter === k} onClick={() => setFilter(k)}>{label} <b>{counts[k] || 0}</b></button>
  );

  return <>
    <div className="answers" id="answers">
      {all.length > 0 && <>
        <div className="chips" role="group" aria-label="Show">
          {chip("all", "All")}{chip("clear_non_reply", "Not answered")}{chip("ambivalent", "Partly")}{chip("clear_reply", "Answered")}
        </div>
        {shown.slice().reverse().map((x) => {
          const q = QUALITY[x.quality];
          const asker = x.asker || nameOf(x.qt), answerer = x.answerer || nameOf(x.at);
          const qText = x.q || (x.qt ? tail(x.qt.text) : "");
          const aText = x.a || head(x.at.text);
          const evasion = evasionWords(x.type);
          return (
            <article className={`qa ${q.cls}`} key={x.id}>
              <header>
                <span className={`q-badge ${q.cls}`}>{q.label}</span>
                {x.type && evasion && <span className="q-type">{evasion}</span>}
                <span className="q-when">{hhmm(x.at.t_start)}</span>
              </header>
              <div className="qa-pair">
                <div><h3>{asker} asked</h3><blockquote>{qText}</blockquote></div>
                <div><h3>{answerer} replied</h3><blockquote>{aText}</blockquote></div>
              </div>
              {x.why && <p className="qa-why">{x.why}</p>}
              <footer><GoTo t={x.at.t_start} label="Watch the reply" /></footer>
            </article>
          );
        })}
      </>}
    </div>
    <p className="empty center" id="answers-empty" hidden={all.length > 0}>Every question put in the sitting is paired with the reply it got, and the reply is rated: answered, answered in part, or not answered.</p>
  </>;
}
