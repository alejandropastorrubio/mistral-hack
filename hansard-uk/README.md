# hansard-uk — sesiones del Parlamento UK + visores con ASR (Voxtral)

Datos de demo y herramientas usadas para el visor de la sesión histórica del
**Meaningful Vote (15-ene-2019, Commons, derrota 202–432)** y de una sesión
reciente de ejemplo (19-nov-2026).

## Qué hay aquí (trackeado en git)

| Carpeta | Contenido |
|---|---|
| `download_hansard.py` | Descarga sesiones desde la API oficial de Hansard (`hansard-api.parliament.uk`): calendario de sesiones, árbol de debates, JSON por sección y PDF del día |
| `brexit-2019-01-15/Commons/2019-01-15/` | **Sesión Meaningful Vote**: 43 JSON (397 intervenciones en el debate `020_European_Union_Withdrawal_Act.json`) + `sesion_completa.pdf` + `_index.json` |
| `una-sesion/Commons/2026-11-19/` | Sesión de ejemplo reciente (19-nov-2026) |
| `viewer/` | Visor HTML de la sesión 19-nov-2026 (ASR Voxtral + Hansard, delay 0 s) |
| `viewer-brexit/` | Visor HTML del Meaningful Vote: `index.html`, `asr.json` (Voxtral), `transcript.json` (Hansard), `topics.json` (temas/postura por intervención, clasificados con Mistral), `run_asr.zsh` |

## Qué NO está en git (y por qué)

Por `.gitignore` quedan fuera los binarios pesados; **se regeneran** así:

- **Vídeo** (`*.mp4`, 340 MB): se baja del evento de Parliament Live
  (`parliamentlive.tv`, evento `27d512b5-9b1d-43a4-80dd-371b0c5c1a5e` para el
  15-ene-2019) con `yt-dlp` (formatos HLS) y se recorta con `ffmpeg`
  (`-ss 25572 -to 29172` = 18:40–19:40 UTC; el vídeo empieza a las 11:33:48 UTC).
- **Audio y chunks** (`*.wav`, `chunk_*.wav`, `asr_0*.json`).
- **`data/`** (66 MB de nov-2026): `python3 download_hansard.py --house both --from 2026-11-01 --to 2026-11-21 --pdf`

## Cómo regenerar la transcripción ASR (Voxtral)

```bash
# con MISTRAL_API_KEY en el entorno
zsh viewer-brexit/run_asr.zsh   # extrae audio 16 kHz, corta en chunks de 60 s y transcribe con voxtral-small-transcribe-3
```

## Cómo servir los visores

```bash
python3 -m http.server 8766 --bind 127.0.0.1   # en viewer-brexit/  → http://127.0.0.1:8766/index.html
python3 -m http.server 8765 --bind 127.0.0.1   # en viewer/         → http://127.0.0.1:8765/index.html
```

El visor muestra el vídeo con la transcripción en tiempo real (0 s de delay):
modo 🎙️ ASR de Voxtral o 📜 Hansard oficial, con etiquetas de tema por
intervención al terminar cada turno.
