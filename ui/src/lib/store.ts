// The sitting as the server has described it so far, built from /live/state and every /live/stream event.
//
// One mutable store, read by React through useSyncExternalStore. Events arrive many times a second, so
// subscribers are told at most once per animation frame. Each turn has a revision number that goes up
// whenever anything shown on its card changes, so timeline cards can skip re-rendering otherwise.
import { useSyncExternalStore } from "react";
import type {
  Review, Briefing, Caption, Check, Claim, Commitment, Division, FloorEntry, HansardRecord, Insight, Interjection, LiveChapter,
  LiveEvent, LiveState, Point, Qa, Speaker, Status, Topic, Turn,
} from "../types";
import { keyOf, turnIndex } from "./format";

export interface TurnEntry { turn?: Turn; claims: string[]; insight: Insight | null }
export interface Holder { key: string; name: string; kind: string; role?: string | null; party?: string | null; constituency?: string | null; t: number }
export interface LiveCaption { key: string | null; name: string; side: string | null; turn: string | null; words: string[]; all: string[]; started: number; t: number; at: number }
export interface Handoff { id: string; key: string; name: string; side: string; started: number }

const HANDOFF_GIVE_UP_MS = 120_000;   // a paused stream closes the turn after 45 s; past two minutes it is not coming

function emptyCaption(): LiveCaption {
  return { key: null, name: "", side: null, turn: null, words: [], all: [], started: 0, t: 0, at: 0 };
}

export class LiveStore {
  speakers = new Map<string, Speaker>();
  turns = new Map<string, TurnEntry>();
  claims = new Map<string, Claim>();
  checks = new Map<string, Check>();
  /** E8: an editor's decision on a verdict (confirm or override), by claim */
  reviews = new Map<string, Review>();
  editorMode = false;
  points = new Map<string, Point>();
  topics = new Map<string, Topic>();
  divisions = new Map<string, Division>();
  qas = new Map<string, Qa>();
  commitments = new Map<string, Commitment>();
  chapters = new Map<string, LiveChapter>();
  interjections = new Map<string, Interjection>();
  holder: Holder | null = null;
  coverage: [number, number][] = [];
  status: Status | null = null;
  caption: LiveCaption = emptyCaption();
  handoffs = new Map<string, Handoff>();
  briefing: Briefing | null = null;
  /** the Hansard correction pass, once the official record is out (B4/C1) */
  hansard: HansardRecord | null = null;
  business = "";
  now = { text: "", kind: "", turn: -1 };
  voting = false;
  /** when each claim was first seen live, and how long its check took (s) */
  seenAt = new Map<string, number>();
  took = new Map<string, number>();
  hydrating = false;
  /** speeches that arrived live with no waiting card in their place: their card makes an entrance */
  fresh = new Set<string>();

  private revs = new Map<string, number>();
  private version = 0;
  private queued = false;
  private listeners = new Set<() => void>();
  private eventListeners = new Set<(ev: LiveEvent) => void>();
  private timers = new Map<string, ReturnType<typeof setTimeout>>();

  // -- subscription ---------------------------------------------------------------------------
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  getVersion = () => this.version;
  /** Raw events, after the store has applied them (alerts, guided tours). */
  onEvent(fn: (ev: LiveEvent) => void) { this.eventListeners.add(fn); return () => { this.eventListeners.delete(fn); }; }
  rev(turnId: string) { return this.revs.get(turnId) || 0; }

  changed() {
    this.version++;
    if (this.queued) return;
    this.queued = true;
    const flush = () => { this.queued = false; this.listeners.forEach((fn) => fn()); };
    if (typeof requestAnimationFrame === "function" && !document.hidden) requestAnimationFrame(flush);
    else setTimeout(flush, 16);
  }
  private bump(turnId: string | undefined | null) {
    if (turnId) this.revs.set(turnId, (this.revs.get(turnId) || 0) + 1);
  }
  private entry(turnId: string): TurnEntry {
    let e = this.turns.get(turnId);
    if (!e) { e = { claims: [], insight: null }; this.turns.set(turnId, e); }
    return e;
  }

