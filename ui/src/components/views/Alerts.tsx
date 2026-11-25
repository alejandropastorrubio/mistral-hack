// Alerts on what the analysis finds, from a watch list kept in this browser (localStorage "marx.watch").
//
// <AlertWatcher/> is always mounted: it scans each event as it arrives and toasts what matches, and
// quietly scans what was already there (the sitting loaded at boot, or earlier moments when the watch list
// is saved). <Alerts/> is the tab: the watch form and the alerts so far. <AlertsCount/> is the tab badge.
import { useEffect, useState, useSyncExternalStore, type FormEvent } from "react";
import type { Check, Commitment, LiveEvent, Qa, Turn } from "../../types";
import { evasionWords } from "../../lib/derive";
import { displayName, hhmm, pointText, profileFrom } from "../../lib/format";
import { player } from "../../lib/player";
import { store } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { GoTo } from "../common";

// -- the watch list and the alerts it has raised ----------------------------------------------
interface Watch { terms: string[]; people: string[]; falsehood: boolean; dodge: boolean; promise: boolean }
interface Alert { id: string; t?: number; text: string }

const KEY = "marx.watch";
function loadWatch(): Watch | null {
  try { return JSON.parse(localStorage.getItem(KEY) as string) || null; } catch { return null; }
}
let watch: Watch = loadWatch() || { terms: [], people: [], falsehood: true, dodge: true, promise: true };
function saveWatch() { try { localStorage.setItem(KEY, JSON.stringify(watch)); } catch { /* private mode: keeps for this visit */ } }

let alerts: Alert[] = [];
const fired = new Set<string>();
const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
const getAlerts = () => alerts;
const emit = () => listeners.forEach((fn) => fn());
/** set by <AlertWatcher/>: how an alert is announced */
let notify: ((a: Alert) => void) | null = null;
let quiet = false;

const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
const rx = (w: string) => new RegExp(`(^|[^\\p{L}])${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^\\p{L}]|$)`, "iu");
const nameOf = (t?: Turn) => (t ? displayName(profileFrom(store.speakers, t.speaker_key, t), t.speaker_key) : "Someone");

function fire(id: string, t: number | undefined, text: string) {
  if (fired.has(id)) return;
  fired.add(id);
  const a = { id, t, text };
  alerts = [...alerts, a];
  if (!quiet) { notify?.(a); emit(); }
}
function scanTurn(t?: Turn) {
  if (!t || !t.text) return;
  for (const w of watch.terms) if (rx(w).test(t.text)) fire(`term:${w}:${t.id}`, t.t_start, `${nameOf(t)} mentioned “${w}”.`);
  for (const p of watch.people) if (t.speaker && rx(p).test(t.speaker)) fire(`person:${p}:${t.id}`, t.t_start, `${t.speaker} spoke.`);
}
function scanCheck(k: Check) {
  if (!watch.falsehood || !["contradicted", "misleading"].includes(k.status) || k.final === false) return;
  const c = store.claims.get(k.claim_id);
  if (!c) return;
  fire(`check:${k.claim_id}`, c.t_audio, `${c.speaker || "A speaker"}: a claim was rated ${k.status === "contradicted" ? "false" : "misleading"}. ${pointText(c, store.points)}`);
}
function scanQa(q: Qa) {
  if (!watch.dodge || q.answer_quality !== "clear_non_reply") return;
  const t = store.turnOf(q.answer_turn_id);
  const ev = evasionWords(q.evasion_type);
  fire(`qa:${q.id}`, t?.t_start, `${q.answerer || nameOf(t)} did not answer ${q.asker || "the question"}${q.evasion_type && ev ? ` (${ev.toLowerCase()})` : ""}.`);
}
function scanPromise(c: Commitment) {
  if (!watch.promise || c.firmness === "soft") return;
  fire(`promise:${c.id}`, c.t, `${c.speaker || "A speaker"} promised: ${c.summary || c.quote || ""}`);
}
/** Look again at everything already in the store, without toasts. */
function rescan() {
  const before = alerts;
  quiet = true;
  for (const e of store.turns.values()) scanTurn(e.turn);
  for (const k of store.checks.values()) scanCheck(k);
  for (const q of store.qas.values()) scanQa(q);
  for (const c of store.commitments.values()) scanPromise(c);
  quiet = false;
  if (alerts !== before) emit();
}
function onEvent(ev: LiveEvent) {
  switch (ev.type) {
    case "session.reset": alerts = []; fired.clear(); emit(); break;
    case "qa": scanQa(ev as Qa); break;
    case "commitment": scanPromise(ev as Commitment); break;
    case "check": scanCheck(ev as Check); break;
    case "turn": scanTurn(ev as Turn); break;
    default: break;
  }
}

