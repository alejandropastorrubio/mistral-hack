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

## Done in phase 2 (merged on this branch; details in the sections below)
A4–A5, A9 event-log backends incl. optional Postgres, durable jobs, polling fallback · G1–G5, D6 search across sittings, ask with citations, MP profiles, "said this before" and verified contradictions, evasion rates · F1–F8 server-side alerts from a sentence with preview, call-list alerts, digests, email/Slack/webhooks, browser notifications · H5–H6 public API v1 with keys, CSV/XLSX, event webhooks, MCP server · B4/C1 Hansard correction pass · D8 check-worthiness queue · E1–E3 fact sheets, official sources with health tests, earlier fact-checks · E8 editor review (Confirm / Change verdict; `DESPATCH_EDITOR_MODE=1` keeps unreviewed verdicts out of briefings and alerts) · a hand-labelled verdict set (50 claims, `python -m despatch.factcheck.eval_set.run`).

## Known issues / next
- Voxtral Realtime sends no word timestamps: words are dated by audio sent, so replays are capped at 1×.
- Imports made before `ec20e86` may be time-shifted (yt-dlp sections used another clock); re-import them.
- Phase 2 next: Postgres event log (A4), durable workflows (A5), search and memory across sittings (G1–G5), consistency with a speaker's record (D6), alerts on analysis findings and channels (F2–F6), Hansard correction pass (B4). MCP server/API (H5–H6) are in, see above. A hand-labelled verdict set is needed before tuning the fact-checker further.
- Licence (PRU) and biometrics DPIA (voice library B2, faces B6) are decisions for the team, not code.

## A4–A5, A9: event log in Postgres, durable work, stream fallback
- **The store**: `src/despatch/hub/backends.py` has one interface (`EventLog`) with four backends: memory, JSONL, SQLite (the default, `_local/live/hub-<port>.sqlite3`), and Postgres. The hub's API and the event contract are unchanged. New: `hub.publish(events, keys=None)` and an optional `Idempotency-Key` header on `POST /hub/events`. An event already stored under its key (or `session:type:id:rev` when it has a `rev`) is not stored again. Snapshots are taken per sitting every 500 events. `GET /hub/jobs` shows the queue.
- **Enable Postgres**: run `uv sync --extra postgres --no-install-package pyaudio`, then set `DESPATCH_DATABASE_URL=postgresql://…` (in `.env` or in the shell) and start the server as usual. The tables (`events`, `snapshots`, `jobs`, `cursors`) are created on first start. Without the variable, nothing changes. Every hub on the same database sees the others' events through LISTEN/NOTIFY, and `Last-Event-ID`/`?since=` resume works on `/live/stream` and `/hub/stream` across restarts. Servers that share one database also share its work queue. To keep two servers apart, give each its own database.
- **Migrate the old logs** (read-only on the sources; safe to run again, since already-imported events are skipped): `uv run --no-sync python -m despatch.hub.migrate --to "$DESPATCH_DATABASE_URL" _local/live/hub-8080.sqlite3` (add `.jsonl` files too, or use `--dry-run`). Import one server's log per database: the same sitting from two logs would be interleaved.
- **Durable work** (`src/despatch/hub/jobs.py`, `src/despatch/live/work.py`): turn analysis, the reader, topic briefs and fact-checks are jobs in the same store. They are written before they run, resumed on boot, and retried with backoff (2 s, 4 s … up to 5 attempts) before a failure is published. A sitting's queued work is dropped on reset. A fact-check publishes its final verdict exactly once, even when killed mid-check (`factcheck/test_durable.py` kills the real worker with SIGKILL). The fact-checker keeps its stream cursor in the store. DBOS 3.7 installs, but it was not used: it is a process-wide singleton with its own schema, and an idempotent hub made a ~300-line queue simpler.
- **Not durable yet**: Q→A/commitments/chapters (`analyse_more`), speaker profiles, and the standalone `python -m despatch.factcheck.worker` (no job store). A retried analysis cannot retract claims an earlier attempt published under other ids.
- **Dashboard (A9)**: if the stream is down for 6 s, `listen()` polls `/live/state` every 5 s until it is back. A stream that is open but silent for 60 s is reopened from the last event id.
- **Tests**: `uv sync --extra postgres --group pgtest --no-install-package pyaudio`, then `DESPATCH_PORT=8121 uv run --no-sync python -m unittest src/despatch/hub/test_store.py src/despatch/factcheck/test_durable.py src/despatch/live/test_work.py`. Postgres runs on `DESPATCH_TEST_DATABASE_URL`, or on an embedded Postgres 16 (`pgserver`, no Docker needed). Without either, the Postgres cases are skipped. Run the live selftest with your own `DESPATCH_PORT`: importing the server opens `_local/live/hub-<port>.sqlite3`.

