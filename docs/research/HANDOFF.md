# Handoff: state of `product/v2-research`

Plan and priorities: [PLAN-PRODUCTO.md](PLAN-PRODUCTO.md) (features A–I, build order in §6). Market study: [competitors.md](competitors.md), [open-source.md](open-source.md).

## Running it
- Node 22.12+ (one is installed at `~/.local/node-v26.13.1-darwin-arm64/bin`, not on PATH).
- `cd ui && npm install && npm run build`, then `uv run --no-sync python -m despatch.live` (port 8080, or `DESPATCH_PORT`). The server serves `ui/dist`.
- UI with hot reload: keep the server running and `cd ui && DESPATCH_PORT=<port> npm run dev`.
- `MISTRAL_API_KEY` and `EXA_API_KEY` in `.env`.

## Tests
- UI: `cd ui && npx tsc -b && npm test` (35 tests).
- Python: `python -m despatch.live.selftest`, `despatch.hub.selftest`, `despatch.analysis.selftest`, `despatch.graph.selftest`, and `python -m unittest src/despatch/factcheck/test_worker.py src/despatch/factcheck/test_verify.py src/despatch/live/test_briefing.py`.
- Speaker identity, offline and free: `python -m despatch.eval.bench` (dev 99.4 %, held-out 81.8 % of words to the right person; Westminster Hall has no speaker log).
- Q→A and commitments against hand labels (calls Mistral): `python -m despatch.analysis.evaluate --split heldout`.
- Browser end to end: a real Chrome via Playwright with a fake microphone/camera works (`--use-fake-device-for-media-stream --use-file-for-fake-audio-capture=<wav>`); the T3 preview browser throttles video and blocks the microphone.

## Done (roughly phase 0–1)
Server-side capture and following parliamentlive.tv without downloading; speaker identity fusion with confidence (B1, B3); CLARITY Q→A, commitments, chapters, interjections (D1, D4, D5, D7); scoreboard (D2); rhythm strip (D3); clickable, citable transcript (C2–C4); verdict detail with confidence, quote-found, corrections and "How Marx decides" (E5–E7, E9); second checker + judge (E4, **off by default**, `DESPATCH_DUAL_CHECK=1`: it did not beat a single checker, 57 % vs 57 % on 21 unreviewed labels); shareable briefing with PDF/Word and automatic briefing at the end of a sitting (H1, F7); this week's sittings (I2); watch-list alerts (F1); React + TypeScript dashboard in `ui/`.

## Phase 2: Hansard pass, check-worthiness, official sources, verdict set (B4/C1, D8, E1–E3, item 4, E8 backend)

**B4/C1 Hansard correction pass** (`live/hansard_pass.py`). Once Hansard is out it lines our turns up with the official contributions (5-word anchors as in `eval/attribution.py`, then a monotone chain) and publishes `turn.update` (official text, link, word differences, official speaker when ours was wrong or unconfirmed, `previous_speaker`), re-published claims/Q→A/commitments/insights whose speaker came from a changed turn, and one `hansard` event: "Official Hansard text · N differences" in the transcript (`ui/src/components/OfficialText.tsx`). It regenerates the briefing when a speaker changed. Command: `python -m despatch.live.hansard_pass --session <id> [--server …] [--dry-run]`, or `--hub <log copy>` read-only. The server runs a poller for sittings of the last 3 days (`DESPATCH_HANSARD_POLL` seconds, default 1800; `0` turns it off). Measured read-only on 17 logged sittings (280 turns, 30,636 words; `python -m despatch.eval.hansard_correction --hub … --fixtures`):
- 251/280 turns aligned, 2,970 word differences; 32 speakers changed (12 wrong names fixed, 20 unnamed turns named), 4,119 words re-attributed, 34 claims and 5 Q→A pairs re-derived.
- Words attributed to the right person: 76.7 % → 88.5 %; wrong 9.4 % → 8.5 %; unnamed 14.0 % → 3.0 % (word-weighted).
- On the 9 replayed fixtures (22,159 words): right 90.7 % → 98.8 %, but wrong rises 0.7 % → 1.1 %, all in Westminster Hall (no speaker log: 1,887 unnamed words become 93 % right, 7 % wrong).
- Known gap: when one of our turns spans two Hansard contributions (65 turns), the pass names the majority speaker and attaches `official_boundaries`, but does not split the turn.

**D8 check-worthiness** (`factcheck/priority.py`). The score mixes the analyst's priority, claim type (figure > comparison > record > causal > prediction > promise), potential harm (health, safety, benefits, migration, elections), reach (minister, leader) and specific figures, with readable `priority_reasons` in the `check` event. Under load `PriorityGate` gives the next free slot to the highest score; with free slots nothing waits. `python -m despatch.factcheck.eval_set.run --priority` (free):
- Hand labels (3 sittings, 44 claims, 5 false/misleading): the negatives' mean position in the queue 0.63 → 0.28 (0 = first), average precision 0.18 → 0.40; in a burst with 2 slots and 60 s per check, a negative waits 240 s → 96 s.
- Checker verdicts as stand-in labels on 5 logged sittings (93 claims, 9 negatives): 0.60 → 0.54, but negatives in the first quarter fall 33 % → 22 %. The ordering helps on human labels and barely moves on the checker's own; the sample is small.

**E1 fact sheets** (`factcheck/factsheet.py`). For a sitting it reads What's On (or the title), caches about 30 periods of the core ONS series and any named in the business, plus written statements/answers and GOV.UK statistics per business item, in `_local/factsheets/<session>.json` (rebuilt after `DESPATCH_FACTSHEET_TTL_S`, 6 h). The 18 Nov PMQs sheet: 7 topics, 8 series, 16 documents, built in 8.2 s; a matching claim is answered from the cache with no network call. The worker adds this evidence within `DESPATCH_OFFICIAL_BUDGET_S` (6 s); `DESPATCH_OFFICIAL=0` turns it off.

