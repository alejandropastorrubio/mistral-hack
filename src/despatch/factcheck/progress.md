# Progress

- Started performance investigation; preserving untracked files and existing hub and replay.
- Probed official APIs in parallel. Initial Commons Votes Swagger path returned 404; do not assume that path is valid.
- Fetched remote branch references without checking them out; inspected the analysis claim schema and its context field.
- Implemented direct official-source search, fast first model, guarded source quotations, topical excerpts, parallel speculative fallback and an isolated 1x fixture replay. The first replay failed at around 90 s for every check; a second replay with smaller excerpts and stage diagnostics is running.
- Discovered the SDK returns `Running` on deadline; now cancel unfinished sessions and treat them as unverified. Switching the first pass to a bounded Mistral chat API call produced three 1x early assessments in 1.878–2.549 s, none decisive. A further 10x replay exercised JSON-schema responses and source cache.
- Added optional exact-claim matching for operator-provided, explicitly human-reviewed precomputed records. No such reviewed fixture is present, so its real demo accuracy and latency are unmeasured.
- Ran a positive control with an independently checked GOV.UK publication date: supported in 9.37 s including reviewer. Added detailed results in `latency_report.md`.
- Exercised the current schema-mode and ranked-retrieval path with an isolated 10000x burst; three early assessments arrived in 2.054–2.804 s, all unverified, with deeper updates in 26.277–46.835 s.
- Final validation: 19 focused tests passed and Python compilation succeeded. The parallel `web/` work was left untouched.
- 2026-11-21: Root cause of "no text output": `mistral-large-4` emits reasoning (ThinkChunk) before the answer; with max_tokens 1200/3000 the budget ran out before the JSON. Live deep reviewer now uses 16000 tokens / 300 s (env `DESPATCH_REVIEW_MAX_TOKENS`, `DESPATCH_REVIEW_TIMEOUT_MS`, `DESPATCH_REVIEW_TIMEOUT_S`). 21 worker tests pass.
- 2019-01-15 offline: 21 checkable claims researched with mistral-large-4 against primary sources (draft WA Nov 2018, explainer, Belfast Agreement, 14 Jan statement, PSNI evidence). `offline_export_2019.py` adds a guardrail (Hansard-only citation cannot yield a decisive verdict) and writes `demo_2019/{claims,checks,replay}.jsonl`. Final: 7 supported, 1 misleading, 10 context, 3 unverified. Replay smoke-tested through the hub (48 events, all 200). Verdicts are unreviewed model output.
