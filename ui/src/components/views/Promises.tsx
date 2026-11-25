// Promises: undertakings given in the sitting, newest first, so they can be followed up.
import type { Turn } from "../../types";
import { displayName, profileFrom } from "../../lib/format";
import { store, useLive } from "../../lib/store";
import { GoTo } from "../common";

const KIND: Record<string, string> = {
  write: "Will write", publish: "Will publish", meet: "Will meet", legislate: "Will legislate",
  fund: "Will fund", review: "Will review", other: "Undertaking",
};
const nameOf = (t?: Turn) => (t ? displayName(profileFrom(store.speakers, t.speaker_key, t), t.speaker_key) : "Someone");

export default function Promises() {
  const s = useLive();
  const list = [...s.commitments.values()].sort((a, b) => (a.t || 0) - (b.t || 0));
  return <>
    <div className="promises" id="promises">
      {list.slice().reverse().map((c) => {
        const t = s.turnOf(c.turn_id);
        const soft = c.firmness === "soft";
        return (
          <article className={`promise ${soft ? "soft" : "firm"}`} key={c.id}>
            <header>
              <span className="p-kind">{(c.kind && KIND[c.kind]) || KIND.other}</span>
              <span className="p-firm">{soft ? "Soft wording" : "Firm promise"}</span>
              {c.due && <span className="p-due">Due: {c.due}</span>}
            </header>
            <p className="p-summary"><b>{c.speaker || nameOf(t)}</b>: {c.summary || ""}</p>
            {c.quote && <blockquote>{c.quote}</blockquote>}
            <footer><GoTo t={c.t ?? t?.t_start} /></footer>
          </article>
        );
      })}
    </div>
    <p className="empty center" id="promises-empty" hidden={list.length > 0}>Undertakings given in the sitting ("I will write to…", "we will publish…") are listed here so they can be followed up.</p>
  </>;
}
