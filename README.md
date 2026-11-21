# Despatch

**Inteligencia parlamentaria en tiempo real para equipos políticos y consultoras.**
Escuchamos el pleno (PMQs de la Cámara de los Comunes), transcribimos quién dice qué y desmontamos cada intervención en argumentos. Los contrastamos con fuentes y construimos en directo un **grafo de temas, oradores y argumentos** que el equipo ve en un dashboard.

> Hackathon **Le Chonk London** (Mistral).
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
 audio ─► [1] TRANSCRIPCIÓN ──turn──► [2] ANÁLISIS ──claim──┬──► [3] GRAFO ──graph.patch──────────────┐
          (Alonso)                    (Alejandro P.)        │    (Bernardo)  ▲                         ▼
                                                            └──► [4] FACT-CHECK ──check──┘     [4] DASHBOARD
                                                                 (Alex T.)                     (Alex T.)
                           todo pasa por el HUB de eventos; el dashboard escucha turn, claim, check y graph.patch
```

| # | Bloque | Responsable | Rama |
|---|---|---|---|
| 1 | Transcripción en tiempo real | **Alonso** | `ws1-transcription` |
| 2 | Análisis del texto (argumentos y temas) | **Alejandro P.** | `ws2-analysis` |
| 3 | Grafo de ideas | **Bernardo** | `ws3-graph` |
| 4 | Fact-check + hub + dashboard | **Alex T.** | `ws4-dashboard` |

Cada bloque **solo lee y escribe eventos JSON** con el formato de la sección 3, así que se puede desarrollar **en paralelo y sin esperar a nadie**: cada uno empieza con los fixtures de `fixtures/`.

### Hub de eventos (pieza compartida y pequeña; la monta el bloque 4)
- `POST /events`: cualquier bloque publica un evento (`turn`, `claim`, `claim.retract`, `check`, `graph.patch`) o una lista, que se publica entera y en orden. Cada evento necesita `type` y `session`; el hub lo guarda tal cual, sin añadirle nada.
- `GET /stream?types=turn,claim`: flujo SSE de eventos, filtrado por tipo.
  - `&session=…` filtra por sesión.
  - Cada mensaje lleva `id: <seq>`, `event: <type>` y el evento en `data:`.
  - Con `&since=<seq>` (o la cabecera `Last-Event-ID`) llega primero todo lo publicado desde ese punto, así que se reconecta sin perder nada.
- `GET /state`: foto completa por sesión, por si el dashboard o un bloque se reinician. Con `?session=…` devuelve una sola:
  - `turns`: la última pasada de cada turno;
  - `claims`: los activos, sin los retirados;
  - `checks`: el último de cada claim;
  - `graph`: los `graph.patch` ya aplicados;
  - `seq`: para engancharse al stream con `since=seq` sin huecos.
- **Ya hay una versión mínima** en `src/despatch/hub/`. Guarda en memoria y, con `--log`, también en un JSONL que recarga al reiniciar. Para ver el directo con los fixtures, cada orden en su terminal:
  ```bash
  uv run python -m despatch.hub --log _local/hub/events.jsonl
  ```
  ```bash
  uv run python -m despatch.analysis --hub
  ```
  ```bash
  DESPATCH_HUB_URL=http://127.0.0.1:8000 uv run python -m despatch.graph --hub
  ```
  ```bash
  uv run python scripts/replay_fixture.py fixtures/turns_pmqs_2026-11-18.jsonl --from 380 --to 560
  ```
  - `replay_fixture.py` publica cada turno en su `t_end`, como lo haría el bloque 1 en directo. `--speed 4` acelera y `--speed 0` lo manda todo de golpe.
  - **`http://127.0.0.1:8000/live`** muestra el proceso según ocurre: cada turno, sus claims con el contexto y el grafo del bloque 3. Es una vista de depuración, no el dashboard. `uv run python -m despatch.hub.selftest` comprueba el hub sin red.
  - Con `--host 0.0.0.0` entran otros portátiles: exportad `DESPATCH_HUB_URL=http://<ip>:8000`.
  - Para conectar un bloque desde Python: `despatch.hub.HubClient` (`publish`, `stream` y `state`).
  - El orden de arranque da igual: los bloques 2 y 3 esperan al hub, se rehacen desde `/state` y reanudan el stream desde el último `id` visto. Así no pierden nada aunque el hub o ellos se reinicien.
  - Arrancad el hub siempre con `--log`. Sin él, un reinicio borra los eventos y vuelve a numerar desde 1.
  - Si el puerto 8000 está ocupado en vuestro portátil, usad `--port` y exportad `DESPATCH_HUB_URL` con ese puerto.
