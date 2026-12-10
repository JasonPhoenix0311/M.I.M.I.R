"""Ajustes que se cambian desde la interfaz (se guardan en data/settings.json)."""

import json
import threading

from . import config

PATH = config.DATA_DIR / "settings.json"
_lock = threading.Lock()

DEFAULTS = {
    # --- Personalidad
    "sarcasm": 2.0,                  # 0 serio · 1 ligero · 2 sarcástico · 3 sin filtro
    "evolve_relationship": True,     # la confianza y la calidez crecen con el tiempo
    # --- Habilidades
    "mail_notify": True,             # avisar de correos nuevos en la bandeja Principal
    "mail_check_minutes": 3.0,       # cada cuánto revisar Gmail
    "music_suggestions": True,       # comentarios/sugerencias según lo que escuchas en Spotify
    "work_tracking": True,           # bitácora silenciosa de tus sesiones en VS Code
    "work_notes_minutes": 40.0,      # cada cuánto redactar notas de avance durante la sesión
    "reentry_brief": True,           # «¿dónde me quedé?» al volver a un proyecto
    "reentry_hours": 12.0,           # horas sin tocarlo para que cuente como «volver»
    "news_notify": False,            # noticias importantes también fuera de la hibernación
    "news_topics": "",               # temas separados por comas ("" = temas por defecto)
    "drift_weekly": True,            # balance semanal: prioridades vs. tiempo real
    "calendar_alerts": True,         # avisar antes de cada evento de Google Calendar
    "calendar_alert_minutes": 10.0,  # cuántos minutos antes
    "drift_day": 0.0,               # día del balance (0 lunes … 6 domingo), desde las 9:00
    # --- Voz de Mimir
    "tts_engine": "edge",            # "edge" (online, Microsoft) o "piper" (local, sin internet)
    "edge_voice": config.VOICE,
    "piper_voice": "es_MX-ald-medium",
    "voice_speed": 1.0,              # 0.7 lenta … 1.4 rápida
    "voice_pitch": 0.0,              # semitonos: -6 más grave … +4 más agudo
    "voice_effect": 0.0,             # 0–1: timbre "IA" (metálico/coro)
    "voice_reverb": 0.0,             # 0–1: eco/sala
    # --- Escucha
    "mic_device": "",                # nombre del micrófono ("" = el predeterminado de Windows)
    "stt_model": config.STT_MODEL,   # "base" o "small"
    "vocabulary": "",                # palabras que debe reconocer bien, separadas por comas
    "review_before_send": False,     # dejar la frase en el cuadro de texto en vez de enviarla
    "wake_word": False,              # escuchar "Mimir" en segundo plano
    "mic_yield": True,               # ceder el micrófono si otra app lo usa (Discord, Meet…) y retomarlo después
    # --- Conversación
    "hands_free": False,             # tras responder hablando, vuelve a escuchar solo
    "conversation_silence": 1.1,     # modo concentración: pausa (s) que marca el fin de tu turno
    "conversation_interrupt": False, # modo concentración: interrumpir a Mimir hablando (con auricular)
}

_cache: dict | None = None


def get() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            data = {}
            if PATH.exists():
                try:
                    data = json.loads(PATH.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            _cache = {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}
        return dict(_cache)


def update(changes: dict) -> dict:
    global _cache
    current = get()
    for k, v in changes.items():
        if k in DEFAULTS and v is not None:
            # Respeta el tipo del valor por defecto.
            default = DEFAULTS[k]
            if isinstance(default, bool):
                v = bool(v)
            elif isinstance(default, float):
                v = float(v)
            elif isinstance(default, str):
                v = str(v)
            current[k] = v
    with _lock:
        PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        _cache = current
    return dict(current)
