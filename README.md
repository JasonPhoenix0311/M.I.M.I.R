# M.I.M.I.R

**Asistente personal con IA generativa para Windows: asesor, mentor y organizador que conversa por voz, recuerda, investiga y lee tus documentos.**

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Gemini%20%2F%20Gemma-8E75B2)
![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D6?logo=windows&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green)

> *English summary:* M.I.M.I.R is a personal generative-AI assistant for Windows. It combines an
> LLM agent with tool calling (web search, document reading, reminders, Gmail, Spotify), long-term
> memory extracted automatically from conversations, local retrieval over your files (SQLite FTS5),
> and a fully local voice pipeline (Whisper STT, two-stage wake word, custom TTS signature). It runs
> on free API tiers and a 7 GB RAM laptop without a GPU. Built and used daily by its author.

<!-- Demo: añade aquí una captura o GIF, por ejemplo docs/demo.gif -->

## Qué demuestra este proyecto

| Área | Implementación |
|---|---|
| **Agente con herramientas** | Bucle de *function calling* de varios pasos: el modelo decide cuándo buscar en la web, leer páginas o documentos, crear recordatorios, consultar Gmail o controlar Spotify ([brain.py](mimir/brain.py), [tools.py](mimir/tools.py)). |
| **RAG local** | Índice SQLite FTS5 de tus carpetas autorizadas (PDF, Word, Excel, PowerPoint, código) y de tus conversaciones pasadas; la búsqueda no gasta cuota ([documents.py](mimir/documents.py)). |
| **Memoria a largo plazo** | Un modelo secundario extrae hechos de cada intercambio y decide qué añadir, actualizar u olvidar, con salida JSON estructurada ([learning.py](mimir/learning.py)). |
| **Agente proactivo** | Seguimiento de compromisos: detecta en la conversación lo que dices que harás y para cuándo; al vencer cruza tu actividad real (bitácora de VS Code y commits de git) para decidir si lo cumpliste o pedirte cuentas ([commitments.py](mimir/commitments.py)). Detector de desvío entre prioridades declaradas y tiempo real, con balance semanal ([drift.py](mimir/drift.py)). Resumen «¿dónde me quedé?» al volver a un proyecto, a partir de la bitácora y el estado de git ([reentry.py](mimir/reentry.py)). |
| **Ingeniería de prompts** | Prompt de sistema dinámico: personalidad con nivel de sarcasmo, relación que evoluciona con el tiempo, modos de trabajo, entrevista guiada y contexto de habilidades ([personality.py](mimir/personality.py), [training.py](mimir/training.py)). |
| **Fiabilidad con capa gratuita** | Rotación entre 5 modelos según cuota o errores (429/5xx), tiempo máximo para la primera respuesta y enfriamiento por modelo. |
| **Voz local** | faster-whisper en CPU, palabra de activación con doble filtro (Whisper tiny + confirmación + detector de voz Silero), conversación continua *half-duplex* y voz con "firma" DSP propia ([voice.py](mimir/voice.py), [tts.py](mimir/tts.py)). |
| **Producto real** | App de escritorio (núcleo de ~80 MB, ventana WebView2 bajo demanda), orbe de voz, menú de arranque, notificaciones de Windows y permisos de solo lectura con protección de secretos. |

## Arquitectura

```mermaid
flowchart LR
    U([Usuario]) -- texto --> UI[Interfaz web<br/>WebView2]
    U -- voz --> STT[Whisper local<br/>+ palabra de activación]
    STT --> API
    UI --> API[FastAPI<br/>server.py]
    API --> P[Prompt dinámico<br/>personalidad · modo · memoria]
    P --> B[Agente<br/>brain.py]
    B <--> G[(Gemini / Gemma<br/>rotación de modelos)]
    B <--> T{Herramientas}
    T --> W[Web: Tavily · Yahoo · DDG · Wikipedia]
    T --> D[Documentos<br/>índice FTS5 local]
    T --> M[Memoria<br/>SQLite]
    T --> S[Recordatorios · Gmail · Spotify]
    B --> L[Extractor de hechos<br/>learning.py] --> M
    API --> TTS[Voz: Edge / Piper<br/>+ firma DSP] --> U
```

