"""Configuración central, leída desde el archivo .env."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)
WEB_DIR = ROOT / "web"

DB_PATH = DATA_DIR / "mimir.db"
PROFILE_PATH = DATA_DIR / "perfil.md"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# Cadena de modelos: se usa el primero disponible. Si uno se queda sin cuota (429)
# o está saturado (503), Mimir pasa al siguiente. Empieza por Flash-Lite: rápido, con mucha
# cuota gratuita y el más barato con facturación; los Flash quedan de respaldo.
MODELS = [
    m.strip()
    for m in os.getenv(
        "MIMIR_MODELS",
        "gemini-3.5-flash-lite,gemini-3.5-flash,gemini-3.8-flash,gemini-3.6-flash,gemma-4-31b-it",
    ).split(",")
    if m.strip()
]
MODEL = MODELS[0]
# Cadena para hablar (llamada desde el celular y modo concentración): empieza por Flash-Lite,
# que arranca más rápido y tiene mucha más cuota diaria; así los Flash quedan para el chat escrito.
VOICE_MODELS = [
    m.strip()
    for m in os.getenv(
        "MIMIR_VOICE_MODELS",
        "gemini-3.5-flash-lite,gemini-3.5-flash,gemini-3.6-flash,gemini-3.8-flash,gemma-4-31b-it",
    ).split(",")
    if m.strip()
]

# Modelos para tareas internas (aprender de ti). Van aparte para no gastar
# la cuota de los modelos de conversación.
MEMORY_MODELS = [
    m.strip()
    for m in os.getenv(
        "MIMIR_MEMORY_MODELS", "gemma-4-26b-a4b-it,gemma-4-31b-it,gemini-3.5-flash-lite"
    ).split(",")
    if m.strip()
]
# Textos que Mimir escribe por iniciativa propia (balance semanal, «¿dónde me quedé?»): empiezan
# por los modelos con más cuota para no gastar los Flash (20 peticiones/día cada uno) del chat.
BACKGROUND_MODELS = [
    m.strip()
    for m in os.getenv(
        "MIMIR_BACKGROUND_MODELS",
        "gemini-3.5-flash-lite,gemma-4-31b-it,gemini-3.8-flash,gemini-3.5-flash,gemini-3.6-flash",
    ).split(",")
    if m.strip()
]
# Desactiva el aprendizaje automático poniendo MIMIR_LEARNING=0 en .env.
LEARNING = os.getenv("MIMIR_LEARNING", "1").strip() != "0"
# Máximo de hechos que se incluyen en cada mensaje (los más importantes y recientes).
MAX_FACTS_IN_PROMPT = 80

# ---- Voz
# Modelo de Whisper local: "base" (rápido, ~160 MB) o "small" (más preciso, ~500 MB).
STT_MODEL = os.getenv("MIMIR_STT_MODEL", "base").strip()
STT_IDLE_MINUTES = float(os.getenv("MIMIR_STT_IDLE_MINUTES", "10"))
VOICE_SILENCE_SECONDS = float(os.getenv("MIMIR_VOICE_SILENCE", "1.3"))
VOICE_MAX_SECONDS = 45
# Voz de Mimir (edge-tts). Otras: es-MX-DaliaNeural, es-ES-AlvaroNeural, es-CO-GonzaloNeural...
VOICE = os.getenv("MIMIR_VOICE", "es-MX-JorgeNeural").strip()
VOICE_RATE = os.getenv("MIMIR_VOICE_RATE", "+5%").strip()

# ---- Habilidades conectadas
# Gmail: tu dirección y una "contraseña de aplicación" (myaccount.google.com/apppasswords).
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").strip()
# Spotify: Client ID de tu app en developer.spotify.com (no hace falta el secreto: usamos PKCE).
SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
# Google Calendar: cliente OAuth («Aplicación web») de tu proyecto en console.cloud.google.com.
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GCAL_CALENDAR_ID = os.getenv("GCAL_CALENDAR_ID", "").strip()  # vacío = tu calendario principal

# Opcional: clave gratuita de https://tavily.com para búsquedas de mayor calidad.
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()

# Máximo de rondas de herramientas (buscar/leer) por respuesta.
MAX_TOOL_STEPS = 6
USER_NAME = os.getenv("MIMIR_USER_NAME", "").strip()
if USER_NAME == "TuNombre":  # valor de ejemplo de .env.example: aún no lo sabemos
    USER_NAME = ""
PORT = int(os.getenv("MIMIR_PORT", "8000"))

# Cuántos mensajes previos de la conversación se envían al modelo como contexto.
HISTORY_LIMIT = 40