// -- components -------------------------------------------------------------------------------
export function AlertsCount() {
  const list = useSyncExternalStore(subscribe, getAlerts);
  return list.length ? <span className="count" id="n-alerts">{list.length}</span> : null;
}

export function AlertWatcher() {
  const { toast } = useUi();
  useEffect(() => {
    notify = (a) => toast(<><b>Alert</b> {a.text}</>, "warn", a.t == null ? undefined : () => player.seekTo(a.t as number));
    return () => { notify = null; };
  }, [toast]);
  useEffect(() => {
    rescan();
    const off = store.onEvent(onEvent);
    // what reaches the store without an event (the state loaded at boot) is scanned quietly once it lands;
    // events have already been scanned (and toasted) by then, so this only finds what they did not cover
    let size = -1;
    const unsub = store.subscribe(() => {
      const n = store.turns.size + store.checks.size + store.qas.size + store.commitments.size;
      if (n === size) return;
      size = n;
      rescan();
    });
    return () => { off(); unsub(); };
  }, []);
  return null;
}

export default function Alerts() {
  const list = useSyncExternalStore(subscribe, getAlerts);
  const [terms, setTerms] = useState(() => watch.terms.join(", "));
  const [people, setPeople] = useState(() => watch.people.join(", "));
  const [falsehood, setFalsehood] = useState(() => watch.falsehood);
  const [dodge, setDodge] = useState(() => watch.dodge);
  const [promise, setPromise] = useState(() => watch.promise);
  const [saved, setSaved] = useState("");

  const submit = (ev: FormEvent) => {
    ev.preventDefault();
    watch = { terms: split(terms), people: split(people), falsehood, dodge, promise };
    saveWatch();
    setSaved("Saved. Earlier moments were checked too.");
    alerts = []; fired.clear();
    rescan();
    emit();
  };
  const sorted = list.slice().sort((a, b) => (b.t || 0) - (a.t || 0));

  return <>
    <form className="watch" id="watch-form" onSubmit={submit}>
      <h2>Watch for</h2>
      <p className="hint">Get an alert the moment something you care about happens in this sitting. Saved in this browser only.</p>
      <label htmlFor="watch-terms">Words or organisations <span className="hint">(comma separated)</span></label>
      <input id="watch-terms" type="text" autoComplete="off" placeholder="NHS, housing, Thames Water" value={terms} onChange={(e) => setTerms(e.target.value)} />
      <label htmlFor="watch-people">People <span className="hint">(comma separated)</span></label>
      <input id="watch-people" type="text" autoComplete="off" placeholder="Rachel Reeves, Kemi Badenoch" value={people} onChange={(e) => setPeople(e.target.value)} />
      <fieldset>
        <legend>Also tell me when</legend>
        <label><input type="checkbox" id="watch-false" checked={falsehood} onChange={(e) => setFalsehood(e.target.checked)} /> a claim is found false or misleading</label>
        <label><input type="checkbox" id="watch-dodge" checked={dodge} onChange={(e) => setDodge(e.target.checked)} /> a question goes unanswered</label>
        <label><input type="checkbox" id="watch-promise" checked={promise} onChange={(e) => setPromise(e.target.checked)} /> someone makes a firm promise</label>
      </fieldset>
      <button type="submit" className="primary">Save</button> <span className="hint" id="watch-saved" role="status">{saved}</span>
    </form>
    <h2 className="alerts-title">Alerts in this sitting</h2>
    <ol className="alerts" id="alerts">
      {sorted.map((a) => (
        <li key={a.id}><span className="a-when">{a.t == null ? "" : hhmm(a.t)}</span> {a.text} <GoTo t={a.t} label="Go" /></li>
      ))}
    </ol>
    <p className="empty" id="alerts-empty" hidden={list.length > 0}>No alerts yet.</p>
  </>;
}
