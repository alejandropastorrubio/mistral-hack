# Phase 0 Language Feasibility Spike (`ru` / `zh`)

Runnable scripts backing [`docs/lang-spike-results.md`](../../docs/lang-spike-results.md) for Phase 0 of [`docs/language-support-plan.md`](../../docs/language-support-plan.md).

## Prerequisites

```bash
uv sync --no-install-package pyaudio
# Put MISTRAL_API_KEY in .env at repo root (gitignored)
```

## Scripts

1. **Fetch public Russian and Chinese debate clips into `_local/clips/` (gitignored):**
   ```bash
   bash scripts/lang_spike/fetch_clips.sh
   ```
2. **Voxtral Realtime (`voxtral-mini-transcribe-realtime-3`) spike & post-analysis:**
   ```bash
   uv run --no-sync python scripts/lang_spike/voxtral_spike.py
   PYTHONPATH=scripts/lang_spike uv run --no-sync python scripts/lang_spike/voxtral_analysis.py
   ```
3. **60-turn generation paths, fidelity review (`mistral-large-4`), and shuffled-replay stale-translation check:**
   ```bash
   PYTHONPATH=scripts/lang_spike uv run --no-sync python scripts/lang_spike/generation_benchmark.py
   PYTHONPATH=scripts/lang_spike uv run --no-sync python scripts/lang_spike/test_negation_prompt.py
   ```
4. **Source reachability (`.gov.ru`, `.gov.cn`, IMF/World Bank/UN/OECD/BIS), CJK `pypdf`, and web-search recall:**
   ```bash
   uv run --no-sync python scripts/lang_spike/source_reachability.py
   ```

Raw JSON outputs (containing no secrets) are committed under `scripts/lang_spike/results/`.