- Sin hub, cada bloque puede seguir **leyendo los JSONL de `fixtures/` y escribiendo su salida en JSONL**.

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
- **Un `turn` es la intervención completa de un orador**: se cierra al cambiar de orador y se publica en orden. El bloque 2 trocea cada turno en ideas; si llegan frases sueltas, las ideas salen rotas.
- Para el bloque 2 son imprescindibles `id`, `speaker`, `t_start`, `t_end` y `text`. `party` y `member_id` pueden ser `null` si el orador no está identificado (`"speaker":"Unknown (speaker_N)"`).
- La presidencia va como `"speaker":"Mr Speaker"`, `"Madam Deputy Speaker"`, etc., o con `"party":"Speaker"`. El bloque 2 no la analiza.
- El bloque 2 analiza la primera versión que le llega de cada turno. Si después llega un `pass:2`:
  - **Texto casi idéntico y mismo orador:** no publica nada.
  - **Texto casi idéntico y otro orador** (p. ej. un `Unknown (speaker_N)` ya identificado): republica los mismos claims con el orador corregido, sin volver a llamar al LLM.
  - **Texto distinto:** lo vuelve a analizar.
  - En los tres casos, si un claim anterior ya no sale, publica un `claim.retract`.

### `claim`: sale de [2], lo consumen [3] y [4]
```json
{"type":"claim","id":"c_0011_5","turn_id":"t_0011","session":"2026-11-18-pmqs","speaker":"Kemi Badenoch","member_id":4597,
 "party":"Conservative","topic":"Welfare","topic_id":"welfare",
 "argument":"Stated Keir Starmer failed to make welfare cuts due to a rebellion led by the current Chief Whip and First Secretary of State.",
 "quote":"Keir Starmer failed to make welfare cuts because this Chief Whip and that First Secretary of State led the rebellion on welfare.",
 "stance":"attack|defence|proposal|statement","numbers":[],"checkable":true,"responds_to_turn":"t_0010","t_audio":521.4,
 "context":[{"term":"Chief Whip","kind":"person","confidence":"high",
             "explanation":"Anneliese Midgley, the current Labour Chief Whip responsible for party discipline in Parliament."},
            {"term":"rebellion on welfare","kind":"event","confidence":"high",
             "explanation":"A large rebellion of Labour MPs against the Starmer government's welfare cuts in June-July 2025..."}]}
```
- **Cada turno produce una lista de 0 a n claims, uno por idea.** Los turnos de puro ritual (pésames, "Prime Minister.") no producen ninguno.
- `id` tiene el formato `c_<nº de turno>_<n>`: `c_0011_5` es la 5.ª idea del turno `t_0011`. Es determinista: si se re-analiza un turno, los claims salen con los mismos `id` y **reemplazan** a los anteriores. Tratadlo como un string opaco (los fixtures de ejemplo usan `c_0001`). Si al re-analizar salen menos ideas, los `id` sobrantes se retiran con un `claim.retract` (abajo).
- `argument` es una frase neutral que **informa de lo que dijo** el orador. No lleva sujeto, porque el nombre va al lado, y empieza por un verbo de atribución en pasado ("Said…", "Asked…", "Stated…", "Announced…"). Nunca lo presenta como un hecho ni usa verbos que juzguen ("Claimed", "Accused"…); la postura va en `stance`. El bloque 3 la puede usar tal cual como viñeta bajo el nombre del orador.
- `topic_id` es un *slug* estable (`welfare`, `housing`, `nhs`…). El bloque [2] lo normaliza contra la lista de temas de la sesión.
- `checkable` indica si hay algo verificable (cifra, hecho, votación). Si es `false`, el bloque 4 no lo contrasta.
- `quote` es literal del turno, para que el dashboard pueda resaltarlo. Puede venir vacío (`""`) en casos raros.
- `member_id` y `party` pueden ser `null` si el orador no está identificado. **Bloque 3:** en ese caso usad `speaker:<slug del nombre>` como id del nodo, porque `speaker:null` colisionaría.
- `responds_to_turn` es el `id` de un **turno** (no de un claim), o `null` si la intervención abre una pregunta nueva.
- **`context`** (nuevo): lista de notas para entender el claim, que puede estar vacía. Las añade el LLM cuando hay una ley, un informe, unas siglas, jerga, una persona citada por su cargo o un hecho pasado que no se entiende sin más.
  - `term`: el texto tal como aparece en el turno, para poder subrayarlo. Si no aparece literal en el turno, no se subraya.
  - `kind`: `law|bill|decree|report|policy|programme|institution|person|event|concept|acronym|jargon`.
  - `explanation`: 1-2 frases neutrales, en inglés.
  - `confidence`: `high|medium|low`. Sugerencia para el dashboard: destacar `high` y mostrar `medium`/`low` como "contexto sin verificar".
  - **No es un fact-check:** explica *qué es* algo, no si el claim es verdad. Eso es el `check` del bloque 4.
  - Los cargos y hechos recientes salen del briefing de sesión (`src/despatch/analysis/briefings/<session>.md`), que hay que actualizar antes de cada sesión.

