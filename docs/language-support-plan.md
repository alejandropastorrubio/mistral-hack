# Language support plan: Russian and Chinese debates, output in English or the source language

Status: **approved for implementation** (December 2026).
Reviews this plan already absorbed:
- Claude's code survey;
- a critique by Gemini 4 Neon;
- an arbitration by GPT-6.2 Astra, which chose native-first generation.

Line references are from commit `7abf438` and may drift.

## Goal

Marx/Arco must analyse Russian (`ru`) and Chinese (`zh`, Simplified) debates live, with the same outputs it already produces for English:
- transcript and speakers;
- arguments and context notes;
- "Right now", answered/not answered;
- topics;
- fact-checks;
- the briefing.

The viewer chooses the output language: **English, or the debate's own language**. Spanish (`es`) sessions move to the same mechanism.

Out of scope for now:
- other cross-language pairs (e.g. ru→zh);
- languages beyond en/es/ru/zh;
- Traditional Chinese output.

## Architecture decision: native-first, English derived

| Output | Generated in | English version |
|---|---|---|
| Claims (argument, context notes), points, "Right now"/insight, topic cards | The debate's language | Translated from the native card, with a per-session glossary. Prewarmed while an English viewer is subscribed. |
| Fact-check | **One** verdict (status code, citations, original-language evidence spans) | Only the explanation is translated. Translated quotations are labelled as translations. The exact-quote guard always runs on the **original** evidence. |
| Briefing | The debate's language, from revision-pinned material | Translated on request, cached per language |
| Transcript | As spoken, with timestamps | Optional English per segment, on request |
| Topic map (`DESPATCH_GRAPH=1`, off by default) | The analyzer call also returns a short **English** `argument_en` and `topic_en` label next to stable topic IDs, **only when the graph is on** | The graph's English-tuned heuristics (`graph/salience.py`, `taxonomy.py`, `fidelity.py`) run on that projection, so no per-language keyword lists |

**Why this design**
- The English-tuned deterministic code is almost entirely in the optional graph:
  - `server.py:257` keeps the graph off by default;
  - claims are published before graph ingestion (`server.py:449-452`).
  So an English pivot would protect very little code.
- It costs native viewers nothing extra:
  - bilingual single-call output delays every card by about 2–3 s;
  - an eager translation step makes them watch English cards flip.
- It keeps journalists' wording grounded in what was actually said.

