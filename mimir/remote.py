"""Acceso remoto (celular): login, sesiones y límites de lo que se puede hacer desde fuera.

- Desde el propio PC (http://127.0.0.1:8000) no se pide nada, como siempre.
- Cualquier otro acceso (el celular por Tailscale, o el futuro servidor) necesita iniciar
  sesión con la contraseña MIMIR_REMOTE_PASSWORD del .env. Sin contraseña configurada, el
  acceso remoto está desactivado.
- La sesión es una cookie HttpOnly y Secure de 90 días; en disco solo se guarda su hash.
- Intentos fallidos limitados por dirección y en total.
- Desde fuera no se puede: encender el micrófono o el modo concentración del PC, manejar sus
  ventanas, dar permisos de carpetas ni cambiar los ajustes del micrófono.
"""

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time

from . import config

log = logging.getLogger("mimir.remote")

PATH = config.DATA_DIR / "remote_sessions.json"
COOKIE = "mimir_session"
SESSION_DAYS = 90
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
_lock = threading.Lock()

# Rutas que no necesitan sesión (para poder mostrar el login e instalar la app).
PUBLIC = {"/login", "/api/remote/login", "/sw.js", "/manifest.webmanifest"}
PUBLIC_PREFIXES = ("/static/icons/", "/static/login")

# Acciones que solo tienen sentido (o solo son seguras) desde el propio PC.
LOCAL_ONLY_PREFIXES = ("/api/voice/", "/api/desktop/", "/api/docs/folders", "/api/spotify/login",
                       "/api/work/night", "/api/remote/sessions", "/orb",
                       "/api/calendar/login", "/api/calendar/callback", "/api/calendar/logout",
                       "/api/atomo")  # Átomo, por ahora, solo en el escritorio
LOCAL_ONLY_SETTINGS = {"wake_word", "mic_device", "hands_free", "conversation_silence",
                       "conversation_interrupt", "mic_yield", "stt_model", "review_before_send"}

MAX_FAILS_PER_IP = 5        # en 10 minutos
MAX_FAILS_TOTAL = 20        # en 1 hora: si alguien prueba desde muchas IP, se cierra el login un rato
_fails: list[tuple[float, str]] = []


def password() -> str:
    import os

    return os.getenv("MIMIR_REMOTE_PASSWORD", "").strip()


def enabled() -> bool:
    return len(password()) >= 8


def is_local(request) -> bool:
    """¿La petición viene del propio PC y no a través de un túnel (Tailscale, proxy)?"""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
    if host not in LOCAL_HOSTS:
        return False
    proxied = ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip")
    if any(request.headers.get(h) for h in proxied) or any(h.lower().startswith("tailscale-") for h in request.headers):
        return False  # llegó por un túnel o proxy (tailscale serve, Caddy, nginx…): es remoto
    client = request.client.host if request.client else ""
    return client in {"127.0.0.1", "::1"}


def client_ip(request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() or (request.client.host if request.client else "?"))


# ---------------------------------------------------------------- sesiones

def _load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict):
    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(device: str) -> str:
    token = secrets.token_urlsafe(32)
    with _lock:
        data = _load()
        now = time.time()
        data = {k: v for k, v in data.items() if v.get("expires", 0) > now}  # limpia las caducadas
        data[_hash(token)] = {"created": now, "expires": now + SESSION_DAYS * 86400,
                              "device": device[:120], "last": now}
        _save(data)
    return token


def valid(token: str | None) -> bool:
    if not token:
        return False
    h = _hash(token)
    with _lock:
        data = _load()
        s = data.get(h)
        if not s or s.get("expires", 0) < time.time():
            return False
        if time.time() - s.get("last", 0) > 3600:  # anotamos el último uso como mucho cada hora
            s["last"] = time.time()
            _save(data)
    return True


def revoke(token: str | None):
    if not token:
        return
    with _lock:
        data = _load()
        if data.pop(_hash(token), None) is not None:
            _save(data)


def revoke_all() -> int:
    with _lock:
        n = len(_load())
        _save({})
    return n


def sessions() -> list[dict]:
    return [{"device": v.get("device", ""), "created": v.get("created"), "last": v.get("last")}
            for v in _load().values() if v.get("expires", 0) > time.time()]


# ---------------------------------------------------------------- login

def check_password(given: str, ip: str) -> tuple[bool, str]:
    now = time.time()
    global _fails
    _fails = [(t, i) for t, i in _fails if now - t < 3600]
    if not enabled():
        return False, "El acceso remoto está desactivado: falta MIMIR_REMOTE_PASSWORD en el .env del PC."
    if sum(1 for t, i in _fails if i == ip and now - t < 600) >= MAX_FAILS_PER_IP:
        return False, "Demasiados intentos. Espera 10 minutos."
    if len(_fails) >= MAX_FAILS_TOTAL:
        return False, "El inicio de sesión está bloqueado temporalmente por demasiados intentos."
    if hmac.compare_digest(given.encode(), password().encode()):
        return True, ""
    _fails.append((now, ip))
    log.warning("Contraseña remota incorrecta desde %s", ip)
    time.sleep(1)  # frena los intentos automáticos
    return False, "Contraseña incorrecta."


def needs_session(path: str) -> bool:
    return path not in PUBLIC and not path.startswith(PUBLIC_PREFIXES)


def local_only(path: str) -> bool:
    return path.startswith(LOCAL_ONLY_PREFIXES)
