// The recording and the live link to the server.
//
// Parts of the sitting already analysed replay instantly: the page only streams audio (over /live/audio)
// for the parts not covered yet, and stops when playback reaches a covered part. When the server itself
// is listening (server ingest, or a sitting followed from parliamentlive.tv) the page only watches.
import { useSyncExternalStore } from "react";
import type { LogChapter } from "../types";
import { config, keyOf } from "./format";
import { store } from "./store";

export type Mode = "idle" | "connecting" | "live" | "replay";
export interface PlayerView { mode: Mode; word: string; note: string; playing: boolean; t: number; duration: number; bigPlay: string | null }

const params = new URLSearchParams(location.search);

class Player {
  video: HTMLVideoElement | null = null;
  chapters: LogChapter[] = [];
  observer = params.has("watch");      // also set when the server itself is listening
  wantLive = false;
  capturing = false;
  connecting = false;
  private ctx: AudioContext | null = null;
  ws: WebSocket | null = null;
  private nextCovered: number | null = null;
  private failedAt = 0;
  /** what React shows */
  view: PlayerView = { mode: "idle", word: "Ready", note: "", playing: false, t: 0, duration: 0, bigPlay: "Start live analysis" };
  private listeners = new Set<() => void>();
  private ticker: ReturnType<typeof setInterval> | null = null;
  /** hooks for features that stream audio another way (the microphone debate) */
  onPausedCapture: (() => void) | null = null;

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  getView = () => this.view;
  private set(patch: Partial<PlayerView>) {
    const next = { ...this.view, ...patch };
    if (Object.keys(patch).every((k) => (this.view as unknown as Record<string, unknown>)[k] === (next as unknown as Record<string, unknown>)[k])) return;
    this.view = next;
    this.listeners.forEach((fn) => fn());
  }
  note(text: string) { this.set({ note: text }); }
  /** The microphone debate has no video: it reports its own elapsed time for the clock. */
  setTime(t: number) { this.set({ t }); }

  // -- the <video> element --------------------------------------------------------------------
  attach(video: HTMLVideoElement | null) {
    if (this.video === video) return;
    this.video = video;
    if (!video) return;
    const draw = () => this.drawPlayhead();
    video.addEventListener("timeupdate", () => { draw(); this.tick(); this.syncHolder(); });
    video.addEventListener("loadedmetadata", draw);
    video.addEventListener("durationchange", draw);
    video.addEventListener("play", () => { draw(); this.tick(); });
    video.addEventListener("pause", () => { draw(); if (this.capturing) this.stop(); this.updateMode(); });
    video.addEventListener("seeking", () => { if (this.capturing) this.stop(); });
    video.addEventListener("ended", () => { this.stop(); this.updateMode(); });
    video.addEventListener("ratechange", () => { if (this.capturing && video.playbackRate !== 1) video.playbackRate = 1; });
    if (!this.ticker) this.ticker = setInterval(() => this.tick(), 700);
  }
  duration() { const d = this.video?.duration; return d && Number.isFinite(d) ? d : 0; }
  time() { return this.video?.currentTime || 0; }
  private drawPlayhead() {
    const v = this.video;
    if (!v) return;
    this.set({ t: v.currentTime || 0, duration: this.duration(), playing: !v.paused });
  }
  seekTo(t: number) {
    const v = this.video;
    if (!v) return;
    const d = this.duration();
    v.currentTime = Math.max(0, d ? Math.min(t, d - 0.5) : t);
    this.drawPlayhead();
  }

  // -- chapters of the official log: who holds the floor at a moment ---------------------------
  chapterAt(t: number): LogChapter | null {
    let found: LogChapter | null = null;
    for (const c of this.chapters) { if (c.t > t) break; if (c.kind === "member" || c.kind === "chair" || c.kind === "procedure") found = c; }
    return found;
  }
  nextSpeaker() {
    const t = this.time(), here = this.chapterAt(t + 1);
    const next = this.chapters.find((c) => c.kind === "member" && c.t > t + 3 && c.t < this.duration() - 5 && (!here || c.name !== here.name));
    if (next) this.seekTo(Math.max(0, next.t - 4));   // a few seconds early: the Speaker's call
  }
  /** While replaying, the side panel follows the official log. */
  private syncHolder() {
    if (this.capturing || !this.wantLive || !this.video) return;
    const c = this.chapterAt(this.video.currentTime);
    if (!c || (c.kind !== "member" && c.kind !== "chair")) return;
    store.setHolder({ key: keyOf(c.name), name: c.name, kind: c.kind, role: c.role, party: c.party, constituency: null, t: c.t });
  }

  // -- live or replay -------------------------------------------------------------------------
  inCoverage(t: number) { return (store.coverage || []).some(([a, b]) => a <= t + 0.5 && t < b - 1.5); }

