# Marx en directo (bloque 4)

Sigue una sesión del Parlamento **en tiempo real**. No hay nada precalculado: el navegador reproduce la sesión, manda el audio al servidor y el dashboard pinta cada pieza en cuanto el pipeline la produce. Lo que ya está analizado se vuelve a ver sin coste, así que se puede avanzar y retroceder el vídeo libremente.

```
navegador (vídeo) ──audio 16 kHz──► Voxtral Realtime (diarización + biblioteca de voces)
registro oficial de quién habla ───► montador de turnos ──► turn
  (parliamentlive.tv)                     ├─► bloque 2: argumentos (claim) ─► lector: puntos en lenguaje llano
                                          │      ├─► bloque 3: grafo (graph.patch)       └─► fichas de tema
                                          │      └─► fact-checker: veredictos (check)
                                          └─► lector: titular, ¿respondió?, posición de cada orador, «Right now»
Members API + Commons Votes ──► quién es cada orador ese día, sus votos previos, resultado de las divisiones
Parliament Now ──► asunto en curso
```

Todo pasa por el hub del equipo (`despatch.hub`, montado en `/hub`), con registro en `_local/live/hub.jsonl`: un reinicio no pierde la sesión.

## Arrancar

```bash
git lfs pull --include="hansard-uk/viewer-brexit/brexit_vote.mp4"
mkdir -p _local/video
cp hansard-uk/viewer-brexit/brexit_vote.mp4 _local/video/brexit_2019-01-15.mp4
uv sync --locked --no-install-package pyaudio
(cd ui && npm install && npm run build)
uv run --no-sync --with fastapi --with pypdf python -m despatch.live
```

El dashboard es una aplicación React + TypeScript (Vite) en `ui/`. Hace falta Node 22.12 o posterior para compilarlo. El servidor sirve lo compilado en `ui/dist/`. Para trabajar en la interfaz con recarga en caliente, deja el servidor en marcha y ejecuta `npm run dev` en `ui/`: Vite reenvía la API al puerto del servidor (`DESPATCH_PORT`, 8080 por defecto).

