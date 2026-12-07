# Avisos de terceros · Third-party notices

El código de M.I.M.I.R se publica bajo la licencia MIT (ver `LICENSE`).
Este repositorio **no incluye** el código de otras librerías, modelos ni voces: se instalan
aparte con `pip` o se descargan en `data/`, y cada uno conserva su propia licencia.

## Librerías de Python (`requirements.txt`)

| Paquete | Licencia | Uso en Mimir |
|---|---|---|
| google-genai | Apache-2.0 | Cliente de la API de Gemini/Gemma |
| fastapi, ddgs, beautifulsoup4, python-docx, openpyxl, python-pptx, faster-whisper, ctranslate2, sounddevice, win11toast, onnxruntime, charset-normalizer | MIT | Servidor, búsqueda, lectura de documentos, voz, avisos |
| uvicorn, httpx, python-dotenv, psutil, pypdf, pywebview | BSD-3-Clause | Servidor, HTTP, configuración, procesos, PDF, ventana |
| numpy | BSD-3-Clause (y otras permisivas) | Audio |
| pillow | MIT-CMU | Icono |
| edge-tts | LGPL-3.0 | Voz online (se usa como librería sin modificar) |
| pystray | LGPL-3.0 | Icono de bandeja (se usa como librería sin modificar) |

## Componente opcional (`requirements-piper.txt`)

| Paquete | Licencia | Nota |
|---|---|---|
| piper-tts | GPL-3.0-or-later | **Opcional.** Mimir funciona sin él (usa Edge). Si lo instalas, esa librería sigue sujeta a la GPL-3.0. |

Las voces de Piper (`data/voices/`, no incluidas) tienen licencias propias, indicadas en el
archivo `MODEL_CARD` de cada voz en https://huggingface.co/rhasspy/piper-voices.
Los modelos de Whisper (descargados por faster-whisper) se publican bajo licencia MIT.

## Servicios externos

Mimir se conecta a servicios de terceros con **tus propias credenciales**. Su uso se rige
por los términos de cada proveedor, no por la licencia de este repositorio:

- **Google Gemini API** (Google AI Studio): términos de la API de Gemini. En la capa gratuita,
  Google puede usar el contenido para mejorar sus productos.
- **Tavily** (opcional): términos de servicio de Tavily.
- **Spotify Web API** (opcional): Spotify Developer Terms. Cada usuario crea su propia app.
- **Gmail por IMAP** (opcional): acceso de solo lectura con una contraseña de aplicación de Google.
- **Microsoft Edge Read Aloud** (vía edge-tts): servicio no documentado oficialmente para uso
  por terceros. Pensado para uso personal; para uso comercial usa Piper u otro TTS con licencia.
- Búsqueda web en Yahoo, DuckDuckGo y Wikipedia: uso personal y moderado.

## Marcas

"Gemini", "Spotify", "Gmail", "Microsoft Edge", "Visual Studio Code" y otras marcas
pertenecen a sus respectivos dueños. M.I.M.I.R es un proyecto personal independiente, sin
relación con Google, Spotify, Microsoft ni Grafana Labs (autores de "Grafana Mimir").
