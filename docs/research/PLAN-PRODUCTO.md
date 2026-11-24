# Marx v2: plan de producto (funcionalidades, interfaz y robustez)

*24/11/2026 · rama `product/v2-research`.*

Une tres fuentes:
- la auditoría del código actual;
- [competitors.md](competitors.md): desmontaje de 18 competidores y análogos, con una matriz de unas 95 funciones;
- [open-source.md](open-source.md): código, datos, modelos e investigación reutilizables, con su licencia comprobada.

Precios y cuentas quedan fuera de este documento a propósito.

**Leyenda**
- **Prioridad:** **P0** = sin esto no es un producto; **P1** = nos pone por delante de todos; **P2** = después.
- **Esfuerzo** (para una persona): **S** ≤ 3 días; **M** ≤ 3 semanas; **L** > 3 semanas.
- **Origen:** de dónde copiamos la idea o el código.

---

## 1. La tesis en cinco líneas

1. **La transcripción en directo ya no diferencia a nadie.** Polyfact, PolicyMogul, PoliMonitor, Emily, Parvel, Billflo y ahora Dods dan texto a segundos del directo, con nombres, alertas, salto al vídeo y chat.
2. **Nadie verifica lo que se dice en el Parlamento ni mide si se responde a la pregunta.** Los parlamentarios se quedan en "qué se dijo". Los fact-checkers (Factiverse, Full Fact AI, Defacto) no entienden el Parlamento: no conocen el orden del día, las votaciones ni a los diputados.
3. **Nuestro producto es la capa de análisis:**
   - si se respondió o se esquivó;
   - si las afirmaciones son ciertas, con fuente oficial y cita literal;
   - los compromisos;
   - si contradice lo que dijo o votó antes;
   - las interrupciones.
   Todo en directo y con memoria entre sesiones.
4. **Antes hay que igualar lo básico que todos tienen:** alertas, búsqueda, chat con fuentes, clips, MCP y el cambio al texto oficial de Hansard.
5. **La confianza es una función más:** abstenerse cuando no sabemos quién habla, publicar nuestra precisión frente a Hansard, registrar las correcciones y aplicar las mismas reglas a todos los partidos.

## 2. Qué copiamos tal cual y qué solo como idea

| Se puede usar el código o los datos (licencia permisiva) | Solo la idea (código cerrado, AGPL o licencia no comercial) |
|---|---|
| Full Fact **PASTEL** (Apache-2.0), para decidir qué afirmaciones merecen contrastarse | Todo lo de Polyfact, Parvel, PolicyMogul, Factiverse, Full Fact AI, 29N Responde, El Debate y electosfera |
| **inspect-ai** (MIT), para las evaluaciones; ya soporta Mistral | parlparse, OpenParliament.ca, HowTheyVote y Political Watch (AGPL) |
| **DBOS Transact** (MIT), para flujos de trabajo duraderos sobre Postgres | Datos de CLARITY/QEvasion (CC BY-NC-ND): solo para evaluar internamente |
| **WeSpeaker ResNet34** (CC BY 4.0) y **SpeechBrain ECAPA** (Apache-2.0), para la huella de voz | Los modelos de InsightFace, Sortformer v1 y el MMS aligner (no comerciales) |
| **YuNet y SFace** (OpenCV Zoo) y **Light-ASD**, para caras (MIT/Apache) | QuanTemp, FIRE y TARGER (sin fichero de licencia) |
| **hls.js** (Apache), **Hyperaudio Lite** (MIT), **wavesurfer.js** (BSD), **React Aria** (Apache), **TanStack Virtual**, **Observable Plot**, **Cytoscape.js** | |
| **SaT/wtpsplit** (MIT), para cortar frases en texto sin puntuación | |
| **i.AI `parliament-mcp`** (MIT), como referencia para nuestro MCP | |
| **Datos** con licencia Open Parliament o CC BY: Hansard, Members, Votes, Written Questions, Bills, Oral Questions/EDMs, Committees, ParlaMint, open data del Congreso, Senado y Parlamento Europeo | |

## 3. Bloqueos legales que afectan al diseño

No son de precio, pero condicionan cómo construimos varias funciones.

