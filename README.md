# Despatch

**Inteligencia parlamentaria en tiempo real para equipos políticos y consultoras.**
Escuchamos el pleno (PMQs de la Cámara de los Comunes), transcribimos quién dice qué y desmontamos cada intervención en argumentos. Los contrastamos con fuentes y construimos en directo un **grafo de temas, oradores y argumentos** que el equipo ve en un dashboard.

> Hackathon **Le Chonk London** (Mistral) · sábado 21 nov 2026 · entrega con vídeo a las **18:00**
> Este README es la **fuente de verdad** del equipo y de sus agentes. [PLAN.md](PLAN.md) y [TECH.md](TECH.md) son documentos de trabajo anteriores (TECH.md tiene las mediciones de hoy).

---

## 1. La idea

**Para quién**
- El equipo de un político: SpAds, comunicación, research.
- Las consultoras de *public affairs*, que analizan los plenos para sus clientes. Hoy pagan entre £8k y £41k al año por herramientas que solo dan **texto horas después** (Hansard).

**Qué ven en tiempo real**
```
Tema: VIVIENDA ─┬─ Candidato 1 ── argumento A  ✓ contrastado (fuente)
                │               └─ argumento B  ⚠ engañoso (fuente)
                └─ Candidato 2 ── argumento C  ── rebate ──► argumento A
Tema: WELFARE ──┴─ ...
```
- **De qué se está hablando**: los temas que van surgiendo.
- **Qué ha dicho cada uno**: un resumen de sus argumentos por tema.
- **Si es verdad y con qué contexto**: cada argumento contrastado con otra fuente (votaciones, Hansard, datos oficiales).
- **Cómo se relacionan**: quién responde o rebate a quién.

**Por qué ahora:** en 2024 ganó en Londres *Parliament Wow!*, que prometía seguimiento en tiempo real y no llegó a hacerlo. Con **Voxtral 3** (diarización en streaming con nombres reales) y **Le Chonk** ya es posible.

**Demo:** PMQs del miércoles 18/11/2026, Andy Burnham (PM) contra Kemi Badenoch sobre *welfare*, reproducido a velocidad real como si fuera en directo.

---

## 2. Cómo funciona: 4 bloques conectados por eventos

```
 audio ─► [1] TRANSCRIPCIÓN ──turn──► [2] ANÁLISIS + CONTRASTE ──claim──► [3] GRAFO ──graph.patch──► [4] DASHBOARD
                │                              │                                │                         ▲
                └──────────── turn ────────────┴──────────── claim ─────────────┴─────────────────────────┘
                                            (todo pasa por el HUB de eventos)
```

Cada bloque **solo lee y escribe eventos JSON** con el formato de la sección 3, así que se puede desarrollar **en paralelo y sin esperar a nadie**: cada uno empieza con los fixtures de `fixtures/`.

### Hub de eventos (pieza compartida, pequeña; la monta el bloque 4 en los primeros 30 min)
- `POST /events`: cualquier bloque publica un evento (`turn`, `claim`, `graph.patch`).
- `GET /stream?types=turn,claim`: flujo SSE de eventos, filtrado por tipo.
- `GET /state`: foto completa de la sesión (turns, claims y grafo), por si el dashboard se recarga.
- Mientras no exista, cada bloque **lee los JSONL de `fixtures/` y escribe su salida en JSONL**. Conectarse al hub luego es cambiar 2 líneas.

---

## 3. Contratos (no se cambian sin avisar a todos)

### `turn`: sale de [1], lo consumen [2] y [4]
```json
{"type":"turn","id":"t_0011","session":"2026-11-18-pmqs","speaker":"Kemi Badenoch","party":"Conservative",
 "member_id":4597,"name_source":"reference|speaker_call|order_paper|diarization_map|unknown",
 "t_start":465.6,"t_end":540.2,"text":"Mr Speaker, I asked him if he was going to cut the welfare bill...","pass":1}
```
- `pass` 1 es el texto en vivo y 2 el texto corregido. Un turno con `pass:2` **reemplaza** al de mismo `id`.
- `t_start` y `t_end` son segundos del audio y sirven para sincronizar el vídeo y el buffer de delay.

