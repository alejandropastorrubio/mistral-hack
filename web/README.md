# Dashboard en directo (bloque 4)

Sigue una sesión del pleno **en tiempo real**. No hay nada precalculado: el navegador reproduce la sesión, envía su audio al servidor y el dashboard pinta cada pieza en cuanto el pipeline la produce.

```
navegador (vídeo) ──audio 16 kHz──► Voxtral Realtime (diarización + biblioteca de voces)
registro oficial de quién habla ───► montador de turnos ──► turn
  (parliamentlive.tv / Annunciator)        ├─► bloque 2: argumentos (claim, con contexto)
                                           │      ├─► bloque 3: mapa de temas (graph.patch)
                                           │      └─► fact-checker: veredictos (check)
                                           └─► lector: titular, ¿respondió?, posición, «Right now»
Members API + Commons Votes ──► perfil de cada orador en esa fecha, sus votos previos, resultado de la división
Parliament Now (pantallas del Annunciator) ──► asunto en curso
```

Todo pasa por el hub (`/hub/events`, `/hub/stream`, `/hub/state`), así que los demás bloques ven lo mismo.

## Arrancar

1. El vídeo del 15/01/2019 (LFS de la rama `alonso`):
   ```bash
   git lfs fetch origin origin/alonso --include="hansard-uk/viewer-brexit/brexit_vote.mp4"
   git show origin/alonso:hansard-uk/viewer-brexit/brexit_vote.mp4 | git lfs smudge > _local/video/brexit_2019-01-15.mp4
   ```
   El de las PMQs del 18/11/2026 va en `_local/video/pmqs_2026-11-18.mp4` (comando `yt-dlp` en el README principal, con `-f "1444+66"`).
2. Dependencias que aún no están en `pyproject.toml` (cambio compartido pendiente):
   ```bash
   uv pip install --python .venv/bin/python fastapi uvicorn
   ```
3. Con `MISTRAL_API_KEY` en `.env`:
   ```bash
   uv run python -m despatch.hub.live
   ```
4. Abrir **http://127.0.0.1:8080** en Chrome y pulsar **Start live analysis**.

| URL | Para qué |
|---|---|
| `/?t=455` | empezar en un segundo concreto (455 = justo antes de la intervención de Leigh) |
| `/?session=2026-11-18-pmqs` | otra sesión (también desde el selector «Sitting») |
| `/?watch` | segunda pantalla: solo mira, no envía audio |

Teclas: espacio pausa o reanuda; saltar en el vídeo reconecta el directo desde ese punto; **Shift+R** empieza la sesión de cero.

Prueba sin navegador (manda el audio a 1x por el mismo WebSocket y graba los eventos):
```bash
uv run python -m despatch.hub.push_audio --from 455 --to 720 --record _local/live/run.jsonl
```

## Guion de la demo (15/01/2019, voto significativo)

| Segundo del vídeo | Hora | Qué pasa |
|---|---|---|
| 0 | 18:40 | May cierra el debate |
| 468 | 18:47 | Sir Edward Leigh (conservador) pregunta por su enmienda sobre el backstop |
| 548 | 18:49 | El Speaker pide orden |
| 651 | 18:50 | Nigel Dodds (DUP) |
| 1009 | 18:56 | Ian Blackford (SNP) pide ampliar el artículo 50 |
| 1336–3538 | 19:02–19:38 | dos divisiones (los diputados votan; casi sin audio) |
| 3538 | 19:38 | resultado: Ayes 202, Noes 432 |
| 3584 | 19:39 | May: «The House has spoken» |

Lo normal: empezar en 0 o en 455, dejarlo unos minutos, saltar a ~1000 (Blackford) y después a ~3495 para el resultado.

## Qué se ve y de dónde sale

| En pantalla | Fuente | Latencia medida |
|---|---|---|
| Subtítulo en vivo | Voxtral Realtime, 480 ms de retardo | ~0,5 s |
| **On the floor**: nombre, cargo ese día, partido, circunscripción, años de diputado | registro oficial de parliamentlive.tv + Members API (historial por fecha) | 1–2 s |
| Votos previos sobre el tema | Commons Votes API | 3–7 s |
| Tarjeta de la intervención | montador de turnos: cierra al cambiar de orador; los monólogos se cortan cada ~70 s | ~3 s tras el cambio |
| Titular, «Answered / Partly / Did not address», posición sobre la moción | lector (`hub/insight.py`, `mistral-medium-latest`) | 0,7–1,5 s |
| Argumentos con cita y términos explicados | bloque 2 (`TurnAnalyzer`) con temas propios de la sesión | 1,5–4 s |
| Veredictos y fuentes | fact-checker (`factcheck/worker.py`) | 10–60 s |
| Mapa de subtemas al pulsar un tema | bloque 3 (`LiveGraph`) | segundo plano |
| Resultado de la división y voto de cada orador frente a lo leído en directo | Commons Votes API | <1 s tras el resultado |

## Identidad: cómo se decide quién habla

