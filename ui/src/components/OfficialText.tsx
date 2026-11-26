// B4/C1: Hansard's text and speaker alongside our automatic transcript, once the official record is out.
import { useState } from "react";
import type { HansardRecord, Turn } from "../types";

/** "Official Hansard text · 12 differences" for the whole sitting. */
export function hansardLabel(h: HansardRecord): string {
  const n = h.differences;
  return `Official Hansard text · ${n} difference${n === 1 ? "" : "s"}`;
}

/** Under a speech: who Hansard says spoke (if we had it wrong), and a toggle to read its text. */
export function OfficialText({ t }: { t: Turn }) {
  const [open, setOpen] = useState(false);
  if (!t.official_text) return null;
  const changed = t.speaker_source === "hansard" && t.previous_speaker !== undefined;
  const n = t.differences ?? 0;
  return (
    <div className="tr-official">
      {changed && (
        <p className="tr-fixed">Speaker corrected from Hansard{t.previous_speaker ? <> (we had <s>{t.previous_speaker}</s>)</> : null}.</p>
      )}
      <button type="button" className="tr-official-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide official text" : "Official text"} · {n} difference{n === 1 ? "" : "s"}
      </button>
      {open && (
        <blockquote className="tr-official-text">
          {t.official_text.split("\n\n").map((p, i) => <p key={i}>{p}</p>)}
          {t.official_url && <a href={t.official_url} target="_blank" rel="noreferrer">Read in Hansard</a>}
        </blockquote>
      )}
    </div>
  );
}
