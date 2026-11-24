# Block 3 · Integration notes (live graph)

What Block 3 receives (Block 2's `claim` events by default), what Block 4 (hub + dashboard, Alex T.) receives, and the README change to agree as a team. "Implemented" means it's in this folder and covered by `selftest.py`. "Proposed" means it needs team agreement.

## 0. Compatibility at a glance
| Interface | Status |
|---|---|
| **Default input: `claim` from Block 2** | Unchanged README §3 contract, including `context`, `c_<turn>_<n>` IDs and possibly empty `quote`. **Team decision (21 Nov):** Block 2 splits each turn into ideas once, and every block shares the same claim IDs. That way a card's `source_claim_ids` link straight to the claim, its `context` and Block 4's `check`. All 214 real Block 2 claims from the session load without errors (checked by Block 2). Also accepts the proposed `claim.retract` (§1, §6 item 4). |
| **Fallback input: per-person turns** (`--inputs chunks`) | README §3 `turn`. Block 3 then splits the turns into ideas itself (structured extraction with verbatim evidence). Use it only if Block 2 isn't running: its card IDs (`<turn>@<version>#<n>`) don't link to claims or checks. Use **one** input kind per run, otherwise the same speech is counted twice. |
| **Input: `check` from Block 4** | Accepted and stored. It has **no effect** on the live graph. |
| **Output: `graph.patch` to Block 4** | **Same envelope** as README §3: `type`, `session`, `t_audio`, `add_nodes`, `add_edges`, `update_nodes`, `remove_nodes`. There's one extra key, `"mode": "live"`, that consumers can ignore. Nodes keep `{id, kind, label, …}` and edges keep `{source, target, kind}` (`test_16`). Input events are never modified. |
| **Output content** | **Different node and edge kinds** (implemented; README wording proposed in §6): `topic` / `subtopic` / `mp` nodes, and `subtopic_of` / `spoke_on` edges. There are no `argument` nodes, no `check_status` and no `argues` / `about` / `rebuts` / … edges. |

## 1. Input → Block 3

### Fallback: per-person turns (`--inputs chunks`)
**Fields accepted:** the README §3 `turn`.
- **Required:** `id`, `session`, `text`.
- **Optional:** `speaker`, `member_id`, `party`, `name_source`, `t_start`, `t_end`, `pass`.
- The display position is `t_end`.
- Since Alejandro's README update, a `turn` is one speaker's **whole** intervention, published in order. The chair is `"Mr Speaker"` / `"Madam Deputy Speaker"`… or `party: "Speaker"`.

**Pipeline**
1. **Re-sent chunks and revisions**
   - **Transport duplicate** (same `id`, identical event): ignored.
   - **Same text under a different `id`:** a distinct intervention, kept as its own source record.
   - **`pass: 2` replaces `pass: 1`.** A `pass: 1` arriving after an accepted `pass: 2` for the same `id` is ignored. Without pass numbers, the latest delivery wins. There's no revision field in the contract.
   - **Speaker metadata changed, text unchanged:** the contributions are re-attributed without a model call.
2. **Pre-filter, deterministic, with no model call.** These chunks are skipped and recorded in the diagnostics:
   - chunks under 4 words;
   - the chair under 15 words (name calls, "Order");
   - courtesy-only chunks.

   A longer chair statement is extracted and shown as the chair (`speaker:name-mr-speaker`, no member ID, photo or party invented).
3. **Extraction** (structured output). The model gets:
   - the chunk text;
   - the speaker's name and party;
   - the **categories currently in use**, with up to 2 example excerpts each;
   - **read-only context**: the 2 chunks immediately before this one in **debate order** (by `t_start`), 400 characters each, each with its `chunk_id`.

   It returns contributions, each with a topic (an existing ID, a new label, or empty if unclear), a subtopic, a neutral point and a verbatim evidence excerpt. It never returns IDs, patches or identities.
4. **Validation in application code**
   - **Evidence must occur verbatim in this chunk** (case, spacing and punctuation ignored, at least 3 words). So words from the context, or from other speakers, can never be attributed to the current speaker.
   - **Character spans** are recorded. If an excerpt occurs more than once, all spans are kept, `evidence_ambiguous` is set, and the first occurrence is used.
   - **One excerpt feeds at most 2 scopes.**
   - A point that's too long or trips the neutrality heuristic is replaced by the verbatim evidence, so negation and wording are kept.
   - **Diagnostics** list dropped proposals with the reason, and any substantive sentence no evidence covers (`unassigned`).
5. **Registry** (`taxonomy.py`)
   - An existing ID is valid only under its own parent.
   - New labels are rejected if they're catch-alls ("Government policy"), name the speaker or a position, or aren't neutral.
   - A label naming a party or side keeps only its subject ("Opposition to welfare cuts" → "Welfare cuts"; "Labour plans" → nothing specific, so General). Subjects that only look like party names ("labour market", "welfare reform", "green belt", "independent review") are kept. The same rule applies to placement labels on the live claims path.
   - **A missing or rejected topic goes to the holding group "Unsorted speech"**, never to a substantive category.
   - A paraphrase (same slug, or at least 60 % word overlap within the same parent) reuses the existing entry and is recorded as an alias.
   - Subtopic names only: a paraphrase the word rule misses ("Farm funding" / "Farm support") also reuses the existing entry when its `mistral-embed` similarity is at least 0.86 (`embeddings.py`). This runs before the cap, on both the turns path and the claims placement path. It's on with the Mistral summarizer; `DESPATCH_GRAPH_EMBED=0` turns it off. If embeddings fail, the word rule decides alone. Merges are listed under `embedding_merges` in the chunk report.
   - New topics are broad, department-sized areas. The prompt suggests 20 names (`models.SUGGESTED_TOPICS`), and narrower subjects become subtopics.
   - Caps: 20 topics (then "Other topics") and 12 subtopics per topic (then "Other discussion"; holding groups are never offered to the model). Content is never dropped.
   - Keys are the slug of the first accepted label. They never change and are never deleted. Accents are folded, and non-Latin labels get a hash key, so they can't collide.
6. **Commit**
   - Up to 2 extraction calls run at once per session.
   - Each result commits **synchronously against the current registry**, and only if the chunk text is still the version it was computed from. Otherwise it is counted as `superseded_results`, and nothing it proposed is registered.
   - A chunk's contributions (`<chunk_id>@<version>#<n>`) are replaced as a whole. Fewer or zero new ones remove the old material.
   - Every affected (session, topic, subtopic, MP) card is refreshed.
7. **Failures**
   - One retry (`extract_retries`), then the deterministic fallback: one verbatim excerpt under "Unsorted speech", labelled `fallback: …` in the diagnostics.
   - If the queue is full (`max_queue_per_topic`), chunks get the fallback immediately instead of piling up.
   - Model-call errors are logged with any API key redacted.
8. **Traceability**
   - `snapshot()["pipeline"]` has the counters (`accepted_versions`, `duplicate_events`, `stale_pass1_ignored`, `superseded_results`, `extract_failures`, `queue_overflow_fallback`, …), the per-chunk diagnostics and the taxonomy with aliases.
   - `LiveGraph.trace(session)` gives one row per contribution: chunk/version → evidence and spans → contribution → topic/subtopic → speaker → card → bullets citing it → patch numbers → context chunk IDs.

**Contract gaps**
- There's no chunk retraction event.
- There's no revision field beyond `pass`.
- There's no stream cursor.

### Default: Block 2 `claim` input
Block 2 already splits each turn into claims with `topic_id`. Block 3 keeps them as the source records for its cards:
- **Uses:** `session`, `id`, `turn_id`, `speaker`, `member_id`, `party`, `topic`, `topic_id`, `argument`, `quote`, `numbers`, `t_audio`.
- **Ignores in live mode:** `stance`, `checkable`, `responds_to_turn`, `check`.
- **Placement:** a new claim appears under "General discussion" and is then placed in a subtopic by the model. Without a model it stays under "General discussion".
- **Re-sent claims:**
  - an exact duplicate, or a change only to hidden fields, does nothing;
  - a content change means the claim is placed again;
  - a change to attribution only keeps the subtopic and moves the claim to the right card.
- **Withdrawing:** `{"type":"claim.retract","session":…,"id":…}` (proposed, already implemented) removes the claim, refreshes its card, and removes any emptied card, subtopic or topic. It fixes Block 2's documented gap, where a re-analysed turn with fewer ideas leaves its old IDs behind. Until Block 2 emits it, those stale claims stay visible.
- **Wording:** bullets come from Block 2's `argument` until our summary model rewrites them. Block 2 starting every `argument` with an attribution verb ("Said…", "Asked…") keeps even the no-model cards from reading like facts.

### Rules that apply to both inputs
**Context is never speech.**
- Block 2's `context` notes (definitions, legal explanations, research notes) are stored with the claim for Block 4 and never read by the live graph. They don't group, summarize, narrate or trigger anything.
- A change to `context` alone produces no patch and no model call (`test_42`).
- In the turns fallback, extra fields on a turn (glossaries, notes) are never sent to the model. A proposal whose evidence comes from them is dropped, because evidence must occur in the speaker's own text (`test_43`).
- An AST check confirms the live code never reads `context` (`test_44`).

**What creates a membership (turns fallback, `test_45`).** A topic/subtopic membership needs a meaningful contribution *about* the subject: a claim, question, proposal, figure or position.
- **Length is never the test.** "And rents?" is a valid contribution. Short evidence is accepted only when it is a whole sentence of the speech, so a bare keyword can't anchor a membership.
- **The pre-filter skips by pattern only:** ritual or courtesy-only turns ("Prime Minister.", "Order.", "Thank you, Mr Speaker.", "Question number one, sir."), and the chair's calls when they contain no question and are at most 15 words.
- **Mentions are not memberships:** the model marks each item with a `basis` (`claim | question | proposal | figure | position | mention`). Incidental mentions, analogies and items in a list of examples (`mention`) are dropped, and each is listed in the diagnostics with its reason.
- **Uncertain stays uncertain:** an item with `assignment: "uncertain"` goes to "Unsorted speech", and the proposed labels are kept in the trace.
- **Every membership shows its evidence:** `snapshot()["memberships"]` lists, for each card, its source records with evidence, character spans, basis, assignment and referent.

**Generic labels don't merge different programmes (`test_46`).**
- Each contribution keeps a `referent`: the programme, scheme or project as the speaker named it.
- A subtopic label made only of generic words ("Funding") becomes "<Referent> funding".
- Labels are reused only when their distinctive words (the referent) **and** their generic words (the aspect) both match. So "Affordable homes programme funding" and "Social homes programme funding" stay apart, and so do a programme's funding and its delivery.
- A later statement about the same programme reuses its subtopic ID.

**Processing ledger (`test_47`).** Every turn version gets one ledger entry, in `snapshot()["pipeline"]["ledger"]`. Its states:
- `received`, `pending`, `processing`: the version is waiting for or in extraction;
- `processed`: N contributions. **Zero is a valid answer**, recorded as "model returned no substantive contributions", and flagged for review when the turn has 25 words or more;
- `non_substantive`: the pre-filter's reason;
- `failed`: the actual error (`timeout after …`, `exception: …`, `invalid model output: …`). The deterministic fallback is applied, and the entry says so;
- `superseded`: a newer version arrived.

`pipeline.no_contributions` lists every current turn with no accepted contributions and why, including what was dropped and which sentences were left unassigned. A version is committed **at most once**: the ledger is checked before the model call and again before applying the result, so retries, duplicate deliveries and forced duplicate jobs can't process it twice.

**Figure fidelity (`fidelity.py`, `test_48`).** These are source-fidelity checks, not fact-checking. They compare each generated point with its own evidence, and each summary bullet with the claims it cites:
- a figure (value, scale and kind) not in the cited source, which also catches a figure moved from one programme to another;
- a self-corrected figure used instead of the correction ("£100 million—sorry, £10 million");
- percent vs percentage points;
- "per year" added or dropped;
- a forecast or proposal presented as current or completed (questions don't count as forecasts);
- an added geographic or population scope.

On a flag, an extracted point is replaced by the verbatim evidence, and a model summary is rejected in favour of the bullets taken from the source. These are heuristics: spelled-out numbers aren't parsed, and a flagged paraphrase only makes the output more conservative.

### Salience gate: only substantive points reach the map (`salience.py`, tests 51–63)
Every claim (and every turns-path contribution) gets a decision **before** it can create a topic, subtopic, card or bullet. The decision is internal: the wire contract is unchanged.

| Decision | Importance | When | On the map |
|---|---|---|---|
| `visible` | 2–3 | policy claim or clarification; specific question or answer; proposal or commitment; figure or attributed evidence; concrete case or consequence; criticism with specific substance | yes |
| `held` | 1 | generic rhetoric, slogans, insults with no specific content; no information | no (promoted if the same MP later makes a substantive point on the same subject) |
| `filtered` | 0 | complete procedural/ceremonial units: the chair, calls, "Order", thanks, tributes, condolences, congratulations, the engagements ritual, bill presentations and titles, reading dates | no |
| `merged` | – | the same MP repeating a visible point: similar words **and** the same figures, negation, place/population, period (per year vs total), direction (up/down) and status (proposed vs done), per `meaning_differs()` (`test_63`). The model's `duplicate_of` passes the same check. When in doubt it fails closed, keeping two bullets. | as an extra source on the existing bullet, never a new bullet |
| `pending` | – | model mode, held by the rules, waiting for the model's verdict | no |

**How it decides**
- **Stage A (rules, no model):** chair; ceremony and procedure patterns on the reported argument (Block 2's "Paid tribute…" and the verbatim `Said: "…"` form); procedural category labels.
  - A rule removes only a **complete** routine unit. Any substance cue (a figure, a real question, a policy noun, a second reporting clause) sends the claim on, so a keyword never drops a point ("asked the PM to join her in congratulating Wales *and to back funding for grassroots rugby*" stays).
  - A substantive claim filed under a procedural label ("Points of order", "Parliamentary business") moves to "Unsorted speech" rather than creating that branch. Procedural labels are rejected by the taxonomy and by subtopic placement too.
- **Stage B:**
  - without a model: a deterministic heuristic, **conservative** (substance is the default; only generic rhetoric or no information is held), labelled `source: "heuristic"`;
  - with a model: the verdict (`importance`, `reason`, `duplicate_of`) **rides on the existing placement call**, so there's no extra model call. The placement payload no longer carries the speaker's name or party.
  - On the turns path, the extraction model's `basis` is the verdict. A new basis, `routine`, is dropped in `validate()`, like `mention`.
  - A failed or timed-out model call is **never** read as procedural: the deterministic decision stays, and its `detail` says so.
- **No minimum** length, number of speakers or number of claims is ever required. A new issue raised once gets its subtopic at once (`test_56`).
- **Neutrality:** the inputs are the argument, quote, figures and topic labels. Stance, party, speaker name and `member_id` are never read; an AST/source check enforces this (`test_57`). The only speaker fact used is the chair *role*. A chair-attributed point that looks substantive is held (a probable diarization merge, e.g. `t_0068`), never shown as the chair's.
- **Nothing is deleted:** `snapshot()["pipeline"]["salience"]` has `counts`, `sources`, and a `ledger` (every claim, with its state, importance, reason, source, detail, history and `on_map`). It also has `retired` (the last decision of each retracted or superseded record). `/metrics` on `live.py` shows the counts, and `trace()` rows carry `salience`.
- **Reconciling an existing projection:**
  - `LiveGraph.regate(session)` re-runs the gate over all active records and emits real `remove_nodes`/`update_nodes` through the normal diff. Unaffected nodes keep their IDs (`test_60`).
  - The hub adapter already does this on start: it seeds the hub's nodes, then re-ingests its claims, so stale fluff nodes on the hub are removed.

**Recommended for Block 2 (Alejandro; Block 3 does not depend on these)**
1. Widen `RITUAL_TOPICS` (`analysis/analyzer.py`) beyond prefix matching: `engagements`, `parliamentary-business`, `points-of-order`, `business-of-the-house`, `presentation-of-bills`, `congratulations`, `courtesy`, `speaker`/`chair`. Also drop ideas whose topic **contains** `tribute`/`condolence`.
2. Optionally add `salience: {importance: 0-3, reason}` to `claim`. Block 3 would use it as a stage-B verdict for claims (with the same validation) and skip nothing else.
3. The clerk's readings ("Powers of Attorney Bill.", "Friday 19th March 2027.") come from Block 1 attribution. Block 3 now filters bare bill titles and dates, but the speaker is still wrong upstream.

## 2. Block 3 → Block 4: live `graph.patch`

### Nodes (implemented)
| `kind` | `id` | Main fields |
|---|---|---|
| `topic` | `topic:<topic_id>` (as in the README) | `label`, `topic_id`, `depth: 0`, `grouping`: `specific` / `unsorted` (holding group, not a classification) / `other` (cap overflow) |
| `subtopic` | `subtopic:<topic_id>/<subtopic key>` | `label`, `topic_id`, `subtopic_id` (key), `parent` (topic node ID), `depth: 1`, `grouping`: `specific` / `general` / `other` |
| `mp` | `mp:<topic_id>/<subtopic key>/<speaker key>` | listed below |

An `mp` node is **one person's card within one subtopic.** Its fields:
- `label` (name), `speaker_id`, `member_id`, `party` and `photo`, the last three possibly null;
- `topic_id`, `subtopic_id`, `parent`, `depth: 2`;
- `bullets: [{text, source_claim_ids}]`, 1–4 and ordered;
- `summary_source`: `model` or `fallback`;
- `summary_status`: `pending`, `partial` (fewer than 3 bullets) or `ready` (3–4 bullets);
- `statement_count`, the number of distinct active source records (contributions or claims), and `source_chunk_count`, the number of distinct interventions (turns) behind them. Repeat events and model re-splitting don't inflate `source_chunk_count`;
- `source_claim_ids`, `turn_ids`, `t_audio_first`, `t_audio_last`;
- `content_version`;
- `audio: {status: "not_generated", url: null, content_version: null}`.

The same person in several subtopics has several cards, all with the same `speaker_id`. For known members that is `speaker:<member_id>`, as in the README.

**Edges (implemented):** `subtopic_of` (subtopic → topic) and `spoke_on` (card → subtopic). They express membership only. They are stored child → parent, but the layout should still run left to right (§4).

**Speaker keys and escaping:** free-form parts (`topic_id`, `turn_id`, claim ID) are percent-encoded, so `/` and `:` can't collide. Subtopic and name keys are slugs. The speaker key is one of:
- `<member_id>` for a known member;
- `unknown-turn-<turn_id>` for an unknown speaker (one temporary identity per intervention, label "Unknown speaker"). The README now suggests `speaker:<slug of the name>` for unknowns. That would merge every `Unknown (speaker_4)` into one person, and the label isn't stable across backbenchers (TECH.md), so Block 3 deliberately keeps them separate;
- `name-<slug>` for a named speaker without a member ID, such as `name-mr-speaker`.

### Grouping and summaries (claim input; turns in fallback mode are placed directly, see §1)
**What the viewer sees**
- A new claim appears **at once** under **"General discussion"** (`grouping: general`). Its bullets come straight from the claim's text, with `summary_status: pending`.
- With a model configured, a background step then places it in a specific subtopic and rewrites that MP's bullets. That step moves the card: the old card ID is removed and the new one added.
- Without a model, everything stays under "General discussion". Each bullet is the analysed `argument` text, and repeated points are merged.

**Placement rules**
- Once accepted, a placement is stable. Paraphrased labels reuse the existing subtopic.
- Each topic is capped at 12 specific subtopics, after which claims go to "Other discussion".

**Summary rules**
- Bullets cover all of that MP's statements in that subtopic, cite their source claim IDs, and are checked before being accepted.
- A generated summary that fails the neutrality heuristic is rejected as a whole, and the bullets from the claim text are kept. No source is dropped and no quotation is edited.

**Timing:** for the demo's "Verified" delay this is invisible. Both patches carry the claim's `t_audio`, so the dashboard applies them together once `now ≥ t_audio + delay`. In "Live" mode, viewers see the card move from "General discussion" to its subtopic.

### Applying patches (implemented reference: `reducer.py`)
1. `remove_nodes`, removing each node's incident edges too (Cytoscape `ele.remove()` does this).
2. `add_nodes`.
3. `update_nodes`, each a **full replacement** of the node, including the whole bullet list.
4. `add_edges`: upsert by `source|kind|target`, and skip an edge if an endpoint is missing.

Further rules:
- Apply patches **in arrival order**. They're diffs, so their order matters. Applying the same patch twice is harmless.
- A node never changes parent, because its ID encodes the parent. A move is a removal plus an addition. Emptied cards, subtopics and topics are removed.
- `t_audio` is the audio position of the newest content in the patch, also set on removals. It is not wall-clock time.
- **No `remove_edges` field is needed**, because edges only disappear with their nodes. If a future feature needs to remove edges independently, `remove_edges: [{source, target, kind}]` would be proposed then.
- **Recovery:** `LiveGraph.snapshot(session)` returns sorted `nodes` and `edges` (equal to replaying every patch, `test_*` `check()`), plus `active_claims`, `pending_jobs` and `narration`. A dashboard that reloads should rebuild from the hub's `GET /state` graph. When the graph worker restarts against the hub, it rebuilds from the claims in `/state` and seeds the hub's current graph, so stale nodes are removed. There's no shared stream cursor, so events published during a disconnect are only recovered through `/state`.

### Running live without the hub (`live.py`)
- **Flow per turn:** Block 1 appends a finished `turn` (one JSON line) to a file. `live.py --follow FILE` picks it up within about 0.4 s and passes it to Block 2's `TurnAnalyzer.analyse(turn)` (about 3–6 s with `mistral-medium-latest`, Block 2's measurement). The resulting `claim` / `claim.retract` events go into the graph. A claim appears at once under its topic, then the background step files it under a subtopic and rewrites the card (one more model call). The local page animates every patch.
- **Ordering:** turns are analysed concurrently (`--concurrency 3`). A slow turn never holds up the next one. Corrections (`pass: 2`) are handled by Block 2 (re-attribution or `claim.retract`) and by the graph.
- **What Block 1 has to do:** write each finished intervention as one README-shaped `turn` line (`id`, `session`, `speaker`, `member_id`, `party`, `t_start`, `t_end`, `text`, `pass`) to an append-only file, and flush after each line. With the hub running, `--hub` replaces the file (§ Delivery from the worker).
- **Measured delay** (hub run, 24 Nov, PMQs replayed at x8, `mistral-medium-latest`): from a turn reaching the hub to its card in a subtopic, median 5.5 s, p90 8.4 s, max 11.8 s. Block 2's turn → claim took median 3.0 s (p90 3.9 s); the card appears under "General discussion" at once and is placed a median 2.4 s later (p90 5.2 s).

### Connecting Alonso's live transcription (`beta/live.py` on the `alonso` branch)
His service already sends its page two messages per turn: `{"type":"closed","turn":{…}}` when a turn closes, and `{"type":"analysis","id":…,"claims":[…]}` once Block 2's `TurnAnalyzer` has analysed it (claims plus `claim.retract`). To feed the graph without the hub, his `emit()` also appends each message to a JSONL file. That's a three-line change in his folder, proposed below and **not applied**:

```python
EVENTS = os.getenv("DESPATCH_LIVE_EVENTS")          # e.g. _local/beta/live_events.jsonl

async def emit(kind, **fields):
    async with write_lock:
        msg = dict(type=kind, **fields)
        await ws.send_json(msg)
        if EVENTS:
            with open(EVENTS, "a", encoding="utf-8") as f:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")
```

Then run:

```bash
uv run --no-sync python -m despatch.graph.live --follow _local/beta/live_events.jsonl --via source
```

Open http://localhost:8765. His turns update the "Now" ticker, and his Block 2 claims drive the map, so nothing is analysed twice. His turns carry no `session`, so `--session` (default `live`) is used. This was tested with messages in exactly his format, built from the 18/11 welfare exchange.

### Delivery from the worker
- **Offline:** `uv run --no-sync python -m despatch.graph --in <file|-> [--inputs claims|chunks] [--out F] [--snapshot F] [--provider auto|mistral|fallback] [--timeout S] [--drain-timeout S]`. Patches are written to stdout in emission order.
- **Hub:** `uv run --no-sync python -m despatch.graph --hub [URL]` (default `$DESPATCH_HUB_URL`). It subscribes to `GET /stream?types=claim,claim.retract` (`types=turn,chunk` with `--inputs chunks`), posts every patch to `POST /events` in order, and reconnects with backoff (1→30 s). It never reads `graph.patch`, so it can't loop on its own output. **Tested against the real hub** (`python -m despatch.hub`, 24 Nov): hub + Block 2 + Block 3 on the real model, 83 PMQs turns → 216 claims → 417 patches. Every patch had the agreed envelope and node fields, replaying them gave exactly the hub's `/state` graph (146 nodes, 130 edges), with no dangling edges, empty groups or retracted claims shown. 196 of 216 claims were on the final map; the other 20 were courtesies and asides removed by the salience gate.
- **Python API:** `LiveGraph(summarizer, extractor=…, timeout=…, on_patch=callback)`, then `await ingest(event)`, `snapshot(session)`, `narration(session, node_id)`, `await drain()` and `await close()`. Without `on_patch`, publish `take_patches()` before each `ingest` result to keep the order. Chunk patches always arrive through `on_patch` or `take_patches()`; for chunks, `ingest` returns `[]`.

## 3. Narration and audio handoff
`narration(session, node_id)` covers topic, subtopic and MP cards. It returns `{scope, session, node_id, text, content_version, source_claim_ids, audio}`.
- **Text:** neutral, built only from the current bullets, and marked "so far in the debate". Topic and subtopic narration list attributed contributions one after another, with no comparison.
- **Versioning:** `content_version` changes when the content or attribution changes. It doesn't change for check-only or stance-only updates.
- **No TTS here:** `audio` is always `not_generated` with `url: null`.
- **For whoever connects TTS** (Voxtral TTS 3 is backlog):
  - synthesize `text`;
  - store the asset with the `content_version` it was rendered from;
  - serve its URL only while that matches the current narration `content_version`;
  - otherwise show the audio as stale or unavailable.

## 4. Renderer and design handoff for Block 4
**Layout (desktop): left to right.** Column 0 is topics, column 1 subtopics, column 2 MP cards. Use `depth`, not edge direction.
- Do **not** map `parent` to Cytoscape's compound `parent`, which draws nested boxes instead of columns. `render.py:cytoscape_elements()` renames it to `semantic_parent`.
- Keep node positions, expanded state, selection and viewport when patches arrive. Place only new nodes, under their last sibling, and provide an explicit "Fit" button instead of refitting automatically.
- On small screens, stack vertically: topic, then its subtopics, then full-width cards with readable bullets. Don't shrink the canvas.

**Cards**
- Show the name, a party chip (text plus accent colour, never colour alone), the photo when there is one, and the bullets in the card or an expandable detail.
- Show `summary_status` honestly: "Updating…" for `pending`, "Early summary" for `partial`, nothing for `ready`.
- A `summary_source: fallback` card can show "From transcript notes".
- "General discussion" and "Other discussion" should look like holding groups.

**Colour:** topic colours must be distinct from party colours. Party is identity metadata, not a position.

**Connectors:** thin, neutral membership lines with no arrowheads, routed between columns so they don't cross card text.

**Interaction**
- Selecting a card highlights every card with the same `speaker_id` without merging them, and dims unrelated content gently.
- Clear click targets, visible keyboard focus, Enter/Space to expand.
- 180–300 ms opacity and transform transitions, with `prefers-reduced-motion` respected.

**Never show in live mode:** stance, verdict badges or argument cards with verdicts, for/against labels, or relation arrows. That covers **the whole live screen**, not just the graph. Today the README places "tarjetas de argumentos con su veredicto" in the dashboard's right panel; under this scope that belongs to the post-debate mode, which the user chooses explicitly.

**Cytoscape is optional.** For a strict three-column tree, an HTML/CSS grid with SVG connectors may be simpler and more readable than a Cytoscape canvas, because cards carry text. Either way, consume the same patches.

```js
// Minimal patch consumer (Cytoscape). parent -> semantic_parent; positions are kept.
const COL_X = [0, 340, 720];
function applyLivePatch(cy, p) {
  if (p.type !== 'graph.patch') return;
  cy.batch(() => {
    p.remove_nodes.forEach(id => cy.getElementById(id).remove());      // drops incident edges
    [...p.add_nodes, ...p.update_nodes].forEach(n => {
      const data = { ...n, semantic_parent: n.parent }; delete data.parent;
      const el = cy.getElementById(n.id);
      if (el.nonempty()) { el.data(data); return; }                    // full replacement, keep position
      const sibs = cy.nodes().filter(x => x.data('semantic_parent') === n.parent);
      const anchor = cy.getElementById(n.parent);
      const y = sibs.nonempty() ? Math.max(...sibs.map(x => x.position('y'))) + 90
                                : (anchor.nonempty() ? anchor.position('y') : cy.nodes().length * 90);
      cy.add({ group: 'nodes', data, position: { x: COL_X[n.depth], y } });
    });
    p.add_edges.forEach(e => {
      const id = `${e.source}|${e.kind}|${e.target}`;
      if (cy.getElementById(id).empty() && cy.getElementById(e.source).nonempty()
          && cy.getElementById(e.target).nonempty()) cy.add({ group: 'edges', data: { id, ...e } });
    });
  });
}
```

**Visual reference "Alpha Life": pending.** No link has been supplied, so nothing has been inspected. The guidance above is provisional, not derived from that project. Once the exact link arrives:
1. inspect the repository, any screenshots and running screens if they're available;
2. record the colours, type, surfaces, spacing, density and interaction patterns actually observed;
3. turn them into concrete tokens here for Block 4.

## 5. What remains / not verified
- **Non-parliament video (Jubilee "Surrounded", 21 Nov 2026 demo): speakers are not identified.** The dashboard's
  live turn builder only names people through Parliament's official speaker log or a voice library. A YouTube
  discussion has neither, so every voice is "Unidentified member", and one speaker's turn runs until the
  ~70 s passage cut. Block 3 now keeps each such intervention as its own card: "Unidentified …" is treated
  like "Unknown (speaker_N)", a placeholder, never one shared identity. **This does not affect the parliamentary
  sessions**, which identify members from the official log. Not planned to fix for the demo.
- **First real Mistral run of Block 3 (21 Nov 2026):** on the Agents SDK path (`agents.Agent.run`,
  mistralai 3.8.0, Python 3.12), every placement, summary and extraction call failed *after* the model answered
  (`TypeError` while building `Completed[str]`), so the live graph silently stayed on the fallback. All three now
  use one structured chat call (`StructuredChat` in `summarizers.py`, the same pattern as Block 2). Measured once
  each with the real API: placement 1.6 s, summary 0.6 s, extraction 0.8 s (`mistral-medium-latest`).
- **The model path runs against the API** (23–24 Nov, `mistral-medium-latest`) on both inputs; latency and hub results are under § Running live and § Delivery from the worker. Don't use `mistral-large-4` live: Block 2 measured about 100 s per intervention, over the 30 s timeout.
- **The chunk schema is the README `turn`,** now confirmed by Alejandro's README update (one whole intervention, published in order). The fields still need checking against Block 1's real output once it exists.
- **The e2e semantic checks have run on the real model** (`uv run --no-sync python -m despatch.graph.e2e --provider mistral`, 23–24 Nov): 19/19 in 7 of 12 runs, 18/19 in the rest. The only failure is check 03, where Bob's question about "how much of the housing programme funding goes to construction training" is filed under housing funding rather than training; both readings are defensible. The first run also exposed a real bug: the extraction schema's optional topic fields let the model omit them, so a session's first points went to "Unsorted speech". They're now required (nullable). `DESPATCH_GRAPH_MODEL=mistral-small-latest` is faster, but Block 2 found it drops ideas.
- **Full-transcript semantic review is pending.** `uv run --no-sync python -m despatch.graph.review` replays all 83 real turns and writes `demo/review_sheet.md` (and `.json`). The deterministic checks pass with no model: every turn has a ledger state, 0 are pending or failed, there are 0 attribution errors, and every turn without contributions has a reason. The semantic results (missed contributions, wrong topics, duplicate categories, unsupported summary content) need `--provider mistral` and a human pass over the sample, so they are marked **PENDING**. The no-model sample already shows an upstream issue for Block 1: the clerk's readings ("Powers of Attorney Bill.", "Friday 19th March 2027.") are attributed by diarization to Burnham and Badenoch, and `t_0068` merges a member's question into the Speaker's turn.
- **No post-debate analysis mode** (support/opposition, comparisons, argument relations). It's deliberately out of scope here.
- **No TTS** and no Workflows or persistence. Embeddings are used only to match subtopic names.
- **The neutrality text check is a heuristic, not a guarantee.** The real guarantee is structural: no stance or relation data ever reaches the summarizer or the output (`test_10`).

## 6a. Correctness pack (Graph_Correctness_Check_Prompts.md): status
Each prompt was turned into no-network tests in `selftest.py`. Failures reproduced *before* fixing:
- non-Latin labels all became `untitled` and collided;
- a missing or catch-all topic ("Government policy") or a party-named topic was accepted;
- a late `pass:1` overwrote an accepted `pass:2`;
- context was the previous chunk in arrival order instead of debate order;
- extraction was serialized per session.

| Prompt | Covered by | Status |
|---|---|---|
| 00 Input boundary | `test_17`, `test_25` (raw chunks → 3 topics, 4 subtopics) | pass |
| 01 Multi-topic extraction | `test_17`, `test_18`, `test_26`, `test_27` | plumbing pass; semantic splitting needs a real model |
| 02 Registry | `test_19`, `test_28`, `test_29` | pass; paraphrases that share no words (e.g. "GP appointments" / "primary-care access") rely on the model choosing the existing ID. The canonical label depends on which arrives first. |
| 03 Attribution and context | `test_30`, `test_31` | pass. Evidence from other speakers can't be attributed, structurally. Resolving a reference from context is a model judgment (pending). |
| 04 Identities and invariants | `test_32` plus `Run.check()` after every test | pass |
| 05 Revisions and races | `test_33`–`test_36` | pass |
| 06 Summary scope | `test_37`, `test_22` | pass (selection policy and prompt bound); faithfulness of the model's paraphrases is pending |
| 07 Boundaries and load | `test_38`, `test_39` | pass; no real-model latency was measured |
| 08 End to end | `python -m despatch.graph.e2e`, report in `demo/e2e_report.json` | 12/12 plumbing pass; with `--provider mistral`, 19/19 in 7 of 12 runs (the rest fail only the ambiguous check 03, §5) |
| Context separation | `test_42`–`test_44` | pass |
| Membership criterion | `test_45` | plumbing pass; whether the model separates mentions from contributions is pending |
| Generic labels and programmes | `test_46` | pass |
| Processing ledger | `test_47` | pass |
| Figure fidelity | `test_48` (8 distortion cases flagged, 5 faithful cases not flagged) | pass (heuristic) |
| Block 2 `claim.retract` (PR #4) | `test_49`, with the exact shape and order | pass |
| Full-transcript review | `python -m despatch.graph.review` | deterministic checks pass; semantic review **pending** |

Reproduced before fixing in this batch:
- turns under 4 words were skipped ("What about rents?");
- short-sentence turns counted as courtesy;
- the chair's questions were skipped;
- short evidence ("And rents?") was rejected;
- "2 percentage points" was parsed as a percent;
- the forecast check treated questions ("will the Prime Minister…?") as forecasts.

## 6. Proposed README diff (for the team to agree; not applied)
1. **§4 Bloque 3, "Qué hace":** replace with: *"Mantiene en directo un mapa neutral **tema → subtema → diputado** con 3–4 viñetas de resumen por diputado y subtema. No clasifica posturas ni dibuja relaciones entre argumentos durante el debate; eso va a un modo de análisis posterior, elegido explícitamente."*
2. **§4 Bloque 3, tasks 2–3 and "Hecho cuando":** drop the live `check_status` and relations. The input stays `claim` (the subtopics are Block 3's). New criterion: *"con los claims del bloque 2 genera nodos `topic`/`subtopic`/`mp` con viñetas neutrales que citan los `id` de los claims y aristas de pertenencia, y `python -m despatch.graph.selftest` pasa."*
3. **§3 `graph.patch`:** keep the envelope and add: *"En modo directo (`mode: "live"`) los nodos son `topic`, `subtopic` y `mp` (tarjeta de un diputado dentro de un subtema, con `bullets`), y las aristas solo `subtopic_of` y `spoke_on`. Borrar un nodo borra sus aristas. `update_nodes` lleva el nodo completo."* Remove the line about Block 3 publishing `check_status` when a `check` arrives.
4. **§3 `claim`:** a retraction event `{"type":"claim.retract","id":…,"session":…}`, which Block 2 emits for each ID a re-analysed turn no longer produces. **Block 3 already accepts it.** Optionally also a `revision` integer, so late, stale replacements can be detected.
5. **§4 Bloque 4, dashboard:** in live mode, no stance or verdict badges and no argument cards with verdicts. The centre shows the left-to-right map (§4 above). Verdicts and comparisons go to the post-debate mode.
