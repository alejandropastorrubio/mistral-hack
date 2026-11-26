// Calls to the live server (src/despatch/live/server.py). Every function throws an Error with the
// server's own message when the request fails.
import type { Briefing, LiveEvent, LiveState, LogChapter, SessionConfig } from "../types";
import { store } from "./store";

const q = (session: string) => `session=${encodeURIComponent(session)}`;

async function json<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { error?: string }).error || res.statusText);
  return data as T;
}
const post = (url: string, body?: unknown) =>
  fetch(url, body === undefined ? { method: "POST" } : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const getSessions = async () => json<{ default?: string; sessions: SessionConfig[] }>(await fetch("/live/sessions"));
export const getState = async (session: string) => json<LiveState>(await fetch(`/live/state?${q(session)}`));
export const getChapters = async (session: string) =>
  (await json<{ chapters?: LogChapter[] }>(await fetch(`/live/chapters?${q(session)}`))).chapters || [];
/** Warm the server up for this sitting (speaker profiles, voices). Fire and forget. */
export const prepare = (session: string) => { post(`/live/prepare?${q(session)}`).catch(() => {}); };
export const reset = async (session: string) => { await post(`/live/reset?${q(session)}`); };
export const restore = async (session: string) => { await post(`/live/restore?${q(session)}`); };

/** Write the end-of-sitting briefing from everything analysed so far; it is also kept in the store. */
export async function writeBriefing(session: string): Promise<Briefing> {
  const b = await json<Briefing>(await post(`/live/briefing?${q(session)}`));
  store.briefing = b;
  store.changed();
  return b;
}

/** The stored briefing of a sitting: the latest, or a given version. */
export const getBriefing = async (session: string, version?: string) =>
  json<Briefing>(await fetch(`/live/briefing/${encodeURIComponent(session)}${version ? `?v=${encodeURIComponent(version)}` : ""}`));
/** The briefing as a Word document. */
export const briefingDocxUrl = (session: string, version?: string) =>
  `/live/briefing/${encodeURIComponent(session)}.docx${version ? `?v=${encodeURIComponent(version)}` : ""}`;
/** The read-only page of a briefing, to share (and print as PDF with `print`). */
export const briefingShareUrl = (session: string, version?: string, print = false) =>
  `${location.origin}/?brief=${encodeURIComponent(session)}${version ? `&v=${encodeURIComponent(version)}` : ""}${print ? "&print=1" : ""}`;

// -- finding sittings on parliamentlive.tv -----------------------------------------------------
export interface CatalogEvent { id: string; title: string; house?: string; when?: string; upcoming?: boolean }
export interface AgendaItem { label: string; t: number; end_t?: number | null; speakers: string[] }
export interface Agenda { items: AgendaItem[]; video_start: string }
export interface ImportJob { id: string; state: "running" | "ready" | "failed" | string; progress?: number; message?: string; session?: string }

export const recentEvents = async () => json<{ events: CatalogEvent[] }>(await fetch("/live/catalog/recent"));
export const eventsOn = async (day: string) => json<{ events: CatalogEvent[] }>(await fetch(`/live/catalog/search?day=${encodeURIComponent(day)}`));
export const agenda = async (event: string) => json<Agenda>(await fetch(`/live/catalog/agenda?event=${encodeURIComponent(event)}`));
export const startImport = async (body: { event: string; title: string; house: string; video_start: string; from_t: number; minutes: number }) =>
  json<ImportJob>(await post("/live/catalog/import", body));
export const importJob = async (id: string) => json<ImportJob>(await fetch(`/live/catalog/job?id=${encodeURIComponent(id)}`));
/** An event of the week view (/live/catalog/week). */
export interface WeekEvent extends CatalogEvent {
  channel: string; day: string; start: string; start_local: string; end_local?: string | null;
  started: boolean; business?: string | null; status: "live" | "replay" | "upcoming" | "due"; label: string;
}
export interface WeekDay { day: string; label: string; today: boolean; events: WeekEvent[] }
export const weekEvents = async () => json<{ days: WeekDay[]; today: string; checked_at: string }>(await fetch("/live/catalog/week"));
export const follow = async (body: { event: string; title: string; house: string; from_t: number }) =>
  json<{ session: SessionConfig }>(await post("/live/follow", body));

// -- our own debate --------------------------------------------------------------------------
export const createDebate = async (body: {
  question: string; for_label: string; against_label: string;
  participants: { name: string; side: string; wav: string | null }[]; script: string[];
}) => json<{ session: string }>(await post("/live/mic", body));
export const locateFace = async (body: { session: string; speaker: string; name: string; frames: string[]; others: Record<string, [number, number]> }) =>
  json<{ seat?: { x: number; y: number; h: number }; photo_quality?: number }>(await post("/live/camera/locate", body));
export const savePhoto = async (body: { session: string; speaker: string; jpeg: string }) => (await post("/live/camera/photo", body)).ok;

/** How the dashboard notices a dead stream (A9). */
export const WATCHDOG = { checkMs: 2000, downMs: 6000, pollMs: 5000, silentMs: 60000 };

/** Follow the sitting's events. Returns a function that closes the stream.
 *
 * A9: when the stream has been down for `downMs` the dashboard polls /live/state every `pollMs`
 * (handed to `on.poll`) until the stream is back, so it never freezes; the browser's own reconnect
 * sends Last-Event-ID, so nothing published meanwhile is lost. A stream that stays open but silent
 * for `silentMs` (a proxy holding it) is reopened from the last event id. */
export function listen(session: string, on: {
  event: (ev: LiveEvent) => void; open?: () => void; error?: () => void;
  poll?: (st: LiveState) => void; mode?: (mode: "stream" | "polling") => void;
}) {
  let es: EventSource;
  let lastId = "", heard = Date.now(), downSince: number | null = null, polling = false, lastPoll = 0, closed = false;
  const setPolling = (on_: boolean) => { if (polling !== on_) { polling = on_; on.mode?.(on_ ? "polling" : "stream"); } };
  const connect = () => {
    es = new EventSource(`/live/stream?${q(session)}${lastId ? `&since=${encodeURIComponent(lastId)}` : ""}`);
    es.onmessage = (m) => {
      heard = Date.now();
      if (m.lastEventId) lastId = m.lastEventId;
      try { on.event(JSON.parse(m.data)); } catch (err) { console.error(err); }
    };
    es.onerror = () => { downSince ??= Date.now(); on.error?.(); };
    es.onopen = () => { heard = Date.now(); downSince = null; setPolling(false); on.open?.(); };
  };
  connect();
  const watchdog = setInterval(() => {
    if (closed) return;
    const now = Date.now();
    if (es.readyState === EventSource.OPEN) {
      downSince = null;
      setPolling(false);
      if (now - heard > WATCHDOG.silentMs) { es.close(); heard = now; downSince = now; connect(); }
      return;
    }
    downSince ??= now;
    if (es.readyState === EventSource.CLOSED) connect();   // the browser gave up (e.g. a 5xx): try again ourselves
    if (now - downSince >= WATCHDOG.downMs && on.poll) {
      setPolling(true);
      if (now - lastPoll >= WATCHDOG.pollMs) {
        lastPoll = now;
        getState(session).then((st) => { if (!closed && polling) on.poll?.(st); }).catch(() => {});
      }
    }
  }, WATCHDOG.checkMs);
  return () => { closed = true; clearInterval(watchdog); es.close(); };
}

export const goToSession = (id: string, extra = "") => { location.search = `?session=${encodeURIComponent(id)}${extra}`; };

/** E8: an editor confirms the verdict or replaces it (status) before it reaches briefings and alerts. */
export const reviewVerdict = async (body: { session: string; claim_id: string; decision: "confirm" | "override"; status?: string; note?: string; reviewer?: string }) =>
  json<{ claim_id: string; status: string }>(await post("/live/review", body));
