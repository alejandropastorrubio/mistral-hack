import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LiveState } from "../types";
import { listen, WATCHDOG } from "./api";

// A9: the stream degrades to polling /live/state, with a watchdog, and comes back.
class FakeSource {
  static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
  static all: FakeSource[] = [];
  readyState = FakeSource.CONNECTING;
  onmessage: ((m: { data: string; lastEventId: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onopen: (() => void) | null = null;
  url: string;
  constructor(url: string) { this.url = url; FakeSource.all.push(this); }
  open() { this.readyState = FakeSource.OPEN; this.onopen?.(); }
  drop() { this.readyState = FakeSource.CONNECTING; this.onerror?.(); }
  send(id: string, ev: object) { this.onmessage?.({ data: JSON.stringify(ev), lastEventId: id }); }
  close() { this.readyState = FakeSource.CLOSED; }
}

describe("listen", () => {
  const state = { turns: [] } as unknown as LiveState;
  let fetches: string[];
  beforeEach(() => {
    vi.useFakeTimers();
    FakeSource.all = [];
    fetches = [];
    vi.stubGlobal("EventSource", FakeSource);
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { fetches.push(url); return new Response(JSON.stringify(state)); }));
  });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("polls the state while the stream is down and stops when it is back", async () => {
    const events: unknown[] = [], polls: unknown[] = [], modes: string[] = [];
    const close = listen("s1", { event: (e) => events.push(e), poll: (st) => polls.push(st), mode: (m) => modes.push(m) });
    const es = FakeSource.all[0];
    es.open();
    es.send("7", { type: "turn", id: "t_1" });
    expect(events).toHaveLength(1);
    es.drop();
    await vi.advanceTimersByTimeAsync(WATCHDOG.downMs - 1000);
    expect(fetches).toHaveLength(0);                      // a short blip does not poll
    await vi.advanceTimersByTimeAsync(WATCHDOG.pollMs * 2 + 2000);
    expect(modes).toEqual(["polling"]);
    expect(fetches.length).toBeGreaterThanOrEqual(2);
    expect(fetches[0]).toBe("/live/state?session=s1");
    expect(polls[0]).toEqual(state);
    es.open();                                            // the browser reconnected (with Last-Event-ID)
    const before = fetches.length;
    await vi.advanceTimersByTimeAsync(WATCHDOG.pollMs * 3);
    expect(fetches.length).toBe(before);
    expect(modes).toEqual(["polling", "stream"]);
    close();
  });

  it("reopens a silent stream from the last event id, and a closed one by itself", async () => {
    const close = listen("s1", { event: () => {} });
    FakeSource.all[0].open();
    FakeSource.all[0].send("42", { type: "status" });
    await vi.advanceTimersByTimeAsync(WATCHDOG.silentMs + WATCHDOG.checkMs);
    expect(FakeSource.all).toHaveLength(2);
    expect(FakeSource.all[0].readyState).toBe(FakeSource.CLOSED);
    expect(FakeSource.all[1].url).toBe("/live/stream?session=s1&since=42");
    FakeSource.all[1].close();                            // e.g. the server answered 502 and the browser gave up
    await vi.advanceTimersByTimeAsync(WATCHDOG.checkMs);
    expect(FakeSource.all).toHaveLength(3);
    close();
    await vi.advanceTimersByTimeAsync(WATCHDOG.checkMs * 5);
    expect(FakeSource.all).toHaveLength(3);
  });
});