### `claim`: sale de [2], lo consumen [3] y [4]
```json
{"type":"claim","id":"c_0003","turn_id":"t_0011","session":"2026-11-18-pmqs","speaker":"Kemi Badenoch","member_id":4597,
 "party":"Conservative","topic":"Welfare","topic_id":"welfare",
 "argument":"Working-age welfare costs £180bn a year and will rise above £220bn",
 "quote":"working age welfare alone is costing £180 billion a year...","stance":"attack|defence|proposal|statement",
 "numbers":["£180bn/year","£220bn/year"],
 "check":{"status":"supported|contradicted|misleading|context|unverified","summary":"...","sources":[{"label":"OBR, Welfare trends 2026","url":"https://..."}]},
 "t_audio":502.4}
```
- **Regla de seguridad:** si `status` es `supported`, `contradicted` o `misleading`, tiene que llevar al menos una `source` con URL. Si no la tiene, se marca `unverified`.
- `topic_id` es un *slug* estable (`welfare`, `housing`, `nhs`…). El bloque [2] lo normaliza contra la lista de temas de la sesión.

### `graph.patch`: sale de [3], lo consume [4]
```json
{"type":"graph.patch","session":"2026-11-18-pmqs","t_audio":545.0,
 "add_nodes":[{"id":"topic:welfare","kind":"topic","label":"Welfare"},
              {"id":"speaker:4597","kind":"speaker","label":"Kemi Badenoch","party":"Conservative","photo":"https://members-api.parliament.uk/api/Members/4597/Thumbnail"},
              {"id":"arg:c_0003","kind":"argument","label":"Welfare £180bn → £220bn","claim_id":"c_0003","check_status":"unverified"}],
 "add_edges":[{"source":"speaker:4597","target":"arg:c_0003","kind":"argues"},
              {"source":"arg:c_0003","target":"topic:welfare","kind":"about"},
              {"source":"arg:c_0003","target":"arg:c_0002","kind":"rebuts|supports|contradicts|responds_to"}],
 "update_nodes":[], "remove_nodes":[]}
```
- Los IDs son deterministas (`topic:<slug>`, `speaker:<member_id>`, `arg:<claim_id>`), así que aplicar el mismo patch dos veces no rompe nada.

### Fixtures disponibles (datos reales del 18/11)
| Fichero | Contenido |
|---|---|
| `fixtures/turns_pmqs_2026-11-18.jsonl` | **83 turnos reales** de las PMQs completas, transcritos con Voxtral Small 3 y diarizados. Burnham, Badenoch y el Speaker ya tienen nombre; el resto sale como `Unknown (speaker_N)`, y ponerles nombre es trabajo del bloque 1 |
| `fixtures/claims_example.jsonl` | 4 claims de ejemplo del intercambio sobre welfare (t=400–560 s), **sin contrastar** |
| `fixtures/graph_example.json` | El patch del grafo que corresponde a esos 4 claims |

---

## 4. División de tareas

> Cada bloque tiene su carpeta, su rama y su responsable. **No se tocan carpetas ajenas**: si hace falta cambiar un contrato, se cambia aquí en el README y se avisa al resto.

### Bloque 1 · Transcripción en tiempo real → `turn`
- **Responsable:** _por asignar_ · **Rama:** `ws1-transcription` · **Carpeta:** `src/despatch/transcription/`
- **Qué hace:** audio (fichero reproducido a velocidad real o directo de parliamentlive) → Voxtral Realtime 3 → turnos con el nombre del orador.
- **Tareas:**
  1. Reproductor del fichero a 1x, en bloques PCM de 100 ms. Ver `scripts/smoke_realtime.py`, que ya funciona.
  2. Realtime 3 con `diarize=True`, `speaker_references` (clips en `_local/audio/refs/`, se generan con `scripts/make_refs.sh`) y `context_bias`. Usar **`target_streaming_delay_ms=480`**: lo hemos medido y da un 98,8 % de texto y un 100 % de nombres; con 2400 los nombres salen peor.
  3. Agrupar los `SegmentDelta` en turnos y cerrar cada turno al cambiar de orador.
  4. **Resolver nombres** más allá de los 4 con referencia. El Speaker anuncia a cada diputado ("Tim Farron.") y el orden del día de PMQs se saca de la Oral Questions API. Partido y foto vienen de la Members API.
  5. Segunda pasada (`pass:2`) con `voxtral-small-transcribe-3` sobre el audio de cada turno cerrado.