Cada palabra se coloca 2,5 s después de oírla, para dar tiempo al registro oficial:
1. Si la voz está en la biblioteca, se usa, salvo que el registro diga que tiene la palabra otra persona y el dueño de esa voz no aparezca cerca. En ese caso es un error de diarización y gana el registro. En las pruebas corrigió que Voxtral atribuyera al Speaker media pregunta de Leigh.
2. Una voz desconocida toma el nombre de quien tiene la palabra según el registro.
3. Durante una división, su resultado o una cuestión de orden, habla la presidencia.
4. Un cambio de orador necesita 4 palabras de la persona nueva, o que lo confirme el registro.

**Biblioteca de voces:** son clips cortos de las voces habituales sacados de la propia grabación. En producción se construye sola a partir de sesiones anteriores, usando el registro oficial para etiquetar cada clip. Las PMQs funcionan sin biblioteca, solo con el registro.

**Fuentes oficiales comprobadas:**
- `parliamentlive.tv/Event/Logs/{evento}`: cada cambio de orador con hora, cargo, circunscripción y partido, más divisiones y cuestiones de orden. Es la fuente de identidad. En una sesión en directo el registro crece mientras se emite (`ParliamentLiveLog.refresh`), aunque no se ha podido probar sin sesión abierta.
- `now-api.parliament.uk` (Parliament Now): tiene histórico reciente. Da el asunto en curso y a veces el diputado, pero **no cambia con cada orador** (en las PMQs solo muestra «Prime Minister's Questions»). Por eso se usa como contexto, no como identidad. No tiene datos de 2019.

## Contratos

Los tipos del README §3 (`turn`, `claim`, `check`, `graph.patch`) no cambian. El hub acepta además tipos que solo usa el dashboard y que los demás bloques pueden ignorar: `claim.retract`, `caption` (no se guarda), `floor`, `speaker`, `insight`, `division` y `status`. Los `turn` llevan campos extra: `role`, `constituency`, `side`, `speaker_key`, `continues` y `closed_by`.

## Ficheros

| Fichero | Qué hace |
|---|---|
| `src/despatch/hub/live.py` | servidor: hub, audio, pipeline, estáticos |
| `src/despatch/hub/turns.py` | turnos a partir de voces y registro oficial |
| `src/despatch/hub/feeds.py` | registro de parliamentlive y Parliament Now |
| `src/despatch/hub/members.py` | Members API y Commons Votes |
| `src/despatch/hub/insight.py` | lector del debate |
| `src/despatch/hub/sessions.py` | sesiones disponibles (para añadir una basta el id del evento de parliamentlive) |
| `src/despatch/hub/push_audio.py` | fuente de audio sin navegador, para pruebas |
| `web/index.html`, `app.js`, `styles.css` | dashboard |
| `web/pcm.js` | worklet de audio (de `beta/pcm.js`, rama `alonso`) |

## Cameron question-discovery demo

The 22 February 2016 European Council statement has no preconfigured question, position labels or voice references. Enable this mode with `discover_question=True` for a recording of one agenda item. The reader receives the official item title and the current passage. When an adjacent passage by the same speaker is available it can use both sides of a transcription boundary. It proposes a question, verifies that the decision is pending, and attaches a sentence from the transcript. Each later stance requires evidence from that turn.

The Cameron recording starts at 15:30:23 UTC and ends at 16:13:38 UTC. Place it at `_local/video/european-council-opening.mp4`. [Parliament recording](https://parliamentlive.tv/event/index/0efcd00b-79dd-4536-8eef-cfe29ccb6dab?in=15:30:23&out=16:13:38)

Open `/?session=2016-02-22-european-council` to analyse the recording in real time. To capture a short demonstration, start a fresh local server and run:

```sh
python scripts/cameron_question_trial.py --url http://127.0.0.1:8080
```

The script sends four chronological audio excerpts at normal speed, covering the opening, referendum announcement, Cash and Johnson. It writes the recorded run under `_local/video/` and prints the review URL. The review plays evidence from the original recording. A separate live view can start with an empty session.

## Spanish electoral debate

The 19 November 2026 Sánchez–Feijóo session uses Spanish audio, English argument summaries and quotes from the original Spanish turns. The opening handovers between 02:30 and 06:48 are annotated from María Casado's introductions. Elsewhere, identity comes from short voice references and may be uncertain during interruptions. The UK parliamentary fact-check and member services are disabled for this session.

Download the full broadcast locally and select the session in the dashboard:

```sh
yt-dlp -N 8 -f 'bv[height<=720]+ba' --merge-output-format mp4 \
  -o '_local/video/sanchez-feijoo-2026-11-19.%(ext)s' \
  'https://www.rtve.es/play/videos/especiales-informativos/debate-cara-pedro-sanchez-feijoo-elecciones-2026/17322618/'
```

Open `/?session=2026-11-19-sanchez-feijoo` and press **Start live analysis**. The default start is 02:54, when the moderator asks the candidates to assess the legislature.
