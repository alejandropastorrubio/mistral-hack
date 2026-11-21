# Commons playback beta

For audio-driven transcription and automatic turn detection, see [Live audio demo](#live-audio-demo).

The player includes the full 60-minute Commons recording from 18:40 to 19:40 UTC. Five turns in the Northern Ireland backstop exchange have analysis. Speaker boundaries are annotated against the Voxtral segments in `hansard-uk/viewer-brexit/asr.json`. The model analyses those words in English.

From the repository root, place the Git LFS video from the `alonso` branch at `hansard-uk/viewer-brexit/brexit_vote.mp4`. Set `MISTRAL_API_KEY` in the environment or the project's .env file, then build the portable player:

```sh
mkdir -p _local/beta
cp hansard-uk/viewer-brexit/brexit_vote.mp4 _local/beta/
uv run python beta/playback.py build
```

Open `_local/beta/index.html` alongside brexit_vote.mp4 for offline playback with recorded results. To make fresh model calls as playback crosses each turn ending, run the local service and open its printed URL:

```sh
uv run python beta/playback.py serve
```

Seeking forward in live mode requests all completed turns. Seeking back hides later results and keeps them available for replay. Reloading starts a new playback session.

## Live audio demo

On branch `alonso`, install Git LFS, FFmpeg and uv. Set `MISTRAL_API_KEY` in your environment or project `.env`. From the repository root, run:

```sh
git lfs pull --include="hansard-uk/viewer-brexit/brexit_vote.mp4"
mkdir -p _local/beta
cp hansard-uk/viewer-brexit/brexit_vote.mp4 _local/beta/
uv run python beta/live.py
```

Open http://127.0.0.1:8877 in Chrome and click **Start live transcription**.
The browser sends the playing video's mono 16 kHz PCM audio to a local WebSocket.
One Voxtral Realtime session returns speaker-labelled captions. After 2.5 seconds of low audio energy and 1.5 seconds without a caption, the player marks the turn provisional. Speech from the same speaker continues that turn. A handover closes it; pausing, seeking or explicitly stopping labels the final turn partial. The end of the recording also flushes the last turn. The existing Mistral analyser processes closed turns while
captions continue. The live path uses four voice enrollment clips from the
recording and requires no transcript or turn-boundary file.

The player opens near the Leigh–May exchange. Seek before starting to test another
part of the recording. Pausing, seeking or changing playback speed ends the
current stream. Press Play to resume transcription. Earlier results remain in the feed until the page is reloaded. Times in the feed are
estimates from the audio clock. Crowd noise, interruptions and similar voices can
affect turn detection and attribution.


To evaluate the full recording through the running local service, run
`uv run python beta/evaluate_live.py`. The evaluator streams eight consecutive windows, with up to three independent sessions at a time. Window cuts are explicitly flushed. It saves turn and analysis
events under `_local/beta/` and compares each of ten annotated reference
turns with the best single output turn. It reports word coverage in both
directions and the speaker label. Use `--speed 8` for accelerated input;
audio-clock estimates from an accelerated run are unsuitable for latency checks.
Use `--score-only` to score the log again without new API calls.


### Connect the live map

In a second terminal run the graph worker from the same repository root:

```sh
uv run python -m despatch.graph.live --follow _local/beta/live_events.jsonl --via source --port 8878
```

Open **Open live map** in the player. The worker follows the player's append-only
journal, reuses its claims, and reconstructs the map after a worker restart.
Each viewer receives the current snapshot when its event stream connects or
reconnects. New captures get new turn IDs, including when the same passage is
played again. The journal is local and contains debate transcripts.