  // -- reading --------------------------------------------------------------------------------
  turnOf = (id: string | null | undefined) => (id ? this.turns.get(id)?.turn : undefined);
  /** Turns in the order they were said. */
  orderedTurns(): (TurnEntry & { turn: Turn })[] {
    return [...this.turns.values()].filter((e): e is TurnEntry & { turn: Turn } => !!e.turn)
      .sort((a, b) => a.turn.t_start - b.turn.t_start);
  }

  // -- writing --------------------------------------------------------------------------------
  reset() {
    for (const t of this.timers.values()) clearTimeout(t);
    this.timers.clear();
    for (const m of [this.speakers, this.turns, this.claims, this.checks, this.reviews, this.points, this.topics, this.divisions,
      this.qas, this.commitments, this.chapters, this.interjections, this.handoffs, this.seenAt, this.took, this.revs, this.fresh]) m.clear();
    this.holder = null; this.coverage = []; this.status = null; this.caption = emptyCaption();
    this.briefing = null; this.hansard = null; this.business = ""; this.now = { text: "", kind: "", turn: -1 }; this.voting = false;
    this.changed();
  }

  hydrate(st: LiveState) {
    this.hydrating = true;
    if (st.briefing) this.briefing = st.briefing;
    if (st.hansard) this.hansard = st.hansard;
    st.speakers.forEach((s) => this.speakers.set(s.id, s));
    st.turns.forEach((t) => { this.entry(t.id).turn = t; this.bump(t.id); });
    st.claims.forEach((c) => this.addClaim(c));
    st.checks.forEach((k) => { this.checks.set(k.claim_id, k); if (k.review) this.reviews.set(k.claim_id, k.review); });
    this.editorMode = !!(st as { editor_mode?: boolean }).editor_mode;
    Object.values(st.points || {}).forEach((pts) => Object.entries(pts).forEach(([cid, p]) => this.points.set(cid, p)));
    (st.topics || []).forEach((t) => this.topics.set(t.id, t));
    [...st.insights].sort((a, b) => turnIndex(a.turn_id) - turnIndex(b.turn_id)).forEach((i) => this.applyInsight(i));
    st.floor.forEach((f) => this.applyFloor(f));
    st.divisions.forEach((d) => this.divisions.set(d.id, { ...(this.divisions.get(d.id) || {}), ...d }));
    (st.qas || []).forEach((q) => this.qas.set(q.id, q));
    (st.commitments || []).forEach((c) => this.commitments.set(c.id, c));
    (st.chapters_live || []).forEach((c) => this.chapters.set(c.id, c));
    (st.interjections || []).forEach((j) => this.interjections.set(j.id, j));
    this.coverage = st.coverage || [];
    if (st.status) this.status = { ...st.status, coverage: this.coverage };
    this.hydrating = false;
    this.changed();
  }

