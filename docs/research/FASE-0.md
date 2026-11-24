# Fase 0 · Cimientos (rama `product/v2-research`)

Estado a 24-nov-2026. Ver el plan completo en [PLAN-PRODUCTO.md](PLAN-PRODUCTO.md).

## Hecho

| # | Qué | Dónde | Probado |
|---|---|---|---|
| A1 | **El servidor capta el audio él mismo.** Fuentes: parliamentlive.tv (Red Bee → HLS sin cifrar, pista de solo audio), un vídeo local o el navegador (micrófono, compatibilidad). Una sola fuente por sesión; los paneles solo miran | `live/ingest.py`, `POST /live/ingest/start`, `/live/ingest/stop`, `GET /live/ingest`, `POST /live/follow` | Archivo local a 2×; archivo de parliamentlive.tv; **directo de los Comunes de hoy** |
| A2 | Reloj común: el segundo 0 de una sesión es su `clip_start_utc` en todas las fuentes. En directo se pide a HLS el instante UTC exacto (`?start=`) | `ingest.py` | Correlación de audio archivo↔HLS: ~1 s de desfase (ver abajo) |
| A3 | **IDs estables**: `t_<ms desde el segundo 0>`. Reconectar, reiniciar o reanalizar da el mismo ID | `server.py: next_id`, `turns.py` | `live.selftest` |
| A4 | **Registro de eventos duradero en SQLite (WAL)**: cada evento se escribe antes de emitirse; el log JSONL anterior se importa una vez | `hub/store.py` (`_local/live/hub-<puerto>.sqlite3`) | `hub.selftest` (8/8) |
| A6 | Recuperación de huecos: si la fuente se cae, se reinicia desde el último segundo que llegó a Voxtral, con backoff (hasta 8 intentos) | `IngestManager` | `live.selftest` |
| A9 | El SSE del panel lleva `id:` y acepta `Last-Event-ID`/`?since=`: una reconexión no pierde eventos | `GET /live/stream` | manual |
| A10 | **Banco de evaluación de oradores contra Hansard**: alinea por texto (frases de 5 palabras) y puntúa por palabras: bien / mal / sin nombre | `python -m despatch.eval.attribution --hub … --session …` | 4 sesiones (abajo) |

El panel detecta que el servidor está escuchando y se pone en modo "viendo" (no abre una segunda transcripción).

## Línea base de atribución (A10)

Palabras alineadas con Hansard que van a la persona correcta:

| Sesión | Turnos | Correctas | Erróneas | Nota |
|---|---|---|---|---|
| PMQs 18-nov-2026 (demo) | 8 | 100 % | 0 % | ajustada a mano |
| Cameron 22-feb-2016 (demo) | 14 | 99,3 % | 0,7 % | ajustada a mano |
| Brexit 15-ene-2019 (demo) | 9 | 96,6 % | 3,4 % | ajustada a mano |
| **Cabinet Office 19-nov-2026 (importada)** | 13 | **65,1 %** | **34,8 %** | sin ajustar: el dato real de producto |

Lo que falla en la sesión real: el ministro que responde y el diputado que pregunta se intercambian (p. ej. Paul Davies ↔ Louise Haigh, Jon Pearce ↔ Sally Jameson). Es exactamente lo que ataca la Fase 1 (B1 fusión con la lista de llamadas `stacks` + B2 biblioteca de voces desde Hansard + B3 abstención).

## Pendiente / conocido

- **Desfase de ~1,1 s** entre el vídeo descargado con yt-dlp y el HLS buscado con ffmpeg para la misma sesión. Irrelevante para nombres (el registro oficial va al segundo), pero hay que fijarlo antes de cortar clips: leer `EXT-X-PROGRAM-DATE-TIME` del playlist en vez de confiar en el `-ss`.
- A5 (DBOS), A7 (vista de salud), A8 (varias fuentes con conmutación), A11 (OpenTelemetry), A12 (página pública) siguen por hacer.
- Postgres: decidido SQLite por ahora (no hay Docker en esta máquina y un solo proceso no necesita más). El contrato del hub no cambia, así que pasar a Postgres + `LISTEN/NOTIFY` es un cambio local a `store.py` cuando haya varios procesos.
- El banco de evaluación solo mide nombres. Faltan WER, recall de afirmaciones, precisión de veredictos, latencia y coste.
