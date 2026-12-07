"""Spotify (API oficial, cuenta Premium): tus gustos, playlists y control de la música.

- Inicio de sesión con OAuth + PKCE: solo hace falta el Client ID (sin secreto).
- El token se guarda en data/spotify_token.json y se renueva solo.
- Usa solo endpoints disponibles en Development Mode tras los cambios de 2026
  (/playlists/{id}/items, POST /me/playlists, búsqueda con máx. 10 resultados…).
"""

import base64
import hashlib
import json
import logging
import secrets
import time
from urllib.parse import urlencode

import httpx

from . import config, settings

log = logging.getLogger("mimir.spotify")

TOKEN_PATH = config.DATA_DIR / "spotify_token.json"
API = "https://api.spotify.com/v1"
SCOPES = " ".join([
    "user-read-currently-playing", "user-read-playback-state", "user-modify-playback-state",
    "user-read-recently-played", "user-top-read", "user-library-read",
    "playlist-read-private", "playlist-read-collaborative",
    "playlist-modify-private", "playlist-modify-public",
])


def redirect_uri() -> str:
    # Spotify exige 127.0.0.1 (no "localhost") para direcciones locales.
    return f"http://127.0.0.1:{config.PORT}/api/spotify/callback"


def configured() -> bool:
    return bool(config.SPOTIFY_CLIENT_ID)


def connected() -> bool:
    return configured() and TOKEN_PATH.exists()


# ---------------------------------------------------------------- OAuth PKCE

_pending: dict[str, str] = {}  # state -> code_verifier


def login_url() -> str:
    verifier = secrets.token_urlsafe(64)[:100]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _pending[state] = verifier
    return "https://accounts.spotify.com/authorize?" + urlencode({
        "client_id": config.SPOTIFY_CLIENT_ID, "response_type": "code",
        "redirect_uri": redirect_uri(), "scope": SCOPES, "state": state,
        "code_challenge_method": "S256", "code_challenge": challenge,
    })


def _save_token(data: dict):
    old = _load_token()
    token = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or old.get("refresh_token"),
        "expires_at": time.time() + int(data.get("expires_in", 3600)) - 60,
    }
    TOKEN_PATH.write_text(json.dumps(token), encoding="utf-8")


def _load_token() -> dict:
    try:
        return json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def finish_login(code: str, state: str):
    verifier = _pending.pop(state, None)
    if not verifier:
        raise RuntimeError("La sesión de inicio caducó; vuelve a pulsar «Conectar Spotify».")
    r = httpx.post("https://accounts.spotify.com/api/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
        "client_id": config.SPOTIFY_CLIENT_ID, "code_verifier": verifier,
    }, timeout=20)
    r.raise_for_status()
    _save_token(r.json())


def logout():
    TOKEN_PATH.unlink(missing_ok=True)


def _access_token() -> str:
    tok = _load_token()
    if not tok:
        raise RuntimeError("Spotify no está conectado. Conéctalo en ⚡ Habilidades.")
    if time.time() >= tok.get("expires_at", 0):
        r = httpx.post("https://accounts.spotify.com/api/token", data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
            "client_id": config.SPOTIFY_CLIENT_ID,
        }, timeout=20)
        if r.status_code in (400, 401):
            logout()
            raise RuntimeError("La sesión de Spotify caducó; vuelve a conectarlo en ⚡ Habilidades.")
        r.raise_for_status()
        _save_token(r.json())
        tok = _load_token()
    return tok["access_token"]


class SpotifyError(Exception):
    pass


def api(method: str, path: str, params: dict | None = None, body: dict | None = None):
    r = httpx.request(method, API + path, params=params, json=body, timeout=20,
                      headers={"Authorization": f"Bearer {_access_token()}"})
    if r.status_code == 204 or not r.content:
        return None
    if r.status_code == 429:
        raise SpotifyError(f"Spotify pide esperar {r.headers.get('Retry-After', 'unos')} segundos (límite de uso).")
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
            msg, reason = err.get("message", r.text), err.get("reason", "")
        except Exception:
            msg, reason = r.text, ""
        raise SpotifyError(f"{r.status_code} {reason or msg}".strip())
    return r.json()


