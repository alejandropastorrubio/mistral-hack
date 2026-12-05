# How Arco fits together

## Live language pipeline

The live server sends each recording's audio to Voxtral with its `source_language`, speaker references, and native `context_bias`. `TurnBuilder` uses broadcast cues when supplied and closes unpunctuated Chinese turns at silence gaps or a character cap. The server normalizes Chinese ASR to Simplified before making turns. The analyzer, reader, and briefing generate native content. The optional topic graph uses the analyzer's short English projections when enabled. [Language support plan](language-support-plan.md)

The fact-check worker subscribes to hub claims. The session's `country` selects the UK, Spanish, Russian, or mainland China pack. Russian and mainland Chinese packs search in the source language and in English. They prefer international primary sources, label state sources, and cap a lone uncorroborated state source at **Needs context**. Each fact-check has one verdict and an original-language evidence record.

## English translation events

The translator subscribes to the hub alongside the fact-check worker. It translates native cards as they arrive while an English viewer is subscribed and backfills missing translations. The dashboard can display the native text with a pending indicator while it waits. The translator uses the session glossary and checks numeric magnitudes. A numeric mismatch triggers a retry on the fallback model. The translator suppresses the English version if both attempts fail verification.

The native event carries `session`, `type`, `id`, `revision`, `source_hash`, and `source_lang` alongside its content. The translation is a separate event with this shape.

```json
{
  "type": "translation",
  "session": "2026-03-06-npc",
  "target_type": "claim",
  "id": "c_1_1",
  "revision": 1,
  "source_hash": "<hash of the native translatable fields>",
  "lang": "en",
  "fields": {"argument": "…", "topic": "…", "quote_en": "…", "quote_en_is_translation": true},
  "model": "mistral-small-2603"
}
```

The live fold and dashboard require both `revision` and `source_hash` to match the current item. The rule protects corrections, retractions, resets, and check updates. The translation keeps the native claim event stable so it cannot trigger another fact-check. Quote translations live in labelled `*_en` companion fields. The exact-quote guard checks the original text and evidence.

## Chinese release gate

Phase 6 replays both demos through the live pipeline and repeats the Phase 0 fidelity benchmark using the production analyzer and translator. Chinese release requires zero changed verdicts, figures, or negations, 100% original quote matches, at least 95% substantive turn admission, and bilingual human sign-off. The Russian benchmark is a regression check. [Evaluation and review checklist](lang-e2e-results.md)

## Historical design snapshot

![Architecture of the live beta, file pipeline and proposed shared services](architecture.svg)

**The live demo connects Alonso and Alejandro. The file pipeline connects Alejandro and Bernardo. The missing link is publishing the live session as shared events that Bernardo’s graph and Alex’s dashboard can consume.** The browser currently owns its own feed, so opening a second player starts a second transcription session.

This map covers the remote heads visible on 21 November 2026. Alex T.’s responsibilities come from the project README. A hub server, fact-check worker, integrated dashboard and `ws4-dashboard` branch were absent from the inspected remote heads. Unpublished work is outside the snapshot.

