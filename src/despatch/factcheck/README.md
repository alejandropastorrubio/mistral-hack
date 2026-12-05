# Block 4 · Fact-check worker (`despatch.factcheck`)

Domain judgment notes not captured by `test_worker.py` or `despatch.contracts`:

- **Epistemic limits:** source snippets are incomplete and never prove absence. A speaker's own words (or Hansard) prove only what was said, not that it is true. Predictions, motives, and characterisations cap at `context`, not decisive verdicts.
- **Voting records:** an aye/no vote on an amendment does not establish a position on the whole bill; never infer a voting target from the speaker's `member_id` when they refer to another MP.
- **Precomputed demo fast lane (`DESPATCH_PRECHECKED_FILE`):** operator responsibility to ensure `reviewed: true` records reflect genuine human verification; URL syntax checks do not verify provenance. Restart worker after editing the file.
- **Operational tradeoffs:** speculative web search (`DESPATCH_SPECULATIVE_SEARCH=1`) trades extra API calls for lower tail latency; `mistral-large-4` emits reasoning tokens before JSON so keep review token/timeout budgets generous (`DESPATCH_REVIEW_MAX_TOKENS`, `DESPATCH_REVIEW_TIMEOUT_MS`).
