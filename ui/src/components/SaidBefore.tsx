// "Said this before…" on a point (G4), and the record behind it (D6): the earlier statements by the same
// person on the same subject, their Hansard contributions and votes, and a consistency check that quotes
// both sides (run only when there is something earlier to compare with; cached on the server).
import { useEffect, useState } from "react";
import * as mem from "../lib/memory";
import { useUi } from "../lib/ui";
import { MomentLink } from "./views/Memory";
import { at } from "../lib/memoryUrl";
import "./memory.css";

const day = (d: string) => (d ? new Date(d).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "");
const REL: Record<mem.Consistency["relation"], string> = {
  contradiction: "Contradicts what they said before", shift: "Their position has moved", consistent: "Consistent with what they said before",
  unrelated: "Not the same subject after all", unsure: "Marx cannot tell",
};

export function SaidBeforeTag({ claimId, open, onToggle }: { claimId: string; open: boolean; onToggle: () => void }) {
  const said = mem.useSaidBeforeOf(claimId);
  if (!said?.n) return null;
  const first = said.earlier[said.earlier.length - 1];
  return (
    <div className="said-line">
      <button type="button" className="said" aria-expanded={open} onClick={onToggle}
        title="What they said before on this subject, how they voted, and whether it is consistent">
        Said this before{said.n > 1 ? ` · ${said.n} times` : ""}{first ? `, ${day(first.date)}` : ""}
      </button>
    </div>
  );
}

export function RecordPanel({ claimId }: { claimId: string }) {
  const { session } = useUi();
  const [rec, setRec] = useState<mem.PointRecord | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    mem.pointRecord(session, claimId).then(setRec).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [session, claimId]);
  if (error) return <div className="record"><p className="err">{error}</p></div>;
  if (!rec) return <div className="record"><p className="status"><span className="dots"><i></i><i></i><i></i></span> Checking their record…</p></div>;
  const c = rec.consistency;
  return (
    <div className="record" aria-live="polite">
      {c && (
        <>
          <h4>Consistency</h4>
          <p className="verdict-line"><span className={`rel ${c.relation}`}>{REL[c.relation]}</span></p>
          {c.explanation && <p>{c.explanation}</p>}
          {c.flag && c.current_quote && c.earlier_quote && c.earlier && (
            <div className="pair">
              <blockquote>“{c.current_quote}”<cite>Now, {day(rec.claim.date)}</cite></blockquote>
              <blockquote>“{c.earlier_quote}”<cite>
                {c.earlier.source === "hansard"
                  ? <a href={c.earlier.link} target="_blank" rel="noreferrer">{c.earlier.where}, {day(c.earlier.date)}</a>
                  : <a href={c.earlier.link}>{c.earlier.where}, {day(c.earlier.date)}</a>}
              </cite></blockquote>
            </div>
          )}
          {!c.flag && c.relation !== "consistent" && <p className="hint">Only flagged when both quotes are found word for word in the two statements.</p>}
        </>
      )}
      {rec.earlier.length > 0 && (
        <>
          <h4>Said before, in sittings Marx followed</h4>
          <ul>
            {rec.earlier.map((e) => (
              <li key={e.doc_id}>
                <span>{e.point}</span>{" "}
                <MomentLink session={e.session} t={e.t}>{day(e.date)}, {e.title} · {at(e.t)}</MomentLink>
              </li>
            ))}
          </ul>
        </>
      )}
      {rec.hansard.length > 0 && (
        <>
          <h4>In Hansard</h4>
          <ul>
            {rec.hansard.map((h) => (
              <li key={h.url}><span className="q">“{h.text.length > 240 ? `${h.text.slice(0, 240)}…` : h.text}”</span>{" "}
                <a className="link-btn" href={h.url} target="_blank" rel="noreferrer">{day(h.date)}{h.debate ? `, ${h.debate}` : ""}</a></li>
            ))}
          </ul>
        </>
      )}
      {rec.votes.length > 0 && (
        <>
          <h4>How they voted on it</h4>
          <ul>
            {rec.votes.map((v) => (
              <li key={v.division_id}><b>{v.vote}</b> · <a href={v.url} target="_blank" rel="noreferrer">{v.title}</a> <span className="hint-inline">({day(v.date)})</span></li>
            ))}
          </ul>
        </>
      )}
      {rec.notes.map((n) => <p key={n} className="hint">{n}</p>)}
    </div>
  );
}
