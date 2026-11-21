# Fact-check worker

Consumes the team's `claim` events and emits replacement `check` events through the hub. It ignores `checkable: false` claims and publishes `unverified` immediately for every checkable claim. It can then publish a list of **potential** sources, an early assessment, and a later replacement after a deeper search. Potential sources have not yet been assessed for relevance and are not a verdict.

## Live architecture

1. Search GOV.UK directly using short terms from the claim and optional analysis `context` as retrieval hints. For an explicitly identified voting target, query the Commons Votes API too. Results are not evidence that the complete claim is true.
2. Fetch up to four pages in parallel, with a five-minute process-local cache. Search results from GOV.UK with a `public_timestamp` after the session date are excluded, but publication/update dates are not independently guaranteed.
3. Select at most two literal excerpts from each of up to three fetched sources; send them, the complete claim and its matching turn to Mistral chat (`mistral-small-latest` by default). A Pydantic schema validates the JSON response. The selected snippets are incomplete and must never be treated as proof of absence.
4. Check each cited URL against a source actually fetched and verify its quote is a literal substring of the selected text. `supported`, `contradicted` and `misleading` additionally require independent review by an Agents SDK model (`mistral-large-4` by default). Invalid output, failure or missing evidence must not produce a decisive verdict.
5. If the quick assessment is `unverified` or `context`, publish it and use Mistral web search for a deeper pass. By default that web search begins speculatively alongside the quick pass; this reduces latency but incurs extra requests even when they are not needed. This path has different source/date coverage from the GOV.UK API path.

## Run

Requires Python 3.12, the project environment and `MISTRAL_API_KEY` in `.env`. The shared project manifest does not yet include the hub's FastAPI dependency. Install it locally without editing the manifest:

```sh
uv pip install --python .venv/bin/python fastapi uvicorn
.venv/bin/uvicorn despatch.hub.app:app --port 8000
```

In another terminal:

```sh
.venv/bin/python -m despatch.factcheck.worker
```

Start the worker before replaying inputs. In a third terminal:

```sh
.venv/bin/python scripts/replay_fixture.py fixtures/turns_pmqs_2026-11-18.jsonl --speed 100000
.venv/bin/python scripts/replay_fixture.py fixtures/claims_example.jsonl --speed 100000
curl 'http://127.0.0.1:8000/state?session=2026-11-18-pmqs'
```

`GET /stream?types=check` is live only: open it **before** replaying to see all updates. To run an isolated benchmark that starts and stops its own hub and worker:

```sh
.venv/bin/python -m despatch.factcheck.benchmark --speed 1
```

This replays the four fixture claims and their corresponding fixture turns, not the audio or block 2's model. A claim is sent no earlier than the end of its associated turn; `--analysis-delay` adds an assumed analyst delay in seconds. `--speed 1` preserves the relative audio spacing; values above 1 compress it and can change load. The reported latency starts at the claim POST, **not** when the speaker began talking. A claim's timestamp inside a turn is not proof that the upstream analysis was already available. A completion timeout is reported as missing, not zero latency. The benchmark uses real API calls and consumes credits.

## Optional demo fast lane

The video-specific fact-checks are not in this branch. An operator may configure `DESPATCH_PRECHECKED_FILE` to point to a UTF-8 JSONL file containing one record per line:

```json
{"reviewed":true,"claim":{"type":"claim","id":"c_1","session":"session-id","checkable":true,"argument":"..."},"check":{"type":"check","id":"k_1","claim_id":"c_1","session":"session-id","status":"supported","summary":"...","sources":[{"label":"Official source","url":"https://www.gov.uk/a-real-source"}],"t_audio":1}}
```

The example is a schema illustration, **not verified evidence**. Store the full actual claim object, not the abbreviated example. The cache requires an exact fingerprint of the complete incoming claim, the same session and claim ID, `reviewed: true`, and a nonempty source URL for a decisive verdict; ambiguous duplicate records are ignored. On a match it publishes the normal initial `unverified` and then a check explicitly labelled **precomputed, marked as human-reviewed**. There is no model call on that path. Any mismatch falls through to live research. A URL syntax check cannot establish that a source exists or supports the verdict; the operator is responsible for actual human review and provenance. The file is loaded at worker start; restart after editing it.

## Configuration and limitations

`DESPATCH_HUB` changes the hub URL. `DESPATCH_EDITOR_MODEL`, `DESPATCH_REVIEW_MODEL` and `DESPATCH_SEARCH_MODEL` choose models. `DESPATCH_RETRIEVER=web` bypasses the official fast path. Set `DESPATCH_DEEP_FALLBACK=0` to stop after the quick assessment or `DESPATCH_SPECULATIVE_SEARCH=0` to avoid starting the web search until it is needed. `DESPATCH_FACTCHECK_CONCURRENCY` limits simultaneous claims (default 3). Rate limits and model availability depend on the Mistral account.

Source identity and a matching quote cannot prove a model's interpretation. A human must check each conclusion and source before external use. Source snippets can omit crucial context, some pages block access, PDFs are not read, and the API search can return unrelated pages. The worker does not independently validate all source publication dates or the transcript. The Commons Votes lookup is triggered only by an explicit `target_member_id` or an unambiguous first-person `I voted` quote; aye/no on an amendment is not automatically a position on the whole bill. It does not provide generic Hansard, ONS, OBR or legislation search yet. The source text and verified quote are not included in the team event contract. Work is in memory; claims missed during hub disconnect or worker restart are not recovered. This is not a production-grade automated fact-checker.

Run tests with `.venv/bin/python -m unittest despatch.factcheck.test_worker -v`.
