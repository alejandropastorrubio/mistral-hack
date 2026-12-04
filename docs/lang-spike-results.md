# Phase 0 Language Feasibility Spike Results (`ru` / `zh`)

**Plan reference:** [docs/language-support-plan.md](language-support-plan.md), Phase 0 (items 1–5)  
**Date:** 2026-12-04  
**Scripts & raw JSON artifacts:** `scripts/lang_spike/` and `scripts/lang_spike/results/`  
**Total estimated API spend:** **~$2.85** (well under the $10 budget; see §7)

---

## Executive Verdict: Go / No-Go & English Delivery Mode

- **Russian (`ru`):** **GO** — meets every Phase 0 fidelity, admission, quote-match, and stale-translation threshold on Path (a2) (`mistral-medium-2604` native-first + `mistral-small-2603` translator).
- **Chinese (`zh`, Simplified):** **NO-GO on raw LLM output alone / CONDITIONAL GO with two deterministic guardrails** — strict "zero changed verdicts, figures or negations" threshold was **missed** across all tested `zh` paths (1 contrastive-negation omission in native extraction on `zh_28` in the primary run; in a prompt-hardened follow-up, `zh_17`/`zh_28` were fixed, but `mistral-small-2603` committed a stochastic 10× `万亿` translation error on `zh_10` — `6万亿元` → `"60,000 billion yuan"` — and native extraction dropped a legal cap negation on `zh_15`). Meanwhile, **English pivot (Path c)** and **Bilingual single call (Path b)** performed significantly worse on Chinese figures (3 and 1 critical errors respectively, including 10× `亿` inflation). Proceeding to Phases 1–3 for `zh` is viable **only if** Phase 3 adds:
  1. a deterministic `万`/`亿`/`万亿` numeric-magnitude check between native claims and English translations (retrying on `mistral-medium-2604` or flagging on mismatch), and
  2. explicit contrastive-negation instructions + human bilingual spot-review before Phase 6 release.
- **Lazy vs. Prewarmed English decision:** **EAGER PREWARM with `mistral-small-2603`** (triggered by the hub subscriber whenever an English viewer is subscribed). Warm lazy English p95 overhead was **2.174 s (`ru`)** and **3.478 s (`zh`)** on Small — exceeding the **≤ 2.0 s** lazy gate (Medium also exceeded on `zh` at **3.290 s**). Native-first added **0.000 s** overhead to native viewers (≤ 1.0 s gate passed). Eager prewarm with `mistral-small-2603` processed all 28 substantive turns in **8.09 s (`ru`, p95 2.304 s)** and **11.14 s (`zh`, p95 3.176 s)** — well inside live debate turn cadence (~15–35 s/turn), yielding 0 s cache-hit wait on scroll/switch without delaying native viewers.

### Phase 0 Go / No-Go Summary Table

> **Review caveat:** Fidelity was scored by **`mistral-large-4` (`reasoning_effort="low"`)** — **model review, not human bilingual review**.

