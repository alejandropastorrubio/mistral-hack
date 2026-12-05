# Block 3 · Live graph (`despatch.graph`)

Domain judgment notes not captured by `selftest.py` or `despatch.contracts`:

- **Live scope:** maintain a strictly neutral `Topic -> Subtopic -> MP` membership map. Do not run or display stance classification, comparisons, verdicts, or rebuttal edges in live mode; post-debate analysis is explicitly out of scope.
- **Renderer handoff:** desktop layout runs left-to-right by `depth` (0/1/2), not edge direction. Map `parent` to `semantic_parent` rather than Cytoscape compound nesting so columns do not collapse into nested boxes; stack vertically on small screens. Preserve existing node positions, selection, and viewport across patches (provide an explicit Fit action rather than auto-refitting). Keep topic palette distinct from party identity colours.
- **Model selection:** default `DESPATCH_GRAPH_MODEL=mistral-medium-latest`. Avoid `mistral-large-4` in live placement (~100 s/call exceeds the 30 s budget) and `mistral-small-latest` (drops ideas).
- **Audio handoff:** TTS is out of scope here; serve audio URLs only when asset `content_version` matches current narration `content_version`.