1. **El vídeo de parliamentlive.tv no está bajo la Open Parliament Licence.** Sus condiciones prohíben el uso comercial y "añadir" contenido al vídeo. Para clips renderizados y para servir el vídeo a clientes hace falta una **licencia de la Parliamentary Recording Unit** (pru@parliament.uk).
   - Mientras tanto, los clips se comparten con el **enlace oficial `?in=&out=`**, que es seguro.
   - El texto (Hansard y las APIs) sí se puede usar comercialmente citando la fuente.
2. **La huella de voz y de cara son datos biométricos** de categoría especial (RGPD del Reino Unido y de la UE). Antes de crear la biblioteca de voces de los diputados hace falta una evaluación de impacto (DPIA). En el modo micrófono, consentimiento explícito.
3. **Los retratos de `web/portraits/`** pueden no tener una licencia válida para uso comercial: hay que revisarlo.
4. **El Parlamento Europeo** permite reutilizar el vídeo comercialmente citando la fuente. **El Congreso** permite reutilizar sus datos con condiciones: citar, no alterar y poner la fecha.

---

## 4. Lista maestra de funcionalidades

### A. Cimientos robustos: que nunca se caiga ni se contradiga (P0)

Hoy hay cinco problemas de fondo:
- el navegador es el dueño del audio, y un segundo visor abre una segunda transcripción;
- los IDs se reinician al reconectar;
- las correcciones se pierden por el camino;
- el estado vive en memoria y en ficheros JSONL;
- no hay evaluaciones.

| # | Funcionalidad | Cómo | Origen | Esfuerzo |
|---|---|---|---|---|
| A1 | **Captura del audio en el servidor**: un proceso supervisado por sesión, y los navegadores solo leen | Token anónimo de la API de Red Bee → HLS sin cifrar (pista de solo audio) → `ffmpeg` → PCM a 16 kHz → Voxtral. **Probado hoy en directo** | open-source §0.1 y §3.2 | S–M |
| A2 | **Reloj real**: cada muestra de audio se convierte en hora UTC mediante `EXT-X-PROGRAM-DATE-TIME` | La hora queda fijada al reloj de la retransmisión, no al de la conexión | open-source §7.1 | S |
| A3 | **IDs naturales y versionados**: `turn_key = sesión:inicio_utc_ms`, `claim_key = turn_key:n`, más `rev` y `supersedes` | Reconectar o reiniciar no duplica nada. `turn.update` y `claim.retract` se aplican igual en todas partes | open-source §7.1 | S |
| A4 | **Registro de eventos en Postgres**: tabla `events` de solo añadir, con clave de idempotencia y snapshots; `LISTEN/NOTIFY` para el SSE con `Last-Event-ID` | Sustituye al hub en memoria y a los JSONL, manteniendo el contrato de la API | open-source §7.3 | M |
| A5 | **Flujos de trabajo duraderos** (DBOS): afirmación → contraste → revisión; lector; mapa de temas | Reintentos, colas y reanudación tras una caída sin perder afirmaciones | open-source §7.2 | S–M |
| A6 | **Recuperar huecos**: tras una caída, se piden a HLS los minutos perdidos (`?start=&end=`) y se reprocesan | Ningún hueco en la transcripción | open-source §0.2 | S |
| A7 | **Telemetría de salud por sesión**: posición del cursor, latido, ventanas perdidas, reintentos y motivo de cierre | Vista de operaciones interna | Polyfact (competitors §4b) | S |
| A8 | **Varias fuentes de vídeo** ordenadas por prioridad, con cambio automático si una falla; la caída de la conexión no se trata como fin de la emisión | — | Polyfact y Parvel (§4b) | S–M |
| A9 | **Tiempo real que se degrada a sondeo**, con vigilancia, en el panel | Si se cae el SSE, el panel no se congela | Polyfact (§4b) | S |
| A10 | **Banco de evaluación** (inspect-ai) con verdad de referencia sacada de Hansard y del Congreso. Mide: palabras atribuidas a la persona correcta, tasa de abstención, recall de afirmaciones, precisión de veredictos, latencia de cada etapa y coste por hora | En CI con fixtures y cada noche con sesiones reales | open-source §7.5 | M |
| A11 | **Observabilidad**: OpenTelemetry → Langfuse o Mistral Studio, con trazas por turno y por afirmación | — | open-source | S |
| A12 | **Página pública de estado y precisión**: disponibilidad, latencia mediana, tasa de error de palabras (WER) frente a Hansard y acierto de oradores por cámara, más el registro de cambios | Señal de confianza que nadie más publica a diario | Polyfact, Parvel y Emily (U17) | S |