## Memory across sittings (G1–G5, D6) — branch `t3/sittings-memory-search-chat`
Code: `src/despatch/memory/` (new package), mounted in `server.py` with one line (`memory_mount`). UI: tab **Search all sittings** (`/` or ⌘K) with Search · Ask · Evasion rates; profile page `?profile=<speaker key>&from=<sitting>` (every speaker name in a card links to it, new tab); a **Said this before** tag under a point opens its record.
- **Index (G1)**: every sitting in the hub becomes documents (speech, point + verdict, Q→A + CLARITY rating, promise) in SQLite FTS5 (`_local/memory/index-<port>.sqlite3`, porter stemming, bm25, snippets). Events are read only through the hub's public API (`HubSource`: `session_events`, and `session_ids()`/`session_event_count()` if the Postgres store adds them), so it works on either backend. Only sittings whose event count changed are re-indexed (checked at most every 3 s, on each request). `index.Backend` is the interface a Postgres backend (tsvector + pgvector) would implement; the docstring says how.
- **Semantic search**: mistral-embed vectors cached on disk by text hash (`_local/memory/embeddings.sqlite3`), filled in the background after indexing (`DESPATCH_MEMORY_EMBED=0` turns it off); a search fuses full text and vectors (RRF). Filters: speaker, topic, verdict, kind, evasion, promises, date range, sitting, chapter.
- **Ask (G2)**: scope this sitting / a chapter / a speaker / everything; retrieval = the scope's best matches plus, for "dodged / failed / promised", the matching records. mistral-medium-latest answers as sentences with source numbers; a sentence that cites nothing, cites a source it was not given, or has a figure not in its sources is dropped; nothing left = an abstention ("Marx cannot answer this from the record").
- **Profile (G3)** and **evasion (G5)**: from the index, plus the last 12 Commons votes, each compared with how the member's party voted (division detail cached for good in `_local/memory/parliament/`). Evasion = share of answers rated `ambivalent` or `clear_non_reply`; by person, by department (from the government post), by sitting.
- **Consistency (D6, G4)**: "said this before" = earlier-day points/promises by the same person, same topic and mistral-embed cosine ≥ 0.855 (≥ 0.875 across topics; same-speaker unrelated points reach 0.84, median 0.78 on PMQs 18 vs 25 Nov). The record adds Hansard (`hansard-api` contributions search, kept only if it shares ≥ 2 words with the point) and votes whose titles share its words. The contradiction check (one mistral-medium call, cached by content in `_local/memory/consistency/`) runs only when something earlier exists; it must quote both sides, both quotes are matched word for word (a misspelling is tolerated, a changed word is not), else the verdict is "unsure" and nothing is flagged.
- **Extra logs**: `DESPATCH_MEMORY_LOGS=a.sqlite3,b.jsonl` adds other servers' logs (read from a private copy). CLI to measure: `python -m despatch.memory --log … stats|search|ask|profile|evasion|said-before|record`.
- **Tests**: `python -m unittest src/despatch/memory/test_memory.py` (25, no network); UI `src/lib/memoryUrl.test.ts`.
- **Measured on the real logs (26 Nov)**: 7 logs → 20 sittings, 473 documents (175 speeches, 282 points, 9 Q→A, 7 promises), 51 people, indexed in 0.05 s. Full-text search 0.3 ms median; hybrid 340 ms (one query embedding). Embedding the whole corpus once: 39k tokens, $0.004. Ask: 8 questions, mean $0.0011 (max $0.0016), 1.6 s median; 6 answered with every sentence cited, 2 out-of-record questions ("Who won the 2024 election?", "inflation forecast for 2027") abstained, 0 sentences dropped. Consistency check: ~$0.0005 per point, once.
- **Limits**: the logs hold few repeat speakers across days, so "said this before" fires rarely on real data (1 point; tested with fixtures). Hansard search ranks loosely. Votes "against their party" are only for the last 12 divisions. EDMs (D6) are not covered. Sittings on the same day are not ordered (no start time in the index), so "before" means an earlier day.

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
