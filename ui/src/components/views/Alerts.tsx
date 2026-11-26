// Alerts kept on the server (src/despatch/alerts): this tab is their editor.
//
// <AlertWatcher/> is always mounted: it follows /alerts/stream and announces new alerts (toast, the
// sitting's one browser notification, the headline read aloud). <Alerts/> is the tab: write an alert as a
// sentence, edit what Marx proposes, preview it over past sittings, choose where it goes; then the rules,
// the alerts in this sitting and what was delivered. <AlertsCount/> is the tab badge.
import { useEffect, useState, useSyncExternalStore, type FormEvent } from "react";
import {
  TRIGGERS, alertsState, api, describe, emptyRule, follow, joinList, loadPrefs, markImported, notify, oldWatch,
  refresh, savePrefs, speak, splitList, type AlertEvent, type Channel, type ChannelStatus, type Preview, type Prefs, type Rule,
} from "../../lib/alerts";
import { hhmm } from "../../lib/format";
import { player } from "../../lib/player";
import { useUi } from "../../lib/ui";
import { GoTo } from "../common";

let prefs: Prefs = loadPrefs();

export function AlertsCount() {
  const { session } = useUi();
  const { matches } = useSyncExternalStore(alertsState.subscribe, alertsState.get);
  const n = matches.filter((m) => m.session === session).length;
  return n ? <span className="count" id="n-alerts">{n}</span> : null;
}

export function AlertWatcher() {
  const { toast, session, showView } = useUi();
  useEffect(() => {
    refresh();
    return follow((ev: AlertEvent) => {
      const here = ev.session === session;
      const t = ev.match.t;
      toast(<><b>{ev.rule_name}</b> {here ? "" : `${ev.sitting}: `}{ev.match.text}</>, "warn",
        here && t != null ? () => player.seekTo(t) : () => showView("alerts"));
      if (prefs.notify) notify(ev);
      if (prefs.speak && !ev.muted) speak(ev.match.text);
    });
  }, [toast, session, showView]);
  return null;
}

// -- the editor --------------------------------------------------------------------------------------
function ChannelRow({ ch, onChange, onRemove }: { ch: Channel; onChange: (c: Channel) => void; onRemove: () => void }) {
  return (
    <div className="ch-row">
      <select aria-label="Channel" value={ch.kind} onChange={(e) => onChange({ kind: e.target.value as Channel["kind"] })}>
        <option value="email">Email</option><option value="slack">Slack</option><option value="webhook">Webhook</option>
      </select>
      {ch.kind === "email"
        ? <input type="text" aria-label="Email addresses" placeholder="desk@example.org, editor@example.org" value={joinList(ch.to)}
            onChange={(e) => onChange({ ...ch, to: splitList(e.target.value) })} />
        : <input type="url" aria-label={ch.kind === "slack" ? "Slack incoming webhook URL" : "Webhook URL"}
            placeholder={ch.kind === "slack" ? "https://hooks.slack.com/services/…" : "https://example.org/marx"}
            value={ch.url || ""} onChange={(e) => onChange({ ...ch, url: e.target.value })} />}
      {ch.kind === "webhook" && <input type="password" aria-label="Signing secret" placeholder="Signing secret (optional)" autoComplete="off"
        value={ch.secret || ""} onChange={(e) => onChange({ ...ch, secret: e.target.value })} />}
      <button type="button" className="link-btn" onClick={onRemove}>Remove</button>
    </div>
  );
}

