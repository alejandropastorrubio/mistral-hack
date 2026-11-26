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