### `claim.retract`: sale de [2], lo consumen [3] y [4]
```json
{"type":"claim.retract","id":"c_0041_2","session":"2026-11-18-pmqs","turn_id":"t_0041"}
```
- Retira un claim publicado antes. Sale cuando un turno re-analizado ya no produce ese `id`, porque ahora tiene menos ideas o ya no tiene contenido (p. ej. el `pass:2` revela que hablaba el Speaker).
- Va **después** de los claims nuevos del mismo turno, así que basta con aplicarlos en orden.
- **Bloque 3:** quita el claim de su tarjeta y borra lo que quede vacío (ya implementado). **Bloque 4:** olvidad su `check` y no lo mostréis.
- `turn_id` es informativo; para retirar basta con `session` + `id`.

### `check`: sale de [4] (fact-check), lo consumen [3] y [4] (dashboard)
```json
{"type":"check","id":"k_0003","claim_id":"c_0003","session":"2026-11-18-pmqs",
 "status":"supported|contradicted|misleading|context|unverified",
 "summary":"OBR forecasts working-age welfare at £X bn in 2026-27, rising to £Y bn by 2030-31.",
 "sources":[{"label":"OBR, Welfare trends report 2026","url":"https://..."}],
 "t_audio":502.4}
```
- **Regla de seguridad:** si `status` es `supported`, `contradicted` o `misleading`, tiene que llevar al menos una `source` con URL. Si no la tiene, se publica como `unverified`.
- Un `check` posterior con el mismo `claim_id` reemplaza al anterior. Así se puede publicar primero `unverified` y luego el veredicto.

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
- Cuando llega un `check`, el bloque 3 publica un `update_nodes` con el `check_status` nuevo del argumento.