**E2 official sources** (`factcheck/official.py`): ONS time series (CPI, CPIH, unemployment, employment, inactivity, pay, GDP, debt, borrowing), Eurostat HICP-ES and INE CPI with their current codes, Hansard search, written answers and statements, Bills, legislation.gov.uk, GOV.UK statistics. `python -m despatch.factcheck.official --health` checks every series is alive and recent and flags renumbered ones; today all 17 current series and sources are OK and the two legacy Eurostat/INE CPI codes are flagged stale (last period 2025-12), as the plan predicted.

**E3 already checked?** (`factcheck/debunked.py`). Google Fact Check Tools (ClaimReview) runs when `GOOGLE_FACTCHECK_API_KEY` is set; there is no key here, so it is tested on recorded responses. Full Fact comes through Exa (it has no search API), matched on its "What was claimed / Our verdict" boxes. The verdict detail shows "Already corrected on <date>" only when the earlier verdict is negative and the overlap is strong (3 content words, or a figure and 2). On the 50 labelled claims: 16 find an earlier Full Fact check, 0 wrong "corrected" badges (one before the strict rule: a check of "Labour did not triple fees" on a true claim that the Coalition trebled them), and none of the 5 negatives had been checked before. About $0.50 of Exa searches.

**Verdict evaluation set** (`factcheck/eval_set/`): 50 claims (21 from the 2019 meaningful vote, 29 from logged 2016/2026 sittings), each labelled by reading the listed sources, 12 flagged uncertain; labels: 25 supported, 20 context, 4 misleading, 1 contradicted. Few negatives: the logged sittings contain few false claims, so recall on false claims rests on 5 items. Build: `python -m despatch.factcheck.eval_set.build --hubs …`; run: `python -m despatch.factcheck.eval_set.run --config base|official|dual`.

Accuracy on the set (`_local/eval-verdicts/<config>.json`; each run uses the official retriever without web search, as `offline_verify_2019` does; one claim = 2 points):

| config | all (n=50) | certain labels (n=38) | 2019 (n=21) | logged (n=29) | false/misleading caught | false alarms | unverified | cost | median s/claim |
|---|---|---|---|---|---|---|---|---|---|
| base (`DESPATCH_OFFICIAL=0`) | 50 % | 63.2 % | 76.2 % | 31.0 % | 0 / 5 | 2 | 21 | $0.30 | 40 |
| + E1/E2 official sources | 48 % | 60.5 % | 66.7 % | 34.5 % | 0 / 5 | 0 | 22 | $0.34 | 46 |
| + `DESPATCH_DUAL_CHECK=1` | 54 % | 65.8 % | 85.7 % | 31.0 % | 0 / 5 | 0 | 19 | $0.52 | 71 |

- The differences are within noise: paired, base and official disagree on 7 claims (4 vs 3), base and dual on 8 (3 vs 5). In the dual run, checker A alone scored 50 %, the panel 54 %. Dual still costs 1.7× and adds ~25 s per claim, so keep it off.
- Official sources made it into the evidence for 9 of 50 claims. They removed both false alarms (true or opinion claims called false or misleading) and helped "supported" (40 % → 48 %), but cost two 2019 Brexit claims, where ONS series are noise.
- The real failure is "unverified": 19–22 of 50, including all 5 false or misleading claims. None of the configurations catches a single one. These claims are wrong for reasons the sources show only indirectly: what a document does not guarantee (the withdrawal agreement's co-operation ends in 2020), the condition attached to a 2010 manifesto pledge, how EU law is made, which ONS data vintage counts, and announcing as new something published a year earlier. Four of the five are labelled uncertain, so recall on false claims rests on one certain item. The next work is a set with more and clearer negatives, and evidence for "what the source leaves out", not more checkers.
- Total API cost of item 4: $1.17 Mistral (three runs, 50 claims each, list prices in `run.py`), plus about $0.50 in Exa for E3.

**E8 editor mode (backend)** (`live/editor.py`). `POST /live/review` publishes `check.review` (confirm or override, note, reviewer, the verdict seen). With `DESPATCH_EDITOR_MODE=1` only reviewed verdicts go into the briefing; a review lapses if the checker later publishes a different verdict. `python -m despatch.live.editor --export --session …` appends reviewed verdicts to `_local/eval-verdicts/editor.jsonl` in the evaluation-set shape. The dashboard box, alerts rule and tests are on `product/v2-research` (lead).

**Needs from other areas**: the Postgres event log must carry `turn.update` fields (`official_text`, `differences`, `speaker_source`, `official_boundaries`), `hansard` and `check.review` events; search/memory (G) should prefer the official text once present; alerts (F2–F6) should read `priority` to rank, and suppress a "false" alert when an earlier fact-check already corrected the claim.

## Known issues / next
- Voxtral Realtime sends no word timestamps: words are dated by audio sent, so replays are capped at 1×.
- Imports made before `ec20e86` may be time-shifted (yt-dlp sections used another clock); re-import them.
- Phase 2 next: Postgres event log (A4), durable workflows (A5), search and memory across sittings (G1–G5), consistency with a speaker's record (D6), alerts on analysis findings and channels (F2–F6), MCP server/API (H5–H6), Hansard correction pass (B4, done: see above).
- Licence (PRU) and biometrics DPIA (voice library B2, faces B6) are decisions for the team, not code.
