# Despatch — inteligencia en directo sobre los plenos para equipos políticos y consultoras

> Le Chonk London · sábado 21 nov 2026 · entrega con vídeo a las **18:00**
> Nombre provisional: **Despatch**, por la *Despatch Box* desde la que hablan en los Comunes.

## 1. El problema real (Reino Unido)

- **Quién lo sufre:**
  - El equipo de un diputado o ministro: SpAds, researchers, comunicación y el PPS.
  - Las consultoras de *public affairs*, que venden seguimiento y análisis a sus clientes.
- **Cómo se trabaja hoy:**
  - Las PMQs se preparan desde el jueves anterior con un *briefing pack* que tiene tres partes por tema: la acusación, los hechos (también los incómodos) y la *line to take*. Los SpAds añaden un apartado político con *attack lines* ([IfG](https://www.instituteforgovernment.org.uk/explainer/prime-ministers-questions-pmqs)).
  - Durante el pleno, el PPS pasa notas al ministro.
  - Al terminar, toca salir a los medios. Es justo el momento con menos tiempo y menos información.
- **Lo que pagan las consultoras y los organismos públicos:**
  - Dods: un contrato público de [£41.400/año](https://www.find-tender.service.gov.uk/Notice/008829-2026).
  - DeHavilland: unos [£8.000/año](https://about.policymogul.com/comparison/policymogul-vs-dehavilland/).
  - PolicyMogul: desde £395/mes.
  - Todos ofrecen sobre todo **texto a posteriori**: alertas y búsqueda en Hansard, que se publica horas después.
- **Lo que no existe:** análisis **en directo y a partir de la voz** que diga, para cada intervención:
  - qué se ha dicho;
  - si encaja con lo que esa persona ha dicho y votado antes;
  - qué ha funcionado y qué no;
  - y cómo prepararse para la siguiente entrevista.
- **Precedente:** *Parliament Wow!* ganó el Mistral London Hackathon de 2024 con la promesa de "realtime monitoring", pero nunca lo llegó a hacer ([HN](https://news.ycombinator.com/item?id=41780690)). Lo contamos nosotros en el pitch: *"en 2024 no se podía; con Voxtral 3 sí"*.

## 2. Qué construimos (alcance de hoy)

Tres momentos, cada uno con su pantalla:

1. **EN DIRECTO — "War room".** Suena el pleno y en la pantalla aparece:
   - la transcripción con **el nombre de cada orador**, gracias a la diarización de Voxtral con *speaker references*;
   - tarjetas de **afirmación**: tema, postura, cifra y si es ataque o defensa;
   - **contraste con el historial**: "dijo X, pero votó Y el 12/03/2025", con fuente;
   - **notas de PPS digital**: réplica sugerida para nuestro lado, siempre con fuente;
   - un **marcador** por intercambio: ¿respondió?, ¿esquivó?, ¿el ataque funcionó?
2. **DESPUÉS — Debrief automático.** Al terminar la sesión, un **Workflow** genera:
   - un informe de puntos fuertes y débiles, temas y momentos clave (los *clips* virales);
   - un **recorrido histórico** de lo que cada persona ha dicho y votado sobre cada tema;
   - un resumen en formato *briefing pack*: acusación, hechos y línea a seguir.
3. **PREPARACIÓN — Simulacro de entrevista por voz.** "Prepárame para el Today programme":
   - un agente de voz hace de periodista y pregunta por **los puntos débiles de hoy**;
   - el político (en la demo, uno de nosotros) contesta en voz alta;
   - al final recibe feedback.

> Línea ética, porque el jurado preguntará por seguridad: el sistema solo genera contrastes y *attack lines* **respaldados por registro público citado** (Hansard, votaciones, fuentes oficiales). No hay contenido sin fuente ni clonado de voces reales. Es *opposition research* basado en hechos, no desinformación.

## 3. Componentes de Mistral (cuantos más, mejor) y dónde va cada uno

| Componente | Uso en Despatch | Premio al que suma |
|---|---|---|
| **Voxtral Mini Transcribe Realtime 3** (`voxtral-mini-transcribe-realtime-3`, WebSocket, `diarize: true`, `speaker_references`) | Transcripción en directo con nombre del orador (clips de 3-15 s de Burnham, Badenoch, Davey y el Speaker) | Voxtral |
| **Voxtral Mini/Small Transcribe 3** (offline, `diarize=True`, timestamps por segmento) | Retranscripción de calidad al acabar la sesión y extracción automática de los clips de referencia | Voxtral |
| **Voice Agents SDK** (`mistralai[voice-agents]`, LiveKit) + **Voxtral TTS 3** | El periodista del simulacro de entrevista, con herramientas (consulta el debrief y el MCP del Parlamento) | Voxtral |
| **Mistral Large 4 / "Le Chonk"** (`mistral-large-4`) | El cerebro de los agentes de análisis | Track 01 |
| **Managed Agents SDK** (`from mistralai import agents`) | Agente orquestador con **subagentes**: Extractor de afirmaciones, Historial/contraste, Retórica/marcador, PPS (réplicas) y Editor. **Structured output** con Pydantic. **Guardrails**: no se publica nada sin fuente | Bonus Agents |
| **MCP**: [`uk-parliament-mcp`](https://github.com/ChrisBrooksbank/uk-parliament-data-mcp) (233 herramientas: diputados, votaciones, Hansard, proyectos de ley) | El subagente de historial consulta votaciones e intervenciones anteriores | Track 01 (MCP) |
| **Mistral Workflows** (Temporal gestionado) | (a) un workflow por intervención, como en Veristral pero en el producto oficial; (b) el **workflow de debrief** al cerrar la sesión; (c) una **schedule** cada día de sesión tras las PMQs (`cron` 12:45 los miércoles) que manda el debrief a los clientes | Bonus Workflows |
| **Libraries (RAG)** | Biblioteca por diputado con sus intervenciones y manifiestos para el recorrido histórico | Track 01 |
| **Web search** (herramienta integrada) | Contraste de cifras con ONS, gov.uk o IFS | Track 01 |
| **Mistral Moderation 2 / guardrails** | Filtro antes de mostrar *attack lines* | Seguridad (pregunta del jurado) |
| **Mistral Vibe CLI** | (1) Con él construimos. (2) Una **skill de Vibe** `pmqs-debrief` y **nuestro propio MCP** (`despatch-mcp`: `get_session`, `get_claims`, `get_scorecard`) para que un consultor haga preguntas a la sesión desde Vibe. (3) Una tarea programada | Track 01 ("agents, skills, MCPs, scheduled tasks") |
| *(opcional)* OCR 4.1, `mistral-embed` | Cargar PDFs de manifiestos en la Library; agrupar temas para el mapa | Extra |

## 4. Arquitectura

```
Audio (PMQs 18-nov-2026, reproducido como si fuera en directo)
   │  PCM 16 kHz
   ▼
Voxtral Realtime 3 (WS, diarize + speaker_references) ──► frases con nombre + timestamp
   │
   ▼  1 Workflow por intervención (Mistral Workflows)
Agente orquestador (Le Chonk, Agents SDK)
   ├─ Subagente Extractor ── structured output: {tema, postura, cifras, ataque/defensa}
   ├─ Subagente Historial ── uk-parliament-mcp + Library + web_search → contrastes con fuente
   ├─ Subagente Retórica ── ¿respondió la pregunta? ¿esquivó? marcador
   ├─ Subagente PPS ─────── réplica sugerida para "nuestro" lado
   └─ Editor + guardrails ─ solo pasa lo que tiene fuente
   │
   ▼  SSE/WebSocket
Dashboard "War room" (web)

Fin de sesión ─► Workflow Debrief (Voxtral offline + agentes) ─► informe + recorrido histórico
Simulacro ─────► Voice Agent (Voxtral 3 + TTS) con herramientas sobre el debrief
Consultor ─────► Vibe CLI + skill `pmqs-debrief` + `despatch-mcp`
```

## 5. Material para la demo (ya comprobado)

- **PMQs del miércoles 18/11/2026**: Andy Burnham (PM) contra Kemi Badenoch, con Ed Davey y Tim Farron. 71 intervenciones y unas 7.200 palabras en [Hansard](https://hansard.parliament.uk/Commons/2026-11-18) (debate `A8A9B825-68F6-494E-AD08-4723820DA876`).
  - El texto de Hansard nos sirve de **referencia para medir** nuestra transcripción en directo. Es una buena métrica para enseñar.
- Ese mismo día hubo un **Opposition Day sobre UK-EU Relations y Rosebank Oilfield, con votaciones**. Sirve para "dijo X y votó Y".
- **Audio:** vídeo de parliamentlive.tv para uso personal o demo (un producto real necesitaría licencia PRU). Recorte de 3-4 minutos: el intercambio Burnham-Badenoch.
- **Hoy es sábado y no hay sesión.** El "directo" de la demo es reproducir la grabación por el pipeline en tiempo real, igual que hizo Veristral.

## 6. Guion de la demo (5 min)

1. **0:00 Problema (40 s):** "Miércoles a las 12:00, PMQs. A las 12:35 tu jefe está delante de la BBC. Las consultoras pagan hasta £41k al año por texto que llega horas tarde."
2. **0:40 En directo (2 min):** suena el clip.
   - Aparecen los nombres, las tarjetas de afirmación y un **contraste con su voto**.
   - Llega una **nota del PPS digital**.
   - El marcador se mueve.
3. **2:40 Debrief (50 s):** clic en "End session".
   - Se enseña la **línea de tiempo del Workflow en Mistral Studio**.
   - Sale el informe: puntos fuertes, débiles y recorrido histórico.
4. **3:30 Simulacro de voz (1 min):** "Prep me for the Today programme".
   - El periodista virtual ataca el punto débil de hoy y un compañero responde en directo.
   - Feedback final.
5. **4:30 Arquitectura (30 s):** diapositiva con todas las piezas de Mistral y dónde va cada una. Esto sirve para el bonus.

## 7. Plan de trabajo (11:00 → 18:00)

| Hora | Hito |
|---|---|
| 11:00–11:45 | Setup: API key, entorno `uv`, descarga y recorte del audio, clips de referencia por orador, comprobar que Realtime 3 transcribe con nombres |
| 11:45–14:00 | En paralelo: pipeline de audio a eventos · agentes y subagentes con structured output · dashboard · MCP del Parlamento conectado |
| 14:00–15:30 | Workflows (por intervención y debrief) · simulacro de voz · skill de Vibe y `despatch-mcp` |
| 15:30–16:30 | Integración de punta a punta con el clip real. **Congelar funcionalidades a las 16:30** |
| 16:30–17:30 | Grabar el vídeo demo, con plan B grabado por si falla el directo |
| 17:30–18:00 | Entrega, README y diapositiva de arquitectura |

### Reparto (equipo de 3 a 5)

- **A · Audio:** ingesta, Voxtral Realtime con diarización y referencias, y emisión de eventos JSON.
- **B · Agentes:** orquestador y subagentes (Le Chonk), prompts, structured output, guardrails y MCP del Parlamento.
- **C · Front:** dashboard "War room" y pantalla de debrief.
- **D · Voz + pitch:** simulacro con el Voice Agents SDK, guion, vídeo y diapositivas.
- **E · Workflows + Vibe:** workflows por intervención y debrief, schedule, skill de Vibe y `despatch-mcp`.
  - Con 3 personas: A+E, B y C+D.

## 8. Riesgos y plan B

| Riesgo | Plan B |
|---|---|
| Realtime 3 no puede diarizar y detectar fin de turno a la vez | Usar diarización y trocear por silencio o por cambio de `speaker_id` |
| La diarización en directo falla | Precalcular la diarización offline del clip y "reproducirla" sincronizada |
| Workflows o Agents SDK en *public preview* dan problemas | Mantener la misma lógica en `asyncio` local y enseñar Workflows solo en el debrief |
| Latencia de Le Chonk | Usar `mistral-small` en el extractor y dejar Le Chonk para el historial y el editor |
| Wi-Fi del recinto | Tener el vídeo de la demo grabado antes de las 17:30 |

## 9. Siguientes pasos inmediatos

1. Crear la API key en console.mistral.ai, canjear `LECHONK-LONDON-NOV-26-CRED` y guardar la clave en `.env` con `MISTRAL_API_KEY=...` (ya está en `.gitignore`).
2. `uv init` con `mistralai[voice-agents]`, `mistralai-agents`, `mistralai-workflows[mistralai]` y `uk-parliament-mcp`, y PortAudio y ffmpeg para el audio.
3. Smoke tests: Le Chonk, transcripción offline con diarización del clip, Realtime 3 por WebSocket y TTS 3.