### Fixtures disponibles (datos reales del 18/11)
| Fichero | Contenido |
|---|---|
| `fixtures/turns_pmqs_2026-11-18.jsonl` | **83 turnos reales** de las PMQs completas, transcritos con Voxtral Small 3 y diarizados. Burnham, Badenoch y el Speaker ya tienen nombre; el resto sale como `Unknown (speaker_N)`, y ponerles nombre es trabajo del bloque 1 |
| `fixtures/claims_example.jsonl` | 4 claims de ejemplo del intercambio sobre welfare (t=400–560 s), con su `context` (dos de ellos con la lista vacía) |
| `fixtures/checks_example.jsonl` | Sus 4 `check`, todos `unverified` (marcadores de posición para que el bloque 4 los sustituya por veredictos reales) |
| `fixtures/graph_example.json` | El patch del grafo que corresponde a esos 4 claims |

---

## 4. División de tareas

> Cada bloque tiene su carpeta, su rama y su responsable. **No se tocan carpetas ajenas**: si hace falta cambiar un contrato, se cambia aquí en el README y se avisa al resto.

### Bloque 1 · Transcripción en tiempo real → `turn`
- **Responsable:** **Alonso** · **Rama:** `ws1-transcription` · **Carpeta:** `src/despatch/transcription/`
- **Qué hace:** audio (fichero reproducido a velocidad real o directo de parliamentlive) → Voxtral Realtime 3 → turnos con el nombre del orador.
- **Tareas:**
  1. Reproductor del fichero a 1x, en bloques PCM de 100 ms. Ver `scripts/smoke_realtime.py`, que ya funciona.
  2. Realtime 3 con `diarize=True`, `speaker_references` (clips en `_local/audio/refs/`, se generan con `scripts/make_refs.sh`) y `context_bias`. Usar **`target_streaming_delay_ms=480`**: lo hemos medido y da un 98,8 % de texto y un 100 % de nombres; con 2400 los nombres salen peor.
  3. Agrupar los `SegmentDelta` en turnos y cerrar cada turno al cambiar de orador.
  4. **Resolver nombres** más allá de los 4 con referencia. El Speaker anuncia a cada diputado ("Tim Farron.") y el orden del día de PMQs se saca de la Oral Questions API. Partido y foto vienen de la Members API.
  5. Segunda pasada (`pass:2`) con `voxtral-small-transcribe-3` sobre el audio de cada turno cerrado.
- **Hecho cuando:** emite `turn` en vivo del tramo 380–560 s con nombres correctos.
- **Conectar al hub:** publicar cada turno al cerrarlo con `await HubClient(url).publish(turn)`, con todos los campos de la sección 3 (`type:"turn"` incluido). Una pasada posterior va con el mismo `id`; el bloque 2 decide si re-analiza, re-atribuye o retira.
- **Mistral:** Voxtral Mini Transcribe Realtime 3, Voxtral Small Transcribe 3 (diarización + *speaker references* + *context bias*).

### Bloque 2 · Análisis del texto → `claim`
- **Responsable:** **Alejandro P.** · **Rama:** `ws2-analysis` · **Carpeta:** `src/despatch/analysis/`
- **Qué hace:** cada `turn` → argumentos (`claim`) con tema, postura, cifras y la cita literal. **No contrasta**: eso lo hace el bloque 4.
- **Tareas:**
  1. **Extractor** (Le Chonk, o `mistral-small-latest` para ir más rápido) con *structured output* (Pydantic) del turno a una lista de claims. Ver `scripts/smoke_agent.py`, que ya funciona.
  2. **Filtrar el ruido**: condolencias, "Prime Minister.", cuestiones de orden… Turno sin argumentos, ningún claim.
  3. **Normalizar el tema** contra una lista viva de temas de la sesión, para no tener "Welfare" y "Benefits" como temas distintos.
  4. **Enlazar pregunta y respuesta** (`responds_to_turn`): a qué turno contesta cada intervención.
  5. Marcar `checkable` (hay cifra, hecho o votación verificable) para que el bloque 4 no gaste tiempo en opiniones.
  6. Latencia: publicar cada claim en cuanto sale, sin esperar al resto del turno.
