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

## Public API v1 and MCP server (H5, H6)
Reference with examples and client configs: [docs/api.md](../api.md).
- **Where the code is.**
  - `src/despatch/api/`: the router, keys, webhooks, exports, and `derive.py` (the dashboard's counting rules, ported).
  - `src/despatch/mcp/`: the MCP server and its backends.
  - `src/despatch/common/`: signing and URL safety.
  - `server.py` changes by one call, `install_public_api(...)`. It mounts `/api/v1`, the webhook dispatcher and `/mcp`.
- **How it reads events.** Only through the hub store's public API: `session_events`, `since`, `seq` and `subscribe`. A Postgres-backed hub that keeps those methods needs no change here.
- **Same numbers as the dashboard.** `derive.py` is a line-by-line port of `ui/src/lib/derive.ts`.
  - `test_derive.py` (Python) and `derive.parity.test.ts` (TypeScript) both check against one golden file, `fixtures/api/derive_expected.json`.
  - They run on a real PMQs log and on an edge-case log.
  - Change a rule in both languages, then rerun with `UPDATE_GOLDEN=1`.
- **Keys.**
  - `python -m despatch.api keys create --name X --scopes read,webhooks`. Only the SHA-256 of a key is stored, in `_local/api/api.sqlite3`.
  - Each key has a rate limit.
  - `DESPATCH_API_OPEN=1` lets keyless requests from localhost in, for development only.
- **MCP.**
  - `python -m despatch.mcp` runs over stdio. It talks to `MARX_API_URL` with `MARX_API_KEY`, or reads `--events file.jsonl` offline.
  - `/mcp` is streamable HTTP (stateless, JSON) behind the same keys.
  - `search` and `alerts_create` call `/live/search` and `/live/alerts` over HTTP. They report "not available" until those endpoints exist. The paths are in `mcp/backend.py`, marked `TODO(lead)`.
- **Webhooks.**
  - They carry raw hub events and are signed with `despatch.common.signing`. Alert webhooks should share that module.
  - Retries are held in memory, so a receiver that misses deliveries during a restart catches up through `/api/v1/events?since=`.
- **Not protected.** `/hub/*` and `/live/*` still have no authentication. Before going public, put them behind the same `Auth`, or keep them on a private network.

## Known issues / next
- Voxtral Realtime sends no word timestamps: words are dated by audio sent, so replays are capped at 1×.
- Imports made before `ec20e86` may be time-shifted (yt-dlp sections used another clock); re-import them.
- Phase 2 next: Postgres event log (A4), durable workflows (A5), search and memory across sittings (G1–G5), consistency with a speaker's record (D6), alerts on analysis findings and channels (F2–F6), Hansard correction pass (B4). MCP server/API (H5–H6) are in, see above. A hand-labelled verdict set is needed before tuning the fact-checker further.
- Licence (PRU) and biometrics DPIA (voice library B2, faces B6) are decisions for the team, not code.
