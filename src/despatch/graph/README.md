# Block 3 · Live graph

A neutral live map of the debate:

```
Topic ─► Subtopic ─► MP card (name, party, photo, 1–4 summary bullets)
```

- **Input:** Block 2's `claim` events by default (one idea-splitting step for the whole system, and cards cite the shared `c_…` claim IDs). Block 3 owns the subtopics and the neutral card summaries. If Block 2 isn't running, `--inputs chunks` splits raw turns here instead.
- Claims are internal source material. They are never shown as their own level.
- Visible connections only express membership.
- Live mode never shows stance, for/against labels, verdicts, comparisons, votes or relations between arguments, and never computes them.

The output envelope (`graph.patch`) follows README §3. What changed in the output content, and everything Blocks 2 and 4 need, is in **[INTEGRATION.md](INTEGRATION.md)**.

## Watch it live (all verified)
```bash
uv run --no-sync python -m despatch.graph.live
```
Then open http://localhost:8765. The map builds itself as turns arrive: topics, subtopics and MP cards slide in, cards pulse when they update, and a change feed on the right lists each step. With no arguments it replays the synthetic demo turns (scripted extractor, no model).

```bash
uv run --no-sync python -m despatch.graph.live --follow _local/turns_live.jsonl
```
Follows a file that Block 1's transcription appends one `turn` per line to, and keeps checking it every 0.4 s. With `MISTRAL_API_KEY` set, each turn goes through Block 2 (`TurnAnalyzer`, claims with context notes) and then the graph. Without a key, the graph splits the turns itself (`--via graph`).

```bash
uv run --no-sync python -m despatch.graph.live --replay fixtures/turns_pmqs_2026-11-18.jsonl --speed 10
```
Replays the real session at 10× its audio timing.

### Test it live yourself (two terminals)
```bash
uv run --no-sync python -m despatch.graph.live --follow _local/turns_live.jsonl --simulate-latency 3-6
```
```bash
uv run --no-sync python -m despatch.graph.feed --to _local/turns_live.jsonl --speed 4
```
The second command writes the 83 real PMQs turns into the file one at a time, at their audio timing ×4, as a transcription would. Watch http://localhost:8765 build up. `--simulate-latency 3-6` adds Block 2's measured model delay to every call, so the async path behaves as it would with a key. Timings per turn are at http://localhost:8765/metrics. `feed.py` can also stress the reader: `--split-lines`, `--duplicate N`, `--correct N` (`pass: 2`), `--garbage N`, and `--format alonso`.

## Run (all commands verified)
```bash
uv sync --no-install-package pyaudio
```
(`pyaudio` needs PortAudio, which only the voice rehearsal uses. After `brew install portaudio`, a plain `uv sync` works.)

```bash
uv run --no-sync python -m despatch.graph.selftest
```

```bash
uv run --no-sync python -m despatch.graph --in fixtures/claims_example.jsonl --snapshot /tmp/graph_snapshot.json
```

```bash
uv run --no-sync python -m despatch.analysis fixtures/turns_pmqs_2026-11-18.jsonl -o /tmp/claims.jsonl
```

```bash
uv run --no-sync python -m despatch.graph --in /tmp/claims.jsonl --snapshot /tmp/graph_snapshot.json
```
(Block 2, then Block 3, on the real session. Both need `MISTRAL_API_KEY`.)

```bash
uv run --no-sync python -m despatch.graph --inputs chunks --in fixtures/turns_pmqs_2026-11-18.jsonl
```
(Fallback: split the turns here, without Block 2.)

```bash
uv run --no-sync python -m despatch.graph.e2e
```
(End-to-end trace over a synthetic 13-scenario fixture. Add `--provider mistral` to run the semantic checks on the real model.)

```bash
uv run --no-sync python -m despatch.graph.live_demo
```
(Watch the graph being built live: turns arrive at their audio timing, sped up 20×, and each new topic, subtopic and card, or each update, is printed as it happens. Without a model it uses the scripted test extractor on the synthetic turns. Add `--provider mistral --in fixtures/turns_pmqs_2026-11-18.jsonl` for the real session.)

```bash
uv run --no-sync python -m despatch.graph.review
```
(Replay all 83 real turns and write `demo/review_sheet.md`, a manual review sample with deterministic checks. Semantic results stay PENDING without `--provider mistral`.)

- Patches go to stdout and diagnostics to stderr.
- `--provider auto` uses Mistral (extraction and summaries) when `MISTRAL_API_KEY` is set. Otherwise it uses the no-model fallback: chunks go to "Unsorted speech" as verbatim excerpts, and claims go to "General discussion". Set the model with `DESPATCH_GRAPH_MODEL` (default `mistral-medium-latest`, which Block 2 measured at about 3–6 s per intervention; `mistral-large-4` took about 100 s, far over the 30 s timeout).
- Hub mode is `--hub [URL]`. It is written but has **not been run against a real hub**.

The sample output in [demo/](demo/) was generated from the fixtures with no model (`turns_*` from the 83 real turns, `claims_*` from the claim fixture).

## Files
| File | Role |
|---|---|
| `models.py` | `claim` input model, collision-safe IDs, speaker identity |
| `extraction.py` | Chunk input model, structured extraction (`MistralExtractor`, `FallbackExtractor`), evidence validation |
| `taxonomy.py` | Topic and subtopic IDs owned by the application: reconciliation and caps |
| `chunks.py` | Chunk pipeline: queue, stale checks, replacing contributions, re-attribution |
| `summarizers.py` | Subtopic placement and summaries: `FallbackSummarizer`, `MistralSummarizer` |
| `engine.py` | `LiveGraph`: state per session, background refinement, diff patches, snapshot, narration |
| `reducer.py` | Reference reducer for consumers |
| `render.py` | Cytoscape element mapping example for Block 4 |
| `hub.py` | SSE parser and hub adapter |
| `__main__.py` | Command-line interface |
| `fidelity.py` | Source-fidelity heuristics for figures (units, period, forecast, %/pp, scope, self-corrections) |
| `live_demo.py` | Terminal replay showing the graph being built turn by turn |
| `review.py` | Full-transcript replay and manual review sheet |
| `feed.py` | Live-test sender: writes turns into a file one by one, with optional duplicates, corrections, half-written and malformed lines |
| `live.py` + `viewer/index.html` | Live runner (follow a turns file or replay one, then Block 2, then the graph) and the animated local map (standard library only) |
| `salience.py` | Salience gate: visible / held / filtered / merged before anything reaches the map (rules, conservative heuristic, model verdict on the placement call) |
| `selftest.py` | 63 offline checks, including the correctness pack, context, membership, ledger, fidelity and the salience gate |
| `e2e.py` | End-to-end trace over `demo/e2e_synthetic_turns.jsonl`, with plumbing and semantic results |
| `INTEGRATION.md` | Contracts, renderer and design handoff, proposed README diff |
| `PROMPT.md` | The implementation prompt this module follows |