### B. Quién habla: de 6/10 a más del 95 % (P0)

| # | Funcionalidad | Cómo | Origen | Esfuerzo |
|---|---|---|---|---|
| B1 | **Fusión de señales con abstención**: puntuar solo entre los 10–30 diputados plausibles en ese momento, suavizar en el tiempo (HMM/Viterbi) y abstenerse si hay duda | Señales: registro oficial de oradores, la lista de quién pregunta (`GetShareVideo.stacks`), turno del Speaker, el "I call…", y la voz | open-source §6.2 | M |
| B2 | **Biblioteca de voces de los 650 diputados, creada automáticamente** | Las intervenciones de Hansard (`MemberId` + `Timecode`) sitúan cada voz en el vídeo; se embebe con WeSpeaker y ECAPA y se guarda en pgvector. Requiere la DPIA (§3) | open-source §6.2 | M |
| B3 | **Tres estados de orador**: *Confirmado*, *Probable (72 %)* con el motivo, y *Sin confirmar* con "Sugerir nombre". Lo no confirmado nunca se atribuye en briefings ni alertas | — | Polyfact/POLITICO, Emily y 29N (U6) | S |
| B4 | **Corrección retroactiva con Hansard**: cuando sale Hansard, se realinea y se emiten `turn.update`; el briefing se regenera | — | open-source §6.2 | M |
| B5 | **Corrección de nombres propios** de diputados y cargos contra la Members API dentro del texto | — | Parvel tech (§4b) | S |
| B6 | **Cara como confirmación** (YuNet + SFace + Light-ASD), ya que la cámara del Commons enfoca a quien tiene la palabra. No hay rótulos con el nombre en pantalla, así que el OCR no sirve aquí | Requiere licencia y DPIA | open-source §6.1 | L (P2) |
| B7 | **Cargo en cada intervención**: "Minister for X", "Shadow…", o la organización del testigo en comisiones | — | competitors B | S |

### C. Transcripción y registro (P0–P1)

| # | Funcionalidad | Origen | Esfuerzo |
|---|---|---|---|
| C1 | **Aviso "Transcripción automática, no es el registro oficial"**. Cuando llega Hansard, cambia a "Texto oficial de Hansard · N diferencias", con un botón para ver las diferencias | Emily, PolicyMogul (U5) | M |
| C2 | **Cuatro estados por frase**: provisional (gris), final, oficial (✓ Hansard) y corregida (las diferencias al pasar el ratón) | Polyfact (U3) | S |
| C3 | **Hacer clic en cualquier frase lleva a ese segundo del vídeo**, con transcripción sincronizada (Hyperaudio Lite) | Polyfact, Otter | S |
| C4 | **Acciones al seleccionar texto**: Copiar cita (formato Hansard: "HC Deb 24 Nov 2026, Nombre (Partido), 13:14, provisional"), Crear clip, Contrastar esto, Preguntar sobre esto | Polyfact, Parvel (U3, U19) | S |
| C5 | **Contrastar con los subtítulos en directo de la emisión** (WebVTT) para medir la tasa de error y lanzar alertas de palabra clave de respaldo | open-source §0.1 | S |
| C6 | **Frases bien cortadas** con SaT/wtpsplit antes de extraer las afirmaciones | open-source #18 | S |

### D. Análisis: nuestro diferencial (P1, el núcleo del producto)