Configura `MISTRAL_API_KEY` en `.env` antes de arrancar. Abre el [recorrido de Theresa May](http://localhost:8080/?session=2019-01-15-meaningful-vote&tour=record) para seguir la cita hasta el artículo 126. El botón **Tour** recorre las ocho funciones del dashboard. El [vídeo de un minuto en inglés](../demo/marx-hackathon-demo-en-v2.mp4) se puede ver sin arrancar el servidor.

Los vídeos de cada sesión van en `_local/video/`:

| Sesión | Fichero | Cómo conseguirlo |
|---|---|---|
| Cameron, 22/02/2016 (por defecto) | `cameron_2016-02-22.mp4` | `git lfs pull --include="hansard-uk/european-council-2016-02-22/cameron-eu-referendum.mp4"` y `cp hansard-uk/european-council-2016-02-22/cameron-eu-referendum.mp4 _local/video/cameron_2016-02-22.mp4` |
| May, 15/01/2019 | `brexit_2019-01-15.mp4` | igual, con `hansard-uk/viewer-brexit/brexit_vote.mp4` |
| Sánchez–Feijóo, 19/11/2026 | `sanchez-feijoo-2026-11-19.mp4` | `git lfs pull --include="demo/media/sanchez-feijoo-2026-11-19.mp4"` y `cp demo/media/sanchez-feijoo-2026-11-19.mp4 _local/video/` |
| PMQs, 18/11/2026 | `pmqs_2026-11-18.mp4` | `yt-dlp` (README principal) |
| Cualquier otra | se descarga sola | desde el menú de sesiones del dashboard |

## Guion de la demo (recomendado)

**Sesión: PMQs del miércoles 18/11/2026, Badenoch contra Burnham sobre welfare.** Es la más fuerte para enseñar el producto:
- es de esta semana;
- es el formato que más siguen los equipos políticos (pregunta y respuesta);
- tiene cifras que se pueden comprobar: en el ensayo, dos afirmaciones de Badenoch salieron **False** con la cita literal del IFS y de GOV.UK;
- sirve para enseñar las respuestas que no contestan a la pregunta.

1. Abrir `http://127.0.0.1:8080/?session=2026-11-18-pmqs&fresh` (`&fresh` deja la sesión vacía una vez). Empieza a las 12:05, cuando Badenoch hace su primera pregunta.
2. **Start live analysis**. En unos 7 minutos se ve:
   - la ficha de Badenoch: escaño marginal, mayoría de 2.610 (4,8 %);
   - las tarjetas de cada intervención;
   - "Answering Badenoch: partly answered";
   - los fact-checks llegando, con dos **False** sobre los 180.000 millones y los "10 años sin ahorros";
   - el marcador (quién respondió y qué datos se sostuvieron) y el «Right now».
3. Pestañas: **Fact-checks** (cada veredicto con su fuente oficial y la cita), **Topics**, **Transcript**.
4. **Briefing**: el resumen final de la sesión en unos 5 s (momentos clave, el caso de cada lado, preguntas sin responder, afirmaciones que no se sostienen, compromisos, frases para citar, qué seguir). "Copy as text" lo deja listo para un email. Si el vídeo llega al final, se escribe solo.

Alternativas ya probadas:
- **Cameron, 22/02/2016** (`?session=2016-02-22-european-council&fresh`): la mejor para el panel de la pregunta, Remain frente a Leave con Robertson, Cash, Clegg, Boris Johnson y Miliband.
- **May, 15/01/2019**, empezando en `t=3495`: llega el resultado oficial 202–432 y aparece "the live reading matched X of Y speakers' votes".

**Qué pasa al moverse por el vídeo**:
- **Pausar**: no corta el discurso; al reanudar sigue la misma tarjeta.
- **Volver atrás**: repite sin reanalizar ("Replaying analysed part").
- **Saltar adelante**: conserva lo anterior y reanuda el directo.
- Solo "Start this sitting from scratch" (en el menú de sesiones) o `&fresh` borran lo analizado.

## Debate propio en directo (micrófono)

1. Menú de sesiones → **Run your own debate, live from the microphone**.
2. Escribid la moción o pregunta y el nombre de cada bando (por ejemplo "Rejoin" / "Stay out").
3. Añadid a cada participante con su bando (o "Moderator"). Pulsad **Record voice** y que cada uno hable 6 s: así Voxtral reconoce quién habla.
4. **Create the debate** → **Start the debate**. Todo sale en directo:
   - turnos con nombre y bando;
   - puntos en lenguaje llano;
   - fact-checks contra fuentes oficiales;
   - panel a favor / en contra;
   - «Right now».
5. **Pause** / **Resume**: el turno sigue en la misma tarjeta. **End and write the briefing** cierra con el resumen.

Si la muestra de voz de alguien no coincide, una voz desconocida se asigna así:
- sin pausa: es la misma persona que hablaba;
- tras una pausa: es el participante que lleva más tiempo sin hablar.

Esa asignación se mantiene durante todo el debate. Funciona mejor con un micrófono por mesa y turnos claros. Elegid un tema con datos oficiales del Reino Unido para que el fact-check tenga dónde buscar.

## Uso

- **Start live analysis** (o espacio): reproduce y analiza.
- Barra del vídeo:
  - Botones −15 / +15 y flechas ← → para moverse 10 s.
  - Se puede arrastrar por la barra.
  - Las marcas de colores son los cambios de orador según el registro oficial: al pasar el ratón se ve quién habla.
  - La franja verde clara es lo ya analizado.
- **Modos** (arriba a la derecha):
  - *Live analysis*: se está mandando audio.
  - *Replaying analysed part*: estás en una parte ya analizada y no se gasta nada.
  - Al salir de lo analizado vuelve solo al directo.
- **Vistas**:
  - *Timeline*: bancos del Gobierno y de la oposición a cada lado del pasillo.
  - *Topics*: de qué discuten, en qué consiste cada tema y quién dice qué.
  - *Fact-checks*: todos los veredictos, con conclusión y fuente.
  - *Transcript*: la transcripción completa; la tira lateral la abre.
- **Sesiones** (botón con el título, arriba a la izquierda):
  - Cambiar de sesión.
  - Buscar en parliamentlive.tv las últimas sesiones o las de un día.
  - Ver el orden del día de cada una con sus oradores.
  - "Analyse N minutes from here": descarga ese tramo y lo abre listo para analizarlo en directo.
  - "Start this sitting from scratch": borra lo analizado de la sesión abierta.
- `?watch`: segunda pantalla que solo mira y no manda audio.

Prueba sin navegador (manda el audio a 1x por el mismo WebSocket y graba los eventos):
```bash
uv run python -m despatch.live.push_audio --session 2016-02-22-european-council --from 0 --to 300 --record _local/live/run.jsonl
```

## Quién habla

Cada palabra se coloca 2,5 s después de oírla, para dar tiempo al registro oficial:
1. **Voz de la biblioteca**: se usa, salvo que el registro diga que tiene la palabra otra persona y el dueño de esa voz no aparezca cerca. En ese caso Voxtral se ha equivocado.
2. **Voz desconocida**: toma el nombre de quien tiene la palabra en el registro.
3. **Voz del Speaker**: solo vale para intervenciones cortas (llamadas, "Order!"). Voxtral tiende a asignar al Speaker voces desconocidas. Por eso:
   - una racha larga con su voz mientras un diputado tiene la palabra se atribuye a ese diputado;
   - si el registro le da la palabra a alguien en mitad de un turno "del Speaker", el turno se parte ahí.
4. **Votación, resultado o cuestión de orden**: habla la presidencia.
5. **Cambio de orador**: hacen falta 4 palabras de la persona nueva, o que lo confirme el registro.

**Biblioteca de voces**: clips cortos de voces habituales, que valen para varias sesiones. Bercow, por ejemplo, sale de la grabación de 2019 y se usa también en la de 2016. En producción se construiría sola a partir del registro oficial de sesiones anteriores. Las sesiones importadas funcionan solo con el registro oficial.

**Fuentes oficiales comprobadas**:
- `parliamentlive.tv/Event/Logs/{evento}`: cada cambio de orador con hora, cargo, circunscripción y partido, más divisiones y cuestiones de orden.
- `parliamentlive.tv/Search` y las portadas `/Commons` y `/Lords`: el catálogo de sesiones.
- `yt-dlp`: la hora de inicio de cada vídeo y la descarga de un tramo.
- `now-api.parliament.uk` (Parliament Now): el asunto en curso. No sirve para identificar oradores: no cambia con cada uno.

## Lo que hace cada llamada a Mistral

| Llamada | Modelo | Qué devuelve |
|---|---|---|
| Voxtral Realtime | `voxtral-mini-transcribe-realtime-3` | palabras y voces, 0,5 s de retraso |
| Bloque 2 (`TurnAnalyzer`) | `mistral-medium-latest` | argumentos con cita, tema y términos explicados |
| Lector: turno (`reader.read`) | `mistral-medium-latest` | titular; si respondió a la pregunta; posición del orador (a favor, en contra, "se inclina" o sin aclarar) según todo lo que ha dicho; resumen «Right now» |
| Lector: puntos (`reader.points`) | `mistral-medium-latest` | cada argumento en una frase llana, con el mismo id |
| Lector: tema (`reader.brief`) | `mistral-medium-latest` | qué es el tema, qué se discute, quién dice qué y cómo va |
| Bloque 3 (`LiveGraph`) | `mistral-medium-latest` | grafo tema → subtema → diputado |
| Fact-checker | ver `src/despatch/factcheck/README.md` | veredicto, conclusión y fuente con cita |

## Contratos

Los tipos del README §3 (`turn`, `claim`, `check`, `graph.patch`) no cambian. Además se publican en el hub `floor`, `speaker`, `insight`, `points`, `topic`, `division` y `session.reset`, que los demás bloques pueden ignorar. `caption` y `status` no pasan por el hub: solo van a los dashboards, por `/live/stream`.

## Ficheros

| Fichero | Qué hace |
|---|---|
| `src/despatch/live/server.py` | servidor: hub, audio, pipeline, catálogo, estáticos |
| `src/despatch/live/turns.py` | turnos a partir de voces y registro oficial |
| `src/despatch/live/feeds.py` | registro de parliamentlive y Parliament Now |
| `src/despatch/live/members.py` | Members API y Commons Votes |
| `src/despatch/live/reader.py` | lector: titulares, posiciones, puntos llanos, fichas de tema |
| `src/despatch/live/catalog.py` | buscar e importar sesiones de parliamentlive.tv |
| `src/despatch/live/sessions.py` | sesiones disponibles; las importadas van en `_local/sessions/` |
| `src/despatch/live/push_audio.py` | fuente de audio sin navegador, para pruebas |
| `ui/src/lib/` | estado de la sesión (`store.ts`), cálculos compartidos por las vistas (`derive.ts`), reproductor y envío de audio (`player.ts`), API (`api.ts`) |
| `ui/src/components/` | cabecera, columna de la cámara, vistas (`views/`), sesiones, debate propio, recorridos guiados |
| `ui/public/` | logotipos, retratos y los worklets de audio (`pcm.js` viene de `beta/pcm.js`, rama `alonso`) |
