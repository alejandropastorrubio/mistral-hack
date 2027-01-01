# Arco

[![CI](https://github.com/alejandropastorrubio/mistral-hack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/alejandropastorrubio/mistral-hack/actions/workflows/ci.yml)

**Listens to a political debate and checks what is said against official sources, while people are still talking.**

Built in a day as **Marx**, it won **1st place** among 100+ participants at Mistral's London hackathon in November 2026. The team has kept building it since, under the name Arco.

![One sentence followed through the app: the words in the transcript, the claim inside them, the verdict, and the article of the agreement that backs it](docs/images/follow-a-quote.gif)

Follow one sentence. On the night of the 2019 Brexit vote, Theresa May says her deal delivers "an implementation period—certainty for businesses". The period is a fact, and Article 126 of the draft agreement backs it. The certainty is her opinion, so the verdict leaves it out.

[Watch the one-minute film](demo/arco-hackathon-demo-en-v2.mp4) · [Run it](#run-it) · [Where to look in the code](#where-to-look-in-the-code)

## Five minutes of Brexit, checked

The repository keeps the result of checking five minutes of that debate: 21 claims, of which 7 were supported, 1 was misleading, 10 needed context and 3 could not be verified. Three of them:

| Theresa May said | Verdict | Why |
|---|---|---|
| The deal ensures "continued security co-operation with our European allies, which the Police Service of Northern Ireland says is essential" | **Misleading** | The police did call it essential. The draft only keeps EU law running during the transition period (Article 127). |
| The deal delivers "an implementation period" | **Supported** | Article 126: it starts when the agreement enters into force and ends on 31 December 2020. |
| "No one wants to see the return of a hard border" | **Unverified** | No source can speak for everyone. |

Every verdict, with its sources and quotes, is in [`checks.jsonl`](src/despatch/factcheck/demo_2019/checks.jsonl).

## Nobody gets accused without proof

A language model can call a politician a liar with total confidence and an invented quote. So here the model only proposes a verdict, and ordinary code decides whether it stands:

- **No quote, no verdict.** A source counts only if the quoted passage really appears in the text of that page. If no source survives, the verdict drops to "unverified", whatever the model said. ([`guard_verdict`](src/despatch/factcheck/worker.py))
- **No hindsight.** A debate from 2019 is checked with what was public that day, and laws are read as they stood on that date. ([`asof.py`](src/despatch/factcheck/asof.py), [`statute/`](src/despatch/factcheck/statute))
- **The second opinion can only soften.** When a verdict says that someone got the law wrong, another model reads it again. It can uphold the verdict or weaken it, never make it harsher, and a timeout counts as doubt. ([`second_reader.py`](src/despatch/factcheck/second_reader.py))

## How it works

```mermaid
flowchart LR
    A["Debate audio"] --> B["Live transcript<br/>Voxtral Realtime"]
    B --> C["Who is speaking"]
    C --> D["Claims and arguments<br/>Mistral Medium"]
    D --> E["Fact-checker<br/>official sources, web search,<br/>review by Mistral Large"]
    D --> F["Reader<br/>was the question answered?"]
    D --> G["Topic map"]
    E --> H["Event hub<br/>one ordered log"]
    F --> H
    G --> H
    H --> I["Live dashboard<br/>and final briefing"]
```

The three analysts work at the same time and publish to one event log, so the screen updates as soon as any of them knows something. There are source lists for the UK, Spain, Russia, China and international topics, and the dashboard can translate a debate as it goes.

## Run it

You need Python 3.12, [uv](https://docs.astral.sh/uv/getting-started/installation/) and a [Mistral API key](https://console.mistral.ai/).

```bash
git clone https://github.com/alejandropastorrubio/mistral-hack.git && cd mistral-hack
uv sync --no-install-package pyaudio
echo "MISTRAL_API_KEY=<your key>" > .env
uv run --no-sync python -m despatch.live
```

Open http://127.0.0.1:8080 and drop in a video of any debate, paste a link, or use your microphone. Each check can trigger paid web searches: `DESPATCH_MAX_CHECKS_PER_SESSION=15` in `.env` sets a limit.

The tests need [Node.js](https://nodejs.org) 22 too, but no real key and no network:

```bash
MISTRAL_API_KEY=x uv run --no-sync python scripts/check.py
```

## Where to look in the code

The Python package is called `despatch`, the project's first name.

| If you are curious about | Start here |
|---|---|
| How a claim becomes a verdict | [`factcheck/worker.py`](src/despatch/factcheck/worker.py) |
| Finding the exact article of a law, on a given date | [`factcheck/statute/`](src/despatch/factcheck/statute) |
| Splitting a speech into separate claims | [`analysis/`](src/despatch/analysis) |
| Deciding which points deserve a place on the map | [`graph/salience.py`](src/despatch/graph/salience.py) |
| The live server and the event log | [`live/server.py`](src/despatch/live/server.py), [`hub/`](src/despatch/hub) |
| How well it copes with Russian and Chinese | [`docs/lang-e2e-results.md`](docs/lang-e2e-results.md) |

## What it cannot promise yet

The code checks that a quote exists in the source. It does not prove that the quote settles the claim, and that judgement still comes from a model. There is no measured accuracy against verdicts by professional fact-checkers either. Treat its output as a fast first draft with the sources attached.

## Team

[Alejandro Pastor Rubio](https://github.com/alejandropastorrubio), [Alonso Quezada](https://github.com/alonsoquezadar), [Bernardo Guterres](https://github.com/bernardoguterres) and [Alejandro Treny](https://github.com/aleetreny).