| # | Funcionalidad | Cómo | Origen | Esfuerzo |
|---|---|---|---|---|
| D1 | **Evasivas con la clasificación de CLARITY**: 3 niveles (respuesta clara, ambivalente, no respuesta) y 9 tipos de evasión | Insignia de tres estados en cada par pregunta–respuesta. Si no se respondió, panel con la pregunta a la izquierda y la respuesta a la derecha y las palabras clave resaltadas | SemEval-2026 T6, 29N Responde (U8) | S–M |
| D2 | **Marcador por orador**: tiempo de palabra y %, turnos, turno más largo, interrupciones hechas y recibidas, preguntas respondidas, afirmaciones contrastadas (✓ ✗ ~), compromisos y ataques. Modos "este capítulo" y "toda la sesión" | — | electosfera, 29N, Gong (U9) | M |
| D3 | **Franja de ritmo bajo el vídeo**: un carril de oradores, otro de temas y otro de marcas (veredictos, ◇ evasivas, ⚑ compromisos, ✕ interrupciones) | Clic para ir a ese momento | electosfera, Gong (U10) | M |
| D4 | **Interrupciones, abucheos y "Order!" convertidos en datos**, más una matriz de quién interrumpe a quién | — | Hueco del mercado #11 | S–M |
| D5 | **Registro de compromisos ministeriales**: "I will write to…", "we will publish by spring"… Se siguen hasta que se cumplen (declaraciones escritas, GOV.UK), con estado "vencido" | — | Hueco #5 | M |
| D6 | **Coherencia con su propio historial**: al hablar alguien, se muestra lo que dijo antes sobre el tema (Hansard y sesiones de Marx), cómo votó y qué EDMs firmó. Las contradicciones se marcan con las dos citas | — | Hueco #4; Civly en campañas | M |
| D7 | **Capítulos en directo a partir del orden del día y de los cambios de tema**: título, orador principal, resumen, momentos | — | Polyfact (U1) | M |
| D8 | **Qué merece contrastarse, ordenado por prioridad y daño**: tipos de afirmación (cifra, causal, predicción, promesa) y una cola de prioridad | Con PASTEL más un backend de Mistral | Full Fact (U18) | S–M |
| D9 | **Radar de argumentarios**: detecta una frase coordinada que se repite entre diputados de un mismo partido en la sesión o en la semana | — | Hueco #10 | M |
| D10 | **Explicación del procedimiento en línea**: "Ten Minute Rule motion: es…", "Lords amendments: si los Comunes no están de acuerdo…" | — | Hueco #12 | S |
| D11 | **Previsión de votaciones**: cuando se convoca una votación, se predice el resultado (disciplina de voto, votos previos, discursos de posibles rebeldes, aritmética) y luego se compara con la Votes API | — | Hueco #7 | M |
| D12 | **Fichas de testigo en comisiones**: organización, qué pide, su postura. También detectar mociones | — | Gnowit | M |
| D13 | **Lectura según tus intereses**: una lista de temas, organizaciones y diputados a vigilar, guardada en local por ahora. Puntúa la relevancia de cada argumento y marca "te han mencionado 3 veces" | — | GovConnex, PolicyMogul, Parvel | M |

### E. Verificación (P1)

| # | Funcionalidad | Cómo | Origen | Esfuerzo |
|---|---|---|---|---|
| E1 | **Fichas de datos preparadas antes de la sesión**: cifras oficiales (ONS, OBR, HMRC; en España, INE y AIReF) para los temas del orden del día, de modo que una afirmación que coincide se resuelve en segundos | — | papeleta.es | M |
| E2 | **Más fuentes oficiales**: Hansard, preguntas y declaraciones escritas, Bills, legislation.gov.uk, series de tiempo de ONS, Eurostat e INE | Con pruebas que detecten series muertas, porque las series de IPC de Eurostat e INE que probamos se cortan en diciembre de 2025 y parecen renumeradas | open-source §4 | M |
| E3 | **¿Ya se desmintió esto?**: cruce con ClaimReview (Google Fact Check Tools), Full Fact y BBC Verify, con una insignia "Ya corregido el <fecha>" | — | Full Fact, Factiverse | S |
| E4 | **Dos verificadores independientes más un juez**, mostrando cuándo no están de acuerdo | — | El Debate Verificador | S |
| E5 | **Comprobar que la fuente abre y contiene la cita o la cifra**, con un ✓ "cita encontrada en la fuente" | Ya se comprueba la cita literal; falta mostrarlo | El Debate | S |
| E6 | **Confianza calibrada** con un medidor en la tarjeta del veredicto | — | Defacto, InTruth (U7) | S |
| E7 | **Registro público de correcciones**: cada veredicto está versionado y un cambio se ve tachado, con hora y motivo | — | El Debate (U7) | S |
| E8 | **Modo editor**: un humano confirma o anula el veredicto antes de que salga en briefings y alertas, y lo que decide sirve para evaluar | — | Full Fact, El Debate | M |
| E9 | **Página "Cómo decide Marx"**: jerarquía de fuentes, definición de cada veredicto, mismas reglas para todos, qué no se contrasta | — | El Debate, papeleta (U22) | S |

