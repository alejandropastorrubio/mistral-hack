// E8 editor mode: a person confirms the checker's verdict or replaces it. In editor mode (server env
// DESPATCH_EDITOR_MODE=1) only reviewed verdicts go into briefings and alerts; the decision also feeds the
// evaluation set (python -m despatch.live.editor --export).
import { useState } from "react";
import type { Claim } from "../types";
import * as api from "../lib/api";
import { LABEL } from "../lib/format";
import { store, useLive } from "../lib/store";
import { useUi } from "../lib/ui";

const STATUSES = ["supported", "contradicted", "misleading", "context", "unverified"] as const;

export default function ReviewBox({ c }: { c: Claim }) {
  const s = useLive();
  const { session, toast } = useUi();
  const k = s.checks.get(c.id);
  const r = s.reviews.get(c.id);
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<string>(k?.status || "unverified");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  if (!k || k.final === false) return null;
  const current = !!r && r.original_status === k.status;

  const send = async (decision: "confirm" | "override") => {
    setBusy(true);
    try {
      await api.reviewVerdict({ session, claim_id: c.id, decision, status: decision === "override" ? status : undefined, note });
      setOpen(false);
      toast(decision === "confirm" ? "Verdict confirmed." : `Verdict changed to ${LABEL[status as keyof typeof LABEL] || status}.`);
    } catch (err) { toast(`Could not save the review: ${(err as Error).message}`, "warn"); }
    finally { setBusy(false); }
  };

  return (
    <div className="review-box">
      {current ? (
        <p className="review-state">
          {r!.decision === "confirm" ? "Confirmed by an editor" : `Changed by an editor from ${LABEL[r!.original_status as keyof typeof LABEL] || r!.original_status}`}
          {r!.reviewer && r!.reviewer !== "editor" ? ` (${r!.reviewer})` : ""}{r!.note ? `: ${r!.note}` : "."}
        </p>
      ) : (
        <p className="review-state">
          {r ? "The checker changed this verdict after it was reviewed. It needs another look." : store.editorMode ? "Not reviewed yet: it is left out of briefings and alerts until an editor confirms it." : "Not reviewed by an editor."}
        </p>
      )}
      {!open ? (
        <div className="review-actions">
          <button type="button" disabled={busy} onClick={() => send("confirm")}>Confirm verdict</button>
          <button type="button" disabled={busy} onClick={() => { setStatus(k.status); setOpen(true); }}>Change verdict…</button>
        </div>
      ) : (
        <form className="review-form" onSubmit={(e) => { e.preventDefault(); send("override"); }}>
          <label>Verdict <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {STATUSES.map((x) => <option key={x} value={x}>{LABEL[x]}</option>)}
          </select></label>
          <label>Why <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="The source says…" /></label>
          <button type="submit" className="primary" disabled={busy}>Save</button>
          <button type="button" onClick={() => setOpen(false)}>Cancel</button>
        </form>
      )}
    </div>
  );
}