function PreviewBox({ preview, onGo }: { preview: Preview; onGo: (session: string, t?: number | null) => void }) {
  return (
    <div className="preview" role="status">
      <p><b>{preview.sentence}</b></p>
      {preview.not_replayed && <p className="hint">{preview.not_replayed}</p>}
      <ul>
        {preview.sittings.slice(0, 6).map((s) => (
          <li key={s.session}>
            <span className="a-when">{s.date}</span> {s.title} · <b>{s.count}</b>
            <ul>{s.matches.slice(0, 3).map((m) => (
              <li key={m.id}><button type="button" className="link-btn" onClick={() => onGo(s.session, m.t)}>{m.text}</button></li>
            ))}</ul>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Editor({ initial, explanation, onSaved, onCancel }: { initial: Rule; explanation?: string; onSaved: () => void; onCancel: () => void }) {
  const { session } = useUi();
  const [rule, setRule] = useState<Rule>(initial);
  const [text, setText] = useState({ keywords: joinList(initial.keywords), organisations: joinList(initial.organisations),
    people: joinList(initial.people), topics: joinList(initial.topics) });
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const current = (): Rule => ({ ...rule, keywords: splitList(text.keywords), organisations: splitList(text.organisations),
    people: splitList(text.people), topics: splitList(text.topics) });
  const toggleTrigger = (id: Rule["triggers"][number], on: boolean) =>
    setRule({ ...rule, triggers: on ? [...rule.triggers, id] : rule.triggers.filter((x) => x !== id) });
  const go = (s: string, t?: number | null) => {
    if (s === session && t != null) player.seekTo(t);
    else location.search = `?session=${encodeURIComponent(s)}${t != null ? `&t=${Math.floor(t)}` : ""}`;
  };

  const runPreview = async () => {
    setBusy("preview"); setError("");
    try { setPreview(await api.preview(current())); } catch (e) { setError((e as Error).message); }
    setBusy("");
  };
  const save = async (ev: FormEvent) => {
    ev.preventDefault();
    setBusy("save"); setError("");
    try {
      const r = current();
      await (r.id ? api.update(r) : api.create(r));
      onSaved();
    } catch (e) { setError((e as Error).message); }
    setBusy("");
  };

  return (
    <form className="watch rule-editor" onSubmit={save}>
      <h2>{rule.id ? "Edit alert" : "New alert"}</h2>
      {explanation && <p className="hint">Marx read it as: {explanation}</p>}
      <label htmlFor="r-name">Name</label>
      <input id="r-name" type="text" value={rule.name} onChange={(e) => setRule({ ...rule, name: e.target.value })} />
      <fieldset>
        <legend>Tell me when</legend>
        {TRIGGERS.map((t) => (
          <label key={t.id}><input type="checkbox" checked={rule.triggers.includes(t.id)} onChange={(e) => toggleTrigger(t.id, e.target.checked)} /> {t.label} <span className="hint">· {t.hint}</span></label>
        ))}
        {rule.triggers.includes("dodge") && <label className="sub"><input type="checkbox" checked={rule.include_partial}
          onChange={(e) => setRule({ ...rule, include_partial: e.target.checked })} /> Count half-answers as dodges too</label>}
      </fieldset>
      <p className="hint">Words and people narrow every trigger: “a dodge <i>by these people</i> <i>about these words</i>”. Leave them empty to hear about every dodge.</p>
      <label htmlFor="r-words">Words <span className="hint">(comma separated)</span></label>
      <input id="r-words" type="text" placeholder="water bills, sewage" value={text.keywords} onChange={(e) => setText({ ...text, keywords: e.target.value })} />
      <label htmlFor="r-orgs">Organisations</label>
      <input id="r-orgs" type="text" placeholder="Thames Water, Ofwat" value={text.organisations} onChange={(e) => setText({ ...text, organisations: e.target.value })} />
      <label htmlFor="r-people">People</label>
      <input id="r-people" type="text" placeholder="Rachel Reeves, Kemi Badenoch" value={text.people} onChange={(e) => setText({ ...text, people: e.target.value })} />
      <label htmlFor="r-topics">Topics <span className="hint">(broad; used for fact-check topics, and as words when no words are given)</span></label>
      <input id="r-topics" type="text" placeholder="Housing, Welfare" value={text.topics} onChange={(e) => setText({ ...text, topics: e.target.value })} />
      {rule.triggers.includes("call_list") && <>
        <label htmlFor="r-lead">Warn again when their turn is this close <span className="hint">(minutes)</span></label>
        <input id="r-lead" type="number" min={1} max={120} value={rule.lead_minutes} onChange={(e) => setRule({ ...rule, lead_minutes: Number(e.target.value) || 15 })} />
      </>}
      <fieldset>
        <legend>How soon</legend>
        <label><input type="radio" name="urgency" checked={rule.urgency === "now"} onChange={() => setRule({ ...rule, urgency: "now" })} /> Tell me now <span className="hint">· each alert as it happens; one email per sitting, updated</span></label>
        <label><input type="radio" name="urgency" checked={rule.urgency === "digest"} onChange={() => setRule({ ...rule, urgency: "digest" })} /> Send a summary <span className="hint">· one message when the sitting ends</span></label>
      </fieldset>
      <fieldset>
        <legend>Send to</legend>
        <p className="hint">This dashboard always shows them. Add email, Slack or a webhook for the rest of the team.</p>
        {rule.channels.map((ch, i) => (
          <ChannelRow key={i} ch={ch} onChange={(c) => setRule({ ...rule, channels: rule.channels.map((x, j) => (j === i ? c : x)) })}
            onRemove={() => setRule({ ...rule, channels: rule.channels.filter((_, j) => j !== i) })} />
        ))}
        <button type="button" className="link-btn" onClick={() => setRule({ ...rule, channels: [...rule.channels, { kind: "email", to: [] }] })}>+ Add a recipient</button>
      </fieldset>
      <div className="row-actions">
        <button type="submit" className="primary" disabled={!!busy}>{busy === "save" ? "Saving…" : "Save alert"}</button>
        <button type="button" onClick={runPreview} disabled={!!busy}>{busy === "preview" ? "Checking past sittings…" : "Preview on past sittings"}</button>
        <button type="button" className="link-btn" onClick={onCancel}>Cancel</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {preview && <PreviewBox preview={preview} onGo={go} />}
    </form>
  );
}

function Composer({ onDraft }: { onDraft: (r: Rule, explanation: string) => void }) {
  const [sentence, setSentence] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!sentence.trim()) return;
    setBusy(true); setError("");
    try {
      const out = await api.propose(sentence);
      onDraft(out.rule, out.source === "fallback" ? "Marx could not reach the model; check the words and triggers." : out.explanation);
      setSentence("");
    } catch (e) { setError((e as Error).message); }
    setBusy(false);
  };
  return (
    <form className="watch composer" onSubmit={submit}>
      <h2>New alert</h2>
      <label htmlFor="r-sentence">Say what you want to hear about</label>
      <textarea id="r-sentence" rows={2} placeholder="Tell me straight away if a minister dodges a question on water bills"
        value={sentence} onChange={(e) => setSentence(e.target.value)} />
      <div className="row-actions">
        <button type="submit" className="primary" disabled={busy || !sentence.trim()}>{busy ? "Reading…" : "Draft it"}</button>
        <button type="button" className="link-btn" onClick={() => onDraft(emptyRule(), "")}>or fill in the form</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  );
}

// -- the tab ---------------------------------------------------------------------------------------------
export default function Alerts() {
  const { session } = useUi();
  const { matches, deliveries, connected } = useSyncExternalStore(alertsState.subscribe, alertsState.get);
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [editing, setEditing] = useState<{ rule: Rule; explanation: string } | null>(null);
  const [status, setStatus] = useState<ChannelStatus | null>(null);
  const [my, setMy] = useState<Prefs>(prefs);
  const [legacy, setLegacy] = useState(() => oldWatch());
  const [note, setNote] = useState("");

  const load = async () => {
    try { setRules(await api.rules()); setStatus(await api.channels()); } catch (e) { setNote((e as Error).message); setRules([]); }
  };
  useEffect(() => { load(); }, []);

  const setPref = async (patch: Partial<Prefs>) => {
    if (patch.notify && typeof Notification !== "undefined" && Notification.permission !== "granted") {
      const answer = await Notification.requestPermission();
      if (answer !== "granted") { setNote("The browser did not allow notifications."); patch.notify = false; }
    }
    prefs = { ...prefs, ...patch };
    savePrefs(prefs);
    setMy(prefs);
    if (patch.speak) speak("Headlines will be read aloud.");
  };
  const importOld = async () => {
    const out = await api.importWatch(legacy);
    markImported();
    setLegacy(null);
    setNote(`Imported ${out.imported.length} alert${out.imported.length === 1 ? "" : "s"} from this browser's watch list.`);
    load();
  };
  const toggle = async (r: Rule) => { await api.update({ ...r, enabled: !r.enabled }); load(); };
  const remove = async (r: Rule) => { if (confirm(`Delete “${r.name}”?`)) { await api.remove(r.id as string); load(); } };
  const test = async (r: Rule) => {
    const out = await api.test(r.id as string);
    setNote(out.results.length ? out.results.map((x) => `${x.channel}: ${x.status}${x.detail ? ` (${x.detail})` : ""}`).join(" · ")
      : "This alert has no recipients yet: it only shows here.");
    refresh();
  };
  const mine = matches.filter((m) => m.session === session).sort((a, b) => (b.t ?? 0) - (a.t ?? 0));
  const elsewhere = matches.filter((m) => m.session !== session).slice(0, 8);
  const ruleName = (id: string) => rules?.find((r) => r.id === id)?.name || "";
  const now = Date.now() / 1000;

  return <div className="alerts-view">
    {legacy != null && <p className="banner">This browser has a watch list from before alerts moved to the server.
      <button type="button" onClick={importOld}>Import it</button></p>}
    {note && <p className="hint" role="status">{note}</p>}
    {editing
      ? <Editor key={editing.rule.id || editing.rule.sentence || "new"} initial={editing.rule} explanation={editing.explanation}
          onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); load(); }} />
      : <Composer onDraft={(rule, explanation) => setEditing({ rule, explanation })} />}

    <h2 className="alerts-title">Your alerts</h2>
    {rules && !rules.length && <p className="empty pad">No alerts yet. Write one above.</p>}
    <ul className="rules">
      {(rules || []).map((r) => (
        <li key={r.id} className={r.enabled ? "" : "off"}>
          <div><b>{r.name}</b> {r.urgency === "digest" && <span className="tag">summary</span>}
            {r.muted_until && r.muted_until > now && <span className="tag">muted today</span>}
            {!r.enabled && <span className="tag">paused</span>}</div>
          <div className="hint">{describe(r)}{r.channels.length ? ` → ${r.channels.map((c) => c.kind).join(", ")}` : ""}</div>
          <div className="row-actions">
            <button type="button" className="link-btn" onClick={() => setEditing({ rule: r, explanation: "" })}>Edit</button>
            <button type="button" className="link-btn" onClick={() => toggle(r)}>{r.enabled ? "Pause" : "Resume"}</button>
            <button type="button" className="link-btn" onClick={() => test(r)}>Send a test</button>
            <button type="button" className="link-btn delete" onClick={() => remove(r)}>Delete</button>
          </div>
        </li>
      ))}
    </ul>

    <h2 className="alerts-title">Alerts in this sitting</h2>
    <ol className="alerts" id="alerts">
      {mine.map((a) => (
        <li key={a.id} className={`k-${a.kind}`}><span className="a-when">{a.t == null ? "" : hhmm(a.t)}</span> {a.text}
          <span className="hint"> · {ruleName(a.rule_id)}</span> <GoTo t={a.t ?? undefined} label="Go" /></li>
      ))}
    </ol>
    <p className="empty pad" id="alerts-empty" hidden={mine.length > 0}>No alerts yet.</p>
    {elsewhere.length > 0 && <>
      <h3 className="alerts-sub">Elsewhere</h3>
      <ol className="alerts">{elsewhere.map((a) => <li key={a.id} className={`k-${a.kind}`}>{a.text} <span className="hint">· {a.session}</span></li>)}</ol>
    </>}

    <h2 className="alerts-title">Delivered</h2>
    {status?.email.mode === "outbox" && <p className="hint pad">No email server is set up: emails are written to {status.email.path}. Set DESPATCH_SMTP_HOST to send them.</p>}
    <table className="deliveries">
      <tbody>
        {deliveries.slice(0, 25).map((d) => (
          <tr key={d.id} className={`s-${d.status}`}>
            <td className="a-when">{new Date(d.at * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}</td>
            <td>{d.channel}{d.target ? ` · ${d.target}` : ""}</td>
            <td><b>{d.status}</b>{d.version && d.version > 1 ? ` · v${d.version}` : ""}</td>
            <td className="hint">{d.subject || d.detail}</td>
          </tr>
        ))}
      </tbody>
    </table>
    {!deliveries.length && <p className="empty pad">Nothing sent yet.</p>}

    <fieldset className="watch prefs">
      <legend>On this device</legend>
      <label><input type="checkbox" checked={my.notify} onChange={(e) => setPref({ notify: e.target.checked })} /> One browser notification per sitting, kept up to date</label>
      <label><input type="checkbox" checked={my.speak} onChange={(e) => setPref({ speak: e.target.checked })} /> Read the headlines aloud{status?.tts.available ? " (Voxtral)" : ""}</label>
      <span className="hint">{connected ? "Connected: alerts arrive as they happen." : "Not connected to the alert stream."}</span>
    </fieldset>
  </div>;
}