### F. Alertas (P0 para igualar a la competencia, P1 para diferenciarnos)

| # | Funcionalidad | Origen | Esfuerzo |
|---|---|---|---|
| F1 | **Alertas por palabra, tema y orador** con el fragmento, la hora y el enlace al momento | Todos | S–M |
| F2 | **Alertas sobre lo que encuentra el análisis** (exclusivo): "el ministro esquivó una pregunta sobre X", "una afirmación sobre Y contradicha por ONS", "Z contradice su propio voto", "nuevo compromiso" | Hueco #3 | M |
| F3 | **Alertas en lenguaje natural**, en cuatro pasos: una frase → Marx propone palabras clave, entidades y disparadores, editables → urgencia (*Avísame ya* o *Resumen*) → destinatarios. Con vista previa: "habría saltado 3 veces la semana pasada" | Polyfact, Gong (U11) | M |
| F4 | **Alertas anticipadas** a partir de la lista de preguntas: "tu diputado va en la Topical Q7, en unos 12 minutos"; "se acaba de conceder una urgent question sobre X" | Hueco #6 | M |
| F5 | **Un solo email por sesión y tema**, que se va actualizando: "3 coincidencias · 1 evasiva · 1 afirmación falsa" | Parvel (U12) | S |
| F6 | **Canales**: email, Slack (con botones Destacar, Silenciar hoy y Clip), webhooks; después Teams y WhatsApp | Full Fact, PolicyMogul | S–M |
| F7 | **Briefing automático** cuando la Cámara levanta la sesión, y otro a las 07:00 | Civly, GovConnex (U16) | S |
| F8 | **Una notificación por sesión que se actualiza sola**, y un modo con titulares leídos en voz alta (Voxtral TTS) para salas de crisis | Guardian lab (U20) | S |

### G. Búsqueda y memoria (P1)

| # | Funcionalidad | Origen | Esfuerzo |
|---|---|---|---|
| G1 | **Búsqueda en todas las sesiones**, filtrable por orador, tema, veredicto, evasiva y compromiso (búsqueda de texto de Postgres + pgvector) | Todos | M |
| G2 | **Chat con citas y alcance elegible**: "Preguntando sobre: esta sesión ▾ (capítulo, orador, todo)". Respuestas rápidas: "¿Qué preguntas se esquivaron?", "¿Qué afirmaciones fallaron?". Cada cita lleva al momento del vídeo | Polyfact, Fireflies (U13) | M |
| G3 | **Perfil de diputado**: cada intervención enlazada a su momento, historial de veredictos, porcentaje de evasivas, votos frente a su partido y rebeliones | Polyfact, TheyWorkForYou, Emily | M |
| G4 | **"Ya dijo esto…"**: una etiqueta en cada argumento con las veces anteriores | competitors F | S (si D6 ya está hecho) |
| G5 | **Porcentaje de evasivas por ministro y departamento** a lo largo del tiempo | Hueco #2 | S (si D1 ya está hecho) |

### H. Salidas (P1)

