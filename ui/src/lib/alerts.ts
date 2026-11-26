// Server-side alerts (src/despatch/alerts): rules, the alerts they raised, deliveries, and the live
// stream of new ones. The browser keeps only per-viewer conveniences in localStorage: whether to show a
// browser notification (F8), whether to read headlines aloud, and whether the old watch list was imported.

export type Trigger = "mention" | "speaks" | "dodge" | "false_claim" | "commitment" | "contradiction" | "call_list" | "urgent_question";
export type Urgency = "now" | "digest";
export interface Channel { kind: "email" | "slack" | "webhook" | "browser"; to?: string[]; url?: string; secret?: string }
export interface Rule {
  id?: string; name: string; sentence?: string;
  keywords: string[]; organisations: string[]; people: string[]; topics: string[];
  triggers: Trigger[]; include_partial: boolean; urgency: Urgency; channels: Channel[];
  sessions: string[]; lead_minutes: number; enabled: boolean; muted_until?: number | null;
}
export interface Match {
  id: string; rule_id: string; session: string; kind: Trigger; key: string; text: string;
  t?: number | null; t_end?: number | null; speaker?: string | null; quote?: string | null; term?: string | null; at?: number;
}
export interface Delivery {
  id: number; at: number; rule_id: string | null; session: string | null; channel: string; status: string;
  detail?: string; target?: string; kind?: string; version?: number; attempts?: number; subject?: string;
}
export interface PreviewRow { session: string; title: string; date: string | null; count: number; kinds: Record<string, number>; matches: Match[] }
export interface Preview { total: number; last_week: number; checked: number; sentence: string; sittings: PreviewRow[]; not_replayed?: string | false }
export interface ChannelStatus {
  email: { mode: "smtp" | "outbox"; path?: string; note?: string; host?: string };
  tts: { available: boolean; model: string; voice: string };
  calllist: { enabled: boolean };
}
export interface AlertEvent {
  type: "alert"; rule_id: string; rule_name: string; urgency: Urgency; session: string; sitting: string; match: Match;
  line: { text: string; when: string }; digest: { id: string; version: number; summary: string; count: number }; muted: boolean;
}

export const TRIGGERS: { id: Trigger; label: string; hint: string }[] = [
  { id: "mention", label: "Words are mentioned", hint: "a speech mentions the words or organisations" },
  { id: "speaks", label: "These people speak", hint: "one of the people takes the floor" },
  { id: "dodge", label: "A question goes unanswered", hint: "the answer does not reply to the question" },
  { id: "false_claim", label: "A claim is found false or misleading", hint: "after the fact-check is final" },
  { id: "commitment", label: "A firm commitment is made", hint: "a promise with no hedging" },
  { id: "contradiction", label: "Someone contradicts their own record", hint: "vote or past statement (when available)" },
  { id: "call_list", label: "These people are about to be called", hint: "from the call list, before they speak" },
  { id: "urgent_question", label: "An urgent question is granted", hint: "as soon as it appears on the order paper" },
];

export const emptyRule = (): Rule => ({
  name: "", keywords: [], organisations: [], people: [], topics: [], triggers: ["mention"], include_partial: false,
  urgency: "now", channels: [], sessions: [], lead_minutes: 15, enabled: true,
});

export const splitList = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
export const joinList = (xs: string[] | undefined) => (xs || []).join(", ");

/** "Dodges, false claims · Reeves · on water companies" */
export function describe(rule: Rule): string {
  const t = rule.triggers.map((x) => TRIGGERS.find((d) => d.id === x)?.label.toLowerCase() || x);
  const what = [...rule.keywords, ...rule.organisations];
  const parts = [t.join(", ")];
  if (rule.people.length) parts.push(rule.people.join(", "));
  if (what.length) parts.push(`on ${what.join(", ")}`);
  else if (rule.topics.length) parts.push(`on ${rule.topics.join(", ")}`);
  return parts.join(" · ");
}

/** Text of the one browser notification a sitting keeps (it is replaced, not stacked). */
export function notificationText(sitting: string, summary: string, last: string): { title: string; body: string } {
  return { title: `Marx · ${sitting}`, body: `${summary}\n${last}` };
}

// -- HTTP ------------------------------------------------------------------------------------------
async function json<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { error?: string }).error || res.statusText);
  return data as T;
}
const send = (method: string, url: string, body?: unknown) =>
  fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  rules: async () => (await json<{ rules: Rule[] }>(await fetch("/alerts/rules"))).rules,
  create: async (r: Rule) => json<Rule>(await send("POST", "/alerts/rules", r)),
  update: async (r: Rule) => json<Rule>(await send("PUT", `/alerts/rules/${encodeURIComponent(r.id as string)}`, r)),
  remove: async (id: string) => json<{ deleted: boolean }>(await send("DELETE", `/alerts/rules/${encodeURIComponent(id)}`)),
  propose: async (sentence: string) => json<{ rule: Rule; explanation: string; source: string }>(await send("POST", "/alerts/propose", { sentence })),
  preview: async (rule: Rule) => json<Preview>(await send("POST", "/alerts/preview", { rule })),
  importWatch: async (watch: unknown) => json<{ imported: Rule[] }>(await send("POST", "/alerts/import", { watch })),
  test: async (id: string) => json<{ results: { channel: string; status: string; detail: string }[] }>(await send("POST", `/alerts/rules/${encodeURIComponent(id)}/test`)),
  matches: async (session?: string) => (await json<{ matches: Match[] }>(await fetch(`/alerts/matches${session ? `?session=${encodeURIComponent(session)}` : ""}`))).matches,
  deliveries: async () => (await json<{ deliveries: Delivery[] }>(await fetch("/alerts/deliveries?limit=60"))).deliveries,
  channels: async () => json<ChannelStatus>(await fetch("/alerts/channels")),
};