- **Hecho cuando:** con `fixtures/turns_*.jsonl` de entrada, saca del tramo de welfare claims equivalentes a `fixtures/claims_example.jsonl`.
- **Correcciones:** cuando llega otra pasada de un turno, el bloque 2 republica sus claims con el orador corregido o los retira con `claim.retract`. `uv run python -m despatch.analysis.selftest` lo comprueba sin gastar API.
- **Mistral:** Le Chonk (`mistral-large-4`) / Small 4, **Agents SDK** (agente extractor con structured output), *(opcional)* Moderation para filtrar.

### Bloque 3 · Grafo de ideas → `graph.patch`
- **Responsable:** **Bernardo** · **Rama:** `ws3-graph` · **Carpeta:** `src/despatch/graph/`
- **Qué hace:** acumula los claims en un grafo de **tema → orador → argumento** y detecta las relaciones entre argumentos.
- **Tareas:**
  1. Estado del grafo en memoria (`networkx` o dicts) y emisión de `graph.patch` incrementales.
  2. Nodos de tema, orador (foto y partido) y argumento. El `check_status` se actualiza al llegar cada evento `check` del bloque 4.
  3. **Relaciones entre argumentos** (`responds_to`, `rebuts`, `supports`, `contradicts`) con un agente de Le Chonk que compara el claim nuevo con los del mismo tema.
  4. **Resumen por orador y tema** ("Badenoch sobre welfare: 3 argumentos, 1 engañoso") que se puede pedir al hub.
  5. *(Extra)* Agrupar argumentos casi idénticos con `mistral-embed` para que no se dupliquen nodos.
- **Hecho cuando:** con `fixtures/claims_example.jsonl` de entrada, genera un patch equivalente a `fixtures/graph_example.json`.
- **Mistral:** Le Chonk para las relaciones, `mistral-embed` para la deduplicación y **Workflows** para el estado de sesión duradero (es candidato a Workflow largo).

### Bloque 4 · Fact-check + hub + dashboard → `check` y pantalla
- **Responsable:** **Alex T.** · **Rama:** `ws4-dashboard` · **Carpetas:** `src/despatch/hub/`, `src/despatch/factcheck/` y `web/`
- **Qué hace:** recibe los `claim`, los **contrasta con fuentes** y lo **plasma todo en pantalla**. También monta el hub de eventos que usa todo el equipo.
- **Tareas, en este orden:**
  1. **Primero, el hub**, porque es lo que conecta los bloques en directo. FastAPI con `POST /events`, `GET /stream` (SSE) y `GET /state`, más `scripts/replay_fixture.py`, que publica un JSONL en el hub respetando `t_start` para simular el directo con los fixtures.
     - **Versión mínima hecha** (`src/despatch/hub/`, Starlette, sección 2) para desbloquear el directo. Se puede pasar a FastAPI o ampliar, siempre que los endpoints y el formato de SSE y `/state` sigan igual.
  2. **Fact-checker** (`src/despatch/factcheck/`): por cada claim con `checkable:true`, un agente con subagentes:
     - historial: `uk-parliament-mcp` con votaciones y Hansard anterior ("dijo X, votó Y");
     - datos: `web_search` contra ONS, OBR, IFS o gov.uk;
     - un editor con *guardrail*: sin fuente con URL no hay veredicto, se publica `unverified`.
     - Publicar primero `unverified` y después el veredicto con el mismo `claim_id`, porque el contraste tarda.
  3. **Dashboard** (`web/`):
     - izquierda: **transcripción en vivo** con foto, nombre y color de partido;
     - centro: el **grafo en vivo** (Cytoscape.js por CDN, sin paso de build) que aplica los `graph.patch`;
     - derecha: **tarjetas de argumentos** con su veredicto y sus fuentes, filtrables por tema u orador.
  4. Un **slider de delay** (Live / 30 s / 60 s): muestra cada evento cuando `now ≥ t_audio + delay`. Así da tiempo a que lleguen los `check`.
  5. *(Extra)* Reproductor del audio o vídeo sincronizado con `t_audio`.