| Gate Criterion | Plan Threshold | Path (a2) Native Med + Small Tx (`ru`) | Path (a2) Native Med + Small Tx (`zh`, primary) | Path (a2) `zh` Follow-up (negation rule) | Path (b) Bilingual Med (`ru` / `zh`) | Path (c) English Pivot (`ru` / `zh`) | Status |
|---|---|---|---|---|---|---|---|
| Changed verdicts / stance *(model review)* | **0** | **0 / 28** | **0 / 28** | **0 / 28** | 1 / 1 | 0 / 0 | **PASS** (a2) |
| Changed figures *(model review)* | **0** | **0 / 28** | **0 / 28** | **1 / 28** (`zh_10`: `6万亿`→`60,000B`) | 0 / **1** (`zh_14`: 10× `亿`) | 0 / **3** (`zh_08,14,26`) | **PASS** `ru` / **FAIL** `zh` (needs deterministic magnitude guard) |
| Changed negations *(model review)* | **0** | **0 / 28** | **1 / 28** (`zh_28`, in extraction) | **1 / 28** (`zh_15`, in extraction) | 0 / **1** (`zh_28`) | 0 / 0 | **PASS** `ru` / **FAIL** `zh` (extraction compression) |
| Quotes translated in place | **0** | **0 / 51** | **0 / 68** | **0 / 62** | 0 / 0 | 0 / 0 | **PASS** |
| Original-quote matches (verbatim in source) | **100%** | **100.0%** (51/51) | **100.0%** (68/68) | **100.0%** (62/62) | 100% / 100% | 100% / 100% *(98.1% exact RU)* | **PASS** |
| Stale translations (500 shuffled replays + reset) | **0** | **0 / 500** *(vs 15.09/replay unguarded)* | **0 / 500** | — | N/A | N/A | **PASS** |
| Substantive turns admitted (with Phase 1 filter) | **≥ 95%** | **100.0%** (28/28) | **100.0%** (28/28) *(current filter: **46.4%** 13/28!)* | **100.0%** (28/28) | 100% / 100% | 100% / 100% | **PASS** *(requires Phase 1 filter)* |
| Ritual turns rejected | — | **100%** (2/2) | **100%** (2/2) | **100%** (2/2) | 100% / 100% | 100% / 100% | **PASS** |
| Native p95 overhead | **≤ 1.0 s** | **0.000 s** *(vs pivot extract: −0.022 s)* | **0.000 s** *(vs pivot extract: +0.861 s)* | **0.000 s** | **+1.463 s** / +0.677 s | **+2.553 s** / **+2.978 s** | **PASS** (a2) / **FAIL** (b RU, c) |
| Lazy English warm p95 overhead | **≤ 2.0 s** | **2.174 s** (Small) / 1.821 s (Med) | **3.478 s** (Small) / **3.290 s** (Med) | **2.902 s** (Small) | N/A (bundled) | N/A (native late) | **FAIL** → **Use Eager Prewarm (Small)** |

---

## 1. Public Clips Sourced (Deliverable 1)

Audio is stored locally under gitignored `_local/clips/` and reproducible via [`scripts/lang_spike/fetch_clips.sh`](../scripts/lang_spike/fetch_clips.sh). No audio files are committed.

| Lang | Clip | Source URL | Licence / Reuse Terms | Timestamps & Length | Speakers |
|---|---|---|---|---|---|
| `ru` | State Duma KPRF faction briefing on draft Local Self-Government law (*«Закон о местном самоуправлении обрубит корни у дерева»*) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:%C2%AB%D0%97%D0%B0%D0%BA%D0%BE%D0%BD_%D0%BE_%D0%BC%D0%B5%D1%81%D1%82%D0%BD%D0%BE%D0%BC_%D1%81%D0%B0%D0%BC%D0%BE%D1%83%D0%BF%D1%80%D0%B0%D0%B2%D0%BB%D0%B5%D0%BD%D0%B8%D0%B8_%D0%BE%D0%B1%D1%80%D1%83%D0%B1%D0%B8%D1%82_%D0%BA%D0%BE%D1%80%D0%BD%D0%B8_%D1%83_%D0%B4%D0%B5%D1%80%D0%B5%D0%B2%D0%B0%C2%BB._%D0%9D.%D0%92._%D0%9A%D0%BE%D0%BB%D0%BE%D0%BC%D0%B5%D0%B9%D1%86%D0%B5%D0%B2,_%D0%9C.%D0%9D._%D0%9C%D0%B0%D1%82%D0%B2%D0%B5%D0%B5%D0%B2,_%D0%93.%D0%9F._%D0%9A%D0%B0%D0%BC%D0%BD%D0%B5%D0%B2.webm) | **CC BY 3.0** | `00:00:30–00:03:05` (**155 s**); disjoint voice refs `00:00:08–00:00:18` & `00:03:20–00:03:30` | 2 in clip: Николай Коломейцев, Михаил Матвеев |
| `zh` (TW) | Taiwan Legislative Yuan plenary interpellation (2024-09-27): total budget, NCC Act, Indigenous Logging Ban Compensation Act | `https://www.youtube.com/watch?v=unp9tH4kZx4` | Public parliamentary broadcast (Taiwan Copyright Act Art. 9 public proceedings; **Traditional-script context**) | `00:01:00–00:03:45` (**165 s**); disjoint voice refs `00:00–00:10` & `00:33–00:43` tested against `00:45–01:40` | 2 in clip: 翁曉玲 (KMT), 卓榮泰 (Premier, DPP) |
| `zh` (PRC) | 14th NPC 4th Session Economic Theme Press Conference (2026-03-06, CCTV中文) | `https://www.youtube.com/watch?v=tV44qcx-AHM` | Public official press conference broadcast (**Simplified-script context**; official transcript published by NDRC/Xinhua) | `00:03:00–00:05:45` (**165 s**); official NDRC reference covers `102–165 s` | 1 in clip: 郑栅洁 (NDRC Chair) |

