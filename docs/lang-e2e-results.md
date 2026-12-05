# Russian and Chinese live evaluation

Run date: 5 December 2026. The live replays use the same WebSocket and SSE endpoints as the dashboard. The fidelity benchmark uses the 30-turn datasets from Phase 0, with 28 substantive turns and two ritual turns per language.

## Recordings

| Demo | Playback windows in source recording | Disjoint voice references in source recording |
|---|---|---|
| State Duma KPRF briefing, 25 January 2022 | `00:30–03:05` (155 s). Nikolay Kolomeytsev hands over to Mikhail Matveev at playback `01:33.1`. | Kolomeytsev `00:08–00:18`, Matveev `03:20–03:30`. |
| National People's Congress economic press conference, 6 March 2026 | `01:13–01:29` and `01:56–05:45` (245 s). The splice at playback `00:16` joins the RT reporter's Mandarin question to Zheng Shanjie's answer. | RT reporter `01:06–01:13`, Zheng `01:48–01:55`. |

КПРФ ТВ recorded the Duma briefing. The demo excerpt is cut and re-encoded from the CC BY 3.0 Commons copy. The source gives a recording date, so the demo uses that date as its clock anchor and clip-relative times for evidence. [Wikimedia Commons source and attribution](https://commons.wikimedia.org/wiki/File:%C2%AB%D0%97%D0%B0%D0%BA%D0%BE%D0%BD_%D0%BE_%D0%BC%D0%B5%D1%81%D1%82%D0%BD%D0%BE%D0%BC_%D1%81%D0%B0%D0%BC%D0%BE%D1%83%D0%BF%D1%80%D0%B0%D0%B2%D0%BB%D0%B5%D0%BD%D0%B8%D0%B8_%D0%BE%D0%B1%D1%80%D1%83%D0%B1%D0%B8%D1%82_%D0%BA%D0%BE%D1%80%D0%BD%D0%B8_%D1%83_%D0%B4%D0%B5%D1%80%D0%B5%D0%B2%D0%B0%C2%BB._%D0%9D.%D0%92._%D0%9A%D0%BE%D0%BB%D0%BE%D0%BC%D0%B5%D0%B9%D1%86%D0%B5%D0%B2%2C_%D0%9C.%D0%9D._%D0%9C%D0%B0%D1%82%D0%B2%D0%B5%D0%B5%D0%B2%2C_%D0%93.%D0%9F._%D0%9A%D0%B0%D0%BC%D0%BD%D0%B5%D0%B2.webm), [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)

The CCTV中文 recording is a public broadcast. The Phase 0 excerpt contained only Zheng. The earlier question supplies the second Mandarin voice and identifies the reporter by outlet. The official transcript gives no surname for the reporter. The edit removes the English interpretation and reserves disjoint audio for both references. [CCTV recording](https://www.youtube.com/watch?v=tV44qcx-AHM), [NDRC transcript](https://www.ndrc.gov.cn/fzggw/wld/zsj/zyhd/202603/t20260306_1404063_ext.html)

## Reproduce the evaluation

With `ffmpeg` installed and `MISTRAL_API_KEY` in `.env`, run the commands below from the repository root. The fetch script writes all recordings to gitignored `_local/video/`. Each replay takes at least the length of its clip and may take longer while searches and translations finish. Both evaluation commands save the JSON before returning a nonzero status when a threshold fails.

```bash
uv sync --no-install-package pyaudio
scripts/lang_spike/fetch_clips.sh
uv run --no-sync python -m scripts.lang_e2e.replay ru
uv run --no-sync python -m scripts.lang_e2e.replay zh
uv run --no-sync python -m scripts.lang_e2e.release_gate zh
```

The replay feeds PCM audio at 1× speed to Voxtral through `/live/audio`, with `DESPATCH_ASR_DELAY=1.1`. The English `/live/stream` subscriber registers before audio starts and stays connected through fact-check and translation completion. The harness records the pack received by the real fact-check worker and measures translation latency from native hub publication to translated hub publication. Latency includes queue time and retries. Translation cost per item counts both model attempts and divides by published translations. The Phase 6 prewarm budgets are 5 seconds at p95 and $0.001 per item. Phase 0 adopted prewarming after the separate 2-second lazy budget failed.

For speaker scoring, each turn's midpoint must fall in that speaker's cue, and both speakers must appear. Quote scoring requires a nonempty, contiguous substring in the final turn. Stale translation scoring checks the live event history and 500 deterministic shuffles with wrong-hash translations injected. The source-tag threshold requires state evidence in a final check and checks tags on every state source the worker publishes, including previews.

## Phase 6 fix verification

The full-audio reruns used Voxtral, the production analyzer and fact-check workers, and the English SSE viewer. These runs improved latency but still showed two pending items per language. The replay's HTTP client used a five-second read timeout. When the stream went quiet after the audio, the viewer disconnected before the last native revisions arrived. The translator deduplicates by revision and hash. The former idle check could also finish before the hub subscriber consumed its final events.

The harness now keeps the English viewer connected and waits for both the final content cursor and the translator queue. The final verification reused the native events captured from the two full-audio reruns. It published the events in their original order and batches through the live hub, kept an English SSE viewer subscribed through a six-second quiet period before the last batch, and ran the production translator against the models. The original captures lack wall-clock publication times. This verification measures the translator and SSE path under the recorded batches and reuses the earlier ASR, analysis, search, and pack-routing results. The full-audio reruns consumed most of the $5 evaluation budget.

```bash
uv run --no-sync python -m scripts.lang_e2e.replay ru --recorded-events
uv run --no-sync python -m scripts.lang_e2e.replay zh --recorded-events
```

| Metric | Russian original | Russian full audio | Russian final event replay | Chinese original | Chinese full audio | Chinese final event replay |
|---|---:|---:|---:|---:|---:|---:|
| Translation p50 | Unrecorded | 0.83 s | 0.84 s | Unrecorded | 1.02 s | 1.09 s |
| Translation p95, target ≤5 s | 15.89 s | 3.39 s | 1.75 s | 8.72 s | 1.74 s | 2.15 s |
| Timed translation publications | 25 | 33 | 38 | 39 | 46 | 49 |
| Items pending at the snapshot | 4 | 2 | 0 | 4 | 2 | 0 |
| Items marked failed at the snapshot | State unavailable | 0 | 0 | State unavailable | 0 | 0 |
| Labelled quote companions, including quotes on pending items in the denominator | 10/13 | 15/15 | 15/15 | 23/26 | 24/24 | 24/24 |
| Stale translations, live and 500 shuffled trials | 0 | 0 | 0 | 0 | 0 | 0 |
| Correctly routed final checks | 5/5 | 7/7 | 7/7 from capture | 4/4 | 5/5 | 5/5 from capture |
| Estimated translation USD per publication | $0.001000 | $0.000080 | $0.000082 | $0.001083 | $0.000118 | $0.000219 |

- The original summaries counted 25 Russian and 39 Chinese translations before two further events per language made it into the saved event arrays. Two of the late Russian events matched the latest check revisions, but their English summaries were empty. The harness now freezes the event array at measurement time. The translator checks every populated text slot and retries missing quote companions, blank fields, and unchanged native text in English output. If both attempts fail, the dashboard shows the original with a localised failure note. The next revision can translate again.
- The original translator already scheduled independent items with a shared limit of four concurrent requests. It now allows eight, releases the slot between attempts, and starts consuming live revisions while startup backfill runs. Fixed fact-check text is published locally for every exact revision. This covered 16 of 38 Russian and 11 of 49 Chinese final event replay translations without model calls.
- The old prompts had 1,868 Russian and 1,684 Chinese characters before the user payload. Median system prompts in the final event replays were 1,109 and 1,049 characters. They keep the session's preferred translations and include other glossary entries when they appear in the request. The original logs reported 4 Russian and 16 Chinese fallbacks. The final event replays had 0 and 3, respectively. The p95 wait before the first model call was 0.06 s in Russian and 0.03 s in Chinese. Model-only p95 was 1.75 s and 2.66 s. Chinese fallback calls took 1.32 s at p95.
- Every native claim quote was verbatim in the new audio captures, 11/11 Russian and 17/17 Chinese. The provisional events carried source types and snippet flags. Neither capture returned a state source, so the live state-badge threshold remains unverified. The fixture suite covers the state and snippet badge fields on provisional checks. Both clips still yielded one topic.

[Russian audio and event replays](../scripts/lang_e2e/results/replay_ru.json) · [Chinese audio and event replays](../scripts/lang_e2e/results/replay_zh.json)

### Chinese fidelity rerun

The final zh-only benchmark reviewed all 28 substantive turns. It found **0** changes to figures, negation, or stance, with **67/67** verbatim quotes and **67/67** claim translations. The first attempt found a translation that displayed an incorrect yuan amount beside a correct conversion. The verifier now rejects that combination. An intermediate run flagged a mistranslated name. The final prompt asks the model to preserve referents and retains the explicit glossary. The native analyzer prompts stayed as captured in Phase 6. Human bilingual sign-off is still pending. [Final Chinese benchmark](../scripts/lang_e2e/results/release_gate_zh.json)

### Fix verification spend

| Component | Estimated USD |
|---|---:|
| Russian full-audio rerun, 53 executed searches | $1.9606 |
| Chinese full-audio rerun, 29 executed searches | $1.2152 |
| Interrupted Russian rerun, 20 executed searches, with a full-clip ASR allowance | $0.7112 |
| Three Chinese fidelity runs | $0.7458 |
| Both recorded-event translation runs | $0.0138 |
| **Total estimate** | **$4.6467** |

The interrupted run ended when Voxtral closed the stream with code 1012. The total uses the replay's listed token, search, and ASR rates and the usage returned by the provider.

### Fix regression tests

| Command | Output |
|---|---|
| `uv run --no-sync python -m despatch.analysis.selftest` | `9/9 passed` |
| `uv run --no-sync python -m despatch.hub.selftest` | `7/7 passed` |
| `uv run --no-sync python -m despatch.graph.selftest` | `70/70 passed` |
| `uv run --no-sync python -m unittest src/despatch/test_text.py src/despatch/factcheck/test_worker.py src/despatch/factcheck/test_packs.py src/despatch/live/test_phase2.py src/despatch/analysis/test_phase3a.py src/despatch/translate/test_phase3b.py` | `129 tests`, `OK`. The existing unclosed hub-log warning remains. |
| `node web/test_i18n.mjs` | `8 passed` |

## Original Phase 6 live replay

| Threshold | Russian State Duma | Chinese NPC |
|---|---|---|
| ≥2 speakers matching cues | **PASS**. 2 speakers, 3 turns. | **PASS**. 2 speakers, 6 turns. |
| ≥2 topics | **FAIL**. 1, local self-government. | **FAIL**. 1, economy. |
| 100% verbatim claim quotes | **PASS**. 9/9. | **PASS**. 16/16. |
| Translation p95 ≤5 s | **FAIL**. 15.89 s across 25 translations. | **FAIL**. 8.72 s across 39 translations. |
| Translation cost ≤$0.001 per item | **PASS**. $0.0009998. | **FAIL**. $0.0010833. |
| English coverage | **FAIL**. 4 active items remained pending. | **FAIL**. 4 active items remained pending. |
| Zero stale translations applied | **PASS**. 0 live and 0 across 500 shuffles. | **PASS**. 0 live and 0 across 500 shuffles. |
| Correct pack on every checkable claim | **PASS**. 5/5 final checks via `ru`. | **PASS**. 4/4 final checks via `cn`. |
| State sources tagged | **FAIL to verify**. No state evidence reached a published check. | **FAIL to verify**. No state evidence reached a published check. |
| Every quote companion present and labelled | **FAIL**. 10/12 on translated items, plus 1 quote on a pending item. | **FAIL**. 23/23 on translated items, plus 3 quotes on pending items. |
| Published translations pass the numeric verifier | **PASS**. Zero mismatches on recheck. | **PASS**. Zero mismatches on recheck. |

- The analyzer grouped the recordings under `local-government` and `economy`. It produced one topic card per replay.
- The fact-check worker published an international source on the one supported Russian check and on all four final Chinese checks. Both packs classified those sources as `international`. The provisional `report_sources` path constructs sources with `label`, `url`, `publisher`, and `date`, so it would omit `source_type` even if a state source reached that path. [Fact-check worker](../src/despatch/factcheck/worker.py)
- Both model attempts failed numeric verification for some live content. The primary and fallback models missed the figure on the Chinese `t_0006` headline and figures on the first `economy` topic revision. The Russian `t_0003` insight and `c_0001_2` final check also stayed pending after failed retries. The JSON lists the four pending items per language.
- The replay resolved both final speakers to the expected cues. The voice labels switched at estimated playback `92.9 s` (Russian) and `15.8 s` (Chinese), within `0.2 s` of the cue boundaries. Exact quote matching scores the captured transcript. The first Chinese question includes an ASR error that carries into its English quote companion. The native analyzer also assigned `2025` to a `2026` growth target on `c_0002_1`; the translator preserved the incorrect year. These are live errors outside the fixed-text benchmark. [NDRC transcript](https://www.ndrc.gov.cn/fzggw/wld/zsj/zyhd/202603/t20260306_1404063_ext.html)

[Original Russian replay JSON](https://github.com/alejandropastorrubio/mistral-hack/blob/8164728579df4fc3507c94f9afdc5b47078a8937/scripts/lang_e2e/results/replay_ru.json) · [Original Chinese replay JSON](https://github.com/alejandropastorrubio/mistral-hack/blob/8164728579df4fc3507c94f9afdc5b47078a8937/scripts/lang_e2e/results/replay_zh.json)

## Original translation spot check

The English snapshot preserved every original quote. The Russian claim translations `c_0003_3` and `c_0003_5` omitted their `quote_en` fields even though each native claim had evidence. The Chinese replay included labels on every published companion. A pending parent translation also leaves its quote companion pending.

The one rendered Russian participant name in the sampled text, **Nikolay Kolomeytsev**, matched the glossary. All four Russian native fields with an explicit checked name had empty English fields, so the replay could not establish consistency across items. The translated Chinese text used **Zheng Shanjie** and **RT reporter** where those names appeared. Ten of the twelve Chinese fields with a checked native name used the glossary form. The two others had empty English fields on `t_0005`.

### Russian claim translations

| Claim | Native argument | English argument |
|---|---|---|
| `c_0001_1` | Заявил, что фракция КПРФ будет настаивать на снятии с рассмотрения законопроекта об общих принципах организации местного самоуправления. | Declared that the CPRF faction will insist on the withdrawal from consideration of the draft law on the general principles of organizing local self-government. |
| `c_0001_2` | Сравнил принимаемый законопроект с уничтожением корней дерева и указал, что в 2003 году был принят закон № 131-ФЗ, который фактически уменьшил количество сельских советов на четверть. | Compared the draft law under consideration to the destruction of a tree’s roots and noted that in 2003 Federal Law No. 131-FZ was adopted, which effectively reduced the number of rural councils by a quarter. |
| `c_0001_3` | Указал, что во Франции, Германии и Швейцарии количество органов местного самоуправления на нижнем уровне составляет десятки тысяч, тогда как в России предлагается упразднить низовые звенья. | Nikolay Kolomeytsev pointed out that in France, Germany, and Switzerland the number of local self-government bodies at the lower level runs into the tens of thousands, whereas in Russia it is proposed to abolish the lowest-tier units. |
| `c_0001_4` | Выразил мнение, что упразднение низовых звеньев местного самоуправления недопустимо и дестабилизирует страну в условиях обострения международной ситуации. | Expressed the opinion that the abolition of grassroots local self-government bodies is impermissible and would destabilise the country amid a worsening international situation. |
| `c_0003_2` | Заявил, что текущий процесс превращает местное самоуправление в местное государственное управление. | Stated that the current process is turning local self-government into local state administration. |

### Chinese claim translations

| Claim | Native argument | English argument |
|---|---|---|
| `c_0001_1` | 询问中国将如何实现政府工作报告中4.5%至5%的经济增长预期目标。 | Inquired how China will achieve the economic growth target of 4.5% to 5% set out in the Government Work Report. |
| `c_0002_2` | 表示实现该目标有坚实基础，可从经济总量、创新能力和风险应对三方面分析。 | stated that there is a solid foundation for achieving this target, which can be analyzed from three aspects: economic aggregate, innovation capacity, and risk response. |
| `c_0002_1` | 指出2025年经济增长目标为4.5%至5%的区间指标，由党中央国务院综合研判后提出。 | noted that the 2025 economic growth target is set as an interval indicator ranging from 4.5% to 5%, proposed after comprehensive assessment by the Party Central Committee and the State Council. |
| `c_0003_3` | 指出中国充分发挥制度优势，坚定灵活有效应对来自各方面的风险和挑战。 | points out that China fully leverages its institutional strengths to respond firmly, flexibly, and effectively to risks and challenges from all quarters. |
| `c_0003_2` | 指出中国在创新能力方面成果突出，全球有目共睹，且这些成果汇集了人民群众的生活。 | points out that China's achievements in innovation capacity are outstanding and globally recognized, and that these achievements have benefited the lives of the people. |

## Original Phase 0 fidelity benchmark

`mistral-large-4` reviewed 28 substantive turns per language with low reasoning effort. This was model review. Human bilingual sign-off is pending. The benchmark used `mistral-medium-2604` to generate native claims and `mistral-small-2603` to translate them through the production verifier, with `mistral-medium-2604` as fallback.

| Threshold | Russian regression | Chinese release benchmark |
|---|---|---|
| Changed verdicts or stance = 0 | **PASS**. 0/28. | **PASS**. 0/28. |
| Changed figures = 0 | **PASS**. 0/28. | **PASS**. 0/28. |
| Changed negations = 0 | **PASS**. 0/28. | **PASS**. 0/28. |
| Verbatim original quotes = 100% | **PASS**. 50/50. | **PASS**. 66/66. |
| Substantive turn admission ≥95% | **PASS**. 28/28. | **PASS**. 28/28. |

In both languages, the analyzer returned claims for all substantive turns and none for the ritual turns. Every benchmark claim had an English translation. The Chinese verifier requested fallback on `zh_14` and `zh_15`. The reviewer returned a transient HTTP 520 on an early Chinese attempt. A Russian review batch returned invalid structured output. The Russian retry reviewed the same five turns against the saved analyzer and translator outputs.

The fixed-text Chinese benchmark passes. The Chinese live findings and the required human sign-off keep the demo in evaluation.

[Original Russian benchmark JSON](../scripts/lang_e2e/results/release_gate_ru.json) · [Original Chinese benchmark JSON](https://github.com/alejandropastorrubio/mistral-hack/blob/8164728579df4fc3507c94f9afdc5b47078a8937/scripts/lang_e2e/results/release_gate_zh.json)

## Original evaluation API spend

| Component | Estimated USD |
|---|---:|
| Russian live replay, including 35 web searches and 155 s of Realtime ASR | $1.35 |
| Chinese live replay, including 32 web searches and 245 s of Realtime ASR | $1.38 |
| Russian and Chinese benchmark runs and completed review retry | $0.51 |
| Offline NPC cue transcription and model availability probes | $0.01 |
| Allowance for two early Chinese benchmark attempts that stopped before recording spend | $0.60 |
| **Total estimate** | **$3.86** |

The estimate uses reported prompt and completion tokens at list prices, $0.03 per executed web search and $0.008 per Realtime audio minute. Totals use unrounded figures. [Mistral API pricing](https://mistral.ai/pricing/api/), [Web search price](https://docs.mistral.ai/models/web-search)

## Original English and UK regression checks

| Command | Output |
|---|---|
| `uv run --no-sync python -m despatch.analysis.selftest` | `9/9 passed` |
| `uv run --no-sync python -m despatch.hub.selftest` | `7/7 passed` |
| `uv run --no-sync python -m despatch.graph.selftest` | `70/70 passed` |
| `uv run --no-sync python -m unittest src/despatch/test_text.py src/despatch/factcheck/test_worker.py src/despatch/factcheck/test_packs.py src/despatch/live/test_phase2.py src/despatch/analysis/test_phase3a.py src/despatch/translate/test_phase3b.py` | `Ran 119 tests`, `OK`. Python reported an unclosed hub log at exit. |
| `node web/test_i18n.mjs` | `tests 7`, `pass 7`, `fail 0` |

## Human bilingual sign-off

- [ ] Read all 28 substantive Chinese turns and compare each native claim and English translation with the source. Check stance, attribution, and scope.
- [ ] Verify figure magnitudes and units, especially `zh_10`, `zh_14`, `zh_15`, and `zh_26`. Check speaker self-corrections and the distinction between targets and achieved results.
- [ ] Verify contrastive negation and legal limits in `zh_15`, `zh_17`, and `zh_28`.
- [ ] Play the Chinese clip at the handover. Check speaker labels, Simplified transcript text, original quotations, and English quote labels. Confirm the state-source badges on checks.
- [ ] Record the reviewer, date, and commit. Record each discrepancy by turn or event ID before signing off on Chinese release.