| # | Funcionalidad | Origen | Esfuerzo |
|---|---|---|---|
| H1 | **Briefing con enlace para compartir, PDF y DOCX**, con secciones fijas: Qué ha pasado · Qué significa para ti · Qué hacer primero · Afirmaciones que no se sostienen · Preguntas esquivadas · Compromisos · Clips listos | GovConnex, Civly (U16) | M |
| H2 | **Clips con el enlace oficial `?in=&out=`**, desde ya | open-source §8.1 | S |
| H3 | **Editor de clips**: entrada y salida ajustadas a palabras; formatos 16:9, 9:16 y 1:1; subtítulos aparte (WebVTT); **imagen final con el veredicto o la evasiva** (exclusivo). Requiere la licencia de la PRU | Polyfact, Descript (U14) | M |
| H4 | **Clips sugeridos**: evasivas, afirmaciones contradichas y choques | Civly, OpusClip | S |
| H5 | **Servidor MCP propio**, con herramientas como `dodges`, `verdicts`, `positions`, `search`, `briefing` y `alerts.create` | Polyfact, Parvel (17 herramientas) | M |
| H6 | **API y webhooks del flujo de eventos**, más exportación a CSV y XLSX de afirmaciones y veredictos | Parvel, Quorum | S–M |
| H7 | **Páginas públicas de "sesión verificada"** (con retraso) y un widget embebible de veredictos para medios | PolicyMogul, Emily | M |

### I. Cobertura (P1–P2)

| # | Funcionalidad | Esfuerzo |
|---|---|---|
| I1 | **Todos los canales de parliamentlive.tv**: Commons, Lords, Westminster Hall, Grand Committee y comisiones (P1) | M |
| I2 | **Semana y orden del día**: estado de cada día (Repetición, En directo, Desde las 11:30) y puntos del orden del día con una campana "avísame cuando empiece" (U15) | S |
| I3 | **Congreso de los Diputados**: el open data da orador, inicio, fin y un MP4 por intervención. Parvel no tiene nombres y trocea en bloques de 5 minutos, así que aquí se le gana claramente (P1) | M |
| I4 | **Pegar cualquier URL** (debate de televisión, YouTube) y obtener el análisis completo | M |
| I5 | **Parlamento Europeo**: la reutilización más fácil, con API v2 y HowTheyVote (P2) | M |
| I6 | **Parlamentos autonómicos y devolved** (Holyrood, Senedd, Stormont) (P2) | M |
| I7 | **Modo micrófono**, que ya existe: pulirlo para mítines, ensayos y salas de crisis | S |

---

## 5. Interfaz: bonita, accesible y pensada para seguir un debate en directo

### 5.1 Decisión técnica (recomendada)

Pasar de forma **gradual** a **React + TypeScript (Vite) + React Aria Components**.
- `app.js` tiene 1.984 líneas de DOM manual y unos 74 puntos de `innerHTML` o `addEventListener`.
- Lo que viene necesita widgets complejos y accesibles: transcripción virtualizada, editor de clips, buscador, filtros, comboboxes y diálogos.
- Cómo hacerlo:
  - el cliente SSE y el reductor de estado, en un módulo independiente del framework;
  - rehacer panel a panel sobre el mismo servidor;
  - **seguir los patrones y el estilo de texto del GOV.UK Design System** (lenguaje claro, foco visible, nunca solo color), **sin su marca**: ni corona, ni tipografía, ni colores de GOV.UK.

Componentes:

| Para qué | Componente |
|---|---|
| Vídeo | hls.js + media-chrome |
| Transcripción | Hyperaudio Lite |
| Listas largas | TanStack Virtual |
| Gráficos | Observable Plot |
| Mapa de temas | d3-hierarchy (icicle o treemap), con tabla alternativa |
| Red de argumentos | Cytoscape.js |
| Forma de onda | wavesurfer.js |

### 5.2 Principios

- **WCAG 2.2 AA como mínimo:**
  - todo usable con teclado y con atajos documentados (`?` muestra la ayuda);
  - foco visible;
  - `aria-live` con moderación (los titulares sí, cada palabra no);
  - contraste de 4.5:1;
  - respetar `prefers-reduced-motion`;
  - zoom al 200 % sin romper el diseño.
- **Un veredicto nunca solo con color:** siempre píldora con color, icono y palabra (✓ Se sostiene · ✗ Falso · ◐ Engañoso · ⓘ Falta contexto · ? Sin verificar).
- **Tokens de diseño** en tres capas (primitivas → semánticas → componentes), **modo oscuro** de verdad y **colores de partido** accesibles, con patrón o etiqueta además del color.
- **Inglés y español** desde el principio (i18n), con formatos de fecha y hora locales.
- **Lo provisional se ve provisional:** texto gris o itálico, orador "Probable" con subrayado punteado, veredicto en "Comprobando…" con esqueleto de carga.
- **Cada elemento lleva a su fuente:** argumento, veredicto y cita se pueden reproducir y enlazar (deep link por URL), y los filtros se guardan en la URL (`?speaker=`, `?topic=`, `?verdict=`).