// -- live state ---------------------------------------------------------------------------------------
interface State { matches: Match[]; deliveries: Delivery[]; connected: boolean }
let state: State = { matches: [], deliveries: [], connected: false };
const listeners = new Set<() => void>();
const set = (patch: Partial<State>) => { state = { ...state, ...patch }; listeners.forEach((fn) => fn()); };
export const alertsState = {
  subscribe: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
  get: () => state,
};

export async function refresh() {
  try {
    const [matches, deliveries] = await Promise.all([api.matches(), api.deliveries()]);
    set({ matches, deliveries });
  } catch { /* the server may be an older build without alerts: stay empty */ }
}

/** Follow /alerts/stream. `onAlert` is called for each new alert (toast, notification, voice). */
export function follow(onAlert: (ev: AlertEvent) => void): () => void {
  if (typeof EventSource === "undefined") return () => {};
  const es = new EventSource("/alerts/stream");
  es.onopen = () => { set({ connected: true }); refresh(); };
  es.onerror = () => set({ connected: false });
  es.onmessage = (m) => {
    let ev: { type: string } & Record<string, unknown>;
    try { ev = JSON.parse(m.data); } catch { return; }
    if (ev.type === "alert") {
      const a = ev as unknown as AlertEvent;
      if (!state.matches.some((x) => x.id === a.match.id)) set({ matches: [{ ...a.match, at: Date.now() / 1000 }, ...state.matches] });
      onAlert(a);
    } else if (ev.type === "delivery") {
      set({ deliveries: [ev as unknown as Delivery, ...state.deliveries].slice(0, 100) });
    }
  };
  return () => es.close();
}

// -- per-viewer preferences ------------------------------------------------------------------------------
const PREFS = "marx.alerts.prefs";
export interface Prefs { notify: boolean; speak: boolean }
export function loadPrefs(): Prefs {
  try { return { notify: false, speak: false, ...JSON.parse(localStorage.getItem(PREFS) || "{}") }; } catch { return { notify: false, speak: false }; }
}
export function savePrefs(p: Prefs) { try { localStorage.setItem(PREFS, JSON.stringify(p)); } catch { /* private mode */ } }

/** The browser's old watch list, if it has one that was not imported yet. */
export function oldWatch(): unknown | null {
  try {
    if (localStorage.getItem("marx.watch.imported")) return null;
    const w = JSON.parse(localStorage.getItem("marx.watch") as string);
    return w && ((w.terms || []).length || (w.people || []).length) ? w : null;
  } catch { return null; }
}
export function markImported() { try { localStorage.setItem("marx.watch.imported", "1"); } catch { /* private mode */ } }

// -- F8: one notification per sitting, and headlines read aloud ---------------------------------------------
export function notify(ev: AlertEvent) {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  const { title, body } = notificationText(ev.sitting, ev.digest.summary, ev.line.text);
  try {
    // the same tag replaces the sitting's notification instead of stacking a new one; renotify makes it sound again
    new Notification(title, { body, tag: `marx-${ev.session}`, renotify: true } as NotificationOptions);
  } catch { /* some browsers only allow notifications from a service worker */ }
}

const queue: string[] = [];
let speaking = false;
async function speakNext() {
  if (speaking || !queue.length) return;
  speaking = true;
  const text = queue.shift() as string;
  try {
    const res = await send("POST", "/alerts/speak", { text });
    if (!res.ok) throw new Error(String(res.status));
    const url = URL.createObjectURL(await res.blob());
    const audio = new Audio(url);
    await new Promise<void>((done) => { audio.onended = () => done(); audio.onerror = () => done(); audio.play().catch(() => done()); });
    URL.revokeObjectURL(url);
  } catch {
    // Voxtral unavailable: the browser's own voice
    if (typeof speechSynthesis !== "undefined") {
      await new Promise<void>((done) => {
        const u = new SpeechSynthesisUtterance(text);
        u.lang = "en-GB";
        u.onend = () => done(); u.onerror = () => done();
        speechSynthesis.speak(u);
      });
    }
  }
  speaking = false;
  speakNext();
}
export function speak(text: string) {
  if (queue.length > 4) queue.splice(0, queue.length - 4);   // in a busy sitting keep only the latest
  queue.push(text);
  speakNext();
}
