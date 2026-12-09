# Live Bill and statute connector plan: clause-exact, point-in-time legal evidence for live fact-checks

Status: **design, ready for implementation** (December 2026).
Inputs this plan already absorbed:
- the Marx codebase audit (Wave 1A) at commit `e8b5ccd`;
- live HTTP probes of the official APIs (Wave 1B) on 2026-12-08: UK Bills API, legislation.gov.uk, i.AI Lex, BOE consolidated legislation API, congreso.es;
- the Wave 3 senior architecture & invariants review (`4 Critical, 9 High, 13 Medium, 6 Low`), fully absorbed. Every finding (C1–C4, H1–H9, M1–M13, L1–L6) is resolved in the body below. The resolution index at the end maps each finding to where it is fixed.

Line references are from commit `e8b5ccd` and may drift. Where an API behaviour was **not** probed, this plan says so and gives the spike that pins it.

## Goal

When a speaker says "Clause 44(6)(b) lets ministers…", "section 86 of the Online Safety Act already requires…", or "el artículo 18 de la Ley 12/2023 obliga…", Marx/Arco should check the claim against the **exact provision as it stood on the sitting date**. Never today's version, and never a search snippet. It should do this:
- **deterministically**: a parser and official APIs, no model guessing which section is meant;
- **within the live budget**: under 100 ms for a provision the pre-sitting warm-up already fetched, and a few seconds on a cold fetch;
- **without hindsight**: nothing published, amended, commenced or decided after `as_of` enters evidence, including retroactive amendments and data cached by a later sitting's preload;
- **with a second read**: a decisive "contradicted" or "misleading" legal verdict is re-read sceptically before it ever reaches the screen;
- **inside Render's 512 MB**: no new heavy dependencies, byte-capped caches, no bulk legal text in hub events.

Out of scope:
- bypassing Cloudflare (Commons prints on `publications.parliament.uk` and `bills.parliament.uk`) or Akamai (`congreso.es`). We never do this. Those documents come in by manual upload.
- devolved legislatures and Spanish regional law (`ambito` other than Estatal);
- languages or packs other than `uk` and `es` (ru/cn/intl keep their current path unchanged);
- dashboard UI beyond the optional `desk.*` keys listed in PR 3.

## Executive summary

Four pillars. Each one ships as one or more stacked PRs (see Pillar 4):

1. **Deterministic statute and clause resolver.**
   - A citation grammar for UK and ES provisions. A ref is accepted only when its surface form is found verbatim in the speaker's quote or turn.
   - Point-in-time connectors for legislation.gov.uk (CLML XML: Act sections, schedule paragraphs, SIs) and the BOE consolidated API, both guarded against retroactive amendments.
   - One `effective_as_of()` used by every retrieval path.
   - Fixes for the cutoff, cache, retract and restore gaps found in the audit.
2. **Pre-sitting live Bill intelligence.**
   - Resolve which Bills the sitting debates, before it starts.
   - Fetch the print and the tabled amendments, and index them clause by clause in a local SQLite file that stores **raw, dated observations**. The `as_of` gate is applied at read time, so one sitting's preload never leaks into another sitting's replay.
   - Ground "what the speaker says the Bill does" against the printed clause.
3. **Selective sceptical second reader.**
   - Runs only on decisive negative verdicts (`contradicted`, `misleading`) whose surviving source is backed by a legal evidence item, on both the UK and the pack path.
   - Holds the card while it reads: 3.5 s with a ~3,000-token bundle on UK Stage 1, 12 s on the single-stage pack path, 45 s deep.
   - Demotes to `context` with fixed neutral copy on timeout, soften or reject, so neither a false "contradicted" nor its draft wording ever flashes.
4. **Stacked PRs, wire contracts, fallbacks, tests.** Every new connector fails closed to the existing `gov.uk` / Exa / `web_search` / `library.py` path. Every contract change is additive.

### End-to-end architecture

```mermaid
flowchart TD
  A["Sitting discovery (ParliamentLiveLog items, Parliament Now business, manual SessionConfig.bills, Desk binding)"] --> B["Pre-sitting Bill preloader (Runtime.start; covers /live/prepare, replay and batch)"]
  B --> C["Statute index (_local/statute/index.sqlite3, WAL: raw dated observations)"]
  D["Live turn to analyzer: claim (quote, argument, ContextNote term/kind) + turn text"] --> E["Deterministic citation resolver (statute/cite.py, verbatim-located refs only)"]
  C -- "SQLite read, as_of gate at read time (worker may be a separate OS process)" --> E
  E --> F["Point-in-time connectors (legislation.gov.uk CLML, BOE consolidada; bounded_get, own UA, no auto-redirect)"]
  F --> G["Retrieval merge (≤ 3 legal items + gov_search, library, divisions, votes, Exa or web_search, pack documents)"]
  G --> H["Editor (UK quick or primary, pack fast editor; EditorSource schema, no legal fields)"]
  H --> I{"Draft is contradicted or misleading AND a surviving source's evidence item has legal metadata?"}
  I -- "yes" --> J["Sceptical second reader (UK Stage 1 3.5 s / pack 12 s / deep 45 s)"]
  I -- "no" --> K["guard_verdict (legal metadata from evidence, MAX_QUOTE_CHARS) + apply_source_policy"]
  J --> K
  K --> L["stamp_check (RevisionTracker: revision, source_hash)"]
  L --> M["Hub POST /events, SSE /stream, fold() (drops checks for retracted claims), dashboard and translator"]
```

**Worker topologies.** The fact-check worker runs in two shapes, and the plan works in both:
- **In-process**: an `asyncio` task in the web server (`server.py:1099-1105`, `DESPATCH_FACTCHECK=1`).
- **Separate OS process**: `python -m despatch.factcheck.worker` (`benchmark.py:63`, `worker.py:1045`), talking to the hub over HTTP only.

The worker has no handle on `Runtime` and **cannot** await `Runtime.bills_ready`. It reads Bill bindings, clauses and amendments only from SQLite (`session_bill`, `provision`, `amendment`), opened in WAL mode with `busy_timeout`. If a session has no `session_bill` rows, it may call `preload.ensure(session)` in the background, never awaited on the claim path. `Runtime.bills_ready` is a server/batch optimisation only.

**Invariants carried through every pillar**
- `ContextNote.explanation` is model prose. It is **never** evidence and **never** a search term (`test_worker.py:60-63`). `ContextNote.term` and `claim["argument"]` are model output too. A `CitationRef` is accepted only when its surface form is located verbatim (`analysis/postprocess.locate_quote`) in `claim["quote"]` or the bounded turn window. `argument` is used only to bind such a ref, never as an independent ref source.
- Legal metadata (`provision`, `as_of`, `legal_kind`, `legal_status`, the internal `legal` dict) always comes from the **evidence item**, never from model output. The editor's JSON schema has no legal fields (`EditorSource`).
- `as_of` is enforced when evidence is **read**, not only when it is fetched. The SQLite index stores raw dated observations, and `index.lookup()` gates every row against the asking claim's `as_of`.
- Bulk legal text never travels in hub events. The hub JSONL is replayed into RAM on start (`hub/store.py:182-192`), and snapshots are deep-copied per `/state` (`hub/store.py:155-156`). Only small `check.sources[]` entries (label, URL, a quote of 20–600 characters, provision ref) reach the hub.
- `claim` events are never republished to attach legal data, because `prechecked.fingerprint` (`prechecked.py:12-18`) would restart the check. Resolved citations live on evidence, not on the claim.
- `guard_verdict` (`worker.py:575-608`) stays the last gate. Every verdict, including second-reader revisions, passes it again.

## Verified baseline (`e8b5ccd`)

| Area | Where | What it means for this plan |
|---|---|---|
| Context notes | `analysis/models.py:18-38`; wire `contracts.py:79` | `ContextKind` already has `law`, `bill`, `decree`. `ContextNote` is `term, kind, explanation, confidence`, with no id, URL or `as_of`. It is a strict structured-output schema with no defaults, so we do **not** add fields to it. `term` is model output. |
| Context terms used in search | `retrieval.py:43-63` (`query_terms`) | UK only, kinds `{law, bill, report, policy, programme, institution}`. **`decree` is excluded.** `explanation` is ignored (test `test_worker.py:60-63`). |
| Worker topology | `server.py:1099-1105` (in-process task); `benchmark.py:63`, `worker.py:1045` (separate process) | The worker reaches the server only through hub HTTP. It cannot see `Runtime` state. |
| Worker subscription | `worker.py:1000`; test `test_worker.py:272` | `types=claim,session.reset`. **No `claim.retract`**: a retracted claim keeps running and publishes. The test asserts the exact string. |
| Worker HTTP client | `worker.py:996` | `User-Agent: DespatchFactCheck/0.1`. The server client (`Runtime.http`) is `Arco/0.1 (hackathon prototype)` (`server.py:109`) with `follow_redirects=True` (`:1095`). |
| Editor schema | `worker.py:52-59` (`Source`), `:625`, `:636`, `:646` (`Verdict.model_json_schema()`) | Every field on `Source` becomes part of the schema the LLM fills. |
| Revision stamping | `worker.py:49`, `:778-790`; `translate/schema.py:387`, `:439-473`; check fields `:60-72` | Every publish (`checking`, `reading`, quick, final) bumps `revision`. `source_hash` covers `summary`, `conclusion`, `sources[].{url,quote}`. |
| Fold | `live/server.py:167` (`_fold_with_meta`), retract handling at `:204-217`, checks keyed at `:218-226`, translation matching at `:288-335` | The latest revision wins per `claim_id`. A retract pops the check, but a check that arrives **after** the retract is stored again (`:218-226` never consults `retracted`). A translation attaches only on an exact `(revision, source_hash)` match. |
| Hub replay | `hub/store.py:182-192` (JSONL replay), `:155-156` (deep-copied snapshot) | Every stored event is held in RAM and replayed on restart. |
| Decisive verdicts | `contracts.py:16-17`, `:101-122`; `hub/store.py:47-54` | Decisive = `supported`, `contradicted`, `misleading`. Each needs at least one http(s) source URL, otherwise `_safe_check` downgrades it to `unverified`. |
| Allowlists | `packs/__init__.py:121-129` (`is_trusted_url`); `packs/uk.py:9-19`, `:83`; `packs/es.py:13-29`; `exa.py:17` | UK: `gov.uk` covers `legislation.gov.uk`; `parliament.uk` covers `bills.parliament.uk` and `bills-api.parliament.uk`; `hansard.parliament.uk` is excluded. ES: `boe.es`, `congreso.es`, `senado.es`, `gob.es`. Exa `DOMAINS` omits `un.org`. |
| Quote guard | `worker.py:575-608`, `_strip_html` `:175`, `_norm_quote_text` `:181`, `MIN_QUOTE_CHARS` `:152` | Drops a citation for: unknown URL, `[...]`, under 20 characters, or no verbatim match against the **excerpt** supplied. There is **no maximum length**. `valid` is a dict keyed by URL, so two evidence items with the same URL overwrite each other. |
| Excerpts | `retrieval.py:73-87` (`relevant_excerpt`) | Overlapping windows (step `width-200`) are joined with `" [...] "`. Adjacent selected windows duplicate the overlap and insert `[...]` into contiguous text, so a quote that crosses the seam fails the guard. |
| Quote repair | `worker.py:796-800`, `:879-886` | One retry, on the pack path only. UK `investigate()` has none. |
| Existing reviewer | `worker.py:728-740` | UK Stage 2 (`retriever != "web"`), **all** decisive statuses including `supported`. `REVIEW_MODEL` (`mistral-large-4`), `DESPATCH_REVIEW_TIMEOUT_S=300`, then `guard_verdict`. Nothing comparable runs on Stage 1 or packs. |
| Stage 2 supersession | `worker.py:961-964` | The Stage 2 verdict replaces Stage 1, except that a final `unverified` never erases a sourced quick assessment (a decisive one is demoted to `context`). |
| Pack path | `worker.py:937-940` (in `process`) | One stage, `final=True`. There is no Stage 2 to rescue a demotion. |
| Fallback demotion pattern | `worker.py:722-726`, `:959-967` | Fallback-model or failed-Stage-2 decisive verdicts are demoted to `context` with their sources kept. The second reader reuses this pattern. |
| Cutoff gap 1 | `worker.py:266-276` (`search_results`), `:295-320`, `:690`, `:921-922`; `packs/uk.py:82` | UK has `require_dated_search_results=False`, and the `elif active.code != "uk"` branch skips the date check for UK, so **UK results are never date-filtered even when `as_of` is passed**. `deep_search` is called with no `as_of` at `:690` (web retriever) and `:922` (speculative). On Render `EXA_API_KEY` is unset, so this runs on every UK claim. |
| Cutoff gap 2 | `retrieval.py:66-70`, `:91`, `:139`; `library.py:48`, `:115`; `worker.py:682`; `packs/__init__.py:341-348` | The UK path reads `session_id[:10]`, while packs read `cfg.date`. A dossier import gets a new id with today's prefix but keeps the original `date` (`server.py:2691-2699`, `:2838`), so the two disagree. Media uploads (`server.py:1848`), tab sittings (`:1720`) and URL imports (`catalog.py:554`) default `date` to now. |
| Cutoff gap 3 | `worker.py:46-47`, `:524-548` | `fetch_cached` keys `source_cache` and `source_inflight` on the bare URL (300 s TTL) and ignores `as_of`. Tests patch both as dicts (`test_worker.py:150`, `test_packs.py`). |
| Cutoff gap 4 | `worker.py:459-521` | `fetch_source` returns the current page, with no in-page date validation. |
| Restore overwrite | `server.py:1414-1432`, `:2174-2180` | `_reset_session_state` publishes `session.reset`, so the worker clears `seen` (`worker.py:1016-1023`). The restored `claim` events are then re-processed, and `process()` publishes `checking` over the restored final verdicts. |
| Lifecycle hooks | `server.py:469-485` (`Runtime.start`), `:487-505` (`warm`), `:1434-1441` (`/live/prepare`, awaits `runtime(session)` at `:1438`), `:1029-1046` (`_submit_batch_job`, `await runtime(...)` at `:1035`), `:1049-1054` (`_on_imported_session` → `_submit_batch_job`) | `runtime()` runs `start()` for live, replay, `/live/prepare` and batch (including imports), so `Runtime.start` is the single preload hook. |
| Agenda | `feeds.py:36-68` (`FloorEntry`, `parse_label`, `kind="item"`, `"Debate - "` prefix), `:108-129` (`ParliamentLiveLog`), `:132-161` (`ParliamentNowFeed.parse` gives `business`) | Bill titles come from agenda items. |
| Session config | `live/sessions.py:63-187`; `load_imported` `:404-447`; `all_sessions()` `:448` | `all_sessions()` re-reads every imported JSON from disk on each call, and the worker calls it per claim (`worker.py:749`, `:756`, `:761`, `:918`). A JSON that fails `SessionConfig(...)` is skipped, so the session silently falls back to the UK pack. |
| Batch | `batch.py:588-641` (`run_batch_analysis`: transcribe `:624`, analyse `:634`), `:497-515` | Waits only `DESPATCH_BATCH_CHECK_WAIT_S=25` s for checks before the briefing. |
| Render profile | `render.yaml` (free plan, ephemeral disk); `pyproject.toml` | No `lxml` or `defusedxml`. `httpx` 0.28.1 is imported directly (`worker.py:17`, `retrieval.py:10`) but only arrives transitively. |
| RAM risks | `worker.py:46`, `:539-542` (`source_cache`: 256 × up to 2,000,000 chars); `library.py:43` (`_documents` unbounded); `worker.py:480-486` (10 MB buffered body) | Worst case `source_cache` alone is about 512 MB, the whole instance. `TextExtractor`, `decode_bytes` and `relevant_excerpt` run on the event loop. |
| i18n guard | `web/test_i18n.mjs:256-341` (legacy SHA-256 `ae4703ea…` at `:340`, `added` at `:275`) | Backend PRs never touch `web/i18n.js`. Any future UI string uses `desk.*` or `settings.*`, or is registered in `added` for en/es/ru/zh. |

