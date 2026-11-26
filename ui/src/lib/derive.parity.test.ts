// The public API (Python, src/despatch/api/derive.py) must count exactly like this file's derive.ts.
// Both compute the same snapshot from the same hub events and compare it with one golden file;
// src/despatch/api/test_derive.py does the Python side. Change a rule here, change it there too.
import { describe, expect, it } from "vitest";
import golden from "../../../fixtures/api/derive_expected.json?raw";
import edge from "../../../fixtures/api/derive_edge.jsonl?raw";
import pmqs from "../../../fixtures/api/pmqs_2026-11-18.jsonl?raw";
import type { LiveEvent } from "../types";
import { answers, evasionWords, positions, scoreboard, speakerStats, verdictOf } from "./derive";
import { LiveStore } from "./store";

function load(jsonl: string): LiveStore {
  const s = new LiveStore();
  for (const line of jsonl.split("\n")) if (line.trim()) s.apply(JSON.parse(line) as LiveEvent);
  return s;
}

function snapshot(s: LiveStore) {
  const all = answers(s);
  return {
    verdicts: Object.fromEntries([...s.claims.values()].map((c) => [c.id, verdictOf(s, c)])),
    answers: all.map((x) => ({
      id: x.id, quality: x.quality, type: x.type, why: x.why ?? null, q: x.q ?? null, a: x.a ?? null,
      qt: x.qt?.id ?? null, at: x.at.id, asker: x.asker ?? null, answerer: x.answerer ?? null,
    })),
    scoreboard: scoreboard(s).map((r) => ({
      key: r.key, turn: r.turn.id, secs: r.secs, speeches: r.speeches, words: r.words, longest: r.longest,
      claims: r.claims, verdicts: r.verdicts, asked: r.asked, gave: r.gave, promises: r.promises,
      interrupts: r.interrupts, interrupted: r.interrupted, first: r.first,
    })),
    speakerStats: Object.fromEntries([...new Set([...s.turns.values()].filter((e) => e.turn).map((e) => e.turn!.speaker_key))]
      .map((k) => [k, speakerStats(s, k)])),
    positions: [...positions(s).entries()],
    evasion: Object.fromEntries([...new Set(all.map((x) => x.type).filter((t): t is string => !!t))].sort()
      .map((t) => [t, evasionWords(t)])),
  };
}

describe("Python API and dashboard count the same", () => {
  const expected = JSON.parse(golden);
  it("on a real sitting (PMQs, 18 November 2026)", () => {
    expect(snapshot(load(pmqs))).toEqual(expected.pmqs);
  });
  it("on the edge cases (retracts, pending checks, the chair, interjections, resets)", () => {
    expect(snapshot(load(edge))).toEqual(expected.edge);
  });
});
