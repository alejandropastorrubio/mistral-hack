# Block 3 · Integration notes (live graph)

What Block 3 receives (per-person speech chunks), what Block 4 (hub + dashboard, Alex T.) receives, and the README change to agree as a team. "Implemented" means it's in this folder and covered by `selftest.py`. "Proposed" means it needs team agreement.

## 0. Compatibility at a glance
| Interface | Status |
|---|---|
| **Primary input: per-person speech chunks** | One event per person's intervention, in the README §3 **`turn`** shape (`type` `turn` or `chunk`). **No `topic_id`, subtopic or argument is needed upstream.** Block 3 derives topics, subtopics and points itself. Field mapping lives only in `extraction.py:Chunk`. **Open point:** confirm the real chunk schema and which block sends it (see §1). |
| **Legacy input: `claim` from Block 2** | Still supported, unchanged (`--inputs claims`). Use **one** input kind per run, otherwise the same speech is counted twice. |
| **Input: `check` from Block 4** | Accepted and stored. It has **no effect** on the live graph. |
| **Output: `graph.patch` to Block 4** | **Same envelope** as README §3: `type`, `session`, `t_audio`, `add_nodes`, `add_edges`, `update_nodes`, `remove_nodes`. There's one extra key, `"mode": "live"`, that consumers can ignore. Nodes keep `{id, kind, label, …}` and edges keep `{source, target, kind}` (`test_16`). Input events are never modified. |
| **Output content** | **Different node and edge kinds** (implemented; README wording proposed in §6): `topic` / `subtopic` / `mp` nodes, and `subtopic_of` / `spoke_on` edges. There are no `argument` nodes, no `check_status` and no `argues` / `about` / `rebuts` / … edges. |

## 1. Input → Block 3

### Per-person speech chunks (default)
**Fields accepted**
- **Required:** `id`, `session` and `text`.
- **Optional:** `speaker`, `member_id`, `party`, `name_source`, `t_start`, `t_end`, `pass`. Other fields are kept and ignored.
- The display position is `t_end`, or `t_start` if there is no `t_end`.

**Pipeline** (`chunks.py`, `extraction.py`, `taxonomy.py`)
1. **Extraction** (structured output, `MistralExtractor`). The model gets:
   - the chunk text;
   - the speaker's name and party;
   - the session's **current taxonomy** (topic and subtopic IDs and labels);
   - a **read-only** excerpt of the previous chunk, for references like "he" or "that policy".

   It returns contributions. Each has a topic (an existing ID or a new label), a subtopic (an existing ID or a new label), one neutral attributed point, and a **verbatim evidence excerpt**. One chunk can produce several contributions on different topics. Procedural speech produces none.
2. **Validation in application code**
   - Evidence must occur in the chunk text (case, spacing and punctuation ignored), with at least 3 words. Otherwise the contribution is dropped.
   - A point that is too long, or that trips the neutrality heuristic, is replaced by the verbatim evidence (`Said: "…"`), so no source material is lost.
   - At most 6 contributions per chunk, with duplicates removed.
3. **Taxonomy** (application-owned)
   - An existing ID is reused.
   - A new label is cleaned and checked. If it matches an existing label (by slug or word overlap), that category is reused.
   - Otherwise a new one is created, up to 12 topics (then "Other topics") and 8 subtopics per topic (then "Other discussion").
   - An unknown or made-up ID is never trusted.
   - **Canonical IDs are slugs created by the application.**
4. **Graph update**
   - Each contribution becomes an internal source record with ID `<chunk_id>@<chunk_version>#<n>`. It keeps `chunk_id`, `chunk_version`, the point and the evidence; these are listed in `snapshot()["contributions"]`.
   - The record is placed directly in its topic and subtopic, and the card for **(session, topic, subtopic, MP)** is updated.
   - A card with several contributions is re-summarized into 1–4 bullets.

**Re-sent chunks**
- **Same text, different speaker metadata** (a name resolved): the existing contributions move to the right person's cards. There's no new model call.
- **Different text** (for example `pass: 2`): extract again, then replace **all** of that chunk's earlier contributions in one patch and refresh every affected card. Emptied cards, subtopics and topics are removed.
- **Exact duplicate:** nothing happens.

**Running the jobs**
- Extraction runs one chunk at a time per session, because the taxonomy is shared. It is bounded (`max_queue_per_topic`) and has a timeout (`--timeout`).
- A result for text that has since changed is discarded.
- On failure or timeout, the deterministic fallback applies: one verbatim excerpt per substantive chunk, under an honestly labelled **"Unsorted speech"** topic. It skips very short chunks, courtesies and the procedural chair. Without a model, that is the whole output: the fallback does not guess topics.

**Contract gaps**
- There's no chunk retraction event.
- There's no revision field, so the latest delivery wins.

### Legacy `claim` input (`--inputs claims`)
This is the earlier path, unchanged:
- **Uses:** `session`, `id`, `turn_id`, `speaker`, `member_id`, `party`, `topic`, `topic_id`, `argument`, `quote`, `numbers`, `t_audio`.
- **Ignores in live mode:** `stance`, `checkable`, `responds_to_turn`, `check`.
- **Placement:** a new claim appears under "General discussion" and is then placed in a subtopic by the model. Without a model it stays under "General discussion".
- **Re-sent claims:**
  - an exact duplicate, or a change only to hidden fields, does nothing;
  - a content change means the claim is placed again;
  - a change to attribution only keeps the subtopic and moves the claim to the right card.

## 2. Block 3 → Block 4: live `graph.patch`