## Instalación rápida

Requisitos: Windows 10/11. Si no tienes Python 3.12+, el instalador te ofrece instalarlo.

**Opción 1 — sin descargar nada.** Abre PowerShell y pega:

```powershell
irm https://raw.githubusercontent.com/JasonPhoenix0311/M.I.M.I.R/main/instalar.ps1 | iex
```

Descarga Mimir en `%USERPROFILE%\Mimir` (otra carpeta: `$env:MIMIR_DESTINO = "D:\Mimir"` antes de
pegar la línea).

**Opción 2 — desde una copia del repositorio.** `git clone` o *Code → Download ZIP*, y doble clic en
**`instalar.bat`**.

El instalador crea el entorno de Python, instala las dependencias, te pregunta cómo quieres que
Mimir te llame y tu clave gratuita de Gemini (https://aistudio.google.com/apikey), y deja a Mimir en
el menú Inicio. **Cada instalación empieza desde cero**: usuario, memoria, notas y tareas nuevos.
Los datos personales (`data/`) y las claves (`.env`) nunca están en el repositorio; si el
instalador encuentra datos previos en la carpeta, los guarda aparte como respaldo (nunca los borra).

La primera vez que lo abres, Mimir se presenta y te propone **conocerte en cinco preguntas** (a qué te
dedicas, tus proyectos, tu prioridad del mes, cómo trabajas mejor y en qué quieres ayuda). Con eso arranca
tu perfil (`data/perfil.md`, editable), tus prioridades, tus tareas y tus primeras notas en Átomo.

Opcional: voz 100 % local con `pip install -r requirements-piper.txt` (ver
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

## Licencia

Código bajo licencia [MIT](LICENSE) © 2026 Erick Mauricio Ramirez Arias. Las librerías, modelos,
voces y servicios de terceros conservan sus propias licencias y términos:
ver [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Proyecto independiente, sin relación con
Google, Spotify, Microsoft ni Grafana Labs.

---

# Guía de uso

## Al encender el PC (menú de arranque)
Con «Iniciar con Windows» activado, aparece una consola de Mimir que pregunta cómo empezar
(si no eliges en 60 s, entra en segundo plano):
1. **Segundo plano:** solo el icono junto al reloj; bitácora de VS Code y recordatorios.
2. **Concentración:** abre la interfaz en modo Investigación con la web activada.
3. **Hibernación:** sin voz, micrófono ni bitácora; solo avisos de texto (recordatorios,
   correos y noticias importantes). Doble clic en el icono junto al reloj lo despierta.
4. **Apagado:** no inicia Mimir.

## Chat único (etapa de entrenamiento)
Todo lo que hablas con Mimir (texto, voz, orbe, concentración) va a un único chat
«Mimir · entrenamiento». «🧹 Limpiar pantalla» solo despeja la vista. La Luz Nocturna se guarda
como contexto oculto (Mimir la recuerda, pero no aparece como texto). Antes de unir las
conversaciones se guardó una copia en `data/backups/`.

## 🎓 Entrenamiento y 📁 carpetas
Panel **🎓 Entrenamiento** (barra lateral), o modo «🎓 Entrenamiento» en el selector:
- **Entrevista guiada:** Mimir te pregunta tema por tema (quién eres, cómo trabajas, proyectos,
  negocio, habilidades, objetivos, cómo quieres que te asesore y, opcional, tu mundo). Una pregunta
  a la vez, profundiza, resume para que le corrijas y marca el avance de cada tema (progreso en
  el panel; `data/training.json`). Lo que aprende va a 🧠 Memoria. Funciona escrito o por voz (🎧).
- **Carpetas autorizadas** (`data/folders.json`): Mimir puede **leer** —nunca modificar, mover ni
  borrar— PDF, Word, Excel, PowerPoint, Markdown, texto y código. Índice local en `data/docs.db`
  (búsqueda sin gastar cuota; se actualiza cada 30 min y al añadir una carpeta). Ignora `.env`,
  claves y archivos de contraseñas, y no deja autorizar el disco entero ni carpetas del sistema.
  Solo tú das permisos, desde el panel. Herramientas: `buscar_en_documentos`, `explorar_carpetas`,
  `leer_documento`, `resumen_carpeta` (radiografía de un proyecto: estructura, README, commits).
- Lo que Mimir lee se envía a Gemini (capa gratuita): no autorices datos confidenciales de clientes.

## Arrancar
**App de Windows (recomendado):** doble clic en el acceso directo **Mimir** del escritorio
(o `.venv\Scripts\pythonw.exe desktop.py`).
- Ventana propia, sin navegador ni consola. Icono junto al reloj (clic derecho: menú).
- **Ctrl+Alt+M** muestra/oculta Mimir desde cualquier programa.
- Cerrar con la X solo lo oculta. Si sigue oculto 5 min, la ventana se libera de la RAM
  (~250 MB abierta → ~80 MB en reposo). Ajustable con `MIMIR_WINDOW_IDLE_MINUTES` en `.env`.
- "Iniciar con Windows" se activa desde el menú del icono. "Salir de Mimir" lo cierra del todo.

**Modo voz (orbe):** **Win+R → `mimir` → Enter.** Sin ventana: aparece un orbe animado abajo a
la derecha y empieza una conversación por voz. El orbe cambia según el estado (cian escuchando,
violeta pensando, dorado hablando, rojo silenciado) y late con tu voz y con la de Mimir.
Clic: silenciar/activar micro · doble clic: abrir la ventana completa · ✕: terminar.
Termina solo al decir "termina la conversación" o tras 2 minutos sin hablar.
(Registrado en `HKCU\Software\Microsoft\Windows\CurrentVersion\App Paths\mimir.exe` →
`Mimir (voz).lnk`; bórralo para quitar el comando.)

**Modo web (alternativo):** `iniciar_mimir.bat` y abre http://localhost:8000.
No uses los dos modos a la vez: comparten el puerto.

Primera vez: clave gratuita de Gemini en https://aistudio.google.com/apikey, pegada en `.env`.

## Uso
- **Modos:** General, Desarrollo, Investigación, Emprendimiento (selector arriba a la derecha).
- **🌐 Web:** Mimir puede buscar en internet y leer páginas por su cuenta, y cita las fuentes.
  Buscadores en cadena: Tavily (opcional, con clave gratuita en `.env`) → Yahoo → DuckDuckGo → Wikipedia.
  Cada búsqueda gasta 2–4 peticiones de cuota de Gemini: actívalo solo cuando lo necesites.
- **Cuota gratuita:** cada modelo de Gemini permite unas 20 peticiones al día. Mimir rota entre los
  modelos de `MIMIR_MODELS` cuando uno se agota (Gemma 4 va al final como reserva).
- **Perfil:** edita `data/perfil.md` con tu información y tus proyectos. Mimir lo lee en cada mensaje.
- **Historial:** se guarda en tu PC, en `data/mimir.db`.
- **🧠 Memoria:** tras cada respuesta, un modelo secundario (Gemma 4, con su propia cuota)
  extrae lo duradero: quién eres, proyectos, objetivos, preferencias. Lo verás bajo la respuesta
  ("🧠 Aprendí: …"). En el panel 🧠 Memoria puedes revisar, añadir o borrar. Mimir también puede
  buscar en conversaciones pasadas ("¿qué hablamos sobre…?"). Desactívalo con `MIMIR_LEARNING=0`.

> Nota: en la capa gratuita de Gemini, Google puede usar el contenido de las conversaciones para mejorar sus productos. No compartas datos sensibles de tus clientes.

## ⚡ Habilidades
Panel **⚡ Habilidades** (barra lateral): estado, configuración y lo que Mimir no hace.
- **⏰ Recordatorios:** «recuérdame llamar a Luis el viernes a las 6», «cada lunes a las 9…».
  Notificación de Windows + aviso en la app (Posponer 10 min / 1 hora / Hecho) + voz.
  Repeticiones: diario, laborables, semanal, mensual. Si Mimir estaba cerrado, avisa al abrirse.
- **📧 Gmail** (contraseña de aplicación en `.env`): avisa de correos nuevos de la bandeja
  Principal (ignora Promociones/Social), con «Abrir en Gmail» y «Resúmelo». Mimir puede buscar
  («¿me escribió Luis esta semana?») y leer un correo cuando se lo pides. Nunca envía, borra ni
  marca como leído.
- **🎵 Spotify** (Premium, `SPOTIFY_CLIENT_ID` en `.env` + «Conectar Spotify»): tus artistas y
  canciones top, lo reciente, tus playlists, qué suena (Mimir puede comentarlo), recomendaciones
  con criterio, crear playlists, reproducir, pausar, siguiente, volumen y cola.
- **✅ Tareas por proyecto**: la lista de pendientes de cada proyecto, con prioridad y fecha
  opcional. Las añades en ⚡ Habilidades o se las pides a Mimir («anota en Phoenix Office: revisar
  el contrato, prioridad alta»); él las tiene en cuenta al aconsejarte y al planear tu día.
- **📅 Google Calendar** (cliente OAuth propio en `.env` + «Conectar Google Calendar»): Mimir ve tu
  agenda, te avisa unos minutos antes de cada evento (con el enlace de Meet), planea tu día con tus
  huecos libres, tareas y compromisos («planea mi día»), y propone eventos o cambios de horario.
  **Nunca crea ni mueve nada sin que pulses «Confirmar»** (en el PC o en el celular) y no borra eventos.
  Configuración paso a paso en ⚡ Habilidades → 📅 Google Calendar.
- **⚛️ Átomo** (solo escritorio): red de notas estilo Obsidian con **Mimir como núcleo**. Vista de
  grafo interactiva (arrastrar, zoom, clic para abrir) y editor Markdown con enlaces `[[Título]]`.
  Mimir crea y mantiene al día una nota por proyecto (prioridad, tiempo, tareas y compromisos, en
  una sección automática que no pisa lo que escribes) y guarda por iniciativa propia decisiones,
  ideas y aprendizajes importantes, enlazados al proyecto. Las notas son archivos `.md` en
  `data/atomo/`: puedes abrir esa carpeta como bóveda de Obsidian. Borrar las manda a `.papelera/`.

## 📒 Bitácora de trabajo y 🌙 Luz Nocturna
- Con Mimir en segundo plano, al abrir **VS Code** empieza una sesión en silencio: registra el
  proyecto/archivo al frente (título de la ventana), archivos modificados y commits, y lo que
  hablas con Mimir. Cada ~40 min y al cerrar VS Code redacta notas de avance (modelo secundario).
  No lee ni envía el contenido de tu código. Se ve en ⚡ Habilidades → Bitácora.
- Di **«Luz Nocturna»** (orbe, 🎙️, palabra de activación o modo concentración): Mimir te da una
  retroalimentación **hablada** del día (1–2 min, con su sarcasmo), sin escribirla en el chat.
  Queda guardada en una conversación «🌙 Luz nocturna» por si quieres seguir hablando del tema.
- Para que detecte VS Code, Mimir debe estar abierto: activa **«Iniciar con Windows»** en el menú
  del icono junto al reloj (arranca en silencio, solo el icono, ~80 MB).

## Personalidad
- Carácter propio: mayordomo-estratega con criterio, opiniones y **sarcasmo seco** (nivel ajustable
  en 🧠 Memoria: Serio · Ligero · Sarcástico · Sin filtro). Primero la ayuda útil, luego la chispa.
- **Lee el ambiente:** si estás estresado, frustrado o el tema es delicado, el sarcasmo baja a cero.
- **Relación que evoluciona** (🤝 Recién presentados → 💼 Colegas → 🎭 Cómplices → 🛡️ Viejos aliados):
  avanza con la constancia (días distintos hablando) y el volumen de conversación. Cada etapa da más
  confianza, complicidad, franqueza y calidez, de forma gradual. Se ve en el panel 🧠 Memoria.
- **Complicidad:** aprende bromas internas, anécdotas y lo que te hace reír, y las recuerda con oportunidad.

## Voz
- **Hablar:** botón 🎙️ o **Ctrl+Alt+Espacio** desde cualquier programa (app de escritorio).
  Habla y se detiene sola al notar silencio. Whisper corre en tu PC: el audio no sale de ella.
- **Comandos locales** (no gastan cuota), opcionalmente empezando por "Mimir…":
  "modo general / desarrollo / investigación / emprendimiento", "activa / apaga la web",
  "nueva conversación", "abre / cierra la memoria", "silencio", "repite",
  "activa / desactiva la voz", "ocúltate", "cancela".
  Se pueden combinar con una pregunta: *"Mimir, modo investigación. Busca tendencias de…"*.
- **🔊 Voz:** si está activo, Mimir responde en voz alta a lo que le dices hablando.
- **Panel 🎚️ Voz y escucha** (barra lateral):
  - *La voz de Mimir:* motor **Piper** (local, sin internet, ~1 s por frase) o **Edge** (online,
    más natural; si falla, pasa solo a Piper). Estilos: Natural, ✦ Mimir, Oráculo, Sintética, y
    controles de velocidad, tono, timbre IA y eco: la "firma" que hace que Mimir suene a Mimir.
  - *Escucha:* micrófono (elige tu auricular), precisión (base/small), vocabulario personal y
    "revisar antes de enviar".
  - *Palabra de activación:* di **"Mimir"** sin pulsar nada. Doble filtro (Whisper tiny + confirmación
    con el modelo principal) y detector de voz Silero: no se activa con "mañana", "mira", ruido o música.
    ~110 MB de RAM; CPU solo cuando hay voz.
  - *Manos libres:* tras responder hablando, vuelve a escucharte. Di "Mimir" para interrumpirlo.
- Un tono suave indica que el micrófono ya está abierto: habla después del tono.

### 🎧 Modo concentración (conversación 1 a 1)
Micrófono abierto, como una llamada de trabajo: hablas, Mimir detecta la pausa, responde en
voz alta (breve, natural; el código queda en pantalla sin leerse) y vuelve a escucharte.
- Activar: botón 🎧, **Ctrl+Alt+C** o decir *"modo concentración"* / *"empecemos a trabajar"*.
- Terminar: botón *Terminar*, Ctrl+Alt+C o decir *"termina la conversación"*. *Silenciar* pausa el micro.
- Mientras Mimir piensa/habla no escucha (para no oírse por los altavoces). Con auricular,
  activa *"interrumpir hablando"* en 🎚️ Voz y escucha. Ahí también se ajusta la pausa de fin de turno.
- Funciona con cualquier modo (Desarrollo, Emprendimiento…). Cada turno gasta 1 petición de cuota.

## 📱 Mimir en el celular (Android)

Mimir se instala en el celular como app (PWA) y se conecta a tu PC por **Tailscale**, una red
privada gratuita: funciona fuera de casa, con HTTPS, sin abrir puertos ni exponer Mimir a internet.

1. En el `.env` del PC añade una contraseña de al menos 8 caracteres: `MIMIR_REMOTE_PASSWORD=...`
   y reinicia Mimir.
2. Instala Tailscale en el PC (https://tailscale.com/download) y en el celular (Play Store), con la
   misma cuenta.
3. En el PC, en una terminal: `tailscale serve --bg 8000`. Te dará una dirección
   `https://<tu-pc>.<tu-red>.ts.net`.
4. Ábrela en Chrome del celular, entra con la contraseña y en el menú ⋮ elige **Instalar app**.

En el celular: el mismo chat y memoria, compromisos, recordatorios y balances. El botón 🎙️ usa el
dictado de Android. Por seguridad, desde el celular **no** se puede encender el micrófono del PC, usar
el modo concentración, manejar sus ventanas ni dar permisos de carpetas. La sesión dura 90 días;
el botón 🚪 la cierra. El PC tiene que estar encendido (en una fase posterior, el cerebro de Mimir
pasará a un servidor propio).

## Estructura
```
mimir/config.py       configuración (.env)
mimir/personality.py  identidad y modos de Mimir
mimir/brain.py        modelo de IA (Gemini/Gemma con rotación y herramientas)
mimir/tools.py        herramientas: buscar_web, leer_pagina
mimir/memory.py       historial, hechos aprendidos y búsqueda (SQLite + FTS5)
mimir/learning.py     extractor de recuerdos (Fase 2)
mimir/voice.py        escuchar: micrófono, Whisper local, comandos, palabra de activación
mimir/tts.py          hablar: Piper/Edge + firma de audio de Mimir
mimir/settings.py     ajustes del panel (data/settings.json)
mimir/relationship.py etapas de la relación (confianza que crece con el tiempo)
mimir/notify.py       avisos: notificación de Windows + aviso en la app + voz
mimir/worksession.py  bitácora de sesiones en VS Code y Luz Nocturna
mimir/icon.py         genera el icono (orbe); `python -m mimir.icon web/mimir.ico` lo regenera
mimir/startup_menu.py menú de arranque en consola
mimir/profile.py      perfil elegido al arrancar (trabajo/concentración/hibernación)
mimir/news.py         noticias importantes filtradas para ti
mimir/training.py     entrenamiento guiado (temario y progreso)
mimir/documents.py    lectura de tus carpetas autorizadas + índice local
mimir/reminders.py    recordatorios y su vigilante
mimir/mail.py         Gmail por IMAP (solo lectura)
mimir/spotify.py      Spotify Web API (OAuth PKCE)
mimir/tasks.py        tareas por proyecto
mimir/atomo.py        Átomo: red de notas Markdown con [[enlaces]] y núcleo MIMIR
mimir/gcal.py         Google Calendar (OAuth; propuestas que tú confirmas, avisos antes de cada evento)
data/voices/          voces de Piper descargadas (+ muestras/)
mimir/events.py       eventos en vivo hacia la interfaz (SSE)
desktop.py            app de Windows: núcleo + bandeja + atajos + ventana
mimir/server.py       API web (FastAPI)
web/                  interfaz
```

## Hoja de ruta
- [x] Fase 1: núcleo, personalidad, modos, chat web, búsqueda web, historial
- [x] Fase 2: memoria que aprende (hechos automáticos, panel 🧠 Memoria, búsqueda en conversaciones pasadas)
- [~] Fase 3: herramientas de investigación — búsqueda web y lectura de páginas listas; faltan PDFs e informes
- [x] Fase 4: organizador — recordatorios, compromisos, tareas por proyecto, Google Calendar, Gmail y Spotify
- [x] Fase 5: voz — comandos, Whisper local, palabra de activación "Mimir", voz propia (Piper + firma), manos libres. Futuro: clonar una voz de referencia
- [ ] Fase 6: interfaz JARVIS completa (voz en tiempo real, panel de proyectos)