# ---------------------------------------------------------------- utilidades

def _track(t: dict | None) -> dict | None:
    if not t:
        return None
    return {
        "cancion": t.get("name"),
        "artistas": ", ".join(a["name"] for a in t.get("artists", [])),
        "album": (t.get("album") or {}).get("name"),
        "uri": t.get("uri"),
        "url": (t.get("external_urls") or {}).get("spotify"),
    }


def _item(entry: dict) -> dict | None:
    # Tras 2026 los elementos de playlist usan "item" (antes "track").
    return entry.get("item") or entry.get("track")


_now_cache = {"t": 0.0, "data": None}


def now_playing(cache_seconds: float = 30) -> dict | None:
    if time.time() - _now_cache["t"] < cache_seconds:
        return _now_cache["data"]
    data = api("GET", "/me/player/currently-playing")
    info = None
    if data and data.get("item"):
        info = {**_track(data["item"]), "sonando": bool(data.get("is_playing"))}
    _now_cache.update(t=time.time(), data=info)
    return info


def _first_device() -> str | None:
    devices = (api("GET", "/me/player/devices") or {}).get("devices", [])
    active = [d for d in devices if d.get("is_active")]
    pick = (active or devices or [None])[0]
    return pick["id"] if pick else None


def _with_device(method: str, path: str, params: dict | None = None, body: dict | None = None):
    """Si no hay reproductor activo, usa el primer dispositivo disponible."""
    try:
        return api(method, path, params, body)
    except SpotifyError as e:
        if "404" not in str(e) and "NO_ACTIVE_DEVICE" not in str(e):
            raise
        device = _first_device()
        if not device:
            raise SpotifyError("No hay ningún Spotify abierto. Abre la app de Spotify (PC o móvil) y vuelve a intentarlo.")
        return api(method, path, {**(params or {}), "device_id": device}, body)


# ---------------------------------------------------------------- herramientas para Mimir

def _safe(fn):
    def wrapper(**kwargs):
        try:
            return fn(**kwargs)
        except (SpotifyError, RuntimeError) as e:
            return {"error": str(e)}
        except httpx.HTTPError as e:
            return {"error": f"Sin conexión con Spotify ({type(e).__name__})"}
    wrapper.__name__ = fn.__name__
    return wrapper


@_safe
def tool_que_suena() -> dict:
    info = now_playing(cache_seconds=0)
    return info or {"nota": "No está sonando nada en Spotify ahora mismo."}


@_safe
def tool_mis_gustos(periodo: str = "medio") -> dict:
    rango = {"corto": "short_term", "medio": "medium_term", "largo": "long_term"}.get(periodo, "medium_term")
    artists = (api("GET", "/me/top/artists", {"time_range": rango, "limit": 20}) or {}).get("items", [])
    tracks = (api("GET", "/me/top/tracks", {"time_range": rango, "limit": 20}) or {}).get("items", [])
    recent = (api("GET", "/me/player/recently-played", {"limit": 20}) or {}).get("items", [])
    genres: dict[str, int] = {}
    for a in artists:
        for g in a.get("genres", []):
            genres[g] = genres.get(g, 0) + 1
    top_genres = sorted(genres, key=genres.get, reverse=True)[:12]
    return {
        "periodo": {"short_term": "últimas 4 semanas", "medium_term": "últimos 6 meses",
                    "long_term": "todo el tiempo"}[rango],
        "artistas_top": [a["name"] for a in artists],
        "generos_frecuentes": top_genres or "Spotify ya no los proporciona: dedúcelos tú por los artistas.",
        "canciones_top": [f"{t['name']} — {', '.join(x['name'] for x in t['artists'])}" for t in tracks],
        "escuchado_recientemente": [f"{r['track']['name']} — {', '.join(x['name'] for x in r['track']['artists'])}"
                                    for r in recent if r.get("track")],
    }


