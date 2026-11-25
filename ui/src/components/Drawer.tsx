// The sittings drawer: sittings ready to analyse, this week on parliamentlive.tv (each day's events with
// their status and order of business), finding one on parliamentlive.tv (import part of it, or have the
// server follow it live), setting up our own debate from the microphone, and starting the open sitting
// from scratch.
import { useEffect, useRef, useState } from "react";
import * as api from "../lib/api";
import type { Agenda, AgendaItem, CatalogEvent, WeekDay, WeekEvent } from "../lib/api";
import { ukFormat } from "../lib/format";
import { player } from "../lib/player";
import { useUi } from "../lib/ui";
import BriefingNotifier from "./BriefingNotifier";
import { micGraph } from "./Mic";

// -- a 12 s voice sample, as a base64 16 kHz mono WAV --------------------------------------------
async function recordSample(seconds: number, onTick: (left: number) => void): Promise<string> {
  const g = await micGraph();
  const parts: Int16Array[] = [];
  g.node.port.onmessage = (e) => parts.push(new Int16Array(e.data));
  for (let left = seconds; left > 0; left--) { onTick(left); await new Promise((r) => setTimeout(r, 1000)); }
  g.stream.getTracks().forEach((t) => t.stop()); await g.ac.close();
  const n = parts.reduce((a, p) => a + p.length, 0), pcm = new Int16Array(n);
  let o = 0; for (const p of parts) { pcm.set(p, o); o += p.length; }
  const buf = new ArrayBuffer(44 + pcm.byteLength), v = new DataView(buf);
  const w = (off: number, str: string) => [...str].forEach((c, i) => v.setUint8(off + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + pcm.byteLength, true); w(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true);
  v.setUint16(22, 1, true); v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, pcm.byteLength, true); new Int16Array(buf, 44).set(pcm);
  let bin = ""; const bytes = new Uint8Array(buf);
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

const longDate = (d: string) => new Date(d).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
const itemTitle = (i: AgendaItem) => i.label.replace(/^Debate - /, "");
// recent/search give "Commons" / "Lords"; the week view gives the channel ("Westminster Hall", "Lords Grand Committee")
const houseName = (house?: string) => (house === "Lords" ? "House of Lords"
  : house && /^House of |Westminster Hall|Committee/.test(house) ? house : "House of Commons");
const minsOf = (i: AgendaItem) => Math.max(1, Math.round(((i.end_t ?? i.t + 1200) - i.t) / 60));
const errText = (err: unknown) => (err instanceof Error ? err.message : String(err));

// -- the order of business of a parliamentlive.tv event ---------------------------------------------
type Job = { kind: "progress"; pct: number; message: string } | { kind: "hint"; text: string };
type AgendaState =
  | { state: "loading"; ev: CatalogEvent }
  | { state: "error"; ev: CatalogEvent; text: string }
  | { state: "ready"; ev: CatalogEvent; data: Agenda };

function AgendaBox({ agenda }: { agenda: AgendaState }) {
  const [jobs, setJobs] = useState<Record<number, Job>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const setJob = (n: number, j: Job) => setJobs((s) => ({ ...s, [n]: j }));
  const setBusyKey = (k: string, b: boolean) => setBusy((s) => ({ ...s, [k]: b }));

  if (agenda.state === "loading") return <p className="hint">Reading the official log of “{agenda.ev.title}”…</p>;
  if (agenda.state === "error") return <p className="hint">Could not read that sitting: {agenda.text}</p>;
  const { ev, data } = agenda;
  if (!data.items.length) return <p className="hint">Nobody spoke in this event's log, so there is nothing to analyse.</p>;
  const startMs = Date.parse(data.video_start);
  const at = (t: number) => ukFormat(new Date(startMs + t * 1000)).slice(0, 5);

  const followEvent = async (item: AgendaItem, n: number) => {
    setBusyKey(`f${n}`, true);
    setJob(n, { kind: "hint", text: "Connecting the server to parliamentlive.tv…" });
    try {
      const res = await api.follow({ event: ev.id, title: itemTitle(item), house: houseName(ev.house), from_t: Math.max(0, item.t - 5) });
      api.goToSession(res.session.id);
    } catch (err) { setJob(n, { kind: "hint", text: `Could not follow it: ${errText(err)}` }); setBusyKey(`f${n}`, false); }
  };
  const startImport = async (item: AgendaItem, n: number) => {
    setBusyKey(`i${n}`, true);
    setJob(n, { kind: "progress", pct: 2, message: "Downloading the video…" });
    try {
      const job = await api.startImport({ event: ev.id, title: itemTitle(item), house: houseName(ev.house),
        video_start: data.video_start, from_t: Math.max(0, item.t - 5), minutes: Math.min(20, minsOf(item)) });
      const poll = async () => {
        const j = await api.importJob(job.id);
        setJob(n, { kind: "progress", pct: Math.max(2, (j.progress || 0) * 100), message: j.message || "" });
        if (j.state === "ready") { setJob(n, { kind: "hint", text: "Ready. Opening it…" }); api.goToSession(j.session || ""); return; }
        if (j.state === "failed") { setBusyKey(`i${n}`, false); return; }
        setTimeout(() => { poll().catch(() => {}); }, 1500);
      };
      poll().catch(() => {});
    } catch (err) { setJob(n, { kind: "hint", text: `Could not import: ${errText(err)}` }); setBusyKey(`i${n}`, false); }
  };

  return (
    <>
      <h4>{ev.title}: order of business</h4>
      <ul>
        {data.items.map((i, n) => {
          const job = jobs[n];
          return (
            <li key={n}>
              <b>{itemTitle(i)}</b>
              <p>{at(i.t)}, about {minsOf(i)} min, {i.speakers.length} speaker{i.speakers.length > 1 ? "s" : ""}: {i.speakers.slice(0, 5).join(", ")}{i.speakers.length > 5 ? "…" : ""}</p>
              <button type="button" data-item={n} disabled={!!busy[`i${n}`]} onClick={() => startImport(i, n)}>Analyse {Math.min(20, minsOf(i))} minutes from here</button>
              <button type="button" data-follow={n} disabled={!!busy[`f${n}`]} onClick={() => followEvent(i, n)}
                title="The server streams it straight from parliamentlive.tv: nothing is downloaded, and it keeps going until the sitting ends">Follow from here, no download</button>
              <div className="job" id={`job-${n}`}>
                {job?.kind === "progress" && <><div className="progress"><i style={{ width: `${job.pct}%` }} /></div><p className="hint">{job.message}</p></>}
                {job?.kind === "hint" && <p className="hint">{job.text}</p>}
              </div>
            </li>
          );
        })}
      </ul>
    </>
  );
}

// -- this week on parliamentlive.tv: each day's events with their status and order of business ----------
function Week({ open }: { open: boolean }) {
  const [days, setDays] = useState<WeekDay[] | null>(null);
  const [status, setStatus] = useState("");
  const [agenda, setAgenda] = useState<AgendaState | null>(null);
  const req = useRef(0);
  const loaded = useRef(false);

  useEffect(() => {
    if (!open || loaded.current) return;
    loaded.current = true;
    setStatus("Looking up this week on parliamentlive.tv…");
    api.weekEvents()
      .then((w) => {
        const shown = w.days.map((d) => ({ ...d, events: d.events.filter((e) => !/^BSL/.test(e.channel)) })).filter((d) => d.events.length);
        setDays(shown);
        setStatus(shown.length ? "" : "Nothing on parliamentlive.tv this week.");
      })
      .catch((err) => { loaded.current = false; setStatus(`Could not reach parliamentlive.tv: ${errText(err)}`); });
  }, [open]);

  const toggle = async (e: WeekEvent) => {
    if (agenda?.ev.id === e.id) { req.current++; setAgenda(null); return; }
    const r = ++req.current;
    const ev: CatalogEvent = { id: e.id, title: e.business || e.channel, house: e.channel, when: e.when };
    setAgenda({ state: "loading", ev });
    try {
      const data = await api.agenda(e.id);
      if (r === req.current) setAgenda({ state: "ready", ev, data });
    } catch (err) { if (r === req.current) setAgenda({ state: "error", ev, text: errText(err) }); }
  };

  return (
    <section className="week" id="week">
      <h3>This week on parliamentlive.tv</h3>
      {status && <p className="hint" id="week-status">{status}</p>}
      {days?.map((d) => (
        <div key={d.day} className={`week-day${d.today ? " today" : ""}`}>
          <h4>{d.label}</h4>
          <ul className="events">
            {d.events.map((e) => {
              const expanded = agenda?.ev.id === e.id;
              return (
                <li key={e.id} aria-expanded={expanded}>
                  <button type="button" data-week-event={e.id} disabled={e.status === "upcoming" || e.status === "due"} onClick={() => toggle(e)}
                    title={e.started ? "Show its order of business" : "It has not started yet"}>
                    <b>{e.business || e.channel}</b>
                    <span><i className={`wk-status ${e.status}`}>{e.label}</i>{e.business ? `${e.channel}, ` : ""}{e.when}</span>
                  </button>
                  {expanded && agenda && <div className="agenda"><AgendaBox key={`${e.id}-${req.current}`} agenda={agenda} /></div>}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </section>
  );
}

// -- our own debate --------------------------------------------------------------------------------
type Rec = "idle" | "rec" | "done" | "blocked";
interface Person { id: number; name: string; side: string; forLabel: string; againstLabel: string; wav: string | null; rec: Rec; left: number }

function Setup() {
  const [question, setQuestion] = useState("");
  const [forLabel, setFor] = useState("For");
  const [against, setAgainst] = useState("Against");
  const [script, setScript] = useState("");
  const [status, setStatus] = useState("");
  const nextId = useRef(1);
  const person = (name: string, side: string, f = forLabel, a = against): Person =>
    ({ id: nextId.current++, name, side, forLabel: f || "For", againstLabel: a || "Against", wav: null, rec: "idle", left: 12 });
  const [people, setPeople] = useState<Person[]>(() => [person("", "for"), person("", "against")]);
  const update = (id: number, p: Partial<Person>) => setPeople((s) => s.map((x) => (x.id === id ? { ...x, ...p } : x)));

  const record = async (id: number) => {
    update(id, { rec: "rec", left: 12 });
    try {
      const wav = await recordSample(12, (left) => update(id, { left }));
      update(id, { rec: "done", wav });
    } catch { update(id, { rec: "blocked" }); }
  };
  const preset = () => {
    const f = "Raise taxes", a = "Don't raise taxes";
    setQuestion("Should taxes go up to pay for public services?");
    setFor(f); setAgainst(a);
    setPeople([["Alex", "for"], ["Rodrigo", "against"], ["Bernardo", "against"]].map(([n, side]) => person(n, side, f, a)));
    setScript("Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo");
    setStatus("Loaded. Now each person presses Record voice and talks for 12 seconds, then Create the debate.");
  };
  const create = async () => {
    const participants = people.map((p) => ({ name: p.name, side: p.side, wav: p.wav || null }));
    setStatus("Creating the debate…");
    try {
      const data = await api.createDebate({ question, for_label: forLabel, against_label: against, participants,
        script: script.split(",").map((x) => x.trim()).filter(Boolean) });
      api.goToSession(data.session);
    } catch (err) { setStatus(errText(err) || "Could not create it."); }
  };
  const voiceText = (p: Person) => (p.rec === "rec" ? `Speak now… ${p.left}` : p.rec === "done" ? "Voice recorded" : p.rec === "blocked" ? "Microphone blocked" : "Record voice");

  return (
    <section className="setup">
      <h3>Run your own debate, live from the microphone</h3>
      <label className="field">Motion or question <input id="m-question" placeholder="Should the UK rejoin the EU single market?" value={question} onChange={(e) => setQuestion(e.target.value)} /></label>
      <div className="field-row">
        <label className="field">Side for <input id="m-for" value={forLabel} onChange={(e) => setFor(e.target.value)} /></label>
        <label className="field">Side against <input id="m-against" value={against} onChange={(e) => setAgainst(e.target.value)} /></label>
      </div>
      <p className="hint">Each person says one or two sentences while their voice is recorded (12 seconds), so the system knows who is speaking.</p>
      <ul className="people" id="m-people">
        {people.map((p) => (
          <li key={p.id}>
            <input placeholder="Name" value={p.name} aria-label="Name" onChange={(e) => update(p.id, { name: e.target.value })} />
            <select aria-label="Side" value={p.side} onChange={(e) => update(p.id, { side: e.target.value })}>
              <option value="for">{p.forLabel}</option><option value="against">{p.againstLabel}</option><option value="neutral">Moderator</option>
            </select>
            <button type="button" className={`voice${p.rec === "rec" ? " rec" : p.rec === "done" ? " done" : ""}`}
              onClick={() => { if (p.rec !== "rec") record(p.id); }}>{voiceText(p)}</button>
            <button type="button" className="x" aria-label="Remove" onClick={() => setPeople((s) => s.filter((x) => x.id !== p.id))}>×</button>
          </li>
        ))}
      </ul>
      <label className="field">Speaking order, if rehearsed (names separated by commas) <input id="m-script" placeholder="Alex, Rodrigo, Bernardo" value={script} onChange={(e) => setScript(e.target.value)} /></label>
      <div className="finder">
        <button type="button" id="m-preset" onClick={preset}>Load the tax debate</button>
        <button type="button" id="m-add" onClick={() => setPeople((s) => [...s, person("", s.length % 2 ? "against" : "for")])}>Add a participant</button>
        <button type="button" className="primary" id="m-create" onClick={create}>Create the debate</button>
      </div>
      <p className="hint" id="m-status">{status}</p>
    </section>
  );
}

// -- the drawer --------------------------------------------------------------------------------------
export default function Drawer({ ready }: { ready: boolean }) {
  const { cfg, sessions, session, drawer, setDrawer } = useUi();
  const closeBtn = useRef<HTMLButtonElement>(null);
  const agendaBox = useRef<HTMLDivElement>(null);
  const wasOpen = useRef(false);
  const [findStatus, setFindStatus] = useState("");
  const [events, setEvents] = useState<CatalogEvent[]>([]);
  const [day, setDay] = useState("");
  const [agenda, setAgenda] = useState<AgendaState | null>(null);
  const agendaReq = useRef(0);

  // no such sitting: choose one
  useEffect(() => { if (ready && !cfg) setDrawer(true); }, [ready, cfg, setDrawer]);

  useEffect(() => {
    if (drawer) closeBtn.current?.focus();
    else if (wasOpen.current) document.getElementById("sitting-btn")?.focus();
    wasOpen.current = drawer;
  }, [drawer]);

  useEffect(() => {
    if (agenda) agendaBox.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [agenda]);

  const findEvents = async (load: () => Promise<{ events: CatalogEvent[] }>, label: string) => {
    setFindStatus(`Looking up ${label}…`);
    setEvents([]); setAgenda(null); agendaReq.current++;
    try {
      const data = await load();
      const found = data.events.filter((e) => !/^BSL/.test(e.title));
      setFindStatus(found.length ? "Choose a sitting to see its order of business." : "No sittings found.");
      setEvents(found);
    } catch (err) { setFindStatus(`Could not reach parliamentlive.tv: ${errText(err)}`); }
  };
  const findDay = () => {
    if (!day) { setFindStatus("Pick a day first."); return; }
    findEvents(() => api.eventsOn(day), `sittings on ${day}`);
  };
  const openEvent = async (ev: CatalogEvent) => {
    const req = ++agendaReq.current;
    setAgenda({ state: "loading", ev });
    try {
      const data = await api.agenda(ev.id);
      if (req === agendaReq.current) setAgenda({ state: "ready", ev, data });
    } catch (err) { if (req === agendaReq.current) setAgenda({ state: "error", ev, text: errText(err) }); }
  };
  const reset = async () => {
    if (!confirm("Start this sitting from scratch? Everything analysed so far is cleared.")) return;
    player.stop();
    await api.reset(session);
    setDrawer(false);
  };

  return (
    <div className="drawer" id="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title" hidden={!drawer}
      onClick={(e) => { if (e.target === e.currentTarget) setDrawer(false); }}>
      <BriefingNotifier />
      <div className="drawer-panel">
        <header><h2 id="drawer-title">Sittings</h2><button type="button" className="x" id="drawer-close" aria-label="Close" ref={closeBtn} onClick={() => setDrawer(false)}>×</button></header>
        <section>
          <h3>Ready to analyse</h3>
          <ul className="sittings" id="sittings">
            {sessions.map((s) => (
              <li key={s.id}>
                <button type="button" data-session={s.id} aria-current={s.id === session ? "true" : undefined} disabled={!s.available}
                  onClick={() => api.goToSession(s.id)}>
                  <b>{s.title}</b><span>{s.house}, {longDate(s.date)}{s.available ? "" : ". Video not downloaded yet"}{s.imported ? ". Imported from parliamentlive.tv" : ""}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
        <Week open={drawer} />
        <section>
          <h3>Find a sitting on parliamentlive.tv</h3>
          <div className="finder">
            <button type="button" id="find-latest" onClick={() => findEvents(api.recentEvents, "the latest sittings")}>Latest sittings</button>
            <span className="or">or</span>
            <input type="date" id="find-day" aria-label="Day of the sitting" value={day} onChange={(e) => setDay(e.target.value)} />
            <button type="button" id="find-day-go" onClick={findDay}>Search that day</button>
          </div>
          <p className="hint" id="find-status">{findStatus}</p>
          <ul className="events" id="events">
            {events.map((e) => (
              <li key={e.id}>
                <button type="button" data-event={e.id} data-title={e.title} data-house={e.house} disabled={!!e.upcoming} onClick={() => openEvent(e)}>
                  <b>{e.title}</b><span>{e.when || ""}{e.house ? `, ${e.house}` : ""}{e.upcoming ? ". Not started yet" : ""}</span>
                </button>
              </li>
            ))}
          </ul>
          <div className="agenda" id="agenda" hidden={!agenda} ref={agendaBox}>
            {agenda && <AgendaBox key={`${agenda.ev.id}-${agendaReq.current}`} agenda={agenda} />}
          </div>
        </section>
        <Setup />
        <section className="danger">
          <button type="button" id="reset-btn" onClick={reset}>Start this sitting from scratch</button>
          <p className="hint">Clears everything analysed so far for the sitting that is open.</p>
        </section>
      </div>
    </div>
  );
}