| Owner | What runs and where state lives | Source snapshot |
|---|---|---|
| Alonso · transcription and beta player | Chrome streams 16 kHz mono audio from the Git LFS Commons recording. A local Python worker opens one Voxtral session per browser connection, holds the active turn in memory, and returns captions. A speaker change closes the turn. Silence keeps it provisional. A manual stop flushes a partial turn. | [Live worker](https://github.com/alejandropastorrubio/mistral-hack/blob/2d84e22/beta/live.py) · [browser](https://github.com/alejandropastorrubio/mistral-hack/blob/2d84e22/beta/live.html) |
| Alejandro P. · argument extraction | The beta calls TurnAnalyzer in-process. The analyser sends substantive turns to Mistral and returns claims with transcript evidence. On main, corrections can also retract obsolete claims. Its CLI writes the events to disk. | [Beta analyser](https://github.com/alejandropastorrubio/mistral-hack/blob/2d84e22/src/despatch/analysis/analyzer.py) · [main and ws2 correction path](https://github.com/alejandropastorrubio/mistral-hack/blob/eb16398/src/despatch/analysis/analyzer.py) |
| Bernardo · graph | The graph engine owns its session graph. It consumes claims and retractions, updates MP cards grouped by topic and subtopic, and emits graph patches. A CLI supports file replay. Its hub adapter is a client that expects an external server. A separate turn-input fallback performs its own extraction. | [Graph on main](https://github.com/alejandropastorrubio/mistral-hack/tree/f109b0b/src/despatch/graph) · [ws3 integration contract](https://github.com/alejandropastorrubio/mistral-hack/blob/9114b50/src/despatch/graph/INTEGRATION.md) · [hub client](https://github.com/alejandropastorrubio/mistral-hack/blob/9114b50/src/despatch/graph/hub.py) |
| Alex T. · hub, fact-check and dashboard | The design assigns the hub the session snapshot and event stream. The fact-check worker consumes checkable claims and returns sourced verdicts. The dashboard joins turns, claims, checks and patches. The current beta shows transcript evidence; that evidence establishes what was said, while a fact-check requires an independent source. | [Team responsibilities and proposed endpoints](https://github.com/alejandropastorrubio/mistral-hack/blob/f109b0b/README.md) |

### Where the chain could break in the live beta

| Priority | Evidence and consequence | Next integration test |
|---|---|---|
| 1 · Speaker attribution | In the full-hour replay, ten annotated debate turns were scored. Nine met the 80% word-overlap threshold in both directions against a single captured turn. Six also had the correct name. Voxtral labelled the second half of Leigh’s question as Mr Speaker, which can suppress its analysis because the analyser filters the chair. This sample measures text grouping and names; semantic accuracy and live latency require separate tests. | Replay the Leigh–May handover and chair interruptions. Inspect the final speaker, transcript and emitted claim together, including after a speaker correction. [Evaluation](https://github.com/alejandropastorrubio/mistral-hack/blob/2d84e22/beta/evaluate_live.py) |
| 2 · Event identity and delivery | The live worker resets its turn counter on every WebSocket connection and uses a fixed debate session name. Its browser messages wrap results in an analysis array. Forwarding those directly to a shared hub could collide on IDs after reconnect and would give the graph the wrong envelope. | Give the shared session a single producer of stable turn IDs. Publish individual typed turn and claim events. Reconnect two viewers and verify one copy of each turn, claim and patch. [Producer](https://github.com/alejandropastorrubio/mistral-hack/blob/2d84e22/beta/live.py) |
| 3 · Corrections across branches | The beta consumes a list of claims. The newer analyser on main can emit claim.retract. Its effect must reach both the browser and graph, otherwise a corrected statement can leave an obsolete card visible. | Feed a corrected turn that removes an idea and another that changes the speaker. Verify the browser, graph and restored snapshot converge. [Correction contract](https://github.com/alejandropastorrubio/mistral-hack/blob/eb16398/src/despatch/analysis/models.py) |
| 4 · Graph and verdict contracts | The original dashboard design expects argument nodes with verdicts and rebuttal edges. Bernardo’s graph emits topic, subtopic and MP nodes, and accepts checks without changing the live graph. A renderer built only against the original fixture could miss the implemented structure. | Agree on one real graph patch and render it in the dashboard. Join checks to the underlying claims by ID and retain the source URLs. Drive the graph from one input mode per session to avoid counting speech twice. [Graph contract](https://github.com/alejandropastorrubio/mistral-hack/blob/9114b50/src/despatch/graph/INTEGRATION.md) |

**First end-to-end milestone:** run one debate producer, one hub and two viewers. Speak one argument, correct its speaker, then reconnect a viewer. Both viewers should recover the same attributed claim and graph card; a verdict should have an independently inspectable source.