### Nodes (implemented)
| `kind` | `id` | Main fields |
|---|---|---|
| `topic` | `topic:<topic_id>` (as in the README) | `label`, `topic_id`, `depth: 0` |
| `subtopic` | `subtopic:<topic_id>/<subtopic key>` | `label`, `topic_id`, `subtopic_id` (key), `parent` (topic node ID), `depth: 1`, `grouping`: `specific` / `general` / `other` |
| `mp` | `mp:<topic_id>/<subtopic key>/<speaker key>` | listed below |

An `mp` node is **one person's card within one subtopic.** Its fields:
- `label` (name), `speaker_id`, `member_id`, `party` and `photo`, the last three possibly null;
- `topic_id`, `subtopic_id`, `parent`, `depth: 2`;
- `bullets: [{text, source_claim_ids}]`, 1–4 and ordered;
- `summary_source`: `model` or `fallback`;
- `summary_status`: `pending`, `partial` (fewer than 3 bullets) or `ready` (3–4 bullets);
- `statement_count`, the number of distinct active claims (repeat events don't count);
- `source_claim_ids`, `turn_ids`, `t_audio_first`, `t_audio_last`;
- `content_version`;
- `audio: {status: "not_generated", url: null, content_version: null}`.

The same person in several subtopics has several cards, all with the same `speaker_id`. For known members that is `speaker:<member_id>`, as in the README.

**Edges (implemented):** `subtopic_of` (subtopic → topic) and `spoke_on` (card → subtopic). They express membership only. They are stored child → parent, but the layout should still run left to right (§4).

**Speaker keys and escaping:** free-form parts (`topic_id`, `turn_id`, claim ID) are percent-encoded, so `/` and `:` can't collide. Subtopic and name keys are slugs. The speaker key is one of:
- `<member_id>` for a known member;
- `unknown-turn-<turn_id>` for an unknown speaker (one temporary identity per intervention, label "Unknown speaker");
- `name-<slug>` for a named speaker without a member ID, such as `name-mr-speaker`.

### Grouping and summaries (legacy claim input; chunks are placed directly, see §1)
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
- **Offline:** `uv run python -m despatch.graph --in <file|-> [--inputs chunks|claims] [--out F] [--snapshot F] [--provider auto|mistral|fallback] [--timeout S] [--drain-timeout S]`. Patches are written to stdout in emission order.
- **Hub:** `uv run python -m despatch.graph --hub [URL]` (default `$DESPATCH_HUB_URL`). It subscribes to `GET /stream?types=turn,chunk` (`types=claim` with `--inputs claims`), posts every patch to `POST /events` in order, and reconnects with backoff (1→30 s). It never reads `graph.patch`, so it can't loop on its own output. **It hasn't been tested against a real hub:** the SSE framing and the `/state` shape follow the README, and the parser accepts plain events or `{data: event}` envelopes. Alex, please confirm the framing.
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
- **The model path has never run against the API:** no `MISTRAL_API_KEY` in this checkout. On the 83-turn fixture every extraction and refresh call failed and fell back, and the run finished. The quality of real extraction, topics and subtopics, and the latency, are unmeasured. With `mistral-large-4` expect roughly one extraction call per chunk, plus summary refreshes.
- **The chunk schema is assumed:** the README `turn` shape. Confirm the real upstream fields. `DESPATCH_GRAPH_MODEL=mistral-small-latest` is the faster option.
- **The hub adapter hasn't been tested against a real hub** (none on `main` yet).
- **No post-debate analysis mode** (support/opposition, comparisons, argument relations). It's deliberately out of scope here.
- **No TTS** and no Workflows, persistence or embeddings.
- **The neutrality text check is a heuristic, not a guarantee.** The real guarantee is structural: no stance or relation data ever reaches the summarizer or the output (`test_10`).

## 6. Proposed README diff (for the team to agree; not applied)
1. **§4 Bloque 3, "Qué hace":** replace with: *"Mantiene en directo un mapa neutral **tema → subtema → diputado** con 3–4 viñetas de resumen por diputado y subtema. No clasifica posturas ni dibuja relaciones entre argumentos durante el debate; eso va a un modo de análisis posterior, elegido explícitamente."*
2. **§4 Bloque 3, tasks 2–3 and "Hecho cuando":** drop the live `check_status` and relations. New input: per-person chunks (`turn`), from which Block 3 derives topics and subtopics. New criterion: *"con `fixtures/turns_pmqs_2026-11-18.jsonl` genera nodos `topic`/`subtopic`/`mp` con viñetas respaldadas por citas literales y aristas de pertenencia, y `python -m despatch.graph.selftest` pasa."*
2b. **§2 diagram:** Block 3 consumes `turn` (per-person chunks) instead of `claim` for the live graph.
3. **§3 `graph.patch`:** keep the envelope and add: *"En modo directo (`mode: "live"`) los nodos son `topic`, `subtopic` y `mp` (tarjeta de un diputado dentro de un subtema, con `bullets`), y las aristas solo `subtopic_of` y `spoke_on`. Borrar un nodo borra sus aristas. `update_nodes` lleva el nodo completo."* Remove the line about Block 3 publishing `check_status` when a `check` arrives.
4. **§3 `claim` (optional, future):** a retraction event, for example `{"type":"claim.retract","id":…,"session":…}`, and an optional `revision` integer so late, stale replacements can be detected.
5. **§4 Bloque 4, dashboard:** in live mode, no stance or verdict badges and no argument cards with verdicts. The centre shows the left-to-right map (§4 above). Verdicts and comparisons go to the post-debate mode.
