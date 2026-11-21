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
   - New labels are rejected if they're catch-alls ("Government policy"), name a party, the speaker or a position, or aren't neutral.
   - **A missing or rejected topic goes to the holding group "Unsorted speech"**, never to a substantive category.
   - A paraphrase (same slug, or at least 60 % word overlap within the same parent) reuses the existing entry and is recorded as an alias.
   - Caps: 12 topics (then "Other topics") and 8 subtopics per topic (then "Other discussion"). Content is never dropped.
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
- Topics are capped at 8 specific subtopics, after which claims go to "Other discussion".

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

### Delivery from the worker
- **Offline:** `uv run --no-sync python -m despatch.graph --in <file|-> [--inputs claims|chunks] [--out F] [--snapshot F] [--provider auto|mistral|fallback] [--timeout S] [--drain-timeout S]`. Patches are written to stdout in emission order.
- **Hub:** `uv run --no-sync python -m despatch.graph --hub [URL]` (default `$DESPATCH_HUB_URL`). It subscribes to `GET /stream?types=claim,claim.retract` (`types=turn,chunk` with `--inputs chunks`), posts every patch to `POST /events` in order, and reconnects with backoff (1→30 s). It never reads `graph.patch`, so it can't loop on its own output. **It hasn't been tested against a real hub:** the SSE framing and the `/state` shape follow the README, and the parser accepts plain events or `{data: event}` envelopes. Alex, please confirm the framing.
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
- **The model path has never run against the API:** no `MISTRAL_API_KEY` in this checkout. On the 83-turn fixture every extraction and refresh call failed and fell back, and the run finished. The quality of real extraction, topics and subtopics, and the latency, are unmeasured. Expect one extraction call per chunk, plus summary refreshes. The default model is `mistral-medium-latest`, which Block 2 measured at about 3–6 s per intervention. Don't use `mistral-large-4` live: it took about 100 s per intervention, over the 30 s timeout.
- **The chunk schema is the README `turn`,** now confirmed by Alejandro's README update (one whole intervention, published in order). The fields still need checking against Block 1's real output once it exists.
- **The e2e semantic checks are pending:** run `uv run --no-sync python -m despatch.graph.e2e --provider mistral` once a key is in `.env`. `DESPATCH_GRAPH_MODEL=mistral-small-latest` is faster, but Block 2 found it drops ideas.
- **The hub adapter hasn't been tested against a real hub** (none on `main` yet).
- **No post-debate analysis mode** (support/opposition, comparisons, argument relations). It's deliberately out of scope here.
- **No TTS** and no Workflows, persistence or embeddings.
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
| 08 End to end | `python -m despatch.graph.e2e`, report in `demo/e2e_report.json` | 12/12 plumbing pass; 7 semantic checks **pending (needs a real model)** |

## 6. Proposed README diff (for the team to agree; not applied)
1. **§4 Bloque 3, "Qué hace":** replace with: *"Mantiene en directo un mapa neutral **tema → subtema → diputado** con 3–4 viñetas de resumen por diputado y subtema. No clasifica posturas ni dibuja relaciones entre argumentos durante el debate; eso va a un modo de análisis posterior, elegido explícitamente."*
2. **§4 Bloque 3, tasks 2–3 and "Hecho cuando":** drop the live `check_status` and relations. The input stays `claim` (the subtopics are Block 3's). New criterion: *"con los claims del bloque 2 genera nodos `topic`/`subtopic`/`mp` con viñetas neutrales que citan los `id` de los claims y aristas de pertenencia, y `python -m despatch.graph.selftest` pasa."*
3. **§3 `graph.patch`:** keep the envelope and add: *"En modo directo (`mode: "live"`) los nodos son `topic`, `subtopic` y `mp` (tarjeta de un diputado dentro de un subtema, con `bullets`), y las aristas solo `subtopic_of` y `spoke_on`. Borrar un nodo borra sus aristas. `update_nodes` lleva el nodo completo."* Remove the line about Block 3 publishing `check_status` when a `check` arrives.
4. **§3 `claim`:** a retraction event `{"type":"claim.retract","id":…,"session":…}`, which Block 2 emits for each ID a re-analysed turn no longer produces. **Block 3 already accepts it.** Optionally also a `revision` integer, so late, stale replacements can be detected.
5. **§4 Bloque 4, dashboard:** in live mode, no stance or verdict badges and no argument cards with verdicts. The centre shows the left-to-right map (§4 above). Verdicts and comparisons go to the post-debate mode.
