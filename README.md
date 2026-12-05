<p align="center">
  <img src="web/brand/arco-logo.png" alt="Arco" width="220">
</p>

<h3 align="center">Live fact-checking and analysis for political debates.</h3>

<p align="center">
  <a href="demo/arco-hackathon-demo-en-v2.mp4"><b>▶ Watch the 1-minute demo</b></a> ·
  <a href="#quick-start">Run it</a> ·
  <a href="docs/architecture.md">Architecture</a>
</p>

---

## Why

Political polarisation has eroded trust in the news. In every debate each side has its own facts, clips spread within minutes, and by the time anyone checks what was really said, the story has moved on.

**Arco listens to a political debate as it happens:**
- it breaks down what each speaker argues;
- it checks the facts against official sources;
- it shows, live, what holds up and what was dodged.

It is built for political teams, journalists and the public, and it works in Parliament, Congress or any political debate.

## How it works

```mermaid
flowchart TD
    V["🎥 Debate video<br/>(parliamentlive.tv)"] -->|"live audio"| ASR["🎙️ Voxtral Realtime<br/>live transcription, ~0.5 s behind"]
    ASR --> WHO["🪪 Who is speaking<br/>official speaker log + voice library"]
    WHO -->|"one turn per speech"| ARG["🧠 Mistral Medium<br/>split into arguments + add context<br/>(ritual such as thanks or 'Order' dropped)"]
    ARG --> FC["✅ Fact-checker<br/>official sources + Mistral web search<br/>Mistral Large reviews UK checks"]
    ARG --> RD["📰 Reader<br/>did they answer? headline, 'Right now'"]
    ARG --> TM["🗺️ Topic map<br/>arguments grouped by subject"]
    FC --> HUB[("📡 Live event hub<br/>one shared, ordered log")]
    RD --> HUB
    TM --> HUB
    HUB --> UI["🖥️ Live dashboard<br/>updates the moment anything is known"]
    UI --> BR["📝 Briefing<br/>written when the session ends"]
```

1. **Listen.** Voxtral Realtime transcribes the debate live. Parliament's official speaker log, plus a small library of known voices, says who is speaking.
2. **Understand.** Mistral Medium splits each speech into its separate arguments, with the context a non-specialist needs.
3. **Analyse.** Three analysts run at once: a fact-checker (official sources, Mistral web search, Mistral Large review), a reader (was the question answered?) and a topic map.
4. **Deliver.** Every step publishes to one live event hub; the dashboard updates in real time, and a briefing is written when the session ends.

**Trust rules.**
- Every argument is attributed ("Said…", "Asked…") and never stated as fact.
- A verdict needs an official source and an exact quote; otherwise it stays *unverified*.
- The same rules apply to every party.

## Built on Mistral

| Step | Mistral |
|---|---|
| Live transcription and speaker diarization | **Voxtral Realtime** (`voxtral-mini-transcribe-realtime-3`) |
| Arguments and context, the reader, the briefing, the topic map | **Mistral Medium**, with structured outputs. Russian and Chinese native generation defaults to `mistral-medium-2604` |
| English translations | **Mistral Small** (`mistral-small-2603`), with `mistral-medium-2604` as fallback |
| Fact-checking search | **Mistral web search** tool (Conversations API) |
| Independent review of decisive verdicts | **Mistral Large** (`mistral-large-4`), via the Agents SDK |

**Other sources:**
- Parliament's official speaker log (parliamentlive.tv);
- the UK Parliament Members and Commons Votes APIs;
- official statistics and government sources;
- Exa search.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Git LFS and a Mistral API key.

```bash
git lfs pull --include="hansard-uk/european-council-2016-02-22/cameron-eu-referendum.mp4"
mkdir -p _local/video && cp hansard-uk/european-council-2016-02-22/cameron-eu-referendum.mp4 _local/video/cameron_2016-02-22.mp4
echo "MISTRAL_API_KEY=<your key>" > .env
uv sync --no-install-package pyaudio
uv run --no-sync python -m despatch.live
```

Then open http://127.0.0.1:8080 and press **Start live analysis**.

`uv sync --no-install-package pyaudio` runs the video demos on machines without PortAudio. Install PortAudio and run `uv sync` if you use a tool that opens a local audio device through PyAudio.

### Russian and Chinese demos

Arco analyses English (`en`), Spanish (`es`), Russian (`ru`), and Simplified Chinese (`zh`). The **Language** switch next to the brand switch changes the dashboard and cards between English and the session language. Transcript excerpts and source quotes stay in the original language. An English translation appears beside the original when available.

With `ffmpeg` on your path, fetch both demo recordings, then start the server.

```bash
scripts/lang_spike/fetch_clips.sh
uv run --no-sync python -m despatch.live
```

Pass `ru` or `zh` to fetch one recording. In the session picker, select **Брифинг КПРФ о местном самоуправлении** or **十四届全国人大四次会议经济主题记者会**, then press **Start live analysis**. The session picker marks demos unavailable until their video files exist under `_local/video/`. The Chinese demo is available for evaluation. Public release requires bilingual sign-off. [Clip sources and evaluation](docs/lang-e2e-results.md)

| Environment variable | Default | Purpose |
|---|---|---|
| `DESPATCH_TRANSLATE` | `1` | Set to `0` to disable English card translation. |
| `DESPATCH_TRANSLATE_MODEL` | `mistral-small-2603` | Primary English translator. |
| `DESPATCH_TRANSLATE_FALLBACK_MODEL` | `mistral-medium-2604` | Retry model after a numeric mismatch or primary failure. |
| `DESPATCH_NATIVE_MODEL` | `mistral-medium-2604` | Native generation for Russian and Chinese. `DESPATCH_ANALYSIS_MODEL_RU` and `DESPATCH_ANALYSIS_MODEL_ZH` override this pin for argument extraction. |
| `DESPATCH_ASR_DELAY` | `0.5` seconds | Timestamp compensation. The replay evaluation used `1.1` seconds based on the Phase 0 timing measurements. |

The full guide, with the other sessions, the demo script and the guided tour, is in [web/README.md](web/README.md) (in Spanish). It also covers:
- PMQs, 18 Nov 2026;
- May's Brexit vote, 15 Jan 2019;
- Sánchez–Feijóo, 19 Nov 2026;
- importing any sitting from parliamentlive.tv.

## Repository layout

| Path | What it is |
|---|---|
| `src/despatch/live/` | Live server: audio to Voxtral, who is speaking, the reader, the briefing |
| `src/despatch/analysis/` | Arguments and context from each speech |
| `src/despatch/factcheck/` | Fact-checker |
| `src/despatch/graph/` | Topic map (Topic → Subtopic → MP), with a salience filter |
| `src/despatch/hub/` | Live event hub (one shared, ordered log) |
| `web/` | The dashboard |
| `fixtures/` | Real PMQs turns and example events, for tests |
| `demo/` | Demo videos and recorded analyses |
| `beta/`, `hansard-uk/` | Earlier live demo and Hansard viewers |
| `docs/` | Architecture, the team's working notes (Spanish), archived planning docs |

The Python package is still called `despatch` (the project's working name).

## Tests

```bash
uv run --no-sync python -m despatch.graph.selftest
uv run --no-sync python -m despatch.hub.selftest
uv run --no-sync python -m despatch.analysis.selftest
uv run --no-sync python -m unittest src/despatch/factcheck/test_worker.py
```

---

Built at the **Le Chonk London** Mistral hackathon, November 2026.