### 5.3 Estructura de pantalla propuesta

```
┌ Barra superior: sesión ▾ · semana/agenda · EN DIRECTO 0,5 s · estado de la tubería · buscar (⌘K) · alertas · idioma/tema ┐
├──────────── Izquierda (vídeo) ────────────┬────────────── Centro (lo que pasa) ──────────────┬─ Derecha (contexto) ─┤
│ Vídeo HLS con DVR                         │ «Ahora mismo» (una línea)                        │ Ficha del orador:    │
│ Franja de ritmo (oradores/temas/marcas)   │ Pestañas: Capítulos · Afirmaciones · Evasivas ·  │ cargo, mayoría,      │
│ Orador actual: Confirmado/Probable/       │   Temas · Transcripción · Marcador · Briefing    │ "dijo antes", votos, │
│   Sin confirmar                           │ Chips de orador con recuento (filtran todo)      │ coherencia           │
│ Pregunta en curso ↔ respuesta (evasivas)  │ Botón «↓ Directo · 3 nuevos» al alejarse         │ Chat con citas       │
│                                           │                                                  │ (panel lateral)      │
└───────────────────────────────────────────┴──────────────────────────────────────────────────┴──────────────────────┘
Móvil y segunda pantalla: una sola columna con «Ahora mismo», veredictos y alertas; modo superpuesto encima de cualquier vídeo.
```

Los 22 patrones de interfaz están especificados para diseño, con sus estados, en [competitors.md §4](competitors.md). Los imprescindibles:
- **U1** capítulos;
- **U3** transcripción con acciones al seleccionar texto;
- **U4** botón para volver al directo;
- **U6** oradores en tres estados;
- **U7** tarjeta de veredicto;
- **U8** evasivas;
- **U9** marcador;
- **U10** franja de ritmo;
- **U11** constructor de alertas;
- **U13** chat;
- **U14** clips.

---

## 6. Orden de construcción

Cada paso se puede entregar por separado y no rompe la demo.

| Fase | Qué | Por qué en este orden |
|---|---|---|
| **0 · Cimientos** | A1–A6, A10 (estado de referencia), B3, B5, C1–C3 | Sin captura en el servidor, IDs estables y mediciones, todo lo demás sale frágil. A partir de aquí cada mejora se mide |
| **1 · Paridad + núcleo diferencial** | B1–B2 (requiere DPIA), D1–D3, D7, E4–E7, E9, F1, F5, F7, H1–H2, I1–I2, y la nueva interfaz (§5) por paneles | Igualamos lo básico de Polyfact y PolicyMogul y estrenamos evasivas, marcador y veredictos fiables |
| **2 · Memoria y alertas inteligentes** | A4–A5 completos, G1–G5, D5–D6, D8, E1–E3, F2–F4, F6, H5–H6, B4 | Con historial, el producto se vuelve imprescindible: coherencia, compromisos y alertas sobre lo que encuentra el análisis |
| **3 · Cobertura y difusión** | I3–I5, D4, D9–D12, E8, F8, H3–H4 (requiere licencia de la PRU), H7, A12, B6 | España con nombres reales, debates de televisión y páginas públicas |

## 7. Decisiones que necesito de ti

1. **Interfaz**: ¿pasamos de forma gradual a React + TypeScript + React Aria (recomendado), o seguimos en JavaScript sin framework con componentes Lit?
2. **Postgres en local** (Docker) como base de todo: ¿te parece bien?
3. **Licencia de la PRU** y **DPIA de biometría**: son gestiones de una persona del equipo, no de código. ¿Quién escribe a pru@parliament.uk?
4. **Por dónde empezar**: propongo la **Fase 0** ya, en esta rama, empezando por A1 (captura en el servidor) y A10 (banco de evaluación), para tener números de referencia antes de tocar nada más.
