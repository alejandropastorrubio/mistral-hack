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

## Known issues / next
- Voxtral Realtime sends no word timestamps: words are dated by audio sent, so replays are capped at 1×.
- Imports made before `ec20e86` may be time-shifted (yt-dlp sections used another clock); re-import them.
- Phase 2 next: Postgres event log (A4), durable workflows (A5), search and memory across sittings (G1–G5), consistency with a speaker's record (D6), alerts on analysis findings and channels (F2–F6), MCP server/API (H5–H6), Hansard correction pass (B4). A hand-labelled verdict set is needed before tuning the fact-checker further.
- Licence (PRU) and biometrics DPIA (voice library B2, faces B6) are decisions for the team, not code.