## Pillar 1: Deterministic statute and clause resolver (UK + ES)

### 1.1 New modules

All new modules are stdlib plus the existing `httpx` and `pypdf`.

| Module | Responsibility |
|---|---|
| `factcheck/asof.py` (PR 1) | `AsOf` dataclass and `effective_as_of(claim, session)`. Shared by every path. |
| `factcheck/cache.py` (PR 1) | `ByteLRU`: byte-accounted LRU with TTL that implements `collections.abc.MutableMapping` (so `patch.dict` in existing tests keeps working). Replaces `source_cache` and bounds `library._documents`. (`source_inflight` stays a dict but shares the new key.) |
| `factcheck/statute/__init__.py` (PR 2) | `legal_evidence(client, claim, session, as_of, *, turn: str = "", budget_s) -> list[dict]` facade, legal-evidence caps, plus feature flags. |
| `factcheck/statute/cite.py` (PR 2) | Citation grammar and `refs_for_claim(claim, session, active_bills, turn: str = "")`. |
| `factcheck/statute/http.py` (PR 2) | `bounded_get()` (byte cap, `Accept`, per-request UA, `follow_redirects=False` with every hop validated, timeout) and per-host `CircuitBreaker`. |
| `factcheck/statute/xmlsafe.py` (PR 2) | Encoding and DOCTYPE/ENTITY rejection, then `xml.etree.ElementTree` parsing in `asyncio.to_thread`. |
| `factcheck/statute/uk_legislation.py` (PR 2) | legislation.gov.uk point-in-time fetch (sections, schedule paragraphs, SI provisions) and CLML extraction. |
| `factcheck/statute/boe.py` (PR 2) | BOE norm lookup, `AAAAMMDD` parsing and `as_of` block/version selection. |
| `factcheck/statute/bills.py`, `akn.py`, `index.py`, `preload.py` (PR 3) | Bills API, Akoma Ntoso clause extraction, SQLite index with read-time gating, pre-sitting warm-up and `preload.ensure`. |
| `factcheck/second_reader.py` (PR 4) | Selective sceptical second reader. |
| `factcheck/statute/lex.py`, `defects.py` (PR 5) | Optional Lex discovery and Bill drafting cues. Both off by default. |

### 1.2 Citation grammar and parser (`statute/cite.py`)

```python
@dataclass(frozen=True)
class CitationRef:
    jurisdiction: Literal["uk", "es"]
    instrument: Literal["bill", "act", "si", "ley", "lo", "rdl", "rd", "rdleg"]
    title: str | None          # "Online Safety Act 2023", "Ley 12/2023" (normalised display form)
    year: int | None
    number: str | None         # Act chapter / SI number / "12/2023"
    path: tuple[str, ...]      # ("section","86","1","e") | ("clause","44","6","b") | ("schedule","3","paragraph","2")
                               # ("regulation","5") | ("article","4") | ("rule","3") | ("article","18") | ("disposicion","adicional","3")
    surface: str               # exact text located verbatim in quote or turn; logs and labels only
    origin: Literal["quote", "turn", "sitting_bill"]   # where the surface was located (or the sitting Bill it bound to)
```

**Grammar.** These are case-insensitive regexes, compiled once. Ordinals and roman numerals are normalised: "segunda" → 2, "tercera" → 3, `bis`/`ter` kept as suffixes.

| Family | Accepted surface forms (examples) | `path` |
|---|---|---|
| UK Bill clause | `Clause 44`, `clause 44(6)(b)`, `cl. 44(6)`, `new clause 12` (amendment), `Clause 44, subsection (6), paragraph (b)` | `("clause", n, sub…)` |
| UK Act section | `s.86(1)(e)`, `s 86`, `section 86(1)(e) of the X Act 2023`, `sections 86 to 88` (expands to the first section, plus a `range` hint) | `("section", n, sub…)` |
| UK schedule | `Schedule 3 para 2`, `Sch. 3, paragraph 2(1)`, `paragraph 2 of Schedule 3` | `("schedule", n, "paragraph", m, sub…)` |
| UK SI | `SI 2024/123 reg. 5`, `S.I. 2024 No. 123, regulation 5`, `the X Regulations 2024, reg 5`, `the X Order 2024, article 4`, `the X Rules 2024, rule 3` | `instrument="si"`, `("regulation"\|"article"\|"rule", n, sub…)` |
| UK Act title | `[A-Z][\w() ,'-]{2,80} Act (\d{4})` (with `c. N` when given) | sets `title`, `year`, `number` |
| ES ley | `Ley 12/2023`, `la Ley 12/2023, de 24 de mayo`, `art. 18 de la Ley 12/2023`, `artículo 18.2.a)` | `instrument="ley"`, `("article", "18", "2", "a")` |
| ES orgánica | `LO 3/2018`, `Ley Orgánica 3/2018`, `LOPDGDD` (acronym table: a short, versioned dict) | `instrument="lo"` |
| ES decreto-ley | `RDL 5/2023`, `Real Decreto-ley 5/2023` | `instrument="rdl"` |
| ES decreto | `RD 1/2024`, `Real Decreto 1/2024`; `RDLeg`/`Real Decreto Legislativo 2/2015` | `rd` / `rdleg` |
| ES dispositions | `disposición adicional tercera`, `DA 3ª`, `disposición transitoria única`, `disposición final segunda`, `disposición derogatoria` | `("disposicion", "adicional", "3")` |

**Ref sources.** `refs_for_claim(claim, session, active_bills, turn="")`. The `turn` argument is the turn text (`(turn or {}).get("text", "")`), passed down from `legal_evidence(..., turn=...)`.
1. **Locate.** Run the grammar over `claim["quote"]` and over a bounded window of `turn`: at most 600 characters centred on the quote's position, found with `locate_quote`. Only these two texts can **produce** a ref. The window catches "it" references like "Clause 44 of **this** Bill".
2. **Nominate.** `claim["context"]` notes with `kind in {"law","bill","decree"}` contribute `note["term"]` only as a *candidate*. A candidate becomes a ref only if its provision and title surface forms are located verbatim (`locate_quote`) in the quote or the turn window. Otherwise it is dropped and logged `note_unlocated`.
3. **Bind.** A provision located in step 1 with no title in the same text may take its title from, in order: the same text, `claim["argument"]`, or the sitting's Bill context (`active_bills`, Pillar 2). `argument` never produces a ref on its own. A bare `Clause 44` with no title binds to the sitting's single active Bill. With several active Bills, it binds only if the current agenda item names exactly one of them. Otherwise the ref is dropped (fail closed).

`note["explanation"]` is never read. Unit tests assert that a note whose explanation contains `s.99 of the Fake Act 2020` yields no ref, that a note `term` absent from the quote and turn yields no ref, and that a citation present only in `argument` yields no ref.

**Disambiguation rules** (deterministic, no model):
- A section ref with no Act title binds to the nearest preceding Act title in the same input, then to the bind order above. Otherwise it is dropped.
- A clause ref binds to a Bill; a section ref binds to an Act. Speakers often say "section" of a Bill. If the bound title ends in "Bill", `section` is rewritten to `clause` and `surface` keeps the original text.
- At most **3 refs per claim** (live budget). Order: explicit title+provision, then provision bound to the sitting Bill, then a title-only Act (resolved to its interpretation section only if the claim is about a definition).

**UK Act title → `(type, year, number)`:**
- First: the sitting index (Pillar 2). AKN Bill XML cross-references to amended Acts, *if present* in the print, give exact `ukpga/YYYY/N` targets.
- Second: a bundled, versioned seed table `statute/uk_acts.json`. It holds about 300 frequently cited Acts and SIs, is under 40 KB and is generated by a script in PR 2.
- Third (pre-sitting only, never in the hot path): a legislation.gov.uk title search. **This was not probed in Wave 1B.** PR 2 starts with a 30-minute spike to pin its URL and latency. If it is unsuitable, title-only refs fall back to the existing search path.

**ES norm → BOE id**, via `boe.find_norm(instrument, number, year)`:
- Query: `query={"query":{"query_string":{"query":"numero_oficial:12/2023 and rango@codigo:1300 and ambito@codigo:1"}}}`. **`ambito@codigo:1` (Estatal) is mandatory.**
- `rango@codigo`: Ley = `1300` (probed). For `lo`, `rdl`, `rd` and `rdleg`, the codes are pinned in PR 2 from the BOE auxiliary `rangos` table and frozen into a test fixture. Until a code is pinned, the **safe fallback query** is `numero_oficial:N/YYYY and ambito@codigo:1`. A result is accepted only if exactly one hit has a `rango.texto` matching the parsed instrument (`"Ley Orgánica"`, `"Real Decreto-ley"`, …). Zero or several hits: no ref (fail closed).
- Never send unknown query parameters: the API returns 400.
- Results are cached in `ByteLRU` for 24 h keyed by `(instrument, number)`. Norm identity does not depend on `as_of`.

### 1.3 Zero-hindsight `as_of` contract

**One function decides the cutoff** (`factcheck/asof.py`, PR 1):

```python
@dataclass(frozen=True)
class AsOf:
    date: str | None                 # ISO YYYY-MM-DD; None = no cutoff known (legacy ad-hoc claims)
    live: bool                       # the sitting is being captured live right now
    source: Literal["as_of", "date", "session_id", "none"]

def effective_as_of(claim: dict, session: SessionConfig | None) -> AsOf:
    # date: 1. session.as_of (new optional field, Desk-settable), 2. session.date, 3. claim["session"][:10], 4. None
    # live = bool(session and (session.live or session.mic or session.tab_audio)) -- ONLY this.
    # Never derived from date == today: a historical recording uploaded today is a replay, not live.
```

Every consumer switches to it:
- `retrieval.gov_search` (`:91`), `parliament_votes` (`:139`), `library.library_for` (`:48`, keyed by `as_of.date`, not the id prefix), `library.divisions` (`:115`), `payload_for` "sitting" (`worker.py:682`), `search_results` (`worker.py:266-276`), and `exa.py` (`session_date` import);
- `Pack.cutoff_for` (`packs/__init__.py:341-348`) becomes a thin wrapper over it.

