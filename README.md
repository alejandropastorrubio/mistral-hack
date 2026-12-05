# Arco (`despatch`)

Real-time fact-checking, argument extraction, and topic mapping for parliamentary debates.

## Quick start & checks
```bash
uv sync --no-install-package pyaudio
uv run --no-sync python scripts/check.py
uv run --no-sync python -m despatch.live
```
- `pyaudio` requires system PortAudio and is only needed for optional voice rehearsal.
- Shared wire contracts live in `src/despatch/contracts.py` (single source of truth).
- Session briefings loaded at runtime live in `src/despatch/analysis/briefings/<session>.md`.

## Editorial & domain judgment rules
- **Attribution, never assertion:** every extracted argument reports what a speaker said or asked; never present speaker allegations as settled facts.
- **Strict live neutrality:** live topic maps show membership (`Topic -> Subtopic -> MP`) only—no stance badges, for/against labels, verdicts, comparisons, or argument-relation edges in live mode. Verdicts stay scoped to claim/check views or post-debate workflows.
- **Provisional unknown speakers:** diarization IDs (`Unknown (speaker_N)`) drift across backbench MPs, so unknown interventions must stay provisional per turn and never merge into one identity or fabricate `member_id`/photo URLs.
- **Equal treatment across parties:** filtering, salience, and verification rules apply identically regardless of party or speaker.