@_safe
def tool_mis_playlists() -> dict:
    items = (api("GET", "/me/playlists", {"limit": 50}) or {}).get("items", [])
    out = []
    for p in items:
        total = (p.get("items") or p.get("tracks") or {}).get("total")
        out.append({"id": p["id"], "nombre": p["name"], "canciones": total,
                    "propia": (p.get("owner") or {}).get("id") == _me_id()})
    return {"playlists": out}


_me = {"id": None}


def _me_id() -> str | None:
    if not _me["id"]:
        _me["id"] = (api("GET", "/me") or {}).get("id")
    return _me["id"]


@_safe
def tool_ver_playlist(id: str) -> dict:
    data = api("GET", f"/playlists/{id}/items", {"limit": 50}) or {}
    songs = [_track(_item(e)) for e in data.get("items", [])]
    return {"canciones": [f"{s['cancion']} — {s['artistas']}" for s in songs if s],
            "nota": "Solo se pueden leer playlists propias o colaborativas (limitación de Spotify)."}


@_safe
def tool_buscar(consulta: str, tipo: str = "track") -> dict:
    tipo = tipo if tipo in ("track", "artist", "album", "playlist") else "track"
    data = api("GET", "/search", {"q": consulta, "type": tipo, "limit": 5}) or {}
    items = (data.get(tipo + "s") or {}).get("items", [])
    if tipo == "track":
        return {"resultados": [_track(t) for t in items if t]}
    return {"resultados": [{"nombre": i.get("name"), "uri": i.get("uri"),
                            "url": (i.get("external_urls") or {}).get("spotify")} for i in items if i]}


@_safe
def tool_reproducir(consulta: str = "", uri: str = "", tipo: str = "track") -> dict:
    if not uri:
        if not consulta:
            _with_device("PUT", "/me/player/play")
            return {"ok": True, "accion": "reanudado"}
        found = tool_buscar(consulta=consulta, tipo=tipo).get("resultados") or []
        if not found:
            return {"error": f"No encontré «{consulta}» en Spotify."}
        uri = found[0]["uri"]
        label = found[0].get("cancion") or found[0].get("nombre")
    else:
        label = uri
    body = {"uris": [uri]} if ":track:" in uri else {"context_uri": uri}
    _with_device("PUT", "/me/player/play", body=body)
    _now_cache["t"] = 0
    return {"ok": True, "reproduciendo": label, "uri": uri}


@_safe
def tool_control(accion: str, volumen: int | None = None) -> dict:
    acciones = {
        "pausa": ("PUT", "/me/player/pause", None),
        "reanudar": ("PUT", "/me/player/play", None),
        "siguiente": ("POST", "/me/player/next", None),
        "anterior": ("POST", "/me/player/previous", None),
        "volumen": ("PUT", "/me/player/volume", {"volume_percent": max(0, min(int(volumen or 50), 100))}),
    }
    if accion not in acciones:
        return {"error": f"Acción no válida: {accion}"}
    method, path, params = acciones[accion]
    _with_device(method, path, params)
    _now_cache["t"] = 0
    return {"ok": True, "accion": accion}


@_safe
def tool_en_cola(consulta: str) -> dict:
    found = tool_buscar(consulta=consulta, tipo="track").get("resultados") or []
    if not found:
        return {"error": f"No encontré «{consulta}»."}
    _with_device("POST", "/me/player/queue", {"uri": found[0]["uri"]})
    return {"ok": True, "en_cola": f"{found[0]['cancion']} — {found[0]['artistas']}"}


@_safe
def tool_crear_playlist(nombre: str, canciones: list, descripcion: str = "") -> dict:
    uris, missing = [], []
    for c in canciones[:50]:
        found = (api("GET", "/search", {"q": c, "type": "track", "limit": 1}) or {}).get("tracks", {}).get("items", [])
        if found:
            uris.append(found[0]["uri"])
        else:
            missing.append(c)
    if not uris:
        return {"error": "No encontré ninguna de esas canciones en Spotify."}
    pl = api("POST", "/me/playlists", body={"name": nombre, "description": descripcion or "Creada por Mimir",
                                             "public": False})
    api("POST", f"/playlists/{pl['id']}/items", body={"uris": uris})
    return {"ok": True, "playlist": nombre, "canciones_añadidas": len(uris), "no_encontradas": missing,
            "url": (pl.get("external_urls") or {}).get("spotify"), "uri": pl.get("uri")}