---

## 2. Voxtral Realtime Spike (Deliverable 2)

Tested `voxtral-mini-transcribe-realtime-3` (matching `src/despatch/live/server.py:554`) with `diarize=True`, `audio_format=pcm_s16le@16kHz`, `target_streaming_delay_ms=480`, streamed at **1.0× real-time** in 100 ms chunks (`scripts/lang_spike/voxtral_spike.py`, `voxtral_analysis.py`; raw results in `results/voxtral_spike.json` and `results/voxtral_summary.json`).

### 2.1 Quality, Diarization, Punctuation & Script Stability

| Run | Audio (s) | Quality Metric | Raw Error | T→S Normalized Error | Punctuation Emitted | Traditional Variant Chars | Speakers Detected | First Event / Switch Lag / Tail Flush Lag |
|---|---:|---|---:|---:|---:|---:|---|---|
| `ru_base` | 155.0 | WER vs `voxtral-small-transcribe-3` offline ref | **6.46%** | — | **61** / 2,165 chars | 0 | `['speaker_1', 'speaker_2']` (2/2 exact) | 2.88 s / **0.9–1.0 s** / 2.81 s |
| `zh_tw_base` | 165.0 | CER (`0–92 s`) vs audited Simplified ref | **10.11%** | **9.57%** | **0** / 707 chars | **97** (13.7%) | `['speaker_1', 'speaker_2']` (2/2 exact) | 1.27 s / **0.9–1.4 s** / 1.50 s |
| `zh_tw_bias` | 165.0 | CER (`0–92 s`) vs audited Simplified ref | **39.63%** | **10.11%** | **0** / 715 chars | **212** (29.7%) | `['speaker_1', 'speaker_2']` | 1.72 s / — / 0.82 s |
| `zh_prc_base` | 165.0 | CER (`102–165 s`) vs official NDRC text | **44.39%** | **13.78%** *(incl. spoken fillers)* | **0** / 540 chars | **134** (24.8%) | `['speaker_1']` (1/1 exact) | 1.40 s / — / 0.93 s |
| `zh_prc_bias` | 65.0 | CER (`102–165 s`) vs official NDRC text | **18.37%** | **14.29%** *(incl. spoken fillers)* | **0** / 213 chars | **8** (3.8%) | `['speaker_1']` | 1.29 s / — / 1.06 s |

### 2.2 Native-Script `context_bias` & Non-ASCII `speaker_references`

- **`context_bias` in native script:** **Accepted cleanly for both Cyrillic and Hanzi**, with strong domain-term gains:
  - `zh_prc_npc` (`102–165 s`, T→S normalized): term hits doubled **4/11 → 8/11** — fixed critical mishearings including `疫情目标` ("epidemic target") → **`预期目标`** ("expected target"), `真提之真效` → **`提质增效`**, `基层效应` → **`集成效应`**, `组合权` → **`组合拳`**, plus **`六万亿`**.
  - `zh_tw_ly` (full 165 s, T→S normalized): term hits rose **4/13 → 7/13** (recovered `本席`, `翁柏宗`, `代理主委`).
  - `ru_duma` (`0–120 s`): **3/10 → 4/10** (recovered `131-й закон`; all 4 terms actually spoken in `0–120 s` hit).
