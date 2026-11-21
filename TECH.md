# Despatch — diseño técnico

Complementa a [PLAN.md](PLAN.md). Aquí está **cómo** se construye; los agentes se añaden encima en la fase 3.

## 1. Caso de uso concreto (Reino Unido)

**Cliente 1: la oficina de un partido o líder** (por ejemplo, el equipo del Leader of the Opposition o del líder Lib Dem).
**Cliente 2: una consultora de *public affairs***, que revende el análisis a empresas y ONG.

| Momento | Qué necesitan | Qué les da Despatch |
|---|---|---|
| **Miércoles 12:00–12:45, PMQs en directo** | Saber qué está pasando, si su líder está ganando el intercambio y qué ha dicho el otro lado que se pueda rebatir | **War room**: transcripción con nombre, foto y partido; tarjetas por afirmación; contraste con votaciones y Hansard; réplica sugerida para "nuestro lado"; marcador por intercambio; marcas de **momentos clipables** para redes |
| **12:45–13:30, ronda de medios y lobby** | *Lines to take*, qué preguntarán los periodistas, qué clips usar | **Debrief automático**: puntos fuertes y débiles, briefing en formato *Accusation / Facts / Line to take*, lista de clips con timestamp y **simulacro de entrevista por voz** |
| **Semana a semana** | Recorrido de lo que cada diputado dice y vota por tema | **Tracker por tema y diputado**, contradicciones dicho/votado, informe semanal para clientes de la consultora (schedule automático) |

Modo de uso: el cliente elige **"nuestro lado"** (partido) y los **temas que sigue** (welfare, NHS, UE…). Todo el análisis se orienta a ese lado.

## 2. Lo que hemos medido hoy con audio real (PMQs 18/11/2026)

| Prueba | Resultado |
|---|---|
| Offline `voxtral-small-transcribe-3` + diarize, 51 min | **93 s** de proceso, 8.031 palabras y 10 oradores (el máximo del modelo) |
| Identificación sin referencias | PM: el 97 % de su tiempo en un mismo `speaker_id`. Badenoch: el 72 %. **Los diputados de bancada se mezclan**, porque hablan unos 30 y el límite es 10 |
| `speaker_2` = **Mr Speaker** | Anuncia a cada diputado antes de que hable: "Tim Farron.", "Sir Ed Davey, leader of the Liberal Democrats." |
| Realtime 3 con referencias (Burnham, Badenoch, Speaker, Davey) en un tramo de 3 min, **delay 480 ms** | Texto **98,8 %** igual al offline. Atribución de orador **100 %** |
| Igual con **delay 2400 ms** | Texto 97,9 %. La diarización es consistente, pero **no casó a Badenoch con su referencia** (salió como `speaker_5`) |
| Latencia percibida | Palabras con nombre unos 1-2 s después de pronunciarlas |
| TTS 3 | Unos 1,4 s por frase |
| Le Chonk con structured output | Unos 10 s por llamada (extracción) |

**Conclusión sobre el "delay para ganar accuracy":** subir el delay del ASR **no mejora** el texto, que ya es casi perfecto, y además empeoró la asignación de nombres. El delay útil es otro: un **buffer de emisión** (como los 30 s de Veristral) que dé tiempo a (1) una segunda pasada con el modelo Small sobre cada turno cerrado, (2) resolver el nombre con el anuncio del Speaker y el orden del día, y (3) que los agentes terminen el fact-check **antes** de enseñar la tarjeta.

## 3. Modos de emisión (el parámetro de delay)

| Modo | Buffer | Qué se ve | Para quién |
|---|---|---|---|
| **Live** | 0 s | Texto en vivo (realtime) y tarjetas cuando llegan, unos 10-20 s | War room interno |
| **Verified** *(por defecto en la demo)* | **30–60 s** configurable | Cada turno se muestra ya corregido (segunda pasada), con nombre confirmado y tarjetas con fuente, sincronizado con el vídeo retrasado | Consultoras y clientes |
| **Hansard-verified** | Horas | Cuando se publica Hansard, el workflow reconcilia el texto y pone la marca "✓ Hansard" | Informe final |

Implementación: cada evento lleva `t_audio` (segundo del audio). El front lo muestra cuando `now ≥ t_audio + buffer`, igual que el `workflow.sleep` de Veristral.

