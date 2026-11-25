// Top bar: the sitting (opens the drawer), what is being debated, the live pipeline, the guided tours,
// whether we are live or replaying, and the time in the chamber.
import { useState } from "react";
import * as api from "../lib/api";
import { checkable, verdictOf } from "../lib/derive";
import { ukTime } from "../lib/format";
import { usePlayer } from "../lib/player";
import { useLive } from "../lib/store";
import { useUi } from "../lib/ui";
import { TourButton } from "./Tour";
import { QuoteButton } from "./QuoteGuide";

const PARLIAMENT_DEMO = "2026-11-18-pmqs";

function Jump() {
  const { cfg, sessions } = useUi();
  const [busy, setBusy] = useState(false);
  if (!cfg) return null;
  if (cfg.mic) {
    // back to the prepared Parliament demo: same timeline, same minute, every time
    const back = async () => {
      setBusy(true);
      try { await api.restore(PARLIAMENT_DEMO); } catch { /* still go back */ }
      location.search = `?session=${PARLIAMENT_DEMO}&t=end`;
    };
    return <button type="button" className="jump" disabled={busy} onClick={back}>Back to Parliament</button>;
  }
  const debates = sessions.filter((x) => x.mic).sort((a, b) => (a.id < b.id ? 1 : -1));
  if (!debates.length) return null;
  return <button type="button" className="jump" onClick={() => api.goToSession(debates[0].id, "&fresh")}>Our live debate</button>;
}

function Pipeline() {
  const s = useLive();
  const st = s.status;
  const items = [...s.claims.values()].filter(checkable);
  const done = items.filter((c) => verdictOf(s, c) !== "checking").length;
  const running = items.length - done;
  const stages = [
    { id: "asr", label: "Transcript", title: "Speech to text (Voxtral Realtime)",
      state: st?.listening ? "ok" : "", text: st?.listening && st.asr_lag != null ? `${st.asr_lag.toFixed(1)} s behind` : "" },
    { id: "analysis", label: "Arguments", title: "Time to find the arguments in a speech",
      state: st?.analysis_s != null ? "ok" : "", text: st?.analysis_s != null ? `${st.analysis_s} s` : "" },
    { id: "checks", label: "Checks", title: "Fact-checks against official sources",
      state: running ? "busy" : done ? "ok" : "", text: running ? `${running} running` : done ? `${done} done` : "" },
  ];
  return (
    <ol className="pipe" id="pipe" aria-label="Live pipeline">
      {stages.map((x) => <li key={x.id} data-stage={x.id} data-state={x.state} title={x.title}>{x.label}<b>{x.text}</b></li>)}
    </ol>
  );
}

export default function Header({ ready, error }: { ready: boolean; error?: string }) {
  const { cfg, setDrawer } = useUi();
  const s = useLive();
  const pv = usePlayer();
  const date = cfg ? new Date(cfg.date) : null;
  const sub = !cfg || !date ? "" : cfg.mic
    ? `Live debate, ${date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })}`
    : date.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  const title = error ? "Could not load" : cfg ? cfg.title : ready ? "Choose a sitting" : "Loading";
  return (
    <header className="top">
      <span className="mark"><img src="/brand/marx-logo.svg?v=codigo" alt="marx" width={96} height={24} /></span>
      <button className="sitting" id="sitting-btn" type="button" aria-haspopup="dialog" title="Change sitting" onClick={() => setDrawer(true)}>
        <b id="s-title">{title}</b><span id="s-sub">{sub}</span>
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3" /></svg>
      </button>
      <span className="business" id="s-business">{cfg?.mic ? cfg.question || "" : s.business}</span>
      <Jump />
      <Pipeline />
      <QuoteButton />
      <TourButton />
      <span className="mode" id="mode" data-mode={pv.mode}><i></i><span id="mode-word">{pv.word}</span></span>
      <time className="clock" id="clock" title={cfg?.uk_commons === false ? "Elapsed video time" : "Time in the chamber (UK)"}>{ukTime(pv.t)}</time>
    </header>
  );
}