- **`speaker_references` with non-ASCII keys (`server.py:555`):** **ACCEPTED AND RETURNED VERBATIM** as `ev.speaker_id`:
  - **Cyrillic keys** (`{"Николай Коломейцев": b64, "Михаил Матвеев": b64}` on disjoint `70–125 s` slice): returned `['Михаил Матвеев', 'Николай Коломейцев']` (81 segments, identical to ASCII control `['kolomeytsev', 'matveev']`, switch detected 0.9 s after ground-truth 93.1 s boundary).
  - **Hanzi keys** (`{"翁晓玲": b64, "卓荣泰": b64}` on disjoint `45–100 s` slice): returned `['speaker_3', '翁晓玲']` (115 segments, identical to ASCII control `['speaker_3', 'weng']`; Premier Cho's 1.8 s reply was too short for voice-id match in both Hanzi and ASCII).
- **Important Realtime API findings:**
  1. **`transcription.segment` events in `voxtral-mini-transcribe-realtime-3` omit `start`/`end` timestamps** (consistent with `server.py:594` estimating `t = position - ASR_DELAY`, though actual observed lag at `target_streaming_delay_ms=480` is **0.9–1.4 s**, not 0.5 s).
  2. **Zero punctuation on Chinese realtime streams (`0` across 2,175 chars)** vs 61 punctuation marks on Russian (2,165 chars).
  3. **Mid-sentence Simplified ↔ Traditional script drift on `language="zh"`** — even on Mainland PRC audio (`zh_prc_base`), Voxtral flipped from Simplified to Traditional mid-utterance (`...风险和挑战以上這些超大的規模和體量...`), inflating raw CER from 13.8% to 44.4%.

---

## 3. Generation Paths & Model Pinning (Deliverable 3)

### Pinned Models (from `client.models.list()` on 2026-12-04)

| Role | Pinned Model ID | API Aliases | API `deprecation` Field |
|---|---|---|---|
| Fast extractor / translator | **`mistral-small-2603`** | `mistral-small-latest` | `None` |
| Primary extractor / fallback translator | **`mistral-medium-2604`** | `mistral-medium-latest`, `mistral-medium-3-5`, `mistral-medium-3.5`, `mistral-medium-3` | `None` *(plan notes Medium 3.5 reported deprecated; pinned explicitly to `mistral-medium-2604`)* |
| Strong-model fidelity reviewer | **`mistral-large-4`** | `mistral-large-4-0`, `mistral-large-latest` | `None` |
| Realtime ASR | **`voxtral-mini-transcribe-realtime-3`** | `voxtral-mini-transcribe-realtime-3-0` | `None` |

### 60-Turn Benchmark Results (30 `ru` + 30 `zh`: 28 substantive + 2 ritual per language)

Dataset (`scripts/lang_spike/turns_dataset.py`): 10 real clip turns + 18 crafted edge-case turns (unspaced zero-digit Chinese, legal articles, simple/contrastive negations, self-corrected figures, `万`/`亿`/`万亿`, Russian `1 000 000` with decimal commas) + 2 ritual turns per language. Raw outputs in `results/generation_benchmark_summary.json` and `generation_benchmark_raw_{ru,zh}.json`.

#### Russian (`ru`) — 28 substantive + 2 ritual turns

| Path | Models (Extract / Translate) | Claims | Admitted (sub / rit rej) | Quote Match (exact / `locate_quote` / SA) | Native Card p50 / p95 (s) | English Card p50 / p95 (s) | Warm Tx p50 / p95 (s) | Billed Tokens (ext + tx) | Est. Cost ($) | Fidelity (v / f / n / q) |
|---|---|---:|---|---|---:|---:|---:|---:|---:|---|
| **(a1)** Native + lazy EN (Small) | `small-2603` / `small-2603` | 34 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 2.69 / 3.44 | 4.43 / 5.73 | 1.66 / 2.45 | 89,637 | $0.0127 | **0 / 0 / 0 / 0** |
| **(a2-S)** Native + lazy EN (Med + Small) | `medium-2604` / `small-2603` | 51 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | **2.35 / 3.09** | 3.93 / 5.35 | 1.54 / **2.17** | 85,183 | $0.0428 | **0 / 0 / 0 / 0** |
| **(a2-M)** Native + lazy EN (Med + Med) | `medium-2604` / `medium-2604` | 51 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | **2.35 / 3.09** | 3.73 / 5.09 | 1.38 / **1.82** | 84,986 | $0.0590 | **0 / 0 / 0 / 0** |
| **(b)** Bilingual single call | `medium-2604` | 46 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 3.01 / **4.55** *(+1.46 s)* | 3.01 / 4.55 | — | 65,543 | $0.0456 | 1 / 0 / 0 / 0 |
| **(c)** English pivot + native back-tx | `medium-2604` / `small-2603` | 52 | 28/28 (100%) / 2/2 | 98.1% / 100% / 100% | 4.22 / **5.64** *(+2.55 s)* | 2.25 / 3.11 | 1.80 / 2.82 | 86,339 | $0.0423 | **0 / 0 / 0 / 0** |

#### Chinese (`zh`) — 28 substantive + 2 ritual turns

| Path | Models (Extract / Translate) | Claims | Admitted (sub / rit rej) | Quote Match (exact / `locate_quote` / SA) | Native Card p50 / p95 (s) | English Card p50 / p95 (s) | Warm Tx p50 / p95 (s) | Billed Tokens (ext + tx) | Est. Cost ($) | Fidelity (v / f / n / q) |
|---|---|---:|---|---|---:|---:|---:|---:|---:|---|
| **(a1)** Native + lazy EN (Small) | `small-2603` / `small-2603` | 46 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 2.30 / 3.79 | 4.35 / 6.87 | 1.98 / 2.96 | 89,065 | $0.0127 | 0 / 0 / **1** / 0 |
| **(a2-S)** Native + lazy EN (Med + Small) | `medium-2604` / `small-2603` | 68 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | **2.44 / 4.05** | 4.28 / 7.42 | 1.90 / **3.48** | 89,154 | $0.0457 | 0 / 0 / **1** / 0 |
| **(a2-M)** Native + lazy EN (Med + Med) | `medium-2604` / `medium-2604` | 68 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | **2.44 / 4.05** | 4.25 / 7.19 | 1.88 / **3.29** | 88,385 | $0.0654 | 0 / 0 / **2** / 0 |
| **(a2-S)** Follow-up (contrastive-neg rule) | `medium-2604` / `small-2603` | 62 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 2.66 / 4.10 | 4.30 / 6.95 | 1.72 / **2.90** | 85,786 | $0.0439 | 0 / **1** / **1** / 0 |
| **(b)** Bilingual single call | `medium-2604` | 65 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 3.12 / **4.73** *(+0.68 s)* | 3.12 / 4.73 | — | 66,515 | $0.0496 | **1 / 1 / 1** / 0 |
| **(c)** English pivot + native back-tx | `medium-2604` / `small-2603` | 70 | 28/28 (100%) / 2/2 | 100% / 100% / 100% | 4.72 / **7.03** *(+2.98 s)* | 2.24 / 3.19 | 2.41 / 3.51 | 89,560 | $0.0459 | 0 / **3** / 0 / 0 |

### Eager Prewarm Benchmark (`mistral-small-2603`, concurrency = 6)

Because lazy warm p95 exceeded ≤ 2.0 s (`2.174 s` RU, `3.478 s` ZH), we benchmarked eager prewarming with `mistral-small-2603` fired immediately when native cards publish:
- **RU (28 turns, 51 claims):** p50 **1.533 s**, p95 **2.304 s**, total wall time **8.09 s** (~$0.005 for 28 turns).
- **ZH (28 turns, 68 claims):** p50 **2.085 s**, p95 **3.176 s**, total wall time **11.14 s** (~$0.006 for 28 turns).
- Note: Our benchmark translated all claims of a turn in one call (~2.4 claims/turn in ZH) plus `quote_companion`; Phase 3's per-claim hub subscriber translates 1 claim per event, which will further lower p95.

---

## 4. Fidelity, Phase 1 Baseline Bugs & Stale-Translation Replay (Deliverable 4)

### 4.1 Concrete Fidelity Errors Found (`mistral-large-4`, model review not human review)

1. **Why English Pivot (Path c) fails Chinese numeric fidelity:**
   - `zh_14`: `二十一亿元新台币` (NT$2.1 billion) → extracted as **`NT$21 billion`** (10× inflation) → back-translated to **`210亿元`**.
   - `zh_26`: `7.4亿平方米` (740 million sqm) → extracted as **`7.4 billion square meters`** (10× inflation) → back-translated to **`74亿平方米`**.
   - `zh_08`: `今年是十五五开局之年` → hallucinated specific year **`2024`** (15th FYP starts in 2026).
2. **Why Bilingual Single Call (Path b) fails:**
   - `zh_14`: Same **10× `亿` inflation** (`二十一亿元` → `NT$21 billion`) in `argument_en`, plus `zh_01` rhetorical-question stance error and `zh_28` dropped negation, plus **+1.46 s** native p95 delay on Russian.
3. **Why Native-first + Small Translator (Path a2-S) still needs two guardrails for `zh`:**
   - **Contrastive negation compression in extraction (`zh_28`, `zh_17`, `zh_15`):** Under the existing `max ~30 words` prompt, `mistral-medium-2604` compressed `推动能源绿色转型并不是要立刻淘汰全部煤电机组，而是…` into only the positive second half (omitting the negation before translation even ran). Adding an explicit contrastive-negation rule fixed `zh_17` and `zh_28`, though `zh_15` dropped a secondary legal cap (`不得突破…10万亿元`).
   - **Stochastic `万亿` conversion slip in `mistral-small-2603` (`zh_10` follow-up):** `6万亿元` (6 trillion) was translated as `"60,000 billion yuan"` (60 trillion). Notice `mistral-medium-2604` as translator had **0 figure errors** across all 56 RU+ZH turns; adding a deterministic `万`/`亿`/`万亿` magnitude checker on `small-2603` output with `medium-2604` fallback cleanly closes this gap.

### 4.2 Quantified Phase 1 Baseline Bugs on Current `src/despatch/analysis/`

Running our extracted native claims against the *unmodified* `src/despatch/analysis/` code confirmed the exact severity of the Phase 1 bugs:
- **`should_analyse()` (`analyzer.py:77`, `MIN_WORDS = 8`)** admits **28/28 (100%)** RU turns, but only **13/28 (46.4%)** substantive ZH turns — silently dropping all 15 unspaced Chinese turns that lack ASCII digits!
- **`_term_key()` (`analyzer.py:39`)** drops **26/34 (76.5%)** Russian context notes and **47/48 (97.9%)** Chinese context notes (only terms containing ASCII/digits like `131-й закон` or `NCC组织法` survive).

### 4.3 Shuffled-Replay Stale-Translation Simulation

Simulated 99 events (10 multi-revision claims with pass-1→pass-2 edits & corrupted-hash translations, 5 four-stage fact-checks `checking → unverified → misleading → contradicted`, 3 refreshed topics, 2 retractions) across **500 random shuffles** (`random.Random(42)`) plus a `session.reset` boundary test:
- **With `{revision, source_hash}` exact match rule:** **0 / 500** stale translations applied (**0** across reset boundary).
- **Without guard (control):** **7,543** stale overwrites across 500 shuffles (**15.09 stale translations per replay**).

---

## 5. Source Reachability, CJK PDF Extraction & Web-Search Recall (Deliverable 5)

Raw results in `results/source_reachability.json` and `results/source_reachability_dns_probe.json`.

### 5.1 HTTP / TLS / Geo / JS Reachability (24 pages)

| Group | Host / Page | Default `httpx` Result | Root Cause / Notes |
|---|---|---|---|
| `.gov.ru` | `rosstat.gov.ru` | **TLS Error** | **Confirmed Russian MinTsifry CA:** `CN=Russian Trusted Sub CA, O=The Ministry of Digital Development and Communications, C=RU` (`CERTIFICATE_VERIFY_FAILED`) |
| `.gov.ru` | `duma.gov.ru`, `government.ru`, `pravo.gov.ru`, `kremlin.ru` | **Timeout / Reset** | Geo-blocking / WAF drop from non-RU IP |
| `.gov.ru` | `gosuslugi.ru` | HTTP 200 (132 chars) | **JS-only** shell (`worker_would_accept=False`) |
| `.gov.ru` | `minfin.gov.ru`, `cbr.ru` | **HTTP 200 OK** | 8,782 chars / 4,056 chars UTF-8 HTML (`worker_would_accept=True`) |
| `.gov.cn` | `pbc.gov.cn` | **HTTP 200 OK** | 3,051 chars UTF-8 HTML (`worker_would_accept=True`) |
| `.gov.cn` | `npc.gov.cn` | **TLS Error** | `SSLV3_ALERT_HANDSHAKE_FAILURE` |
| `.gov.cn` | `www.gov.cn`, `www.stats.gov.cn`, `www.mof.gov.cn`, `www.ndrc.gov.cn` | **DNS Error** (`Errno 8`) | Local recursive DNS failed on Chinese GSLB/WAF CNAMEs (`bsgslb.cn`, `qaxcloudwaf.com`, `wscvip.cn`). Probing via `8.8.8.8` resolved IPs: `www.gov.cn` (200, 68 KB UTF-8, no header charset), `www.stats.gov.cn` (200, 142 KB UTF-8 behind QiAnXin WAF), **`www.mof.gov.cn` (200, 2.5 KB JS-only `browserRedirect()` stub)**. |
| Intl | `worldbank.org`, `news.un.org/{ru,zh}/`, `bis.org` | **HTTP 200 OK** | Clean HTML (`worker_would_accept=True`: 2.7k–15.7k chars). `api.worldbank.org` returns HTTP 200 `application/json` (currently rejected by `worker.py:196` content-type filter). |
| Intl | `imf.org`, `oecd.org` | **HTTP 403 WAF** | Cloudflare/WAF blocks plain `httpx` GET (`imf.org`: 219 chars; `oecd.org`: 16 chars JS challenge). |

### 5.2 `pypdf` Extraction Quality on CJK PDFs

| PDF | Pages | Extracted Chars | CJK Chars (%) | CJK Intra-Word Space Rate | Exact vs. Space-Stripped Match | Finding |
|---|---:|---:|---:|---:|---|---|
| World Bank China SOE Reform ZH (`documents1.worldbank.org`) | 9 | 14,004 | 7,609 (54.3%) | **2.0%** | `"至关重要"`: Exact **False** → No-space **True** | `pypdf` splits words (`至 关重要`, `世 界银行`) — confirms Phase 5 whitespace-stripped quote matching is **mandatory**. |
| NBS China 2026 Budget (`stats.gov.cn`, via `8.8.8.8`) | 26 | 13,680 | 6,831 (49.9%) | **6.5%** | `"国内生产总值"`: Exact True / No-space True | Readable Hanzi, heavy spacing in headings/tables (`目 录`). |
| MOF China 2026 Classification (`yss.mof.gov.cn`) | 233 | **0** | 0 (0%) | — | False / False | Image/scanned PDF with no text layer — `pypdf` extracts nothing. |

### 5.3 Web-Search Recall (Mistral `web_search` on `mistral-medium-2604`)

`EXA_API_KEY` is unset; tested the same `mistral.beta.conversations.start_async(..., tools=[{"type": "web_search"}])` path used by `src/despatch/factcheck/worker.py` on 5 real claims per language (CBR 21% rate, 2024 CPI 9.52%, 2024 GDP >4%, 2025 PIT 13–22%, 2025 MROT 22,440 RUB; China 2024 GDP 134.9T, 2025 4% deficit, 2024 disposable income 41,314 RMB, 2025 retirement reform, 2024 >10M NEVs):
- **Russian (`ru`):** **5/5** returned authoritative sources (**5/5 domestic** `cbr.ru`, `rosstat.gov.ru`, `nalog.gov.ru`, `rostrud.gov.ru`, `interfax.ru`; **2/5 international**). Mean latency 18.9 s.
- **Chinese (`zh`):** **5/5** returned authoritative domestic sources (`stats.gov.cn`, `gov.cn`, `mof.gov.cn`, `npc.gov.cn`, `news.cn`), but **0/5 international sources** when queried only in Chinese! Mean latency 6.1 s.

---

## 6. Real Problems Found With the Plan (Evidence-Backed)

1. **Voxtral Realtime (`language="zh"`) emits ZERO punctuation and drifts unpredictably between Simplified and Traditional Hanzi mid-sentence:**
   - Phase 1 plans sentence-end splitting on `.?!。？！…` (`turns.py:258`, `reader.py:132-143`), but `voxtral-mini-transcribe-realtime-3` emitted **0 punctuation characters across 2,175 zh chars**. Without a CJK character-length / silence-gap flush rule in `TurnBuilder`, live Chinese turns will never flush on punctuation.
   - Even on Mainland PRC audio (`zh_prc_base`), **24.8% of characters drifted to Traditional script mid-sentence**. The plan only puts Simplified/Traditional normalization in Phase 5 (fact-checking); it must move to **Phase 1 (`despatch/text.py`)** so live quote matching, context term deduplication, and `context_bias` remain consistent.
2. **Fetchability gap between Mistral `web_search` results and `factcheck/worker.py`'s direct HTTP fetcher:**
   - Mistral `web_search` finds the right `.gov.ru` / `.gov.cn` URLs (10/10 recall), but **direct `httpx` fetching from outside RU/CN fails on most of them** (MinTsifry CA on `rosstat.gov.ru`, geo-blocks on `duma.gov.ru`/`government.ru`/`kremlin.ru`, DNS CNAME failures and `http://` links on `.gov.cn` rejected by `trusted_url()`'s HTTPS-only check, JS-only `mof.gov.cn`, scanned 0-char PDFs).
   - **Worse, `imf.org` and `oecd.org` both return HTTP 403 WAF** to plain `httpx`, undermining Phase 5's assumption that international sources can simply be scraped directly. Phase 5 should either use official JSON APIs (`api.worldbank.org` — currently blocked by `worker.py:196` rejecting `application/json`!), Exa content-inclusive search, or verified search-tool snippets where direct fetch is WAF-blocked.
3. **Native-only Chinese `web_search` yields 0/5 international sources:**
   - Phase 5 caps uncorroborated state figures at "Needs context" and prefers IMF/World Bank/UN/OECD, yet querying in Chinese alone returned **0 international URLs**. Phase 5's `ru`/`cn` fact-check packs need a **dual-query strategy** (native query for primary domestic record + English query for IMF/World Bank/OECD/BIS/UN corroboration).
4. **Pure lazy English fails the ≤ 2.0 s warm p95 gate; Mistral Small needs a deterministic `万`/`亿`/`万亿` guard:**
   - Warm p95 lazy translation was 2.17 s (`ru`) / 3.48 s (`zh`) on `mistral-small-2603` → switch default to **eager prewarm with `mistral-small-2603`** when an English viewer is subscribed.
   - `mistral-small-2603` made a stochastic 10× `万亿` slip (`6万亿元` → `60,000 billion yuan`) in follow-up testing → add a deterministic numeric-magnitude verifier in Phase 3 that retries on `mistral-medium-2604` on mismatch.
5. **Voxtral Realtime actual streaming lag is ~0.9–1.4 s, not 0.5 s:**
   - `server.py:68` hard-codes `ASR_DELAY = 0.5`, while measured switch lag on `ru`/`zh` at `target_streaming_delay_ms=480` was `0.9–1.4 s` (first event `1.27–2.88 s`). Minor timestamp offset impact, worth noting for Phase 6 replay alignment.

---

## 7. API Spend Breakdown

| Component | Volume | Est. Spend (USD) |
|---|---|---:|
| Voxtral Realtime (`voxtral-mini-transcribe-realtime-3`) | 1,055.0 s @ $0.48/h | $0.1407 |
| Voxtral offline batch inspection (`voxtral-mini/small-transcribe-3`) | ~18 min | $0.0600 |
| Generation benchmark (60 turns × 5 paths + `mistral-large-4` review) | ~1.05M tokens | $1.9857 |
| Contrastive-negation follow-up (30 ZH turns + `mistral-large-4` review) | ~130K tokens | $0.2118 |
| Web-search recall (10 claims on `mistral-medium-2604`) | 228,116 tokens | $0.1049 *(excl. any tool surcharge)* |
| Initial aborted RU review run (before `max_tokens=8192` fix) | ~160K tokens est. | $0.3500 |
| **Total** | | **~$2.85** |
