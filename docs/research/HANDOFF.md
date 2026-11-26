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
Server-side capture and following parliamentlive.tv without downloading; speaker identity fusion with confidence (B1, B3); CLARITY Q→A, commitments, chapters, interjections (D1, D4, D5, D7); scoreboard (D2); rhythm strip (D3); clickable, citable transcript (C2–C4); verdict detail with confidence, quote-found, corrections and "How Marx decides" (E5–E7, E9); second checker + judge (E4, **off by default**, `DESPATCH_DUAL_CHECK=1`: it did not beat a single checker, 57 % vs 57 % on 21 unreviewed labels); shareable briefing with PDF/Word and automatic briefing at the end of a sitting (H1, F7); this week's sittings (I2); watch-list alerts (F1, now server-side: see below); React + TypeScript dashboard in `ui/`.

## Known issues / next
- Voxtral Realtime sends no word timestamps: words are dated by audio sent, so replays are capped at 1×.
- Imports made before `ec20e86` may be time-shifted (yt-dlp sections used another clock); re-import them.
- Phase 2 next: Postgres event log (A4), durable workflows (A5), search and memory across sittings (G1–G5), consistency with a speaker's record (D6), alerts on analysis findings and channels (F2–F6), MCP server/API (H5–H6), Hansard correction pass (B4). A hand-labelled verdict set is needed before tuning the fact-checker further.
- Licence (PRU) and biometrics DPIA (voice library B2, faces B6) are decisions for the team, not code.

## Alerts on the server (F1–F6, F8) — `src/despatch/alerts/`
- **One hook**: `AlertService.consume` subscribes to the hub (`hub.subscribe(None, None)`), not to `Runtime.publish`, because fact-check `check` events arrive from the worker through `POST /hub/events`. Its own store is SQLite at `_local/alerts/alerts.sqlite3` (rules, alerts, digests, deliveries); emails without SMTP go to `_local/alerts/outbox/`.
- **Rules** (`rules.py`): filters (words, organisations, people, topics) × triggers: `mention`, `speaks`, `dodge` (`clear_non_reply`, optionally ambivalent), `false_claim` (final contradicted or misleading), `commitment` (not soft), `contradiction` (accepts a future `consistency` event with `verdict`/`status` containing "contradict"), `call_list`, `urgent_question`. Filters narrow every trigger. Broad topics match the claim's structured topic, and they match text only when no words are given.
- **F3**: `POST /alerts/propose` (mistral-medium-latest, ~1 s; falls back to a rule-based reading) → editable draft; recipients in the sentence become an email channel. `POST /alerts/preview` replays over this server's log plus `DESPATCH_ALERTS_ARCHIVE` (comma-separated globs of other hub logs, read from copies). Over the 22 logged sittings (1,594 events), it takes 2 ms or less per rule.
- **F4**: `CallListWatcher` polls `GetShareVideo.stacks` plus `Event/Logs` of today's Commons events every 90 s (`DESPATCH_ALERTS_CALLLIST_EVERY`), only while a rule needs it. Pace is the median gap between numbered questions (3 min by default). Statements and debates use typical lengths. The adjournment starts at the moment of interruption (on 19 Nov it was estimated for 17:00 and began at 16:59:39). Upcoming events have no `GetShareVideo` until they start.
- **F5/F6**: there is one digest per (rule, sitting), edited in place (`/alerts/digest/{id}`, refreshes itself). Email goes out once on the first alert (urgency now) and once more in the same thread when the digest closes: the automatic briefing, 45 min of quiet (`DESPATCH_ALERTS_DIGEST_IDLE`), or by hand. Slack sends Block Kit with Highlight / Mute today / Clip link as signed links (`/alerts/act`), because incoming webhooks cannot receive clicks. Webhooks carry `X-Marx-Signature: t=…,v1=HMAC-SHA256("t.body")` and are retried 4 times (1, 4, 16 s) on network errors, 429 and 5xx. URLs must be https, with no credentials and no local, private or link-local addresses, also after DNS resolution. URLs and secrets are masked in the API and never logged. SMTP: `DESPATCH_SMTP_HOST/_PORT/_USER/_PASSWORD/_FROM/_TLS`. Links use `DESPATCH_PUBLIC_URL`.
- **F8**: the dashboard keeps one browser notification per sitting (`tag`), and "read the headlines aloud" uses `POST /alerts/speak` (Voxtral `voxtral-mini-tts-latest`, voice `gb_oliver_neutral`, about 1 s, cached), with `speechSynthesis` as a fallback.
- **Dashboard**: the Alerts tab is the rule editor (sentence → draft → preview → channels), and it shows the alerts in this sitting and the deliveries. The old `localStorage` watch list is offered for import.
- Tests: `python -m unittest src/despatch/alerts/test_alerts.py` (fixtures from real data: `fixtures/alerts_pmqs_2026-11-18.jsonl`, `fixtures/calllist_commons_2026-11-19.json`).
- Not done: Teams and WhatsApp; retracting an alert when its `qa`/`commitment` is retracted later; real Slack interactivity (that needs a Slack app, not an incoming webhook); per-user accounts (rules are shared by everyone using the server).
