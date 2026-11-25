// The shared briefing (?brief=<session>[&v=<version>][&print=1]): the stored briefing on its own, read-only,
// without the live dashboard. "Download PDF" prints it (outputs.css has the print stylesheet); with
// &print=1 the print dialog opens as soon as it has loaded.
import { useEffect, useState } from "react";
import type { Briefing } from "../types";
import * as api from "../lib/api";
import { briefingText, kicker } from "../lib/briefing";
import { setConfig } from "../lib/format";
import BriefingDocument from "./BriefingDocument";

type Load = { state: "loading" } | { state: "error"; text: string } | { state: "ready"; b: Briefing };

export default function SharedBriefing({ session, version, print = false }: { session: string; version?: string; print?: boolean }) {
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [status, setStatus] = useState("");

  useEffect(() => {
    document.body.classList.add("shared-brief");
    return () => document.body.classList.remove("shared-brief");
  }, []);

  useEffect(() => {
    (async () => {
      const [{ sessions }, b] = await Promise.all([api.getSessions().catch(() => ({ sessions: [] })), api.getBriefing(session, version)]);
      setConfig(sessions.find((s) => s.id === session) || null);   // clip links and times use the sitting's config
      document.title = `Briefing · ${b.headline}`;
      setLoad({ state: "ready", b });
    })().catch((err) => setLoad({ state: "error", text: err instanceof Error ? err.message : String(err) }));
  }, [session, version]);

  useEffect(() => {
    if (load.state === "ready" && print) {
      const t = setTimeout(() => window.print(), 400);    // let the fonts settle first
      return () => clearTimeout(t);
    }
  }, [load.state, print]);

  if (load.state === "loading") return <main className="sb"><p className="hint">Loading the briefing…</p></main>;
  if (load.state === "error") return <main className="sb"><div className="b-page"><h2>No briefing here</h2><p className="hint">{load.text}</p></div></main>;

  const { b } = load;
  const head = kicker(b);
  const link = api.briefingShareUrl(session, b.version);
  const newer = version && b.versions?.length && b.versions[b.versions.length - 1] !== b.version;
  const copy = async (text: string, done: string) => {
    try { await navigator.clipboard.writeText(text); setStatus(done); } catch { setStatus("Copy is blocked here; select the text instead."); }
  };
  const written = b.written_at ? new Date(b.written_at).toLocaleString("en-GB", { dateStyle: "long", timeStyle: "short", timeZone: "Europe/London" }) : "";

  return (
    <main className="sb">
      <div className="sb-bar">
        <span className="sb-brand">Marx briefing</span>
        <button type="button" onClick={() => copy(link, "Link copied.")}>Copy share link</button>
        <button type="button" onClick={() => window.print()}>Download PDF</button>
        <a className="b-button" href={api.briefingDocxUrl(session, b.version)} download>Download Word</a>
        <button type="button" onClick={() => copy(briefingText(b, head, link), "Copied.")}>Copy as text</button>
        <span className="hint">{status}</span>
      </div>
      {newer && <p className="sb-newer">A newer briefing of this sitting exists. <a href={api.briefingShareUrl(session)}>Read the latest</a></p>}
      <BriefingDocument b={b} kicker={head} footer={
        <p className="sb-foot">{written && `Written ${written}${b.auto ? ", automatically when the sitting ended" : ""}, from ${b.turns} speeches. `}
          Written by Marx from the live analysis of the sitting. Fact-checks cite official sources; quotes are as transcribed.</p>
      } />
    </main>
  );
}