**Cost per debate hour** (Astra's estimate, model calls only, PMQs cadence of about 102 turns/h):

| Option | Model calls, ru / zh | Added delay |
|---|---|---|
| **Native, lazy English (chosen)** | $1.54 / $1.49 | Native: none. English: about $0.03/h for full coverage, 1–4 s on first view, 0 when cached. |
| Bilingual single call | $1.79 / $1.74 | 2–3 s on every card |
| English pivot + eager translation | $1.92 / $1.87 | Native version 3–6 s late |

Speech-to-text (Voxtral Realtime, $0.48/h) and search-tool fees come on top of all three options.

**Event schema**
- **Content events**: `{session, type, id, revision, source_lang, fields, evidence_refs}`.
- **Translation events**: `{type: "translation", session, target_type, id, revision, source_hash, lang, fields, model}`.
- `fold()` (`live/server.py:106`) and the dashboard apply a translation **only when `revision` and `source_hash` match exactly**. This covers retraction, reset and shuffled replay.
- **Why this matters**: `check` publishes up to 4 times per claim (`factcheck/worker.py:456, 472, 489, 508`) and `topic` refreshes every 25 s (`server.py:494`). Without the match rule, a stale translation can overwrite a newer verdict.
- **Never republish a `claim` to attach translations.** The fact-checker dedupes on a fingerprint of the whole claim (`worker.py:559-566`, `prechecked.py:14-16`) and would restart the check.
- **Where the translator runs**: as a **hub subscriber** with restart backfill, because `factcheck/worker.py:408` publishes straight to the hub and bypasses `Runtime.publish`.
- **On a cache miss**: the dashboard shows a "translating…" pending state.

**Model pinning.** The code uses `mistral-medium-latest`. Phase 0 pins explicit model versions for benchmarks, because Medium 3.5 is reported deprecated.

## Phases and PRs

Each phase is one PR (or a few small ones) against `main`. Each PR is green, self-contained and reviewed before the next phase depends on it. Phases 1, 2 and 5a can proceed in parallel after Phase 0.

### Phase 0: Feasibility gate (spike, about 1 day). PR: `scripts/lang_spike/` plus a results doc.
1. **Clips.** Source 2–3 min clips of real public Russian and Chinese political debates or parliamentary sessions. Commit only small, legally reusable excerpts, or store them under `_local/` and document how to fetch them.
2. **Voxtral.** Run `voxtral-mini-transcribe-realtime-3` with `language=ru` and `language=zh`. Measure:
   - transcription quality;
   - diarization;
   - `context_bias` in native script;
   - whether `speaker_references` accepts non-ASCII keys (`server.py:555`);
   - lag.
3. **Generation paths.** Replay 30 ru and 30 zh turns (include unspaced Chinese, legal terms, negations, corrected figures, 万/亿, Russian `1 000 000`) through:
   - (a) native-first plus lazy English (Mistral Small and Medium);
   - (b) bilingual single call;
   - (c) English pivot.
   Record billed tokens and p50/p95 time to card per path.
4. **Source reachability.** Fetch and extract from `.gov.ru` and `.gov.cn` and from international sources (IMF, World Bank, UN, OECD). Check:
   - TLS (Russian MinTsifry CA);
   - geo-blocking;
   - JS-only pages;
   - PDF extraction (pypdf on CJK).
   Also measure web-search recall on 5 real claims per language.
5. **Go/no-go thresholds.**
   - Fidelity, scored by blind bilingual review if available, otherwise a strong-model review flagged as such:
     - zero changed verdicts, figures or negations;
     - 100% original-quote matches;
     - zero stale translations under shuffled replay;
     - at least 95% of substantive turns admitted.
   - Speed: ship lazy English if warm p95 overhead is ≤2 s and native p95 overhead is ≤1 s. Otherwise test eager prewarming with Mistral Small before considering bilingual generation.

### Phase 1: Script-safe text handling. PR: `despatch/text.py` plus call-site fixes and tests.
- **New module `despatch/text.py`** with `name_key` (NFKC plus `\p{L}`, never empty for non-Latin), `token_count` (CJK-aware), `tokens` (Unicode words, CJK character bigrams), `sentences` (`.?!。？！…`), `truncate` and `is_cjk`.
- **Name keys**: `live/feeds.py:160-165` and every use of them:
  - `turns.py:50, 85`;
  - voice WAV paths `server.py:88, 95, 856`;
  - `sessions.py:68`;
  - `/live/camera/photo` `server.py:906`;
  - `feeds.py:100`.
- **Word counts and thresholds**:
  - `analysis/analyzer.py:77` (`MIN_WORDS`);
  - `turns.py:26-27, 72, 181, 221, 230, 313, 330`;
  - `server.py:502`.
- **Sentence ends**: `turns.py:258`, `live/reader.py:132-143` (`tidy`), `graph/extraction.py` `_SENTENCE`.
- **Topic IDs**: `analysis/postprocess.py:65` `slugify` (non-Latin topics all become `"other"`) should use the stable slug approach of `graph/models.py:44-52`.
- **Context terms**: `analyzer.py:39` `_term_key` empties non-Latin terms, so `:191` drops every note.
- **Quote location**: `postprocess.py:8-12, 23`. Add a character-level fallback for CJK and strip `«»「」『』`.
- **Truncation**: `factcheck/worker.py:68-70` `short_conclusion`.
- **Graph word regexes**: `graph/extraction.py:65, 190-199`.
- **Tests**:
  - no name-key collisions across ru/zh/en;
  - CJK counts;
  - quote location in ru/zh;
  - the existing `住宅` slug test still passing;
  - a Chinese turn with no spaces or digits is admitted.

### Phase 2: Language settings and routing. PR.
- **`SessionConfig`** (`live/sessions.py`):
  - `source_language` (keep `audio_language` as a backward-compatible alias);
  - `output_languages` (default `(en, source)`);
  - `country` (selects the fact-check pack);
  - `timezone` (replaces the fixed `Europe/London`);
  - per-participant `display_name`/`surname`, so Russian name order isn't guessed.
  Expose them in `public()` (`sessions.py:56`). Make `load_imported` (`sessions.py:203-217`) tolerant of schema changes.
- **Fact-check routing**: the worker must read `all_sessions()`, not `BUILT_IN` (`worker.py:527, 554`), and route by `country`, not by the Spanish session id (`worker.py:463`).
- **Mic debates**: `server.py:836-869` stops hard-coding UK. Add a language and country picker. Run `debate_facts.match` (`server.py:442-447`) only for the UK tax preset.
- **Strings matched by wording**: replace them with status codes, localised in the UI:
  - `"Checking sources."` (`server.py:245`, `worker.py:399, 471`, `app.js:112`);
  - vote `"Aye"/"No"/"Did not vote"` (`server.py:404`, `app.js:395, 481-485`);
  - `Briefing.flagged.verdict` should become a `Literal` enum (`reader.py:106`, `app.js:670`).
- **Dashboard bench labels**: `app.js:1957-1963` hard-codes PSOE/PP for every non-UK session. Bench labels come from the session's sides and parties.

### Phase 3: Native-first generation and the translation layer. PR(s).
- **Prompts**:
  - analyzer: `prompt.py`, `TurnAnalyzer(lang=…)` driven by `source_language` instead of `server.py:168`;
  - reader: `reader.py:22, 71, 92, 122`;
  - fact-check editors: `worker.py:73-79, 283-298`.
  They write in the source language with a **per-language neutral style guide**: attribution verbs equivalent to "Said…"/"Asked…", never stating claims as fact.
- **Seed topics and ritual lists** (`analyzer.py:31-55`) become per-language or ID-based.
- **Graph on**: the analyzer additionally returns `argument_en`/`topic_en`, and the graph consumes those.
- **Translator service** (hub subscriber; Mistral Small by default, Medium as fallback):
  - structured output preserving keys;
  - a per-session glossary (participants, parties, institutions, terms);
  - never translates verbatim quote fields, only adds `*_en` companions;
  - translates lazily when an English viewer is present, eagerly when prewarm is on.
- **Revision/hash**:
  - add `revision` and `source_hash` to content events;
  - `fold()` keeps `translations[target_type][id][lang]` and applies only exact matches;
  - `/live/state` and `/live/stream` accept `?lang=`.
- **Briefing**: `POST /live/briefing?lang=`. Native generation, translated variant cached.
- **Tests**:
  - shuffled replay gives zero stale translations;
  - a claim does not restart its fact-check;
  - restart backfill.

### Phase 4: Dashboard i18n and language switch. PR(s).
- **`web/i18n.js`**, modelled on `web/brand.js`:
  - language from `?lang=`, then localStorage, then the default;
  - `t(key, vars)` using `Intl.PluralRules` (Russian has 3 forms), `Intl.DateTimeFormat` (session timezone) and `Intl.NumberFormat`;
  - string tables en/ru/zh/es.
- **First pass covers the live dashboard core** (top bar, cards, Right now, checks, topics, briefing, speaker panel, mic setup). The guided tours, the quote tour and the parliamentlive import drawer come later.
- **Language toggle** next to the brand switch. It re-renders cards, topics, checks and the briefing. A single field accessor `tx(obj, field)` reads the matching translation or falls back with a pending marker.
- **Remove English pattern-matching on model output**: `app.js:101, 112, 473, 670, 774, 1596`.
- **Typography**:
  - `<html lang>` plus per-block `lang`;
  - a system CJK font stack (`PingFang SC`, `Microsoft YaHei`, `Noto Sans CJK SC`). Don't depend on Google-hosted CJK fonts, which fail behind the GFW.
  - verify Cyrillic in Atkinson Hyperlegible Next and Source Serif 4;
  - `:lang(zh)` turns off letter-spacing and italics;
  - `overflow-wrap: anywhere; hyphens: auto`;
  - « » for Russian.
- **Text helpers**:
  - CJK-aware `trim()` (`app.js:100`);
  - caption join without spaces for zh (`app.js:754-757, 604`);
  - scorecard counts (`app.js:365, 431`);
  - `keyOf()` (`app.js:783`) mirrors `text.name_key`;
  - `surname()`/`initials()` use the session's participant `surname`;
  - topic sides are matched to speakers by ID, not surname (`app.js:522`).

### Phase 5: Fact-check packs for Russia and China. PR(s).
- **5a, per-country packs**: generalise `factcheck/spain.py` and `worker.py:415-446` into `factcheck/packs/{uk,es,ru,cn}.py`, each with:
  - trusted domains and publishers;
  - a native-language search prompt;
  - editor rules;
  - a date cutoff;
  - a source-type taxonomy.
- **Source policy for ru/cn**:
  - prefer international and independent primary data (IMF, World Bank, UN, OECD, BIS, WHO);
  - tag state sources with a visible **"State source"** badge;
  - a lone uncorroborated state figure is capped at **"Needs context"**.
- **Fetching**:
  - charset detection (Windows-1251, GBK; `worker.py:209`);
  - Chinese quotes compared with whitespace removed (CJK PDFs);
  - Simplified/Traditional normalisation for matching;
  - the minimum quote length (`worker.py:250`, 20 chars) and minimum page length (`:215`, 200 chars) become script-aware;
  - excerpt scoring (`library.py:78-79`, `retrieval.py:51-58`) uses `text.tokens` (CJK bigrams) and searches with the **native** argument;
  - handle TLS and geo-block failures gracefully.
- **Numbers**: `graph/fidelity.py:26-29` and figure checks parse 万/亿/млн/млрд and Russian space-grouped thousands with decimal commas.

### Phase 6: Demo sessions and end-to-end evaluation. PR.
- One built-in ru session and one built-in zh session: clip, speaker cues, voice refs, native-script `context_bias`, participants with display names and surnames, country.
- A full replay test per language, which must show:
  - distinct speakers;
  - separate topics;
  - 100% quote matches;
  - translations within budget;
  - checks routed to the right pack.
- A translation spot check: names consistent, quotes never translated in place.
- Update the README and `docs/architecture.md`.

### Later (not in this plan's PRs unless time allows)
- Topic-map localisation: translated labels, translatable placeholders such as "General discussion"/"Said: …" (`graph/summarizers.py:31-32, 96`), embedding threshold recalibration (`graph/embeddings.py:25-26`).
- i18n of the import drawer. (The tours and the quote tour are translated; interface and content language are now separate settings, see `web/i18n.js`.)
- More output languages.

## Implementation rules
- Small PRs, each with tests (`analysis/selftest.py`, `hub/selftest.py`, `graph/selftest.py` and `factcheck/test_worker.py` patterns).
- Each PR description says which plan phase and items it implements.
- No regressions on English/UK sessions. Run the existing selftests every time.
- Never translate verbatim quotes in place. The exact-quote guards always compare against original text.
- Never commit secrets (`.env`, `MISTRAL_API_KEY`).

## Phase 0 amendments (approved December 2026)

Phase 0 ([PR #10](https://github.com/alejandropastorrubio/mistral-hack/pull/10), `docs/lang-spike-results.md`) passed for Russian. Chinese **failed** the strict fidelity gate: 1 changed figure or negation per 28 turns. The approved decision is a conditional go for both languages, with these changes. The architecture is unchanged.

- **English is prewarmed, not lazy.**
  - Warm lazy p95 was 2.17 s (ru) and 3.48 s (zh) on Small, above the 2 s limit.
  - So English translations are generated eagerly with `mistral-small-2603` while an English viewer is subscribed (Phase 3).
  - Pinned models: `mistral-medium-2604` for native generation, `mistral-small-2603` for translation.
- **Phase 1 additions.**
  - `text.py` gains `to_simplified()`, a Traditional→Simplified normaliser. Voxtral `language=zh` output drifts about 25% to Traditional, even on PRC audio. Apply it to zh transcripts and to every matching path, including quote location.
  - `TurnBuilder` flushes a turn on a silence gap or a CJK character cap, not only on sentence punctuation. Voxtral zh realtime output has **no punctuation**.
  - `ASR_DELAY` (`server.py:68`) becomes configurable. The measured lag is 0.9–1.4 s.
- **Phase 3 additions.**
  - **Deterministic numeric verifier** on every translation: parse 万/亿/万亿/млн/млрд, Russian space-grouped numbers and decimal commas on both sides. On a magnitude mismatch, retry with `mistral-medium-2604`. If it still mismatches, mark the translation failed and don't show it.
  - **Negation rules** in the zh/ru analyzer and translator prompts: keep contrastive negations (不是…而是, 不得超过, не…а) and legal caps.
  - A verifier test covering the failing Phase 0 cases (`6万亿元`, `zh_15`, `zh_28`).
- **Phase 5 additions.**
  - **Dual-language search**: a native query plus an English query, so international sources are found. Native-only Chinese search returned 0/5 international sources.
  - Accept World Bank API JSON (`api.worldbank.org`).
  - Treat IMF/OECD HTTP 403, Russian MinTsifry-CA TLS failures, `.gov.cn` DNS/JS-only pages and empty CJK PDF extraction as graceful "unreachable" outcomes, falling back to the search tool's snippets.
- **Chinese release gate.**
  - Before Phase 6 marks zh as shipped, re-run the Phase 0 zh fidelity benchmark with the Phase 1 and Phase 3 fixes. It must show zero changed figures and negations.
  - A human bilingual reviewer must sign off.
  - Russian is not blocked by this gate.