- **Hecho cuando:** emite `turn` en vivo del tramo 380–560 s con nombres correctos.
- **Mistral:** Voxtral Mini Transcribe Realtime 3, Voxtral Small Transcribe 3 (diarización + *speaker references* + *context bias*).

### Bloque 2 · Análisis del texto + contraste de datos → `claim`
- **Responsable:** _por asignar_ · **Rama:** `ws2-analysis` · **Carpeta:** `src/despatch/analysis/`
- **Qué hace:** cada `turn` → argumentos (`claim`) con tema, postura y cifras → contraste con fuentes y contexto.
- **Tareas:**
  1. **Extractor** (Le Chonk o `mistral-small-latest` para ir más rápido) con *structured output* (Pydantic) del turno a una lista de claims. Ver `scripts/smoke_agent.py`, que ya funciona.
  2. **Normalizar el tema** contra una lista viva de temas de la sesión, para no tener "Welfare" y "Benefits" como temas distintos.
  3. **Contraste** con subagentes:
     - historial: `uk-parliament-mcp` con votaciones y Hansard anterior;
     - datos: `web_search` contra ONS, OBR, IFS o gov.uk;
     - contexto: qué se votó o se dijo antes.
  4. **Editor y guardrail:** sin fuente con URL no hay veredicto, se queda en `unverified`.
  5. Paralelizar: el contraste es lento, así que se emite primero el claim `unverified` y después se actualiza con el veredicto, usando el mismo `id`.
- **Hecho cuando:** con `fixtures/turns_*.jsonl` de entrada, saca claims válidos del tramo de welfare, con al menos un contraste con fuente real.
- **Mistral:** Le Chonk (`mistral-large-4`), **Agents SDK** (orquestador + subagentes, structured output, guardrails), **MCP**, web search, *(opcional)* Libraries/RAG y Moderation.

### Bloque 3 · Grafo de ideas → `graph.patch`
- **Responsable:** _por asignar_ · **Rama:** `ws3-graph` · **Carpeta:** `src/despatch/graph/`
- **Qué hace:** acumula los claims en un grafo de **tema → orador → argumento** y detecta las relaciones entre argumentos.
- **Tareas:**
  1. Estado del grafo en memoria (`networkx` o dicts) y emisión de `graph.patch` incrementales.
  2. Nodos de tema, orador (foto y partido) y argumento (con `check_status`).
  3. **Relaciones entre argumentos** (`responds_to`, `rebuts`, `supports`, `contradicts`) con un agente de Le Chonk que compara el claim nuevo con los del mismo tema.
  4. **Resumen por orador y tema** ("Badenoch sobre welfare: 3 argumentos, 1 engañoso") que se puede pedir al hub.
  5. *(Extra)* Agrupar argumentos casi idénticos con `mistral-embed` para que no se dupliquen nodos.
- **Hecho cuando:** con `fixtures/claims_example.jsonl` de entrada, genera un patch equivalente a `fixtures/graph_example.json`.
- **Mistral:** Le Chonk para las relaciones, `mistral-embed` para la deduplicación y **Workflows** para el estado de sesión duradero (es candidato a Workflow largo).

### Bloque 4 · Dashboard + hub de eventos
- **Responsable:** _por asignar_ · **Rama:** `ws4-dashboard` · **Carpeta:** `src/despatch/hub/` y `web/`
- **Qué hace:** el hub de eventos (sección 2) y la web que ve el cliente.
- **Tareas:**
  1. **Primero (30 min): el hub.** FastAPI con `POST /events`, `GET /stream` (SSE) y `GET /state`, más `scripts/replay_fixture.py`, que publica un JSONL en el hub respetando `t_start`, para simular el directo con los fixtures.
  2. Panel izquierdo: **transcripción en vivo** con foto, nombre y color de partido.
  3. Centro: el **grafo en vivo** (Cytoscape.js o vis-network por CDN, sin paso de build) que aplica los `graph.patch`.
  4. Panel derecho: **tarjetas de argumentos** con su veredicto y sus fuentes, filtrables por tema u orador.
  5. Un **slider de delay** (Live / 30 s / 60 s): muestra cada evento cuando `now ≥ t_audio + delay`.
  6. Reproductor del audio o vídeo sincronizado con `t_audio`.