## 4. Arquitectura

```
                ┌───────────────────────── fuentes ──────────────────────────┐
                │ parliamentlive HLS (en directo, ffmpeg) · fichero (replay 1x) · micro │
                └──────────────┬─────────────────────────────────────────────┘
                               │ PCM s16le 16 kHz, troceado en bloques de 100 ms
                               ▼
┌──────────────────────── capa de voz (ingest/) ───────────────────────────┐
│ Pase 1 · Voxtral Realtime 3                                              │
│   diarize + speaker_references (PM, LOTO, Speaker, líder LD; hasta 8)    │
│   context_bias = apellidos de todos los diputados (Members API) + temas  │
│ TurnBuilder: agrupa SegmentDeltas por speaker → Turn (cerrado al cambiar)│
│ NameResolver: 1) referencia 2) anuncio del Speaker ("Tim Farron.")       │
│               3) orden del día de PMQs (Oral Questions API) 4) "Unknown" │
│ Pase 2 · voxtral-small-transcribe-3 sobre el audio del turno (+refs)     │
│   → texto corregido + timestamps → reemplaza al pase 1                   │
└──────────────┬──────────────────────────────────────────────────────────┘
               │ Turn{id, speaker, party, t_start, t_end, text, pass}
               ▼
┌──────────── núcleo (core/) ─────────────┐      ┌──── análisis (fase 3) ─────┐
│ SQLite: sessions, turns, exchanges,      │─────►│ Workflow por turno         │
│         claims, cards, members           │◄─────│  (Mistral Workflows)       │
│ Exchange = pregunta → respuesta          │      │ Agente orquestador         │
│ Bus asyncio → SSE /events                │      │  + subagentes (ver §6)     │
└──────────────┬──────────────────────────┘      └────────────────────────────┘
               ▼
┌──────── interfaces ────────┐   ┌──────── después de la sesión ──────────────┐
│ Web: War room · Debrief     │   │ Workflow debrief: pase offline completo,   │
│ Vibe: skill + despatch-mcp  │   │ briefing pack, clips, tracker por diputado │
│ Voz: simulacro (Voice SDK)  │   │ Schedule: espera a Hansard → "✓ verified"  │
└────────────────────────────┘   └────────────────────────────────────────────┘
```

### Datos públicos que usamos (todos comprobados hoy)
- **Members API**: nombre, partido, circunscripción y **foto** (`/api/Members/{id}/Thumbnail`). Badenoch es el id 4597.
- **Oral Questions API**: el **orden del día de PMQs** (Q1 Tim Farron, Charlie Dewhirst, Terry Jermy…), que se publica antes de la sesión.
- **Hansard API**: el texto oficial de cada debate y los días con sesión. Sirve de verdad de referencia y de historial.
- **Commons Votes API**: votaciones para el "dijo X, votó Y".
- **`uk-parliament-mcp`**: 233 herramientas sobre todo lo anterior, listas para conectar a los agentes.

## 5. Contratos de datos

```jsonc
// Turn: lo emite la capa de voz
{"id": "t_0042", "session": "2026-11-18-pmqs", "speaker": "Kemi Badenoch", "member_id": 4597,
 "party": "Conservative", "name_source": "reference|speaker_call|order_paper|unknown",
 "t_start": 400.9, "t_end": 407.1, "text": "Mr Speaker, will the Prime Minister cut welfare in this Parliament?",
 "pass": 1|2, "hansard_verified": false}

// Exchange: lo construye el núcleo (pregunta seguida de respuesta)
{"id": "x_07", "question_turn": "t_0042", "answer_turns": ["t_0044"], "topic": "welfare"}

// Card: la emiten los agentes en la fase 3
{"id": "c_19", "turn": "t_0042", "kind": "claim|contrast|rebuttal|clip|score",
 "side": "ours|theirs|neutral", "title": "...", "body": "...",
 "sources": [{"label": "Commons Votes 2025-03-12", "url": "https://..."}], "t_audio": 405.0}
```

## 6. Agentes (fase 3, encima del núcleo)

