# Review fixtures (Stages 3–7)

An invented corpus (`BOE-A-2099-70xx`, audit date `20991201`, run `rv-2099`). Tests and offline CLI runs use it
to drive the model stages and live verification without network access or spend. Nothing here is real law.

## Files

| Path | What it is |
|---|---|
| `corpus.json` | §3.1 rows after Stages 1–2: `normas`, `relaciones`, `blocks` (`[identificador, id_bloque]`, loaded from `live/block/*.xml` through `xmltext.parse_bloque`), `external_docs` (AEAT page + CMS anchor), `flags` F1–F6, `snapshot`. `tests/audit_es/test_agents.py::build_review_db` loads it and writes Stage 2 triage (all survive). |
| `replies.json` | Model replies, `{"replies": {key: reply}}`, read by `agents.FixtureAdapter.from_file`. |
| `live/` | Recorded BOE/AEAT payloads served by `verify.FixtureLiveSource`. |

## Injecting model replies: `agents.FixtureAdapter`

```python
adapter = agents.FixtureAdapter.from_file("tests/audit_es/fixtures/review/replies.json")
guard = agents.BudgetGuard(conn, cap_usd=1000.0)
caller = agents.ModelCaller({"fixture": adapter}, {3: "fixture-sim/reader", 4: "fixture-sim/sceptic",
                                                    5: "fixture-sim/verify", 6: "fixture-sim/final"},
                            guard, prices={"fixture-sim/": (1.0, 2.0)})
```

Models whose ID starts with `fixture-sim/` route to the `"fixture"` adapter. Every call still goes through the
real budget path: reserve worst case → call → settle. Non-zero planning prices make spend show up in the ledger.

Keys are tried most specific first:

1. `"{stage}:{item_id}:{purpose}"`, where purpose is `reader` (stage 3), `sceptic` or `sceptic_retry` (stage 4),
   `quote_repair` (stage 5) or `adversary` (stage 6).
2. `"{stage}:{item_id}"`
3. `"{stage}:*"`

A reply can be:

- A JSON object, which is serialised as the model's text. Keys starting with `_` are stripped:
  - `_usage`: `{input_tokens, output_tokens}`. Without it, usage is estimated as chars/3.5.
  - `_model`: the model ID the provider reports.
- `{"_raise": "..."}`, which raises `InfraError`. The item stays incomplete and the worst-case cost stays counted.
- A list, consumed one entry per call. `3:F6` is `[{"_raise": "timeout"}, {...}]`, so the first Stage 3 pass
  leaves F6 incomplete and the second pass completes it.
- A string (raw text, for example to test fenced or invalid JSON) or a `ModelResponse`.

A missing key raises `InfraError` (the item becomes incomplete), never a silent default. You can also pass
`FixtureAdapter(callable)` with `callable(ModelRequest) -> reply`. `adapter.calls` records every `ModelRequest`.
`FixtureAdapter.from_dir(path)` merges every `*.json` in a directory that has a top-level `replies` mapping.

## Injecting live payloads: `verify.FixtureLiveSource`

```python
live = verify.FixtureLiveSource("tests/audit_es/fixtures/review/live", fetched_at="2099-12-02T08:59:00Z")
verify.run_stage5(conn, run_id, live=live, caller=caller, now=NOW)
```

Layout under `live/` (a missing file is an HTTP 404):

```
block/{identificador}/{id_bloque}.xml     /api/legislacion-consolidada/id/{id}/texto/bloque/{b}
indice/{identificador}.json               .../texto/indice   (fecha_actualizacion per block)
analisis/{identificador}.json             .../analisis       (posteriores / anteriores)
act/{identificador}/{p}.html              /buscar/act.php?id=…&p=…   (deep-link anchors)
sumario/{yyyymmdd}.json                   /datosabiertos/api/boe/sumario/{yyyymmdd}
external/{sha1(page url without #fragment)}.html    AEAT manual pages
failures.json (optional)                  {"block/BOE-A-…/a3": "timeout", "act/BOE-A-…/20990101": "503"}
```

A key listed in `failures.json` raises `LiveSourceError`. That is a transport failure, so the item becomes
incomplete. It is never treated as disproof. Malformed XML raises `BadPayloadError`, also incomplete.
`live.calls` records every request key, so tests can assert that each `(BOE_ID, p)` act page is fetched only once.

To override a single endpoint, wrap the source. `test_agents._Wrapped(live, block_xml=fn)` does this.
`test_novelty.StubBOE` is an in-memory `sumario`/`analisis` source with per-key payloads, statuses or exceptions.

## What each flag exercises

| Flag | Path |
|---|---|
| F1 | REF-DER, 7001 a5 → 7002 a12 (derogated). Survives every stage and is the published card. Stage 5 dedups act.php and applies the fallback `p` rule. |
| F2 | REF-DER from 7003 a1. 7003 is `Desactualizado`, so rule trap T09 discards it at Stage 4 with no model call. |
| F3 | The reader answers "no defect", so Stage 3 discards it. |
| F4 | Same root cause as F1 (same target block). It collapses into F1 at Stage 6 as `duplicate_of:<F1 id>`. |
| F5 | GUIA-CONTRADICTS (AEAT manual section a1…). The quote must lie in that CMS anchor's section. The adversary upholds the text. |
| F6 | The first reader call times out (incomplete), and the retry discards it. |

## Adding a case

1. Add the norm, blocks and flag to `corpus.json`, and the block XML and `indice` entry under `live/`.
2. Add replies under the keys above.
3. Load it with `build_review_db(tmp_path)` and assert outcomes with `ledger.item_states` and `ledger.funnel`.
   Do not count rows directly: attempts supersede earlier rows.