  async togglePlay() {
    const v = this.video;
    if (!v) return;
    if (!this.wantLive) {
      this.wantLive = true;
      if (!this.observer) {
        try { await this.ensureAudio(); } catch { this.note("Live analysis needs Chrome on this computer (localhost)."); }
      }
    }
    if (v.paused) { try { await v.play(); } catch { /* the stream start plays it */ } }
    else v.pause();
    this.updateMode();
  }

  tick() {
    const v = this.video;
    if (!v || this.observer || !this.wantLive || v.paused || v.seeking) { this.updateMode(); return; }
    const t = v.currentTime;
    if (this.capturing) {
      if (this.nextCovered != null && t >= this.nextCovered - 0.3) this.stop();   // reached a part already analysed
    } else if (!this.connecting && !this.inCoverage(t) && this.ctx && Date.now() - this.failedAt > 5000) {
      this.connect();
    }
    this.updateMode();
  }

  updateMode() {
    const v = this.video;
    if (config()?.mic) {
      if (this.connecting) this.set({ mode: "connecting", word: "Connecting" });
      else if (this.capturing) this.set({ mode: "live", word: "Live from the microphone" });
      else this.set({ mode: "idle", word: store.turns.size ? "Paused" : "Ready" });
      return;
    }
    const paused = !v || v.paused;
    if (this.connecting) this.set({ mode: "connecting", word: "Connecting" });
    else if (this.capturing) this.set({ mode: "live", word: "Live analysis" });
    else if (!paused && this.wantLive) this.set({ mode: "replay", word: this.observer ? "Watching" : "Replaying analysed part" });
    else this.set({ mode: "idle", word: this.observer ? "Watching" : (v?.currentTime || 0) > 0 && this.wantLive ? "Paused" : "Ready" });
    this.set({ bigPlay: this.wantLive || this.observer ? null : this.inCoverage(v?.currentTime || 0) ? "Play" : "Start live analysis" });
  }
  /** Reconnecting after the event stream dropped. */
  streamLost() { if (!this.capturing) this.set({ mode: "idle", word: "Reconnecting" }); }

  /** The server is listening to this sitting: stop sending audio and follow it. */
  watchServer(why?: string) {
    if (this.observer) return;
    this.observer = true;
    if (this.ws) { const sock = this.ws; this.ws = null; this.capturing = false; this.connecting = false; try { sock.close(); } catch { /* closed */ } }
    if (this.video) this.video.muted = true;
    this.wantLive = true;
    this.note(why || "The server is listening to this sitting. This screen follows it live.");
    this.updateMode();
  }

  private async ensureAudio() {
    if (this.ctx) { await this.ctx.resume(); return; }
    const v = this.video as HTMLVideoElement;
    const ctx = new AudioContext({ sampleRate: 16000 });
    this.ctx = ctx;
    const source = ctx.createMediaElementSource(v);
    source.connect(ctx.destination);
    await ctx.audioWorklet.addModule("/pcm.js");
    const worklet = new AudioWorkletNode(ctx, "pcm", { channelCount: 1, channelCountMode: "explicit" });
    source.connect(worklet);
    worklet.connect(ctx.destination);
    worklet.port.onmessage = (e) => {
      if (this.capturing && this.ws?.readyState === 1 && !v.paused && !v.seeking) this.ws.send(e.data);
    };
    await ctx.resume();
  }

  private connect() {
    const v = this.video;
    if (!v || this.connecting || this.capturing || this.observer) return;
    this.connecting = true;
    v.pause();
    this.updateMode();
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    this.ws = sock;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: config()?.id, offset: v.currentTime }));
    sock.onmessage = async (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready" && this.ws === sock) {
        this.connecting = false; this.capturing = true;
        const start = v.currentTime;
        const ahead = (store.coverage || []).map(([a]) => a).filter((a) => a > start + 1);
        this.nextCovered = ahead.length ? Math.min(...ahead) : null;
        this.note("");
        try { await v.play(); } catch { this.stop(); }
        this.updateMode();
      } else if (msg.type === "server-ingest") this.watchServer(msg.message);
      else if (msg.type === "error") this.note(msg.message);
    };
    sock.onclose = () => { if (this.ws === sock) { this.ws = null; this.capturing = false; this.connecting = false; this.updateMode(); } };
    sock.onerror = () => {
      if (this.ws === sock) {
        this.connecting = false; this.failedAt = Date.now();
        this.note("Can't reach the live server. Is `python -m despatch.live` running?");
        this.updateMode();
      }
    };
  }

  stop() {
    store.handOff();
    store.changed();
    if (!this.ws) return;
    this.capturing = false; this.connecting = false;
    const sock = this.ws;
    this.ws = null;
    if (sock.readyState === 1) sock.send(this.video?.ended ? "ended" : "finish");
    else sock.close();
    this.updateMode();
  }
}

export const player = new Player();
export const urlParams = params;

export function usePlayer(): PlayerView {
  return useSyncExternalStore(player.subscribe, player.getView);
}