- **Hecho cuando:** con `replay_fixture.py` y los tres fixtures se ve el intercambio de welfare construyéndose en directo.
- **Stack:** FastAPI + HTML + Tailwind (CDN) + EventSource + Cytoscape.js.

### Ideas para después (*backlog*, cuando funcione lo de arriba)
- **Debrief al terminar** (Mistral **Workflows**): puntos fuertes y débiles, *briefing pack* (Accusation / Facts / Line to take) y lista de clips.
- **Simulacro de entrevista por voz** (Voice Agents SDK + Voxtral TTS 3): un periodista virtual pregunta por los puntos débiles del día.
- **Recorrido histórico** por diputado y tema (Libraries/RAG con Hansard).
- **Réplica sugerida** para "nuestro lado" (un PPS digital).
- **Vibe**: una skill `pmqs-debrief` y un `despatch-mcp` para consultar la sesión desde la terminal.
- **Schedule**: arranque automático los miércoles a las 12:00 e informe semanal para clientes.

---

## 5. Calendario de hoy

| Hora | Hito |
|---|---|
| **11:45** | Cada uno con su bloque, rama creada y entorno funcionando |
| **12:15** | Hub listo (bloque 4). Todos publican y leen eventos del hub |
| **13:30** | **Check 1:** cada bloque funciona por separado con fixtures |
| **15:00** | **Check 2:** de punta a punta con el tramo de welfare (380–560 s) |
| **16:30** | **Congelamos funcionalidades.** Solo arreglos y estética |
| **17:00–17:30** | Grabar el vídeo demo, con versión de respaldo |
| **17:45** | Entrega y diapositiva de arquitectura con cada pieza de Mistral señalada (sirve para el bonus) |

---

## 6. Puesta en marcha

```bash
git clone https://github.com/alejandropastorrubio/mistral-hack && cd mistral-hack
```
```bash
echo "MISTRAL_API_KEY=..." > .env
```
```bash
uv sync
```
- `.env` está en `.gitignore`. **No se sube nunca.**
- **PortAudio:** solo hace falta para el simulacro de voz (`mistralai[voice-agents]`). Con `brew install portaudio` basta. Sin Homebrew, ver cómo se compiló en `_local/portaudio` (pregunta a Alejandro).

Audio de la demo (no va al repo; se guarda en `_local/`, que es local):
```bash
uv run yt-dlp -f 66 --download-sections "*00:25:00-01:16:00" -o "_local/audio/pmqs_2026-11-18.%(ext)s" "https://parliamentlive.tv/Event/Index/d0897357-58b5-4775-9162-6513214dc0ef"
```
- Las PMQs empiezan en el **segundo 141**. El tramo estrella, Badenoch contra Burnham sobre welfare, es **380–560 s**.

Scripts que ya funcionan (`scripts/`):
| Script | Qué prueba |
|---|---|
| `smoke_agent.py` | Le Chonk + Agents SDK + structured output |
| `smoke_voice.py` | Voxtral TTS 3 + transcripción offline con diarización y *speaker references* |
| `smoke_realtime.py` | Voxtral Realtime 3 en streaming con nombres de orador |
| `offline_transcribe.py` | Transcripción completa de una sesión a JSON |
| `realtime_delay_bench.py` | Precisión de texto y nombres según `target_streaming_delay_ms` |

---

## 7. Stack de Mistral (para la presentación y el bonus)

| Pieza | Dónde |
|---|---|
| **Le Chonk** (`mistral-large-4`) | Bloques 2 y 3 |
| **Voxtral Realtime 3 / Small Transcribe 3** | Bloque 1 |
| **Agents SDK** (subagentes, structured output, guardrails) | Bloque 2 (y 3) |
| **MCP** (`uk-parliament-mcp`) | Bloque 2 |
| **Workflows** | Estado de la sesión y debrief (bloque 3 y backlog) |
| **Voxtral TTS 3 + Voice Agents** | Backlog: simulacro de entrevista |
| **Vibe** (skills, MCP, schedules) | Con lo que construimos, y backlog |

## 8. Reglas de colaboración (también para agentes de código)
- Una rama por bloque. Se fusiona a `main` en los *checks*.
- Cada bloque solo toca **su carpeta**. Lo compartido (contratos y README) se cambia avisando.
- Nada de claves ni audio en git: `.env` y `_local/` son locales.
- Ante la duda sobre un formato, manda la **sección 3** de este README.