def context_line() -> str:
    """Línea para el prompt: qué está sonando ahora (si Spotify está conectado)."""
    if not connected() or not settings.get()["music_suggestions"]:
        return ""
    try:
        info = now_playing()
    except Exception:
        return ""
    if not info or not info.get("sonando"):
        return ""
    return (f"Ahora mismo {config.USER_NAME or 'el usuario'} está escuchando en Spotify: "
            f"«{info['cancion']}» de {info['artistas']}. Puedes comentarlo de pasada si viene al caso "
            f"(sin forzarlo ni repetirlo en cada mensaje).")


def declarations() -> list[dict]:
    if not connected():
        return []
    obj = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}
    return [
        {"name": "spotify_que_suena", "description": "Qué canción está sonando ahora en Spotify.",
         "parameters_json_schema": obj({})},
        {"name": "spotify_mis_gustos", "description": "Gustos musicales del usuario: artistas y canciones top, "
         "géneros frecuentes y lo escuchado recientemente. Úsala para recomendar música con criterio.",
         "parameters_json_schema": obj({"periodo": {"type": "string", "enum": ["corto", "medio", "largo"],
                                                    "description": "corto=4 semanas, medio=6 meses, largo=siempre"}})},
        {"name": "spotify_mis_playlists", "description": "Lista las playlists del usuario (id, nombre, nº de canciones).",
         "parameters_json_schema": obj({})},
        {"name": "spotify_ver_playlist", "description": "Canciones de una playlist (propia o colaborativa) por su id.",
         "parameters_json_schema": obj({"id": {"type": "string"}}, ["id"])},
        {"name": "spotify_buscar", "description": "Busca en Spotify canciones, artistas, álbumes o playlists.",
         "parameters_json_schema": obj({"consulta": {"type": "string"},
                                        "tipo": {"type": "string", "enum": ["track", "artist", "album", "playlist"]}},
                                       ["consulta"])},
        {"name": "spotify_reproducir", "description": "Reproduce en Spotify una canción, álbum, artista o playlist "
         "(por búsqueda o por uri). Sin argumentos, reanuda la música.",
         "parameters_json_schema": obj({"consulta": {"type": "string"}, "uri": {"type": "string"},
                                        "tipo": {"type": "string", "enum": ["track", "artist", "album", "playlist"]}})},
        {"name": "spotify_control", "description": "Controla la reproducción: pausa, reanudar, siguiente, anterior o volumen.",
         "parameters_json_schema": obj({"accion": {"type": "string",
                                                   "enum": ["pausa", "reanudar", "siguiente", "anterior", "volumen"]},
                                        "volumen": {"type": "integer", "description": "0-100, solo para 'volumen'"}},
                                       ["accion"])},
        {"name": "spotify_en_cola", "description": "Añade una canción a la cola de reproducción.",
         "parameters_json_schema": obj({"consulta": {"type": "string"}}, ["consulta"])},
        {"name": "spotify_crear_playlist", "description": "Crea una playlist privada en la cuenta del usuario con "
         "las canciones indicadas ('Canción - Artista'). Úsala para materializar tus recomendaciones; "
         "confirma antes con el usuario qué quiere.",
         "parameters_json_schema": obj({"nombre": {"type": "string"}, "descripcion": {"type": "string"},
                                        "canciones": {"type": "array", "items": {"type": "string"}}},
                                       ["nombre", "canciones"])},
    ]


DECLARATIONS = []
FUNCTIONS = {
    "spotify_que_suena": tool_que_suena, "spotify_mis_gustos": tool_mis_gustos,
    "spotify_mis_playlists": tool_mis_playlists, "spotify_ver_playlist": tool_ver_playlist,
    "spotify_buscar": tool_buscar, "spotify_reproducir": tool_reproducir, "spotify_control": tool_control,
    "spotify_en_cola": tool_en_cola, "spotify_crear_playlist": tool_crear_playlist,
}