| Agente | Modelo | Entrada → salida | Herramientas Mistral |
|---|---|---|---|
| Extractor | `mistral-small-latest` (rápido) | Turn → afirmaciones `{tema, postura, cifras, ataque/defensa}` | Structured output |
| Router | small | Afirmación → qué especialistas lanzar | Structured output |
| Historial | `mistral-large-4` | Afirmación → contrastes con votaciones y Hansard | **uk-parliament-mcp**, **Library** por diputado |
| Datos | large-4 | Cifra → verificación | **web_search** (ONS, IFS, gov.uk) |
| Retórica | small | Exchange → ¿respondió?, ¿esquivó?, marcador | — |
| PPS | large-4 | Exchange + nuestro lado → réplica sugerida | — |
| Editor | large-4 | Borradores → tarjeta final | **Guardrails**: sin fuente no hay tarjeta. **Moderation** |
| Debrief | large-4 | Sesión completa → briefing pack | **Workflows** (hijo de la sesión) |
| Periodista (voz) | Voice Agents + TTS 3 | Debrief → entrevista de práctica | **Voice Agents SDK**, herramientas `get_debrief` |

Orquestación: con el **Agents SDK**, un orquestador y `agents.Subagent(...)`. Cada turno es un **Workflow** (reintentos, línea de tiempo visible en Studio). La sesión es un Workflow largo que recibe turnos por señal.

Para probar cada agente por separado: `agents chat <nombre>` en la terminal, o el playground de Studio. **No hace falta otro chat** para desplegarlos ni probarlos.

## 7. Estructura del repo

```
despatch/
  ingest/   sources.py (hls|file|mic) · realtime.py · turns.py · names.py · second_pass.py
  core/     db.py (sqlite) · bus.py (asyncio→SSE) · models.py (pydantic: Turn, Exchange, Card)
  data/     parliament.py (Members, Oral Questions, Hansard, Votes)
  agents/   (fase 3) extractor.py · history.py · rhetoric.py · pps.py · editor.py
  workflows/(fase 3) turn_wf.py · session_wf.py · debrief_wf.py · schedules.py
  voice/    rehearsal.py
  mcp/      despatch_mcp.py (FastMCP: get_session, get_turns, get_cards)
  web/      app.py (FastAPI + SSE) · static/ (war room, debrief)
scripts/    smoke_*.py · offline_transcribe.py · realtime_delay_bench.py
_local/     audio, refs, JSON (no va a git)
```

**Stack:** Python 3.12 + uv · FastAPI + SSE · SQLite · front en HTML + Tailwind (CDN) + EventSource (sin build) · `mistralai` 3.8 · `mistralai-agents` 1.1 · `mistralai-workflows` 3.20 · `uk-parliament-mcp`.

## 8. Orden de construcción

| Fase | Entregable | Hecho cuando… |
|---|---|---|
| **F1 · Núcleo de voz** *(sin agentes)* | Replay del tramo → Realtime 3 → turnos con nombre → SSE → War room con transcripción, foto y partido | Se ve el intercambio Badenoch-Burnham en vivo con nombres |
| **F2 · Precisión** | NameResolver (anuncio del Speaker y orden del día) + pase 2 + buffer configurable (Live/Verified) | Los diputados de bancada salen con su nombre y el slider de delay funciona |
| **F3 · Agentes** | Extractor → Router → especialistas → Editor, con tarjetas en la UI | Aparecen tarjetas con fuente durante el clip |
| **F4 · Workflows** | Workflow por turno + sesión + debrief + schedule | Se ve la línea de tiempo en Studio y sale el debrief al pulsar "End session" |
| **F5 · Voz + Vibe** | Simulacro de entrevista · `despatch-mcp` · skill de Vibe | Demo completa |

## 9. Material de la demo

- Audio: `_local/audio/pmqs_2026-11-18.m4a` (51 min). PMQs empieza en el **segundo 141**.
- Tramo estrella, **380–560 s**: Badenoch pregunta *"will the Prime Minister cut welfare in this Parliament?"*, Burnham responde con el informe Milburn y Badenoch remata con *"isn't this more proof that the Labour Party is just the welfare party?"*.
- Gancho: el PM dice *"according to ChatGPT, I shall have further such meetings"* (167 s).
- Referencias de voz: `_local/audio/refs/{Andy Burnham, Kemi Badenoch, Mr Speaker, Ed Davey}.wav`.
- Verdad de referencia: `_local/hansard_pmqs.json` y `_local/pmqs_offline.json`.