**Imported recordings.** Media uploads, tab sittings and URL imports keep `date = now` as they do today. A new optional `SessionConfig.as_of` lets the Desk set the real sitting date of an old recording. Until it is set, those sittings are evaluated as of the import date, and the source line says "Sources up to <date>" (backend string, `messages.py`). They are never `live` unless captured by mic or tab audio, so the replay rules (undated web results dropped, strict Bills dates) apply.

**Per-source rules.** Every rule fails closed: when in doubt, the item is excluded and logged with a reason code. "Replay" means `as_of.live is False`.

| Source | Admit only if | Fail-closed cases |
|---|---|---|
| legislation.gov.uk provision | Fetched point-in-time under the path rules below. The validity window comes from the **nearest ancestor-or-self element carrying `RestrictStartDate`/`RestrictEndDate`** (`P1group`, `P1`, `Pblock`, `Part`, `Schedule`, …), with `RestrictStartDate <= as_of` and (no `RestrictEndDate` or `RestrictEndDate > as_of`). For `/enacted` and `/made`, the window is `ukm:EnactmentDate` / `ukm:Made` `<= as_of`. `Status` is not `Repealed` or `Prospective` (otherwise admitted **only** as a labelled `legal.status` fact, which the second reader can use). No applied effect in the provision's `<Commentaries>` comes from an instrument dated after `as_of` (otherwise `retrospective_effect`, see below). | **404 HTML** for a date before enactment or insertion: the provision did not exist on `as_of`. Record `absent`, **never** fall back to current text. **500 HTML**: we never send an unvalidated date; `date.fromisoformat` runs first. A **future date** silently clamps to current, so we never request a date after today; on live sittings `as_of = today` is fine, but the `Restrict*` check still applies. **Never** fetch the full-Act `/data.xml` (5.9 MB) or an undated `/data.xml` (silently current). `Match="false"` or non-empty `ukm:UnappliedEffects` sets `legal.unapplied_effects=True`; the text is admitted but flagged for the second reader. **Several territorial-extent alternatives** of the same provision (e.g. `E+W` and `S` versions): no evidence (`extent_ambiguous`). |
| legislation.gov.uk retrospective effect | An applied amendment whose amending instrument (from `<Commentary>` → `<Citation Year Number Class>`, plus its date when present) postdates `as_of` means the "as at `as_of`" text was rewritten with hindsight. Set `legal.retrospective_effect=True`. When only a year is known and it equals `as_of`'s year, treat it as postdating (fail closed). | The provision is admitted **only** as labelled context or notice ("text as later amended with retrospective effect"). It can never back a decisive verdict (enforced in `guard_verdict`, 1.4). |
| BOE consolidated norm | Every BOE date is `AAAAMMDD`; parse it with `datetime.strptime(s, "%Y%m%d").date()` and compare against `date.fromisoformat(as_of)`. Never compare raw strings. `/metadatos`: `fecha_publicacion <= as_of`. If `fecha_vigencia > as_of`, the norm is in *vacatio legis*: admitted only as a labelled "published, not yet in force" fact. If `estatus_derogacion` is set with a date `<= as_of`, the norm is repealed. | No hit, an ambiguous hit, or an unparseable date: no evidence. |
| BOE block (`<bloque>`) | Steps 1–6 below. | No version qualifies: `absent` (if published but not in force: `vacatio`). |
| Bills API publication | `publication.displayDate[:10] <= as_of` **and** AKN `FRBRdate <= as_of`. **Live-sitting exception:** `displayDate` was observed future-dated by +1 day (e.g. `2026-12-09` on 2026-12-08). On a live sitting, a print is also admitted when our own preloader recorded `first_seen_utc <= sitting_end_utc` for it (`sitting_end_utc` = now while the sitting runs). Replays use the strict rule only. | Neither date rule holds: excluded. Commons print reachable only via Cloudflare: `needs_upload`. |
| Bills API amendment | Amendments carry **no date field**. Stored raw (no stripping at write time); gated at read time by `index.lookup()`. **Replay:** admit only if the amendment's stage's **last** `stageSittings[].date[:10] <= as_of`, **or** the amendment appears on an amendment-paper publication whose `displayDate[:10] <= as_of`. **Live:** admit only if `first_seen_utc <= sitting_end_utc`. `decision` and `decisionExplanation` are shown only when `decision_sitting_date < as_of` (a same-day decision cannot be shown to precede the claim). Unknown decision sitting: decision hidden. | Anything else: excluded. A mid-stage replay whose only evidence is a stage that ends after `as_of` gets no amendments. Commons amendment papers are Cloudflare-only, so they cannot satisfy the paper rule. |
| Manually uploaded print (Desk) | The operator binds `bill_id`, `print_label`, `published_on`; `published_on <= as_of` is enforced server-side. The provenance `uploaded_by_operator` is shown in the source label. | No `published_on`: rejected at upload (400). |
| Mistral `web_search` / Exa (existing) | PR 1: `search_results(..., as_of=...)` filters UK results too. The `elif active.code != "uk"` branch (`worker.py:266-276`) becomes `elif as_of:` for every pack, and both UK `deep_search` call sites (`worker.py:690`, `:922`) pass `as_of`. A dated item with date `> as_of` is dropped. On a replay, **undated items are dropped** (the replay can't prove they predate the sitting). When live, undated items are allowed, since nothing can be from the future. | Same as today when `as_of.date is None`. |
| `fetch_cached` page content | `source_cache` and `source_inflight` are both keyed by `(url, as_of.date if not as_of.live else None)`. Connector items arrive with `text` pre-filled and never go through `fetch_source`. | Generic pages: unchanged. Gap 4 (current pages) is mitigated by preferring the dated connectors; it is not fully closed for arbitrary pages. |
| i.AI Lex (PR 5, flag off) | Never admitted. A Lex hit is only a *candidate* `(type, year, number, provision)` that must be re-fetched from legislation.gov.uk point-in-time under the rules above. | No `as_of` parameter and a stale corpus (`valid_date 2026-02-05`): never cited, never trusted for status. |

**legislation.gov.uk path rules** (`uk_legislation.path_for(ref, as_of, as_passed)`):

| Instrument / provision | Point-in-time (default) | As passed (claim explicitly about the original text) |
|---|---|---|
| Act section | `/{type}/{y}/{n}/section/{s}/{as_of}/data.xml` | `/{type}/{y}/{n}/section/{s}/enacted/data.xml` |
| Act schedule paragraph | `/{type}/{y}/{n}/schedule/{sch}/paragraph/{p}/{as_of}/data.xml` | `/{type}/{y}/{n}/schedule/{sch}/paragraph/{p}/enacted/data.xml` |
| SI regulation / article / rule | `/{type}/{y}/{n}/{regulation\|article\|rule}/{r}/{as_of}/data.xml`, **only after the PR 2 spike** confirms point-in-time revisions for SIs | `/{type}/{y}/{n}/{regulation\|article\|rule}/{r}/made/data.xml` (SIs have no `/enacted`) |

Until the SI spike lands, SI provisions are fetched `/made` only, admitted only when `ukm:Made <= as_of`, labelled "as made; later amendments not shown", and **never** used for a decisive verdict unless the claim is about the SI as made.

**BOE `as_of` block and version algorithm** (`boe.select_version(bloque_xml, metadatos, as_of)`). All dates are parsed from `AAAAMMDD` first (`datetime.strptime(s, "%Y%m%d").date()`).
1. **Norm gate.** From `/metadatos`, apply the norm rules in the table above.
2. **Block expiry, with the `vacatio_gap` check first.** If the block has `fecha_caducidad` and `as_of >= fecha_caducidad`:
   - Context: in Código Penal `a183ter`, `fecha_caducidad` equals the amending law's `fecha_publicacion`, 30 days *before* its `fecha_vigencia`. During that gap the old wording was still in force.
   - Resolve the amending norm through `/analisis` (*referencias posteriores*): the entry whose amending norm has `fecha_publicacion == fecha_caducidad`. Fetch that norm's `/metadatos` for its `fecha_vigencia` (cached 24 h by norm id).
   - Only if exactly one amending norm is identified **and** `as_of < fecha_vigencia(amending)`: keep the prior in-force wording (step 3–4 over versions with both dates `<= as_of`) and set `legal.vacatio_gap=True`, so the label reads "texto vigente; modificación publicada pendiente de entrada en vigor".
   - Otherwise (no match, several matches, a fetch failure, or `as_of >= fecha_vigencia(amending)`): exclude the block as `absent`.
3. **Filter versions.** Keep `<version>` elements with **both** `fecha_publicacion <= as_of` **and** `fecha_vigencia <= as_of`. A version published after `as_of` with a retroactive `fecha_vigencia` is never admitted. If none qualify but some have `fecha_publicacion <= as_of`, the result is `vacatio`. If none have that either, the result is `absent`.
4. **Sort the survivors explicitly** by `(fecha_vigencia, fecha_publicacion, doc_index)` and take the maximum. Document order is not chronological (Código Penal `a181`, `a183`), and `fecha_vigencia` can repeat (`a274`).
5. **Clean the text.**
   - A version whose text is `(Suprimido)` or `(Derogado)` means "no longer in force": `legal.status="repealed"`.
   - Drop base64 `<img>`.
   - Render `<blockquote>` editorial notes as separate bounded lines prefixed `Nota:`. They are never merged into article text, so a quote can't straddle them.
   - Convert HTML to text with the same `_strip_html` normalisation as `guard_verdict`.
6. **Canonical URL:** `https://www.boe.es/buscar/act.php?id={BOE-A-…}#{bloque_id}` (e.g. `#a18`). The fragment makes each block a distinct evidence key. The probed form is the default. A dated `act.php` variant is **not probed**; PR 2 may adopt it only after a fixture proves it.

**BOE endpoints** (from the probes):
- JSON works only on search/list, `/metadatos`, `/analisis` and `/texto/indice`. `/texto/bloque/{id}` **requires `Accept: application/xml`** (JSON returns 400).
- Never fetch the full `/texto` (2.5 MB for Código Penal).
- Never use the ELI `/con/{YYYYMMDD}/spa/xml`: it returns 200 with an HTML error page. Assert `content-type` and a root element of `<response>`.

**legislation.gov.uk extraction** (`uk_legislation.fetch_provision`):
- Every request goes through `bounded_get`, which sets `User-Agent: DespatchFactCheck/0.1` **per request**. It never inherits the client's default, because the preloader may be handed `Runtime.http` (`Arco/0.1`). With no or an unexpected UA the site returns 404, which would otherwise be misread as "did not exist".
- To tell the two 404s apart, a 404 is interpreted as `absent` only if the request carried our UA and returned a 404 HTML document whose `<title>` is the legislation.gov.uk not-found page. A missing UA is a bug caught by tests.
- Read the validity window from the nearest ancestor-or-self element carrying `Restrict*` (above), **not** from the root `<Legislation>`. Also read `Status`, `Match`, `RestrictExtent`, `ukm:UnappliedEffects/ukm:UnappliedEffect`, and the `<Commentaries>`/`<Citation>` entries referenced from inside the fetched provision.
- Take text from `Body` / `ScheduleBody` / `Schedule` → `Pblock` / `P1` / `P2` / `P3` / `Text`. A provision without `P1group` is handled the same way. Subsection numbers are kept as `(1)`, `(2)(a)` markers so the second reader can point at them.
- Citation URL: the human point-in-time page for the XML we read, plus a fragment, e.g. `https://www.legislation.gov.uk/ukpga/2023/50/section/86/2026-12-08#section-86`.

### 1.4 Hooks into existing code

| File | Change | PR |
|---|---|---|
| `retrieval.py:46` | Add `"decree"` to the kinds set. Still `note["term"]` only. | 1 |
| `retrieval.py:73-87` | `relevant_excerpt`: **merge selected windows whose spans overlap or touch** before joining, so contiguous source text never contains `[...]`. Unit test: a quote crossing a 1000-character boundary in a 3-window text survives `guard_verdict`. | 1 |
| `retrieval.py:66-70`, `:91`, `:139`; `library.py:48`, `:115`; `exa.py` | Use `effective_as_of()`. Keep `session_date` as a deprecated shim for tests. | 1 |
| `worker.py:266-276` (`search_results`) | Replace `elif active.code != "uk"` with `elif as_of:` so UK results are date-filtered; apply the undated-drop rule when `as_of.live is False`. | 1 |
| `worker.py:295-320`, `:690`, `:922` | `deep_search(mistral, claim, *, as_of: AsOf)` passes `as_of` into `search_results`. **Both** call sites (`:690` web retriever, `:922` speculative) pass it. | 1 |
| `worker.py:46-47`, `:524-548` | `source_cache = ByteLRU(max_bytes=DESPATCH_SOURCE_CACHE_MB*2**20, ttl_s=300)`; `source_inflight` stays a plain dict. Both keyed by `(url, as_of.date if not as_of.live else None)`. Stored text capped at 400,000 characters (was 2,000,000 at `:516`). | 1 |
| `worker.py:503-512` | Offload `TextExtractor`, `decode_bytes` and long `" ".join(...split())` to `asyncio.to_thread` when `len(raw) > 256 KiB`. | 1 |
| `library.py:43` | `_documents` becomes a `ByteLRU` (16 MB). On a miss it refetches through `document()` as today. | 1 |
| `worker.py:575-608` (`guard_verdict`) | Add `MAX_QUOTE_CHARS = 600`. A longer quote is trimmed to its longest verbatim prefix of ≤ 600 characters ending on a word boundary (still ≥ `MIN_QUOTE_CHARS`), otherwise dropped (`too_long`). | 1 |
| `worker.py:52-59`, `:625`, `:636`, `:646` | **`EditorSource`** (`label`, `url`, `quote` only) becomes the model-facing source type: `Verdict.model_json_schema()` uses `list[EditorSource]`, so the LLM cannot emit `legal_status` or any legal field. The internal `Source` gains `provision`, `as_of`, `legal_kind`, `legal_status` and an internal `legal: dict \| None` (not serialised to the wire). | 2 |
| `worker.py:575-608` (`guard_verdict`) | Copies `provision`, `as_of`, `legal_kind`, `legal_status` and `legal` **only from `valid[source.url]["legal"]`** (the evidence item), never from model output. A source whose `legal.retrospective_effect` is true never counts toward the decisive-source requirement: if only such sources survive, a decisive verdict becomes `context`. | 2 |
| `statute/__init__.py` (URLs) | Every legal evidence item has a unique canonical URL with a fragment: `#clause-44`, `#clause-44-slice-2`, `#amendment-12`, `#section-86`, `#schedule-3-paragraph-2`, `#a18`. `legal_evidence()` asserts uniqueness before returning, so neither `guard_verdict`'s `valid` dict nor the `investigate` dedupe can overwrite an item. | 2 |
| `worker.py:682` | `payload_for`: "sitting" = `as_of.date`. Add an optional `legal` metadata key per source (status, valid_from/to, provision, unapplied_effects, vacatio_gap, retrospective_effect), never inside `text`. | 1 (sitting), 2 (legal) |
| `worker.py:686-741` (`investigate`) | Merge `statute.legal_evidence(..., turn=turn_text)` into `primary`, after divisions and votes and ahead of library docs. **Legal caps:** at most **3** legal items per claim (clauses, sections and amendments combined), each ≤ **8,000** characters of whole-provision text (no windows; an overflowing clause is split into contiguous subsection slices with their own `#…-slice-N` URLs), and ≤ **20,000** characters combined. Legal items use their own slots, so divisions, votes, library and web sources keep theirs. | 2 |
| `worker.py:803-889` (`check_pack_claim`) | For `pack.code == "es"`, prepend `statute.legal_evidence(...)` to `candidates` under the same caps (pre-filled `text`, so `fetch_cached` is skipped at `:851`). Exclude legal items from `relevant_excerpt` at `:863`; they are already provision-bounded. | 2 |
| `worker.py:1000-1032` (`main`) | Subscribe to `claim,claim.retract,session.reset`. On `claim.retract`: cancel `tasks[key]`, pop `seen[key]`, publish nothing. **Updates the existing assertion at `test_worker.py:272`** (`"claim,session.reset"` → `"claim,claim.retract,session.reset"`). | 1 |
| `server.py:218-226` (`_fold_with_meta`) | Ignore a `check` whose `claim_id` is in `retracted` and has no live claim in `st["claims"]`. This closes the race where a check POST in flight before the cancel lands after the retract. | 1 |
| `worker.py:896-915` (`process`) + `server.py:1414-1432` | **Restore safety.** Every check `process()` publishes carries `claim_fp = fingerprint(claim)[:16]`. When `/state` already holds a check for this claim with `final is True`, `status != "checking"` and an equal `claim_fp`, return without publishing. `restore()` injects `claim_fp` into legacy snapshot checks from the matching claim in `mine` before `hub.publish`. | 1 |
| `packs/uk.py`, `packs/es.py` | `PUBLISHERS`/`SOURCE_TYPES` already cover `legislation.gov.uk`, `boe.es` and `parliament.uk`. Add a `"bills-api.parliament.uk": "UK Parliament Bills"` publisher label. No allowlist widening. | 2 |
| `packs/uk.py:47-62`, `packs/es.py:57-66` | Editor-rule addendum (one paragraph, see 2.4). | 3 |
| `packs/__init__.py:341-348` | `cutoff_for` delegates to `effective_as_of`. | 1 |
| `exa.py:17` | Add `un.org` to `DOMAINS`, to match `packs/uk.py:17`. Independent, one line. | 1 |
| `worker.py:877-886` (pack quote repair) | Reused as-is. PR 2 adds the same one-shot repair to UK `investigate()` Stage 2, only when the dropped citation was a legal item. | 2 |

### 1.5 Render 512 MB budget

| Resource | Today | After this plan | Mechanism |
|---|---|---|---|
| `source_cache` | 256 entries × up to 2 M chars (about 512 MB worst case) | **24 MB** total (`DESPATCH_SOURCE_CACHE_MB=24`) | `ByteLRU`, size = `sys.getsizeof(text)` + a fixed per-entry overhead (key tuple, dict slot, timestamp; ~200 B), eviction on insert. `sys.getsizeof` counts CPython's 1/2/4-byte-per-character storage, which UTF-8 length undercounts 2–4× for non-Latin text. |
| `library._documents` | Unbounded | **16 MB** | `ByteLRU`, refetch on miss |
| Statute/Bill hot set | n/a | **8 MB** per process (`DESPATCH_STATUTE_CACHE_MB=8`), at most 3 sessions | In-memory `ByteLRU` in front of SQLite (one per process; the separate worker has its own) |
| SQLite index | n/a | Disk only, `_local/statute/index.sqlite3`, about 2–6 MB per Bill sitting | stdlib `sqlite3`, `PRAGMA journal_mode=WAL`, `busy_timeout=2000`, every call in `to_thread`, readable from the server and the worker process. Ephemeral-disk-safe: a pure cache, rebuilt by warm-up after restart |
| HTTP bodies | 10 MB buffered (`worker.py:483`) | Connector caps: CLML provision **512 KB**; BOE `/metadatos` **64 KB**, `/analisis` **256 KB**, `/texto/indice` **1 MB**, `/texto/bloque` **512 KB**, search **256 KB**; Bills API JSON **2 MB**; AKN XML **4 MB** (observed 1.6 MB); uploaded PDF/XML **10 MB** (`DESPATCH_BILL_UPLOAD_MAX_MB`). A PR 2 test asserts each fixture's untrimmed probe size fits its cap. | `bounded_get` streams and aborts at the cap (`too_large` reason) |
| XML / PDF parse | n/a | AKN peak about 25–35 MB transient for 1.6 MB. **One global `asyncio.Semaphore(1)`** (`statute.parse_slot`) shared by AKN XML parsing (preload and upload) and PDF upload parsing | `xml.etree.ElementTree.iterparse` with `elem.clear()` after each clause, in `to_thread` |
| XML safety | n/a | `xmlsafe.check_bytes()` rejects a UTF-16/UTF-32 BOM, and any XML declaration whose `encoding` is not UTF-8 or ASCII. It then decodes **strictly** as UTF-8 (errors rejected) and rejects `<!DOCTYPE` or `<!ENTITY` (case-insensitive) on the decoded text. | Expat never sees a DTD or a re-encoded document that hides one, so there are no entity bombs or external entities. |
| PDF (manual upload) | `pdf_text` in a thread, 35 s | Same, plus a **300-page** cap (`DESPATCH_BILL_UPLOAD_MAX_PAGES=300`) and a 2,000,000-character output cap. The thread checks the page limit and a cancellation `threading.Event` before each page. | Existing `pdf_text`, bounded, under `parse_slot` |
| CPU on the loop | `TextExtractor`, `decode_bytes`, `relevant_excerpt` inline | Offloaded above 256 KiB | `asyncio.to_thread` |
| Dependencies | `httpx` transitive | **`httpx>=0.28,<0.29` declared** in `pyproject.toml`. No `lxml`, no `defusedxml`. | PR 1 |
| Hub JSONL | n/a | Unchanged shape: only `check.sources[]` entries (at most 6 × (≤ 600-char quote + label + URL), about 1 KB each) | `MAX_QUOTE_CHARS` (PR 1); invariant test in PR 3 |

Peak added memory target: **under 60 MB** during an AKN warm-up, **under 35 MB** steady. PR 3 measures it with `tracemalloc` (or in an isolated subprocess) in a selftest and fails CI above 80 MB. `ru_maxrss` is not used: it is a process-lifetime high-water mark shared by every test in the `unittest` run.

## Pillar 2: Pre-sitting live Bill intelligence

### 2.1 Sitting-to-Bill resolution

**`SessionConfig` extensions** (`live/sessions.py:63-111`). All optional and backward-compatible. `load_imported` already ignores unknown keys, and `_config_from_dossier` filters by `_CONFIG_FIELDS`.

```python
as_of: str | None = None          # evidence cutoff override (ISO date); None -> date
bills: tuple = ()                 # MANUAL Desk bindings only:
                                  # ({"jurisdiction": "uk"|"es", "bill_id": int|str, "title": str,
                                  #   "house": "Commons"|"Lords"|"Congreso"|"Senado"|None, "stage": str|None}, ...)
```

- Auto-resolved bindings are **never** written into the `SessionConfig` JSON. They live only in SQLite `session_bill` (`source='auto'`). Auto-preload never mutates the frozen config.
- Manual Desk bindings build a new config with `dataclasses.replace(cfg, bills=...)`, then `save()`, and are mirrored into `session_bill` (`source='manual'`).
- `load_imported` coerces `bills` (`list` → `tuple` of dicts, non-dict entries dropped) and normalises bad values to empty, and an invalid `as_of` to `None`, **without raising**. A bad value never drops the whole session (which would silently fall back to the UK pack).
- `public()` (`sessions.py:153-171`) exposes `as_of` and the manual `bills` (titles and ids only). Auto bindings are reported through `/live/prepare`.

**Resolution sources**, run in `preload.resolve_bills(cfg, feed, client)`:
1. `cfg.bills` (manual): always wins.
2. Existing `session_bill` rows for the session (from an earlier warm-up).
3. UK `ParliamentLiveLog` items (`feeds.py:36-68`, `kind == "item"`, label without `"Debate - "`). Extract titles with `r"(.+? Bill(?: \[HL\])?)(?::| -|$)"`, plus the stage words (`Second Reading`, `Committee`, `Report`, `Third Reading`, `Consideration of Lords Amendments`).
4. UK `ParliamentNowFeed.parse()["business"]` (`feeds.py:146-161`), for live sittings.
5. `cfg.briefing`, `cfg.question` and `cfg.title` (cheap regex; manual sittings and mic debates).
6. ES: only manual binding or the operator feed (2.3). There is no automatic Congreso resolution.

**UK title → `bill_id`:**
- `GET /api/v1/Bills?SearchTerm=<title>` takes **8–14 s**. It runs **only in warm-up**, never on the claim path.
- Pick the exact case-folded `shortTitle` match whose **`originatingHouse`** agrees with `cfg.house` when known, and whose `stageSittings` history has at least one sitting `<= as_of`. Several matches, or none: record `unresolved` and surface it in `/live/prepare` (the operator can bind manually).
- **Never** use the Bills API live-state fields (`currentHouse`, `currentStage`, `isAct`, `sponsors`) for historical matching or in labels. They describe the Bill today. The house and stage shown for a sitting come from `originatingHouse` plus the `stageSittings` history `<= as_of`.
- The result is written to `session_bill` (`source='auto'`). Built-in sessions get a constant in `sessions.py`.

### 2.2 Lifecycle hooks

| Hook | Where | Behaviour |
|---|---|---|
| `Runtime.start()` | `server.py:469-485` | After `ParliamentLiveLog.load`, `self.bills_ready = self.spawn(preload.preload_session(self.cfg, self.feed, self.http))` if `DESPATCH_BILL_PRELOAD=1`. Non-blocking. It covers live, replay, `/live/prepare` and batch (including imported sessions, whose `_on_imported_session` → `_submit_batch_job` → `await runtime(...)` reaches `start()`), so there is **no** separate import hook. |
| `/live/prepare` | `server.py:1434-1441` | Awaits `runtime(session)` as today (which runs `start()`), but never awaits `bills_ready`. Returns `"bills": preload.status(session)` (`{"resolved": [...], "unresolved": [...], "needs_upload": [...], "provisions": n}`), read from SQLite. |
| Worker (either topology) | `statute.legal_evidence` | Reads `session_bill`, `provision` and `amendment` from SQLite only. With no `session_bill` rows, calls `preload.ensure(session)`: a background task (never awaited on the claim path) that takes a lease row (`session_bill.status='loading'`, `lease_utc`) so the server and a separate worker never preload the same session twice. It resolves from sources 1, 2 and 5 only (no feed). |
| Batch | `batch.py:588-641` (`run_batch_analysis`) | The preload runs alongside transcription. **After** `transcribe_chunks` (`:624`) and before `analyse_turns` (`:634`): `await asyncio.wait_for(asyncio.shield(rt.bills_ready), DESPATCH_BILL_PRELOAD_WAIT_S=20)`. `TimeoutError` → proceed. `CancelledError` → proceed if the preload task itself was cancelled, re-raise only if the batch task is being cancelled (`asyncio.current_task().cancelling()`), so a cancelled preload never aborts a batch job. Any other exception → log and proceed. Claims then use whatever is indexed. |
| Batch check wait | `batch.py:497-515` | `DESPATCH_BATCH_CHECK_WAIT_S=25` is unchanged. It **may miss Stage 2 legal verdicts** (deep editor plus a 45 s deep second read); those claims show their Stage 1 result in the briefing. PR 4 measures it, and operators raise it (e.g. 90 s) for legal-heavy batches. |
| Restart | `Runtime.start()` on demand | The SQLite file may be gone (ephemeral disk). Warm-up rebuilds it. `Runtime.recheck()` (`:460-467`) republishes non-final claims about 4 s later, so they benefit from the rebuild when it is fast and degrade cleanly when it isn't. |

### 2.3 Warm-up pipeline and index

**`preload.preload_session(cfg, feed, client)`**:
- one per session, idempotent (the `session_bill` lease above);
- XML and PDF parsing under the global `statute.parse_slot` (`asyncio.Semaphore(1)`);
- a total budget of 90 s;
- every request through `bounded_get` (own UA, no auto-redirect), even when `client` is `Runtime.http`.

1. `resolve_bills` (2.1).
2. For each UK bill: `GET /api/v1/Bills/{id}` (about 40 ms; only `originatingHouse`, titles and `stageSittings` are used), then `GET /api/v1/Bills/{id}/Publications` (unpaged).
3. Record `first_seen_utc` for every publication seen. Choose the **latest print admissible on `as_of`** per house: the strict `displayDate` and `FRBRdate` rule, plus the live-sitting observation exception (1.3).
4. Download it:
   - **Lords prints** (API `files[]` present): `GET /api/v1/Publications/{pid}/Documents/{did}/Download`, preferring AKN XML, then HTML, then PDF.
   - **Commons prints** (only `links[]` to `publications.parliament.uk` or `bills.parliament.uk`, Cloudflare 403): **never fetched, never challenged.** Mark `needs_upload` with the canonical link and publication metadata.
5. Parse AKN (`akn.extract`): `clause`, `subsection`, `paragraph`, `schedule`, `part`, `crossHeading`, the `num` and `heading` elements, and `ref href` targets. Store one row per **clause** (whole-clause text ≤ 8,000 characters; overflow split by subsection into contiguous slices, `ref='clause/44/slice/2'`, URL `#clause-44-slice-2`) plus per-schedule-paragraph rows.
6. Amendments, for every stage with at least one sitting (the read-time gate decides admission):
   - `GET /api/v1/Bills/{id}/Stages/{sid}/Amendments` (paged).
   - Then `GET /api/v1/Bills/{id}/Stages/{sid}/Amendments/{amendmentId}` for text. **Use `amendmentId`, never the list item `id`**, which was observed as `0`.
   - Store the **raw observation**: `stage_last_sitting` (the stage's last `stageSittings[].date[:10]` as observed), `paper_date` (the earliest admissible amendment-paper `displayDate[:10]` listing it, Lords papers only), `first_seen_utc`, `decision`, `decision_sitting_date`, `observed_as_of` (the `as_of` of this preload). **Nothing is stripped at write time.**
   - Index by the target clause parsed from the amendment's location fields or the `Clause N, page P, line L` text.
7. ES: provisions come from BOE (enacted norms, 1.3). Active Spanish bills come from:
   - a Desk-uploaded BOCG PDF (bounded `pypdf` in `to_thread` under `parse_slot`, split into `Artículo N` blocks by regex);
   - an **optional operator-synced JSON** at `_local/statute/es_bills.json`, the same schema as `cfg.bills` plus `articles[]`, validated, published-date-gated.
   - We never scrape `congreso.es` from Render (Akamai 403), and `datos.congreso.es` doesn't resolve.
8. Write the SQLite rows and warm the per-process LRU with the clause headings, for fast fuzzy lookup.

**Schema** (`index.py`, `_local/statute/index.sqlite3`). Every composite primary-key column is `TEXT NOT NULL DEFAULT ''`, and writers pass `''` rather than `None`. SQLite treats `NULL`s in a non-integer primary key as distinct, so `INSERT OR REPLACE` with `print_id=NULL` would duplicate rows.

```sql
CREATE TABLE provision (
  jurisdiction TEXT, instrument TEXT,
  instrument_key TEXT NOT NULL DEFAULT '',                    -- 'bill:3456' | 'ukpga/2023/50' | 'uksi/2024/123' | 'BOE-A-2023-12203'
  print_id TEXT NOT NULL DEFAULT '',                          -- '' for Acts, SIs and BOE norms
  ref TEXT NOT NULL DEFAULT '',                               -- 'clause/44' | 'clause/44/slice/2' | 'section/86' | 'schedule/3/paragraph/2' | 'a18'
  as_of TEXT NOT NULL DEFAULT '',
  heading TEXT, text TEXT, url TEXT, publisher TEXT,          -- url carries the unique fragment
  valid_from TEXT, valid_to TEXT, status TEXT, flags TEXT,    -- JSON: unapplied_effects, vacatio_gap, retrospective_effect, provenance
  first_seen_utc TEXT, sha256 TEXT,
  PRIMARY KEY (instrument_key, print_id, ref, as_of)
);
CREATE TABLE amendment (
  bill_id TEXT NOT NULL DEFAULT '', amendment_id TEXT NOT NULL DEFAULT '', observed_as_of TEXT NOT NULL DEFAULT '',
  stage_id TEXT, target_ref TEXT, text TEXT, url TEXT,        -- url: ...#amendment-12
  stage_last_sitting TEXT, paper_date TEXT, first_seen_utc TEXT,
  decision TEXT, decision_sitting_date TEXT,                  -- raw; gated at read time
  PRIMARY KEY (bill_id, amendment_id, observed_as_of)
);
CREATE TABLE session_bill (
  session TEXT NOT NULL DEFAULT '', bill_key TEXT NOT NULL DEFAULT '',
  print_id TEXT, title TEXT, house TEXT, stage TEXT,
  source TEXT, status TEXT, lease_utc TEXT,                   -- source: 'auto'|'manual'; status: resolved|unresolved|needs_upload|loading
  PRIMARY KEY (session, bill_key)
);
CREATE INDEX provision_lookup ON provision (instrument_key, ref, as_of);
```

**Live lookup:**
- `index.lookup(session, refs, as_of) -> list[Provision]`: the LRU first, then SQLite in `to_thread`. The LRU key includes `as_of.date`.
- **Read-time gating.** Every row is checked against the asking claim's `as_of`, whatever preload wrote it. Provisions: `valid_from <= as_of` and the publication rules. Amendments: the replay/live admission and decision rules (1.3), evaluated on the stored raw fields. When several observations of one amendment exist, the row with `observed_as_of == as_of` is preferred, otherwise the latest; `first_seen_utc` is the minimum across rows. A preload for sitting D2 therefore cannot leak a D2 amendment or decision into a replay of sitting D1 < D2.
- Target **p95 < 100 ms** on warm data, under 5 ms in the LRU.
- On a miss for an Act provision or BOE block, a **cold point-in-time fetch** within the live budget (`DESPATCH_STATUTE_LIVE_BUDGET_S=4`). The result is written back to SQLite.
- Bills are never cold-fetched on the claim path: the 8–14 s search is out of the question. A miss on a Bill clause means no Bill evidence.

**Manual upload** (Desk backend, PR 3): `POST /live/sessions/{session_id}/bill-text`.
- Multipart fields: `file` (AKN XML, HTML or PDF, ≤ 10 MB and ≤ 300 pages), `jurisdiction`, `bill_id` or `title`, `print_label`, `published_on` (required, `<= as_of`), and `canonical_url` (must pass `is_trusted_url` for the session's pack).
- It is streamed to disk like `/live/upload` (`server.py:1764-1770`), then parsed under `parse_slot` and indexed in `to_thread`. It binds the Bill with `dataclasses.replace(cfg, bills=...)` + `save()` and mirrors it into `session_bill` (`source='manual'`).
- It is guarded by the existing access middleware (`live/access.py`).
- The bytes are kept under `_local/statute/uploads/` (ephemeral; re-upload after a restart is documented). **This is the only route for Commons prints and BOCG PDFs.**

### 2.4 Speaker claim vs printed clause

When a claim's refs bind to an active Bill, or the claim names the Bill and the clause headings score at least 3 tokens against the quote with `scoring_tokens`:
- Evidence adds Bill items **within the shared cap of 3 legal items per claim** (1.4), in this order:
  - the exact clause ref, or the top lexical match by heading plus text;
  - amendments targeting that clause that pass the read-time gate;
  - further lexical clause matches, if slots remain.
- Label format: `"<Bill title>, Clause 44 (as printed <date>)"` and `"Amendment 12 to Clause 44 (tabled; not decided by <as_of>)"`. Labels never use the Bill's current house, stage or sponsors.
- Editor-rule addendum (UK and ES packs, one paragraph):

  > "Bill text states what is *proposed*, not the law. Check what the speaker says the Bill does against the printed clause. Tabled amendments are proposals unless a recorded decision is supplied. 'May' confers a power; 'must'/'shall' imposes a duty. A fair political summary of a clause is context, not misleading. Misleading requires the clause to state something materially different."

- The verdict quotes printed text verbatim. `guard_verdict` matches against whole-clause (or slice) text with no windows, so there is no `[...]` seam.

### 2.5 Optional Bill defect and drafting-tension cues (`DESPATCH_BILL_DEFECT_CUES=0`)

These are deterministic and pre-sitting only. They read only the print and amendments that pass the read-time gate for `as_of`.

| Cue | Rule |
|---|---|
| Broken cross-reference | `clause N`, `section N`, or `Schedule N` referenced in the print but absent from it; a `ref href` to an Act provision that legislation.gov.uk point-in-time returns 404 for on `as_of`. |
| Undefined term | A term in quotes used in operative clauses with no `"X" means` / `"X" has the meaning` definition in the print. Reported, never asserted as a defect. |
| Delegated / Henry VIII power | `may by regulations`, `amend, repeal or revoke … any enactment` / `Act of Parliament`, `negative procedure` vs `affirmative procedure` counts. |
| Amendment delta | Tabled amendments per clause, and leave-out/insert counts per stage, as of `as_of`. |

Output:
- `preload.cues(session)` adds them to the **briefing material** (`batch.build_briefing_material`, `/live/briefing`) under a fixed backend heading, "Drafting notes (pre-sitting, mechanical)".
- They are **never** `check` events, never verdicts and never live cards. No model call.
- Zero post-cutoff data, by construction: the inputs are the index rows admitted for `as_of`.

## Pillar 3: Selective sceptical second reader (`factcheck/second_reader.py`)

### 3.1 Reconciliation with the existing reviewer

| | Existing reviewer (`worker.py:728-740`) | New second reader |
|---|---|---|
| Path | UK Stage 2 only | UK Stage 1, UK Stage 2 and the pack path (`es`, plus any pack when legal evidence is present) |
| Trigger | Any decisive status, including `supported` | Only `contradicted` or `misleading` (`DECISIVE_CHECK_STATUSES - {"supported"}`) with at least one surviving source `src` for which `valid[src.url].get("legal")` is set (equivalently, `legal_kind` copied onto the source by `guard_verdict`). Never decided from model output. |
| Model / budget | `REVIEW_MODEL`, 300 s | **UK Stage 1 (live):** `DESPATCH_SKEPTIC_MODEL` (default `mistral-small-2603`), **3.5 s**, bundle ≤ ~3,000 tokens. **Pack path** (`es` etc., single stage, `final=True`, no Stage 2 rescue): same model, **12 s** (`DESPATCH_SKEPTIC_PACK_TIMEOUT_S=12`), bundle ≤ 9,000 tokens. **Deep (UK Stage 2 / batch):** `REVIEW_MODEL`, **45 s**, bundle ≤ 9,000 tokens. |
| Input | Claim + evidence + proposed verdict | Structured bundle (3.2) with neighbouring statutory context (pack and deep only) |
| Relationship | Kept unchanged for non-legal claims | **Replaces** the existing reviewer when its trigger holds, so a claim is never reviewed twice in Stage 2 |

`supported`, `unverified`, `context` and non-legal claims are untouched. At p50 this adds zero model calls.

### 3.2 Input bundle

The bundle is built deterministically and capped per path: **~3,000 input tokens (~10,000 characters) for UK Stage 1**, **9,000 tokens (~30,000 characters)** for the pack path and deep reads. It is truncated in priority order 1→6:
1. The claim: `speaker`, `party`, `argument`, `quote`, `numbers`.
2. A speaker/turn excerpt: up to 1,200 characters centred on the quote (600 on UK Stage 1).
3. The draft: `status`, `summary`, `conclusion`, `sources[]` (url, label, quote ≤ 600 characters).
4. Each cited legal item's provision text plus `legal` metadata (status, valid_from/to, unapplied_effects, vacatio_gap, retrospective_effect, print date, amendment decision state). Whole provision (≤ 8,000 characters) on pack and deep reads. On UK Stage 1, at most 6,000 characters centred on the quoted subsection, with its `(n)` markers kept.
5. **Neighbouring statutory context** (pack and deep only; skipped on UK Stage 1), at most 2 extra items, each ≤ 3,000 characters, fetched only for this bundle (index first, cold fetch within the budget):
   - the parent and sibling subsections (already inside the whole-section text);
   - the interpretation or definitions section (UK: the Act's `Interpretation` section from the index or seed table; ES: `artículo 2`/`Definiciones` when the norm's `/texto/indice` names it);
   - commencement or `disposición final` on entrada en vigor;
   - an exception or proviso clause named by `subject to`/`salvo`/`sin perjuicio de` inside the cited text.
6. Other non-legal evidence that the draft cited.

### 3.3 Adversarial refutation checklist

The prompt states it as numbered checks. The reply must name the ids it relied on.

1. **Temporal validity:** repealed, `Prospective`, not commenced, `(Suprimido)`/`(Derogado)`, `UnappliedEffects` pending, *vacatio legis*, `vacatio_gap`, `retrospective_effect`.
2. **Missed exception or proviso:** `subject to`, `unless`, `except`, `salvo`, `sin perjuicio de`, a definitions section narrowing a term.
3. **Bill vs enacted Act:** a printed clause or tabled amendment cited as law, or law cited as the Bill.
4. **Power vs duty:** `may` vs `must`/`shall`; `podrá` vs `deberá`.
5. **Scope:** the wrong subsection, schedule, territorial extent, or person or body covered.
6. **Fair political summary vs literal misstatement:** a reasonable paraphrase is not `contradicted`. `misleading` needs a material omission the text shows.
7. **Evidence sufficiency:** the cited passage must state the incompatible proposition directly. Absence is not contradiction.

Output schema (structured, temperature 0; sources use `EditorSource`, so no legal fields):
`{"decision": "uphold"|"soften"|"reject", "status": CheckStatus, "checks_failed": [int], "summary": str, "conclusion": str, "sources": [{"url","label","quote"}]}`.

### 3.4 State transitions and emission rules

**Hold:**
- When a draft meets the trigger, the worker **does not publish it**.
- The hold **replaces the unreviewed-draft revision**: where the draft would have been published, the worker publishes a `checking` revision with the backend message `check_message("legal_review", lang)` ("Re-reading the cited provision…"). The reviewed verdict follows as the next revision.
- So a triggered claim publishes exactly one revision more than today, untriggered claims none, and no revision ever carries the unreviewed draft. On UK Stage 1: `checking → reading → legal_review → reviewed quick → final`. On the pack path: `checking → reading → legal_review → reviewed final`.

**Allowed transitions.** These are monotone toward caution; the second reader can never upgrade:

```
draft contradicted --uphold--> contradicted
draft contradicted --soften--> misleading | context
draft misleading   --uphold--> misleading
draft misleading   --soften--> context
any                --reject--> context (legal sources kept) | unverified (no surviving source)
timeout / error / invalid JSON --> context (legal sources kept)
```

A reviewer `status` outside the allowed set for the draft is clamped to the nearest allowed one, and logged.

**Wording on demotion.** On **timeout, error, soften or reject**, both `summary` **and** `conclusion` are replaced. Neither the draft's `summary`/`conclusion` nor the reviewer's free text survives:
- `summary` = fixed neutral `messages.py` copy: `legal_unconfirmed` (timeout/error), `legal_context` (→ `context`), `legal_softened` (→ `misleading`), or the existing `no_verdict_quote` copy for `unverified`.
- `conclusion` = a strictly neutral statement built from the first guarded quote (`"<provision label>: “<quote>”"`, trimmed by `short_conclusion`), or fixed `messages.py` copy when no quote survives. Because it is set explicitly, `guard_verdict`'s `verdict.conclusion or verdict.summary` fallback never reaches draft text.
- On **uphold**, the reviewer's own `summary`/`conclusion` are used (they still pass `guard_verdict`).

**Fail-safe policy on timeout: demote to `context` and keep the statutory excerpt.** Justification:
- The cost is asymmetric. A wrong "contradicted" about a named MP's legal claim is the most damaging error the product can show. A late, correct "contradicted" costs little.
- `context` with sources is contract-valid (`contracts.py:101-122` only constrains decisive statuses) and shows the user the provision itself.
- It matches the existing demotions (`worker.py:722-726`, `:959-967`).
- UK Stage 2 or a batch deep read may later **escalate** `context` → `contradicted` after a deep second read upholds it. An escalation adds information; it is not a retraction.
- "Keep the guarded verdict" was rejected: it would publish an un-reread decisive legal negative, which is exactly what this pillar exists to prevent.
- On the pack path a demotion is final, which is why it gets the longer 12 s budget.

**After any revision:**
1. `guard_verdict(revised, evidence, pack)` runs again (unknown URL, `[...]`, length 20–600, verbatim match, legal metadata copied from evidence, `retrospective_effect` sources never decisive).
2. An **official URL check**: at least one surviving source must have `legal` provenance (from its evidence item), no `retrospective_effect`, and `is_trusted_url(url, pack.trusted_domains)`. Otherwise the result is `context` (with the neutral wording above), or `unverified` if no sources survive.
3. `apply_source_policy`.
4. Only then `apply_verdict` → `publish` → `stamp_check`.

**UK two-stage interplay:**
- **Stage 1.** A legal-negative quick draft is held. The live second read runs inside `quick_slots`. On uphold, the verdict is published with `final=False`; otherwise `context` with neutral wording.
- **Stage 2.** If the deep editor's verdict meets the trigger, the deep second read replaces the reviewer at `:728-740`.
- The Stage 2 result (deep editor plus deep second read) **authoritatively supersedes** Stage 1 under the existing rule at `worker.py:961-964`; there is no extra `checks_failed` precondition.
- Any Stage 2 change of an upheld Stage 1 legal negative (to `supported`, `context` or another negative) is logged as `legal_flip` telemetry with both statuses. The PR 4 gate is `legal_flip` to `supported` **≤ 1%** of triggered claims.

**Pack path.** The second read runs after `guard_verdict` and the quote repair (`worker.py:879-886`), before `apply_verdict` at `:937-940`, with the 12 s pack budget.

**Translations.**
- The hold means only the post-review text gets a revision.
- A revision bump is stamped by `RevisionTracker` (`schema.py:439-473`), and `source_hash` changes when the summary, conclusion or sources change.
- `fold()` drops any translation of the pre-review text, since it needs an exact `(revision, source_hash)` match (`server.py:288-335`). No translator change is needed.

**Retract and reset.** The second-read task is a child of `process()`. A `claim.retract` (PR 1) or `session.reset` cancels it via `tasks[key].cancel()`. `asyncio.CancelledError` propagates (`worker.py:972-973`), so nothing is published. A check POST already in flight is dropped by `_fold_with_meta` (1.4).

**Wire markers** (optional extra fields on `check`, allowed by `extra="allow"`):
- `review: "second_read" | "second_read_timeout" | None`;
- `review_checks: list[int]`.

They are not in `source_hash`, so they don't churn translations.

### 3.5 Latency and token budget

These are estimates for the PR 4 benchmark to confirm. Model prices are not hard-coded here; the benchmark records billed tokens. PMQs cadence is about 102 turns/h.

| Metric | UK Stage 1 live read (Small) | Pack read (Small, single stage) | Deep read (`REVIEW_MODEL`, UK Stage 2 / batch) |
|---|---|---|---|
| Trigger rate | Estimated 2–5% of checkable claims (decisive negatives × legal-backed); measured in PR 4 | Same | Same set, Stage 2 / batch only |
| Calls per debate hour | About 1–4 | About 1–4 | About 1–4 |
| Input tokens | ≤ ~3,000 (capped) | 3,000–9,000 (capped) | 3,000–9,000 (capped) |
| Output tokens | ≤ 350 (`max_tokens=400`) | ≤ 350 (`max_tokens=400`) | ≤ 600 |
| Added latency, triggered claims | p50 ≈ 1–2 s, hard cap **3.5 s** (then the timeout demotion) | p50 ≈ 3–6 s, hard cap **12 s** | p50 ≈ 10–20 s, cap **45 s** |
| Added latency, untriggered claims | **0** | **0** | **0** (the existing reviewer is unchanged) |
| Neighbour-context fetch | Not fetched | Index ≤ 100 ms; a cold fetch counts against the budget, and the bundle builds without it if it isn't back by 4 s | ≤ 4 s |

Benchmark gates (PR 4, manual release gates run with a real `MISTRAL_API_KEY`, see 4.5; offline fixtures plus 40 recorded real legal claims, 20 UK and 20 ES):
- zero published decisive legal negatives without `review`;
- second-reader timeout rate **≤ 10%** of triggered claims, per path;
- `legal_flip` to `supported` ≤ 1%;
- p95 Stage 1 time-to-verdict regression ≤ 4 s on triggered claims;
- unchanged on untriggered claims.

The deep reader requests low reasoning effort and a combined token budget of 600 for the answer plus 1,400 for reasoning by default. A truncated reply counts as invalid. The 45-second deadline covers retrieval and the model call.

The benchmark records each second read’s outcome and failure cause. It reports the timeout rate and total failure rate separately. Operators can set an additional total failure limit with `--max-failure-rate`. A run in which every read fails cannot pass.

Use repeated `--pair RUN BASELINE` arguments to combine saved UK and ES replays offline. The report matches claims by session and claim ID. Mark recorded legal claims with `recorded_legal` and use `expect_trigger` and `expect_legal` to check coverage. The default p95 regression tolerance for untriggered claims is zero seconds.

## Pillar 4: Stacked PR roadmap, contracts, fallbacks, tests

### 4.1 Roadmap

Each PR is green on its own and stacks on the previous one. PR 1 is pure safety and is worth merging even if nothing else ships.

| PR | Title | Main files and symbols | Flags (default) | Depends on |
|---|---|---|---|---|
| **1** | Cutoff, cache, retract and restore safety | `factcheck/asof.py` (`AsOf`, `effective_as_of`, flag-only `live`); `factcheck/cache.py` (`ByteLRU`, `MutableMapping`, `sys.getsizeof` accounting); `retrieval.py` (`query_terms` adds `decree`, merged `relevant_excerpt`, `as_of` in `gov_search`/`parliament_votes`); `library.py` (`library_for`, `divisions`, bounded `_documents`); `worker.py` (`search_results` UK date filter, `deep_search(as_of)` at both call sites, `fetch_cached`/`source_inflight` key, LRU, 400k cap, `to_thread` offload, `payload_for` sitting, `guard_verdict` `MAX_QUOTE_CHARS`, `main` subscribes `claim.retract`, `process` `claim_fp` skip); `server.py` (`restore()` `claim_fp` injection, `_fold_with_meta` drops checks for retracted claims); `packs/__init__.py` `cutoff_for`; `exa.py` `un.org`; `sessions.py` `as_of` field and `load_imported` coercion; `pyproject.toml` declares `httpx`. **Existing tests updated:** `test_worker.py:272` (subscription string), `test_worker.py:150` and `test_packs.py` (`patch.dict` on `source_cache` keeps working because `ByteLRU` is a `MutableMapping`). | `DESPATCH_SOURCE_CACHE_MB=24` | — |
| **2** | Citation parser and point-in-time connectors (legislation.gov.uk, BOE) | Spikes first: legislation.gov.uk title search (30 min) and **SI point-in-time revisions** (pins whether `/{as_of}` works for SIs). `factcheck/statute/{__init__,cite,http,xmlsafe,uk_legislation,boe}.py`, `statute/uk_acts.json`; `worker.py` (`EditorSource` schema, `guard_verdict` legal-metadata copy and retrospective rule, `investigate` merges capped legal primary evidence with `turn`, UK legal quote repair, `payload_for` `legal` key); `check_pack_claim` ES merge; `contracts.py` `CheckSource` fields; `packs/uk.py` publisher label; fixtures | `DESPATCH_STATUTE=1`, `DESPATCH_STATUTE_LIVE_BUDGET_S=4`, `DESPATCH_STATUTE_CACHE_MB=8` | 1 |
| **3** | Pre-sitting Bill preloader, index and Desk manual upload | `factcheck/statute/{bills,akn,index,preload}.py` (raw observations, read-time gating, `preload.ensure`, `session_bill` lease, WAL + `busy_timeout`); `sessions.py` manual `bills`; `server.py` (`Runtime.start` spawn, `/live/prepare` status, `POST /live/sessions/{id}/bill-text`); `batch.py` bounded wait after transcription with safe cancellation; shared `parse_slot`; editor-rule addendum (`packs/uk.py`, `packs/es.py`); Bill-clause grounding in `statute.legal_evidence` | `DESPATCH_BILL_PRELOAD=1`, `DESPATCH_BILL_PRELOAD_WAIT_S=20`, `DESPATCH_BILL_UPLOAD_MAX_MB=10`, `DESPATCH_BILL_UPLOAD_MAX_PAGES=300` | 2 |
| **4** | Selective sceptical second reader | `factcheck/second_reader.py` (`should_second_read`, `build_bundle` with per-path caps, `second_read`, `clamp_transition`, `neutral_wording`); `worker.py` (Stage 1 hold, Stage 2 replacement at `:728-740`, `legal_flip` telemetry, pack path); `messages.py` (`legal_review`, `legal_unconfirmed`, `legal_context`, `legal_softened`, en/es/ru/zh); benchmark script `factcheck/benchmark.py` extension (timeout-rate and `legal_flip` gates) | `DESPATCH_SECOND_READER=1`, `DESPATCH_SKEPTIC_MODEL=mistral-small-2603`, `DESPATCH_SKEPTIC_LIVE_TIMEOUT_S=3.5`, `DESPATCH_SKEPTIC_PACK_TIMEOUT_S=12`, `DESPATCH_SKEPTIC_DEEP_TIMEOUT_S=45` | 2 (3 recommended) |
| **5** | Optional Lex discovery and Bill drafting cues | `factcheck/statute/lex.py` (POST search → candidate refs → legislation.gov.uk point-in-time verification only); `factcheck/statute/defects.py`; `batch.build_briefing_material` and `/live/briefing` hook | `DESPATCH_LEX_DISCOVERY=0`, `DESPATCH_BILL_DEFECT_CUES=0` | 3 |

Optional **PR 3b** (UI, only if asked): a Desk "Bills for this sitting" panel with an upload button. It uses `desk.*` keys only, adds no `STRINGS.en` legacy keys, and runs `web/test_desk.mjs`. It is not required for any backend behaviour.

### 4.2 Wire contract diffs (`contracts.py`, backward-compatible)

```python
class CheckSource(BaseModel):          # contracts.py:91-98, extra="allow" stays
    ...
    provision: str | None = None       # "s.86(1)(e)", "Clause 44(6)(b)", "Sch. 3 para 2", "reg. 5", "art. 18.2.a)", "DA 3ª"
    as_of: str | None = None           # ISO date the provision text is valid for
    legal_kind: Literal["statute", "bill", "amendment", "statute_es"] | None = None   # "statute" covers Acts and SIs
    legal_status: Literal["in_force", "prospective", "repealed", "vacatio", "tabled", "printed"] | None = None

class CheckEvent(BaseModel):           # contracts.py:101-122
    ...
    claim_fp: str | None = None        # PR 1: fingerprint(claim)[:16]; restore/replay idempotency
    review: Literal["second_read", "second_read_timeout"] | None = None   # PR 4
    review_checks: list[int] = Field(default_factory=list)                # PR 4
```

- The field is named `legal_kind`, not `source_kind`, to avoid colliding with `SessionConfig.source_kind` (`sessions.py:139`, exposed by `public()`) and `Source.source_type`.
- No change to `ContextNote`, `ClaimEvent`, `ClaimRetractEvent`, `TranslationEvent` or `DECISIVE_CHECK_STATUSES`.
- `translate/schema.py` source hashing stays `sources[].{url,quote}` (`:60-72`), so the new fields never invalidate translations. Quotes are ≤ 600 characters (`MAX_QUOTE_CHARS`).
- `hub/store.py` `validate` and `_safe_check` are unchanged.
- `worker.Source` (`worker.py:52-59`) gains the same four optional fields plus an internal `legal` dict that `apply_verdict` excludes from the wire. `apply_verdict` already drops `None` values (`:773-775`). The model never sees these fields: `Verdict.model_json_schema()` is built on `EditorSource` (`url`, `label`, `quote`), and `guard_verdict` fills legal fields from the evidence item.
- `SessionConfig`: `as_of: str | None = None` (PR 1) and `bills: tuple = ()` (PR 3, manual bindings only). `public()` adds both. `_config_from_dossier` picks them up through `_CONFIG_FIELDS` automatically. `load_imported` coerces and normalises both without raising.

### 4.3 Circuit breakers and fallback matrix

**`bounded_get`** (`statute/http.py`):
- Sets `User-Agent: DespatchFactCheck/0.1` and the right `Accept` on **every request**, whatever client it is handed (never `Runtime.http`'s `Arco/0.1`).
- Sends `follow_redirects=False`. It follows at most 3 redirects itself, and every `Location` must pass `is_trusted_url` and the connector's host list; otherwise `redirect_untrusted`.
- Streams the body and aborts at the per-endpoint cap (`too_large`).

**Per-host `CircuitBreaker`** (`statute/http.py`):
- Counts **only** host-health failures: transport errors, timeouts, 5xx and 429. A 404 (`absent`), `too_large`, a 400, or a parse failure is a content outcome and never opens the breaker.
- Opens after **3** consecutive failures. Stays open for **120 s**, then lets a single half-open probe through.
- Hosts: `www.legislation.gov.uk`, `bills-api.parliament.uk`, `www.boe.es`, `lex.lab.i.ai.gov.uk`.
- State is in memory only, per process.

| Failure | Detected by | Degrades to |
|---|---|---|
| legislation.gov.uk 404 HTML on a dated provision | Status + HTML `<title>` | `absent` fact: no legal evidence for that ref; existing `gov_search` + library + web. Breaker not affected. |
| legislation.gov.uk 500 / 429 / timeout / breaker open | `bounded_get` | Skip legal evidence; existing path |
| CLML with no `Restrict*` ancestor, or unparseable | `uk_legislation` | Skip (log `clml_shape`); existing path |
| CLML with several territorial-extent alternatives | `uk_legislation` | No evidence (`extent_ambiguous`); existing path |
| CLML applied effect from an instrument after `as_of` | `<Commentaries>` / `<Citation>` | `retrospective_effect`: context/notice only, never decisive |
| SI with no point-in-time revision (before the spike lands) | Path rules | `/made` text, labelled, context-only unless the claim is about the SI as made |
| XML has a BOM, non-UTF-8 encoding, invalid UTF-8, DOCTYPE or ENTITY | `xmlsafe.check_bytes` | Reject the document; existing path |
| Body over cap | `bounded_get` | `too_large`; existing path. Breaker not affected. |
| Redirect to an untrusted host | `bounded_get` | `redirect_untrusted`; existing path |
| BOE 400 (wrong `Accept` or unknown parameter) | Status | Bug: test-covered; at runtime skip; ES `web_search` path |
| BOE ambiguous / zero norm hits, or unparseable `AAAAMMDD` | `find_norm` / `boe` | No ref; ES `pack.documents` + Exa/`web_search` |
| BOE amending norm not uniquely identified for a `fecha_caducidad` block | `/analisis` | Block `absent` (no `vacatio_gap` guess) |
| BOE ELI HTML error page (200) | Content-type / root check | Never called; same guard on any 200 non-XML body |
| Bills API search slow (8–14 s) | Warm-up only | `unresolved`; operator binding; claims use the existing path |
| Bills API publication only behind Cloudflare | No `files[]` | `needs_upload`; no Bill evidence until upload |
| Bills API amendments page fails | Status | Clause evidence without amendments; label says "amendments unavailable" |
| SQLite missing or locked (restart, other process writing) | `index` (`busy_timeout`) | Cold fetch (Acts/BOE) or no Bill evidence; warm-up or `preload.ensure` rebuilds |
| Worker sees no `session_bill` rows | `legal_evidence` | Background `preload.ensure`; this claim has no Bill evidence |
| Preload exceeds 90 s | `wait_for` | Partial index; status reports it |
| Batch preload cancelled or slow | `batch.py` wait | Batch proceeds; claims use whatever is indexed |
| Second-reader timeout / error / bad JSON | `second_reader` | `context` with legal sources and neutral wording (3.4) |
| Lex 429 / 5xx / flag off | `lex` | Not consulted (discovery only) |
| `MISTRAL_API_KEY` dummy (`x`) in CI | Tests | All model calls are mocked; connectors use `httpx.MockTransport` |

### 4.4 `web/test_i18n.mjs` safety guarantee

- PRs 1–5 do not modify `web/i18n.js`, `web/app.js` or `web/desk.js`. The legacy `STRINGS.en` digest (`ae4703ea8df0000232d73c103783b7d607e9aa749ae46775feda7eca799d2898`, `test_i18n.mjs:340`) is therefore unchanged by construction.
- New user-visible backend strings (`legal_review`, `legal_unconfirmed`, `legal_context`, `legal_softened`, "Sources up to <date>", "Drafting notes (pre-sitting, mechanical)") go in `factcheck/messages.py` / backend briefing code, with en/es/ru/zh entries.
- Optional PR 3b UI strings use `desk.*` keys only. If any key must live outside `desk.*`/`settings.*`, it is registered in `added` (`:275`) for all four languages in the same PR.
- `scripts/check.py` already runs `node web/test_i18n.mjs` and `node web/test_desk.mjs`, so every PR proves this.

### 4.5 Test plan

There are two kinds of gate, and they are kept apart:
- **Offline CI checks** (every PR, no network, no real key). All model calls are mocked and connectors use `httpx.MockTransport`:

  ```
  MISTRAL_API_KEY=x uv run --no-sync python scripts/check.py
  ```

- **Manual release gates** (PR 4 and any PR that changes verdict behaviour). These need a real `MISTRAL_API_KEY` and network, run `factcheck/benchmark.py` (UK and ES replays plus the 40 recorded legal claims), and are never part of `scripts/check.py`. The PR description reports their numbers.

New tests sit next to the existing ones so `unittest discover -s src/despatch` and `-s tests` pick them up.

**Fixtures.** Small trimmed captures from the 2026-12-08 probes, each ≤ 30 KB and committed, never under `_local/` (`tests/test_repo_invariants.py`). They live in `src/despatch/factcheck/fixtures/statute/`:
- CLML: a section with `P1group RestrictStartDate`/`RestrictEndDate`; a schedule paragraph whose `Restrict*` sits on `Schedule`/`Pblock` with no `P1group`; an SI regulation `/made`; a `Status="Prospective"` section; `ukm:UnappliedEffects`; a section with two territorial-extent alternatives; a section whose `<Commentaries>` cite an amending Act dated after `as_of` (retrospective); the 404 not-found HTML; a 500 HTML.
- BOE: `/metadatos` (in force, vacatio, derogated) with `AAAAMMDD` dates; `/analisis` with *referencias posteriores*; `/texto/indice`; `bloque` fixtures shaped like `a181`/`a183` (out-of-order versions), `a274` (duplicate `fecha_vigencia`), `a183ter` (`fecha_caducidad` = publication of the amending law, 30 days before `fecha_vigencia`), a **retroactive version** (`fecha_publicacion > as_of`, `fecha_vigencia <= as_of`), a `(Suprimido)` version, a base64 `<img>` and an editorial `<blockquote>`; the ELI 200-HTML error page; a search response.
- Bills API: `Bills?SearchTerm` (one and two matches); `Bills/{id}` with `currentHouse` ≠ `originatingHouse`; `Publications` with `displayDate` +1 day, and a Lords amendment paper; a Lords publication with `files[]`; a Commons one with only `links[]`; `Stages/{sid}/Amendments` (list item `id=0`) and `Amendments/{amendmentId}`; a stage whose sittings span D1 and D2; decisions present.
- AKN: a 3-clause Bill fragment with `ref href`, an over-8,000-character clause, a DOCTYPE variant, an ENTITY variant and a UTF-16-with-BOM variant.

| Test file | Covers |
|---|---|
| `factcheck/test_asof.py` (PR 1) | `effective_as_of` priority (`as_of` > `date` > id prefix > None); a dossier import with an old `date` and a new id uses `date`; uploads use `date`/`as_of`; `live` comes only from `live`/`mic`/`tab_audio`, and a historical recording uploaded today (`date == today`) is **not** live. |
| `factcheck/test_worker.py` (extend, PR 1) | `query_terms` includes `decree` terms and still excludes `explanation`; merged `relevant_excerpt` windows let a seam-crossing quote pass `guard_verdict`; `search_results(..., pack=UK, as_of=D)` drops post-`D` dated items and, when not live, undated ones; both `deep_search` call sites (`:690`, `:922`) pass `as_of`; `fetch_cached` stays under its byte cap with 300 × 1 MB inserts and keys `source_cache` and `source_inflight` on `(url, as_of.date if not live else None)`; `ByteLRU` charges `sys.getsizeof` (a 1 M-character non-Latin string costs ≥ 2 MB) and works under `patch.dict`; `guard_verdict` trims or drops quotes over `MAX_QUOTE_CHARS`; the existing subscription assertion (`:272`) reads `claim,claim.retract,session.reset`. |
| `factcheck/test_worker.py` (extend, PR 2) | `Verdict.model_json_schema()` contains no `provision`/`as_of`/`legal_kind`/`legal_status`/`legal`; a model-supplied `legal_status` is ignored; `guard_verdict` copies legal metadata from `valid[url]["legal"]`; a `retrospective_effect`-only decisive verdict becomes `context`; legal evidence URLs are unique (two clauses, two slices and an amendment of one print keep five distinct keys). |
| `factcheck/test_retract_restore.py` (PR 1) | A `claim.retract` cancels the in-flight `process()` with no publish after the retract; a check POST arriving after the retract is ignored by `_fold_with_meta`; after `restore()` plus a replayed `claim`, `process()` publishes nothing when a final check with an equal `claim_fp` exists; legacy snapshot checks get `claim_fp` injected. |
| `factcheck/test_statute_cite.py` (PR 2) | Every grammar row in 1.2 (≥ 40 cases in en/es, including schedule paragraphs and SI regulation/article/rule); an `explanation`-only citation yields no ref; a note `term` not located verbatim in the quote or `turn` window yields no ref; an `argument`-only citation yields no ref, but `argument` can bind a located bare provision; binding to a sitting Bill; ambiguous binding dropped; the 3-ref cap; `refs_for_claim` and `legal_evidence` accept `turn`. |
| `factcheck/test_statute_http.py` (PR 2) | `bounded_get` sends `DespatchFactCheck/0.1` even on a client defaulting to `Arco/0.1`; never auto-follows redirects; an untrusted redirect hop is refused; the byte cap aborts the stream; the breaker opens on 3 timeouts/5xx/429 and **not** on 404 or `too_large`; every fixture's probe size fits its cap (BOE `/texto/bloque` 512 KB). |
| `factcheck/test_statute_uk.py` (PR 2) | The UA header is always sent; date validation happens before the request; 404 → `absent` and **no** current-text fallback; path rules per section, schedule paragraph and SI (`/made`, never `/enacted`); `Restrict*` window from the nearest ancestor (including `Schedule`/`Pblock` with no `P1group`), not the root; `EnactmentDate`/`Made` for `/enacted`/`/made`; extent alternatives fail closed; Prospective/Repealed/UnappliedEffects flags; `<Commentaries>` retrospective flag; never requests `/data.xml` without a provision path or with no date; a future date is never requested; citation URL carries a fragment. |
| `factcheck/test_statute_boe.py` (PR 2) | `ambito@codigo:1` is always in the query; `Accept: application/xml` on `/bloque`; no unknown params; every `AAAAMMDD` parsed with `strptime` (a raw-string comparison would fail the fixture); both `fecha_publicacion` and `fecha_vigencia <= as_of`; the version sort `(fecha_vigencia, fecha_publicacion, doc_index)` on the `a181`/`a274` fixtures; on `a183ter`, the `vacatio_gap` check runs **before** `fecha_caducidad` exclusion and resolves the amending norm via `/analisis`; an unresolved or ambiguous amending norm → `absent`; `(Suprimido)` → repealed; no `<img>` in the text; canonical URL with fragment; the ELI HTML page rejected. |
| `factcheck/test_xmlsafe.py` (PR 2) | DOCTYPE/ENTITY rejection; UTF-16/UTF-32 BOM rejection; a non-UTF-8 `encoding=` declaration rejected; invalid UTF-8 rejected; a DOCTYPE hidden by UTF-16 encoding is still rejected; byte cap; parse in a thread. |
| `factcheck/test_bills.py` (PR 3) | `displayDate`/`FRBRdate` gating; the live `first_seen_utc` exception applies only to live sittings; Commons `links[]`-only → `needs_upload`, **zero** requests to `publications.parliament.uk` or `bills.parliament.uk` (MockTransport asserts the host set); amendments use `amendmentId`; raw amendment observations stored unstripped; bill matching and labels use `originatingHouse` and `stageSittings <= as_of`, never `currentHouse`/`currentStage`/`isAct`/`sponsors`; the search endpoint never called from `legal_evidence` (claim path). |
| `factcheck/test_bill_index.py` (PR 3) | SQLite round trip; `INSERT OR REPLACE` with `print_id=''` deduplicates (no `NULL` PK duplicates); LRU p95 < 5 ms and SQLite p95 < 100 ms on 2,000 provisions (timed, generous CI margin); rebuild after the file is deleted; a second connection in another thread (standing in for the worker process) reads while warm-up writes (WAL, `busy_timeout`); `preload.ensure` takes the lease once; auto bindings land in `session_bill` and the `SessionConfig` JSON on disk is byte-identical afterwards. |
| `tests/test_desk_api.py` (extend, PR 3) | `POST /live/sessions/{id}/bill-text`: access-guarded, 10 MB and 300-page caps, `published_on > as_of` → 400, untrusted `canonical_url` → 400, binds via `dataclasses.replace` + `save()` and mirrors into `session_bill`; `load_imported` coerces a JSON `bills` list to a tuple and normalises bad `bills`/`as_of` values without dropping the session (pack stays `es`). |
| `tests/test_batch.py` (extend, PR 3) | The preload wait happens after transcription; a cancelled `bills_ready` does not abort the batch; a cancelled batch job still re-raises. |
| `factcheck/test_second_reader.py` (PR 4) | Trigger only on `contradicted`/`misleading` whose surviving source's evidence item has `legal` (`supported`, `context`, `unverified`, non-legal, and a model-only legal claim untouched); the transition clamp never upgrades; timeout → `context` with legal sources and `review="second_read_timeout"`; **no draft `conclusion` or `summary` (and no reviewer free text) survives timeout, soften or reject**; per-path budgets and bundle caps (UK Stage 1 3.5 s / ~10,000 chars, pack 12 s, deep 45 s); `guard_verdict` re-run drops an invented quote; the official-URL check; Stage 1 hold publishes no decisive status before the review and exactly one extra revision; Stage 2 supersedes an upheld Stage 1 verdict and logs `legal_flip`; a retract cancels the review. |
| `tests/test_contracts.py` (extend, PR 1/2/4) | New optional `CheckSource` (`provision`, `as_of`, `legal_kind`, `legal_status`) and `CheckEvent` fields validate; legacy events without them still validate; `source_hash` is unchanged by `provision`/`review` fields. |
| `factcheck/test_hindsight.py` (PR 2–3) | **Hindsight leak suite.** Every connector is driven with `as_of = D`. MockTransport serves content dated `D+1` (a publication, a version, a stage sitting, a decision, a Lex hit) and asserts that none of it reaches the `evidence` passed to the editor. **Cross-sitting replay:** preload sitting D2, then replay sitting D1 (`D1 < D2`) against the same SQLite file; zero D2 amendments or decisions appear. **Mid-stage replay:** an amendment from a stage whose last sitting is after `as_of`, and on no admissible amendment paper, is excluded. **Retroactive amendments:** the BOE version published after `as_of` with `fecha_vigencia <= as_of` is never selected; the CLML section with a post-`as_of` `<Citation>` is flagged `retrospective_effect` and never backs a decisive verdict. A property test over random `as_of` across the fixtures asserts every admitted item's validity and publication dates are ≤ `as_of`. |
| `factcheck/test_memory.py` (PR 3) | Warm-up of the 1.6 MB-class AKN fixture (synthetically inflated) keeps the `tracemalloc` peak (or an isolated subprocess's RSS) under 80 MB; hub events carry no `text` field and no field longer than 2,000 characters, which `MAX_QUOTE_CHARS` makes deterministic. |

**Acceptance per PR:**
- offline: `scripts/check.py` is green, with no change to existing selftest outputs;
- manual release gate: UK and ES replay demos (`factcheck/benchmark.py`, real key) show no regression in verdict distribution on non-legal claims;
- PR 4 additionally meets the manual gates in 3.5.

## Implementation rules
- Small PRs, each with tests, following the `factcheck/test_worker.py` and `test_packs.py` patterns. Each PR description names the plan pillar and items it implements.
- Never bypass Cloudflare, Akamai or any bot challenge. Never spoof browsers. Use one honest UA (`DespatchFactCheck/0.1`), set per request, on every connector.
- Never treat `ContextNote.explanation` as evidence or as a search term. Never accept a citation that is not located verbatim in the quote or turn.
- Never let the model set legal metadata; copy it from evidence.
- Never put bulk legal text in hub events, and never republish a `claim` to attach data.
- Gate `as_of` at read time; the SQLite index stores raw observations only.
- Every verdict, including second-reader revisions, passes `guard_verdict` last.
- No new heavy dependencies (only declaring `httpx`). Stdlib XML with encoding and DTD rejection only.
- Never commit secrets or `_local/` artefacts. Fixtures are trimmed public official data.

## Appendix: Wave 3 review resolution index

| Finding | Resolution | Where |
|---|---|---|
| C1 cross-sitting amendment leak | Raw observations, `PRIMARY KEY (bill_id, amendment_id, observed_as_of)`, read-time gating in `index.lookup()`, D2→D1 replay test | 1.3, 2.3, 4.5 |
| C2 mid-stage amendment admission | Replay: stage's last sitting or amendment paper `<= as_of`; live: `first_seen_utc <= sitting_end_utc` | 1.3, 2.3, 4.5 |
| C3 retroactive amendments | BOE both-date filter and sort; CLML `<Commentaries>` → `retrospective_effect`, never decisive; fixtures | 1.3, 1.4, 4.3, 4.5 |
| C4 draft `conclusion` survives demotion | Both `summary` and `conclusion` replaced with neutral copy | 3.4, 4.5 |
| H1 two worker topologies | Topology note; worker reads SQLite (WAL, `busy_timeout`); `preload.ensure` | Architecture, 2.2, 2.3 |
| H2 legal fields in LLM schema | `EditorSource`; `guard_verdict` copies from evidence; trigger on `valid[url]["legal"]` | Invariants, 1.4, 3.1, 4.2 |
| H3 shared URLs overwrite | Unique fragment URLs; uniqueness test | 1.3, 1.4, 2.3, 4.5 |
| H4 unbounded quotes | `MAX_QUOTE_CHARS = 600` | 1.4, 1.5, 4.2, 4.5 |
| H5 `live` from `date == today` | Flag-only `live` | 1.3, 4.5 |
| H6 model-output refs, `turn` | Verbatim location via `locate_quote`; `argument` binds only; `turn` parameter | Invariants, 1.2, 4.5 |
| H7 legislation.gov.uk coverage | Path rules for sections, schedules, SIs (`/made`); nearest-ancestor `Restrict*`; SI spike; extent fail-closed | 1.2, 1.3, 4.1, 4.5 |
| H8 BOE step 2, amending norm, dates | `strptime` parsing; `vacatio_gap` check before exclusion via `/analisis` | 1.3, 4.3, 4.5 |
| H9 second-reader budgets | UK Stage 1 ~3,000 tokens; pack 12 s; timeout-rate gate ≤ 10% | 3.1, 3.2, 3.5, 4.1 |
| M1 UK search date filter | `elif as_of:`; both `deep_search` sites; UK test | 1.3, 1.4, 4.5 |
| M2 UA and redirects | Per-request UA, `follow_redirects=False`, hop validation | 1.3, 4.3, 4.5 |
| M3 breaker and caps | Transport/timeout/5xx/429 only; BOE bloque 512 KB; fixture-size test | 1.5, 4.3, 4.5 |
| M4 legal evidence slots | ≤ 3 items, ≤ 8,000 chars each, ≤ 20,000 total | 1.4, 2.3, 2.4 |
| M5 Bills live-state fields | `originatingHouse` + `stageSittings <= as_of` only | 2.1, 2.4, 4.5 |
| M6 config mutation, `load_imported` | Auto bindings in `session_bill`; manual via `dataclasses.replace`; non-raising coercion | 2.1, 2.3, 4.2, 4.5 |
| M7 NULL PK duplicates | `TEXT NOT NULL DEFAULT ''` on all PK columns | 2.3, 4.5 |
| M8 XML encoding | BOM and encoding rejection, strict UTF-8, DTD check on decoded text | 1.5, 4.5 |
| M9 `ByteLRU` accounting | `sys.getsizeof` + overhead | 1.1, 1.5, 4.5 |
| M10 memory test | `tracemalloc` or subprocess | 1.5, 4.5 |
| M11 parse concurrency, upload caps | Shared `parse_slot`; 10 MB / 300 pages; per-page checks | 1.5, 2.3, 4.1 |
| M12 CI vs release gates | Offline `scripts/check.py` vs manual `benchmark.py` | 3.5, 4.5 |
| M13 Stage 2 demotion rule | Stage 2 supersedes; `legal_flip` telemetry | 3.4 |
| L1 code references | `hub/store.py:182-192`; `catalog.py:554` is URL import; `/live/prepare` awaits `runtime()`; no import hook | Baseline, 2.2 |
| L2 impacted tests | `test_worker.py:272`, `:150`, `test_packs.py`; `MutableMapping` | 1.1, 1.4, 4.1 |
| L3 `as_of_sensitive` | Removed; both caches keyed by `(url, as_of.date if not live else None)` | 1.3, 1.4 |
| L4 hold revision wording | Hold replaces the draft revision; +1 on triggered claims | 3.4 |
| L5 retract POST race | `_fold_with_meta` ignores checks for retracted claims | 1.4, 3.4, 4.5 |
| L6 batch wait, naming | Wait after transcription; safe cancellation; `DESPATCH_BATCH_CHECK_WAIT_S` note; `legal_kind` | 2.2, 4.2, 4.5 |