- **Hecho cuando:** con `replay_fixture.py` y los fixtures se ve el intercambio de welfare construyéndose en directo, y al menos un claim aparece con veredicto y fuente real.
- **Mistral:** **Agents SDK** (orquestador + subagentes + guardrails), **MCP** (`uk-parliament-mcp`), web search, Le Chonk.
- **Stack:** FastAPI + HTML + Tailwind (CDN) + EventSource + Cytoscape.js.
- ⚠ Es el bloque más cargado. Si va justo, el fact-check pasa a quien vaya más adelantado (probablemente el bloque 2 o el 3).

### Ideas para después (*backlog*, cuando funcione lo de arriba)
- **Debrief al terminar** (Mistral **Workflows**): puntos fuertes y débiles, *briefing pack* (Accusation / Facts / Line to take) y lista de clips.
- **Simulacro de entrevista por voz** (Voice Agents SDK + Voxtral TTS 3): un periodista virtual pregunta por los puntos débiles del día.
- **Recorrido histórico** por diputado y tema (Libraries/RAG con Hansard).
- **Réplica sugerida** para "nuestro lado" (un PPS digital).
- **Vibe**: una skill `pmqs-debrief` y un `despatch-mcp` para consultar la sesión desde la terminal.
- **Schedule**: arranque automático los miércoles a las 12:00 e informe semanal para clientes.

---

## 5. Puesta en marcha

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

## 6. Stack de Mistral (para la presentación y el bonus)

| Pieza | Dónde |
|---|---|
| **Le Chonk** (`mistral-large-4`) | Bloques 2, 3 y 4 |
| **Voxtral Realtime 3 / Small Transcribe 3** | Bloque 1 |
| **Agents SDK** (subagentes, structured output, guardrails) | Bloque 2 (extractor) y bloque 4 (fact-checker) |
| **MCP** (`uk-parliament-mcp`) + web search | Bloque 4 (fact-check) |
| **Workflows** | Estado de la sesión y debrief (bloque 3 y backlog) |
| **Voxtral TTS 3 + Voice Agents** | Backlog: simulacro de entrevista |
| **Vibe** (skills, MCP, schedules) | Con lo que construimos, y backlog |

## 7. Cómo trabajamos con git (también para agentes de código)

**Una rama por bloque, una carpeta por bloque.** Como nadie toca la carpeta de otro, las fusiones no dan conflictos.

| Quién | Rama | Solo toca |
|---|---|---|
| Alonso | `ws1-transcription` | `src/despatch/transcription/` |
| Alejandro P. | `ws2-analysis` | `src/despatch/analysis/` |
| Bernardo | `ws3-graph` | `src/despatch/graph/` |
| Alex T. | `ws4-dashboard` | `src/despatch/hub/`, `src/despatch/factcheck/`, `web/`, `scripts/replay_fixture.py` |

Arranque (una vez):
```bash
git checkout main && git pull
```
```bash
git checkout -b ws1-transcription
```
```bash
git push -u origin ws1-transcription
```

Durante el día:
- **Commits pequeños y push a menudo** a tu rama, para que se vea el avance.
- **Traer lo de los demás:** `git pull origin main` en tu rama después de cada fusión a `main`.
- **Fusionar a `main`** cuando tu bloque funcione con los fixtures (el hub, cuanto antes), con un PR desde tu rama. Cada uno fusiona el suyo; si solo has tocado tu carpeta, no habrá conflictos.
- **Cosas compartidas** (este README, `pyproject.toml`, `uv.lock`, `fixtures/`): cambios pequeños directamente en `main` y avisando por el grupo. Si añades una dependencia con `uv add`, súbela a `main` enseguida para que los demás hagan `uv sync`.
- **Contratos (sección 3):** solo se cambian en `main` y avisando a quien los consume.

Reglas:
- Nada de claves ni audio en git: `.env` y `_local/` son locales.
- Ante la duda sobre un formato, manda la **sección 3** de este README.
- Si usas un agente de código (Vibe, Claude…), dale este README y dile cuál es tu bloque y tu carpeta.