  apply(ev: LiveEvent) {
    switch (ev.type) {
      case "session.reset": this.reset(); break;
      case "caption": this.applyCaption(ev as Caption); break;
      case "status": {
        const st = ev as Status;
        this.status = st;
        if (st.coverage) this.coverage = st.coverage;
        break;
      }
      case "floor": this.applyFloor(ev as FloorEntry); break;
      case "speaker": {
        const s = ev as Speaker;
        this.speakers.set(s.id, { ...(this.speakers.get(s.id) || {}), ...s });
        for (const [id, e] of this.turns) if (e.turn?.speaker_key === s.id) this.bump(id);
        break;
      }
      case "turn": {
        const t = ev as Turn;
        if (!this.turns.get(t.id)?.turn && !this.handoffs.has(t.id)) this.fresh.add(t.id);
        this.entry(t.id).turn = t;
        this.bump(t.id);
        this.dropHandoff(t.id);
        if (this.caption.key === t.speaker_key) this.caption.all = [];
        // their speech is over: the card takes over from the live one
        if (t.id === this.caption.turn && t.closed_by !== "passage") this.handOff();
        break;
      }
      case "turn.update": {
        const u = ev as Omit<Partial<Turn>, "type"> & { type: "turn.update"; id: string };
        const e = this.turns.get(u.id);
        if (!e?.turn) return;
        const { type: _type, ...fields } = u;
        e.turn = { ...e.turn, ...fields };
        this.bump(u.id);
        break;
      }
      case "hansard": this.hansard = ev as HansardRecord; break;
      case "claim": {
        const c = ev as Claim;
        this.addClaim(c);
        if (!this.hydrating) this.seenAt.set(c.id, Date.now());
        break;
      }
      case "claim.retract": {
        const c = this.claims.get(ev.id);
        this.claims.delete(ev.id);
        const e = c && this.turns.get(c.turn_id);
        if (e) { e.claims = e.claims.filter((x) => x !== ev.id); this.bump(c.turn_id); }
        break;
      }
      case "check": {
        const k = ev as Check;
        const before = this.checks.get(k.claim_id);
        this.checks.set(k.claim_id, k);
        const c = this.claims.get(k.claim_id);
        if (c) {
          if (pending(before) && !pending(k) && this.seenAt.has(c.id)) {
            this.took.set(c.id, Math.round((Date.now() - (this.seenAt.get(c.id) as number)) / 1000));
          }
          this.bump(c.turn_id);
        }
        break;
      }
      case "check.review": {
        const r = ev as unknown as Review & { claim_id: string };
        this.reviews.set(r.claim_id, r);
        const c = this.claims.get(r.claim_id);
        if (c) this.bump(c.turn_id);
        break;
      }
      case "briefing": this.briefing = ev as Briefing; break;
      case "points": {
        const p = ev as { turn_id: string; points: Record<string, Point> };
        for (const [cid, x] of Object.entries(p.points || {})) this.points.set(cid, x);
        this.bump(p.turn_id);
        break;
      }
      case "topic": {
        const t = ev as Topic;
        this.topics.set(t.id, { ...(this.topics.get(t.id) || {}), ...t });
        break;
      }
      case "insight": this.applyInsight(ev as Insight); break;
      case "division": this.applyDivision(ev as Division); break;
      case "qa": this.qas.set((ev as Qa).id, ev as Qa); break;
      case "commitment": this.commitments.set((ev as Commitment).id, ev as Commitment); break;
      case "chapter": this.chapters.set((ev as LiveChapter).id, ev as LiveChapter); break;
      case "interjection": this.interjections.set((ev as Interjection).id, ev as Interjection); break;
      case "qa.retract": this.qas.delete(ev.id); break;
      case "commitment.retract": this.commitments.delete(ev.id); break;
      case "chapter.retract": this.chapters.delete(ev.id); break;
      case "interjection.retract": this.interjections.delete(ev.id); break;
      default: return;
    }
    this.changed();
    this.eventListeners.forEach((fn) => fn(ev));
  }

  private addClaim(c: Claim) {
    this.claims.set(c.id, c);
    const e = this.entry(c.turn_id);
    if (!e.claims.includes(c.id)) e.claims.push(c.id);
    this.bump(c.turn_id);
  }

  private applyInsight(i: Insight) {
    const e = this.entry(i.turn_id);
    e.insight = { ...(e.insight || {}), ...i };
    this.bump(i.turn_id);
    if (i.now && !this.voting && turnIndex(i.turn_id) >= this.now.turn) {
      this.now = { text: i.now, kind: "", turn: turnIndex(i.turn_id) };
    }
  }

  private applyFloor(ev: FloorEntry) {
    if (ev.kind === "item" || ev.kind === "business") {
      this.business = (ev.label || "").replace(/^Debate - /, "");
      return;
    }
    if (ev.kind === "member" || ev.kind === "chair") {
      this.holder = { key: keyOf(ev.name), name: ev.name || "", kind: ev.kind, role: ev.role, party: ev.party,
        constituency: ev.constituency, t: ev.t };
    }
  }

