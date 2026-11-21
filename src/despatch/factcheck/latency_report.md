# Latency exploration — 21 November 2026

These are small local experiments, not a representative service-level benchmark or an accuracy evaluation. Times vary with network, load, model and cache state. No frontend was used.

## What was simulated

`python -m despatch.factcheck.benchmark --speed 1` started an isolated local hub and worker. It replayed the four checked-in welfare claims and matching turn fixtures at their original relative audio times. The matching turn fixtures are marked `pass:2`; the checked-in example claims do not include the `context` field supported by block 2. The experiment did **not** run Voxtral, process the audio, or run the analysis model in `origin/ws2-analysis`. An upstream analysis delay of zero was assumed. Each claim was sent no earlier than its turn's `t_end`; measured latency starts at the claim POST, not when speaking starts.

The four fixture claims are not a reviewed ground truth: `c_0001` is not checkable and is ignored. Timings below concern `c_0002`, `c_0003`, and `c_0004` only. They are wall-clock seconds after claim delivery, not elapsed audio seconds.

## First exploratory replay

With direct GOV.UK retrieval and an Agents SDK small-model first pass before the excerpt/structured-chat changes, all three checks failed rather than reaching a completed assessment: 91.702 s, 90.308 s and 90.313 s. Diagnostics were not captured, so the exact failure for each is unknown. A later 35-second trial showed that the Agents SDK can return `Running` on timeout; assuming the returned record had `.output` produced an `AttributeError`. The worker now explicitly handles and cancels such records. These results are not an apples-to-apples benchmark against the original web-search-first worker.

## 1x replay after fast chat path

This run used parallel GOV.UK search, four source downloads, selected excerpts, a 500-token small-model chat response in JSON-object mode, and speculative Mistral web search. A potential source is a retrieved page **not yet checked for relevance**. A first assessment marked `unverified` is **not** a verified verdict.

| Claim | Initial unverified | Potential sources | First assessment | Last update | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| c_0002 | 0.005 s | 0.824 s | 2.549 s | 29.958 s | unverified |
| c_0003 | 0.002 s | 0.393 s | 1.880 s | 28.983 s | unverified |
| c_0004 | 0.004 s | 0.380 s | 1.878 s | 24.222 s | unverified; deeper model output failed validation |

No decisive fact was established by this replay. The quick candidate list included unrelated pages, which is why it must be labelled as potential sources. The deep results do not prove that no corroborating source exists. Since this run, the fast response format was changed to JSON schema mode and GOV.UK results were reranked; therefore these numbers are not a remeasurement of the final exact code.

## 10x stress replay with JSON schema mode

Claims were sent ten times closer together than their real audio spacing, increasing overlap and making some source-cache hits possible. This is a separate run, not a direct 1x latency comparison.

| Claim | Potential sources | First assessment | Last update | Result |
| --- | ---: | ---: | ---: | --- |
| c_0002 | 0.403 s | 2.964 s | 25.751 s | unverified |
| c_0003 | 0.054 s | 1.467 s | 27.997 s | unverified |
| c_0004 | 0.060 s | 1.741 s | 30.253 s | unverified |

The 1x and 10x timings above were collected before the last GOV.UK ranking tweak and before adding the optional human-reviewed precomputed path. Both are exploratory samples of three claims, not latency percentiles. A single tiny independent structured-output model smoke test took 4.38 s for Agents SDK small and 12.63 s for large; a separate realistic but single Mistral chat JSON-object call took 1.47 s. They do not isolate provider, SDK and prompt effects.

An additional compressed `--speed 10000` end-to-end smoke test sent the three checkable claims almost simultaneously through the current ranked retrieval and JSON-schema path. Initial assessments arrived at 2.804, 2.054 and 2.659 s, with last updates at 26.277, 46.835 and 37.401 s respectively; all remained `unverified`. This deliberately bursty test validates event flow under a small concurrent load, not ordinary live-arrival timing. It does not exercise a precomputed reviewed file.

## Positive control

A separate constructed control claim, **not a claim from the video**, stated that the report *From a Welfare State to a Working State* was published on 17 November 2026. The current source retrieval, small-model assessment and large-model independent review returned `supported` in 9.37 s with an exact quotation from [the GOV.UK publication page](https://www.gov.uk/government/publications/from-a-welfare-state-to-a-working-state-a-new-settlement-for-the-next-generation). A separate request to its GOV.UK content API returned `first_published_at: 2026-11-17T11:30:00+00:00`. This one easy positive example verifies the decisive path can complete; it does not establish accuracy on difficult political claims or production latency.

## Sources and routes explored

| Source | Measured probe | Appropriate use and limitation |
| --- | --- | --- |
| GOV.UK [search API](https://www.gov.uk/api/search.json?q=Milburn&count=5) | HTTP 200, 0.25 s single initial query | Finding government publications; ranking can be poor, and a government statement is not independent proof of its claims. Integrated. |
| [Commons Votes API Swagger](https://commonsvotes-api.parliament.uk/swagger/docs/v1) | Member-voting query, 200 in 3.64 s initially; a later targeted query returned in 1.10 s | Check an explicitly identified member's recorded aye/no on a specific division. A vote on an amendment does not automatically establish a position on a whole bill. Integrated only for explicit targets or first-person `I voted`. |
| [Members API](https://members-api.parliament.uk/api/Members/4597) | HTTP 200, 0.08 s | Identity and membership, not factual evidence for a policy claim. Not integrated as a fact-check source. |
| [ONS search API](https://api.beta.ons.gov.uk/v1/search?q=welfare) | HTTP 200, 0.11 s | Candidate official statistics. Dataset, geography, series and reference period still need explicit matching. Not integrated. |
| [Hansard Swagger](https://hansard-api.parliament.uk/swagger/docs/v1) | Broad search 200 in 3.5 s and 1.4 MB; guessed contribution requests returned 404/500 | Parliamentary record of what was said, not independent verification. Targeted query design and attribution remain to be implemented. |
| [Legislation.gov.uk feed](https://www.legislation.gov.uk/uksi/2024/data.feed?title=welfare) | HTTP 200, 0.34 s | Primary legal text, subject to commencement, amendments and version date. Not integrated. |
| Mistral web search | The earlier standalone search succeeded; speculative deep searches took roughly 24–30 s to last update in the above sample | Wider discovery, including OBR and Parliament; individual sources still need retrieval and verification. One earlier search timed out. |
| DuckDuckGo HTML | HTTP 200, 0.62 s for one request | A search page was reachable; no stable API contract, rate limits or quality were validated. Not integrated. |

These source tests do not establish coverage, source availability across sessions, accuracy, or dependable operational latency. IFS is an independent think tank, not a government source; OBR is an independent public body. Never infer a politician's voting target from the speaker ID when they discuss another member.

## Demo versus genuine live mode

For the video demo, an operator can load genuinely reviewed claim/check pairs through `DESPATCH_PRECHECKED_FILE` as described in `README.md`: exact complete-claim matching prevents an old result from being silently reused for a changed claim. The check is labelled precomputed. No video-specific reviewed file existed in this branch during these experiments, so no demo-verdict latency or accuracy is claimed.

For genuinely live use, send the first safe `unverified` immediately, optionally display potential sources with a warning, and replace it only as research completes. A source URL and literal quote do not ensure the model's interpretation is correct. Keep human review, date/version verification, source coverage testing, PDF support, robust reconnect/recovery, cost controls and evaluation against reviewed cases as open work.