  private applyDivision(d: Division) {
    this.divisions.set(d.id, { ...(this.divisions.get(d.id) || {}), ...d });
    if (d.status === "voting") {
      this.voting = true;
      this.now = { ...this.now, text: "The House is dividing: MPs are walking through the voting lobbies. The result follows when the tellers report.", kind: "division" };
    } else {
      this.voting = false;
      const verdict = (d.ayes || 0) > (d.noes || 0) ? "Approved" : "Rejected";
      this.now = { ...this.now, text: `Result: ${d.title || "the division"}. Ayes ${d.ayes}, Noes ${d.noes}. ${verdict}.`, kind: "result" };
    }
  }

  /** Who the speaker in the side panel is, when replaying (from the official log's chapters). */
  setHolder(h: Holder) {
    if (this.holder?.key === h.key) return;
    this.holder = h;
    this.changed();
  }

  // -- the live caption and the "speaking now" card ------------------------------------------
  private captionTimer: ReturnType<typeof setTimeout> | null = null;

  private applyCaption(ev: Caption) {
    if (this.caption.key !== ev.speaker_key) {
      if (this.caption.key) this.handOff();   // the previous speaker's card stays on the floor while their speech is analysed
      this.caption = { ...emptyCaption(), key: ev.speaker_key, started: ev.t };
    }
    this.liveHidden = false;
    const cur = this.caption;
    if (ev.turn_id) { cur.turn = ev.turn_id; this.dropHandoff(ev.turn_id); }   // their turn is still open
    cur.name = ev.speaker; cur.side = ev.side; cur.t = ev.t; cur.at = Date.now();
    const words = ev.text.trim().split(/\s+/).filter(Boolean);
    cur.words = [...cur.words, ...words].slice(-40);
    cur.all = [...cur.all, ...words];
    this.caption = { ...cur };
    if (this.captionTimer) clearTimeout(this.captionTimer);
    this.captionTimer = setTimeout(() => { this.handOff(); this.changed(); }, 7000);
  }

  /** The live card is shown while captions keep coming for a speaker other than the chair. */
  get speaking(): boolean {
    const c = this.caption;
    return !!c.key && c.side !== "chair" && !this.liveHidden;
  }
  private liveHidden = false;

  /**
   * When the speaker hands over, falls silent or the audio stops, their live card does not vanish: it
   * stays on the floor, "working out what they said", until the server closes their turn and the real
   * card takes its place. Only for a turn the server has opened, so a two-word slip leaves no ghost.
   */
  handOff() {
    if (this.captionTimer) { clearTimeout(this.captionTimer); this.captionTimer = null; }
    const c = this.caption, id = c.turn;
    if (this.speaking && id && !this.turns.get(id)?.turn && !this.handoffs.has(id)) {
      this.handoffs.set(id, { id, key: c.key as string, name: c.name, side: c.side || "", started: c.started });
      this.timers.set(id, setTimeout(() => { this.dropHandoff(id); this.changed(); }, HANDOFF_GIVE_UP_MS));
    }
    this.liveHidden = true;
  }
  dropHandoff(id: string) {
    const t = this.timers.get(id);
    if (t) clearTimeout(t);
    this.timers.delete(id);
    this.handoffs.delete(id);
  }
}

// -- shared rules -----------------------------------------------------------------------------
export function pending(k: Check | undefined | null): boolean {
  if (!k) return true;
  if (k.final === false) return true;
  if (k.final === true) return false;
  return /^Checking sources\.?$/.test(k.summary || "") || /in progress/i.test(k.summary || "");
}

export const store = new LiveStore();

/** Re-render when the store changes (at most once a frame). Returns the store for reading. */
export function useLive(): LiveStore {
  useSyncExternalStore(store.subscribe, store.getVersion);
  return store;
}
