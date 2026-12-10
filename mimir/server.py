"""Servidor web local de Mimir (FastAPI)."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, events, learning, memory, personality, remote, settings
from .brain import get_brain

log = logging.getLogger("mimir.server")


@asynccontextmanager
async def lifespan(app):
    events.bind(asyncio.get_running_loop())
    from . import commitments, drift, mail, reminders

    from . import documents, news, profile, worksession

    # Etapa de entrenamiento: si quedó alguna conversación suelta, se une al chat único.
    try:
        memory.merge_into_main()
    except Exception:
        log.exception("No se pudo unir las conversaciones al chat único")
    reminders.start()   # vigilante de recordatorios
    commitments.start() # seguimiento de compromisos (te pide cuentas al vencer)
    drift.start()       # balance semanal: prioridades vs. tiempo real
    from . import micguard

    micguard.start()    # cede el micrófono a Discord/Meet/Teams… y lo retoma al terminar
    mail.start()        # vigilante de Gmail (solo actúa si está configurado)
    from . import gcal

    gcal.start()        # avisos antes de cada evento de Google Calendar (si está conectado)
    from . import atomo

    atomo.start()       # Átomo: mantiene al día el núcleo MIMIR y las notas de cada proyecto
    worksession.start() # bitácora silenciosa de sesiones en VS Code
    news.start()        # noticias importantes (en hibernación o si las activas)
    documents.start()   # índice local de las carpetas autorizadas (solo lectura)
    if settings.get()["wake_word"] and not profile.hibernating():  # hibernación: micrófono apagado
        from . import voice

        voice.wake.set_enabled(True)
    yield


app = FastAPI(title="M.I.M.I.R", lifespan=lifespan)
memory.init()
_last = {"mode": "general", "web": False}  # último modo usado en la ventana principal


class TTSIn(BaseModel):
    text: str
    preview: dict | None = None  # ajustes de voz a probar sin guardarlos


class FactIn(BaseModel):
    category: str = "contexto"
    content: str
    project: str | None = None
    importance: int = 2


class FactPatch(BaseModel):
    category: str | None = None
    content: str | None = None
    project: str | None = None
    importance: int | None = None


class ChatRequest(BaseModel):
    message: str
    conversation_id: int | None = None
    mode: str = "general"
    web_search: bool = False
    conversation: bool = False  # modo concentración: respuestas cortas para voz
    hidden: bool = False  # mensaje que Mimir ve pero la interfaz no muestra (p. ej. arrancar la bienvenida)


@app.get("/")
def index():
    return FileResponse(config.WEB_DIR / "index.html")


# ---------------------------------------------------------------- acceso remoto (celular)

@app.middleware("http")
async def remote_guard(request: Request, call_next):
    """Desde el PC, todo como siempre; desde fuera (celular por Tailscale), con sesión y límites."""
    if remote.is_local(request):
        return await call_next(request)
    path = request.url.path
    if remote.needs_session(path) and not remote.valid(request.cookies.get(remote.COOKIE)):
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Inicia sesión en Mimir."}, status_code=401)
        return RedirectResponse("/login")
    if remote.local_only(path):
        return JSONResponse({"detail": "Esto solo se puede hacer desde el PC."}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def no_stale_ui(request: Request, call_next):
    """La interfaz siempre se revalida (ETag): así el celular ve los cambios sin borrar caché."""
    response = await call_next(request)
    path = request.url.path
    if (path in ("/", "/login") or path.startswith("/static/")) and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/login")
def login_page():
    return FileResponse(config.WEB_DIR / "login.html")


@app.post("/api/remote/login")
async def remote_login(request: Request, body: dict):
    ok, error = await asyncio.to_thread(remote.check_password, str(body.get("password", "")), remote.client_ip(request))
    if not ok:
        raise HTTPException(401, error)
    token = remote.create_session(str(body.get("device") or request.headers.get("user-agent", "")))
    log.info("Nueva sesión remota desde %s", remote.client_ip(request))
    resp = JSONResponse({"ok": True})
    resp.set_cookie(remote.COOKIE, token, max_age=remote.SESSION_DAYS * 86400, httponly=True,
                    secure=True, samesite="lax", path="/")
    return resp


@app.post("/api/remote/logout")
def remote_logout(request: Request):
    remote.revoke(request.cookies.get(remote.COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(remote.COOKIE, path="/")
    return resp


@app.get("/api/remote/sessions")
def remote_sessions():
    return {"enabled": remote.enabled(), "sessions": remote.sessions()}


@app.delete("/api/remote/sessions")
def remote_revoke_all():
    return {"revoked": remote.revoke_all()}


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(config.WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # Desde la raíz, para que controle toda la app.
    return FileResponse(config.WEB_DIR / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/orb")
def orb_page():
    return FileResponse(config.WEB_DIR / "orb.html")


@app.get("/api/info")
def info(request: Request):
    return {
        "remote": not remote.is_local(request),
        "model": config.MODEL,
        "user": config.USER_NAME,
        "modes": {k: v["label"] for k, v in personality.MODES.items()},
        "has_key": bool(config.GEMINI_API_KEY) and config.GEMINI_API_KEY != "pega_tu_clave_aqui",
        "desktop": desktop_show is not None,
        "voice": config.VOICE,
        "last_mode": _last["mode"],
        "last_web": _last["web"],
        "voice_owner": _voice_owner(),
        "conversation_state": _conversation_state(),
        "profile": _profile().current,
        "start_ui": _profile().take_start_ui(),  # solo la primera vez tras el arranque
        "main_conversation": memory.main_conversation_id(),
        "welcome": _welcome_status(),
    }


def _welcome_status() -> str:
    from . import welcome

    try:
        return welcome.status()
    except Exception as e:
        log.warning("Bienvenida: no pude leer el estado: %s", e)
        return "hecha"


@app.post("/api/welcome/start")
def welcome_start():
    from . import welcome

    welcome.start()
    return {"ok": True, "message": welcome.START_MESSAGE}


@app.post("/api/welcome/skip")
def welcome_skip():
    from . import welcome

    welcome.skip()
    return {"ok": True}


def _profile():
    from . import profile

    return profile


def _conversation_state() -> str:
    import sys

    v = sys.modules.get("mimir.voice")
    if not v or not v.conversation.running:
        return "off"
    return "muted" if v.conversation.muted else v.conversation.current_state


def _voice_owner() -> str:
    import sys

    v = sys.modules.get("mimir.voice")  # no cargamos la voz solo para esto
    return v.owner if v else "main"


@app.get("/api/conversations")
def conversations():
    return memory.list_conversations()


@app.get("/api/conversations/{conv_id}")
def conversation(conv_id: int):
    if not memory.conversation_exists(conv_id):
        raise HTTPException(404, "Conversación no encontrada")
    return memory.get_messages(conv_id, include_hidden=False)


@app.get("/api/chat/main")
def main_chat(limit: int = 200):
    """El chat único: los últimos mensajes visibles."""
    cid = memory.main_conversation_id()
    return {"conversation_id": cid, "messages": memory.get_messages(cid, limit=limit, include_hidden=False)}


@app.delete("/api/conversations/{conv_id}")
def delete(conv_id: int):
    memory.delete_conversation(conv_id)
    return {"ok": True}


# ---------------------------------------------------------------- eventos y voz

@app.get("/api/events")
async def event_stream():
    async def gen():
        async for ev in events.subscribe():
            if ev is None:
                yield ": ping\n\n"
            else:
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.post("/api/voice/listen")
def voice_listen():
    from . import voice

    return {"state": voice.listener.toggle()}


@app.post("/api/voice/conversation")
def voice_conversation(body: dict):
    """Inicia/termina el modo concentración. body: {"on": bool} (sin "on" = alternar)."""
    from . import voice

    on = body.get("on")
    if on is None:
        on = not voice.conversation.running
    if on:
        voice.conversation.start()
    else:
        voice.conversation.stop()
    return {"on": bool(on)}


@app.post("/api/voice/conversation/resume")
def voice_conversation_resume():
    from . import voice

    voice.conversation.resume()
    return {"ok": True}


@app.post("/api/voice/conversation/mute")
def voice_conversation_mute(body: dict):
    from . import voice

    voice.conversation.set_muted(bool(body.get("muted")))
    return {"muted": voice.conversation.muted}


MAX_CLIP_BYTES = 8 * 1024 * 1024  # ~ varios minutos de audio comprimido


def _decode_clip(data: bytes, rate: int):
    """Cualquier formato (webm/ogg/mp4/wav) -> float32 mono a `rate` Hz, con PyAV."""
    import io

    import av
    import numpy as np

    out = []
    with av.open(io.BytesIO(data)) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in container.decode(audio=0):
            for f in resampler.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
        for f in resampler.resample(None):  # vacía lo que quedó en el resampler
            out.append(f.to_ndarray().reshape(-1))
    if not out:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(out).astype(np.float32) / 32768.0


@app.post("/api/transcribe")
async def transcribe_clip(request: Request):
    """Llamada desde el celular: recibe un trozo de audio (webm/ogg/mp4) y lo pasa por el Whisper
    de Mimir. No toca el micrófono del PC; funciona en cualquier navegador (también Brave)."""
    from starlette.concurrency import run_in_threadpool

    data = await request.body()
    if not data:
        raise HTTPException(400, "Audio vacío")
    if len(data) > MAX_CLIP_BYTES:
        raise HTTPException(413, "Audio demasiado largo")

    def work() -> str:
        from . import voice

        audio = _decode_clip(data, voice.RATE)
        if len(audio) < voice.RATE * 0.3:
            return ""
        text = voice.listener.transcribe(audio)
        return "" if not text or voice._is_hallucination(text, audio) else text

    try:
        return {"text": await run_in_threadpool(work)}
    except Exception as e:
        log.warning("Transcripción remota falló: %s", e)
        raise HTTPException(422, "No pude entender ese audio")


# ---------------------------------------------------------------- habilidades

@app.get("/api/skills")
def skills_status():
    from . import mail, reminders, spotify

    reminders.init()
    items = reminders.list_pending()
    sp = {"configured": spotify.configured(), "connected": spotify.connected(),
          "redirect_uri": spotify.redirect_uri(), "now": None, "error": ""}
    if sp["connected"]:
        try:
            sp["now"] = spotify.now_playing()
        except Exception as e:
            sp["error"] = str(e)
    return {
        "reminders": [{"id": r["id"], "text": r["text"], "when": reminders.human_time(r["due_at"]),
                       "recurrence": r["recurrence"]} for r in items],
        "mail": mail.status(),
        "spotify": sp,
        "settings": {k: settings.get()[k] for k in ("mail_notify", "mail_check_minutes", "music_suggestions")},
    }


@app.get("/api/work")
def work_today():
    from . import worksession

    out = []
    for s in worksession.today():
        st = s["stats"]
        out.append({
            "id": s["id"], "start": s["started_at"], "end": s["ended_at"],
            "minutes": round(st.get("focused", 0) / 60),
            "projects": {k: round(v / 60) for k, v in sorted(st.get("projects", {}).items(),
                                                              key=lambda x: -x[1]) if v >= 60},
            "notes": s["notes"],
        })
    return {"sessions": out, "active": worksession.tracker.session is not None,
            "enabled": settings.get()["work_tracking"]}


@app.post("/api/work/night")
def work_night():
    """Lanza la Luz Nocturna (normalmente se pide por voz)."""
    from . import voice, worksession

    worksession.start_night_review(voice.owner)
    return {"ok": True}


# ---------------------------------------------------------------- entrenamiento y carpetas

@app.get("/api/training")
def training_status():
    from . import documents, training

    return {"areas": training.state(), "progress": training.progress(), "docs": documents.status()}


@app.delete("/api/training/{area}")
def training_reset(area: str):
    from . import training

    training.reset_area(area)
    return {"ok": True}


@app.post("/api/docs/folders")
async def docs_add(body: dict):
    """body: {"path": "..."} o {"pick": true} para abrir el selector de carpetas de Windows."""
    from . import documents

    path = (body.get("path") or "").strip()
    if body.get("pick"):
        path = await asyncio.to_thread(documents.pick_folder)
        if not path:
            return {"cancelled": True}
    try:
        added = documents.add_folder(path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"added": added, **documents.status()}


@app.delete("/api/docs/folders")
def docs_remove(body: dict):
    from . import documents

    documents.remove_folder(body.get("path", ""))
    return documents.status()


@app.post("/api/docs/reindex")
def docs_reindex():
    from . import documents

    documents.reindex()
    return {"ok": True}


@app.get("/api/commitments")
def commitments_list():
    from . import commitments

    commitments.init()
    return {"pending": [commitments.public(c) for c in commitments.list_pending()],
            "closed": [commitments.public(c) for c in commitments.list_recent_closed()],
            "stats": commitments.stats()}


@app.post("/api/commitments/{cid}")
def commitments_update(cid: int, body: dict):
    """body: {"estado": "hecho"|"descartado"|"pendiente"} o {"estado": "movido", "dias": 1} / {"nueva_fecha": ...}."""
    from datetime import date, timedelta

    from . import commitments

    estado = body.get("estado", "")
    fecha = body.get("nueva_fecha", "")
    if estado == "movido" and not fecha:
        fecha = (date.today() + timedelta(days=int(body.get("dias", 1)))).isoformat()
    r = commitments.tool_actualizar(cid, estado, fecha)
    if "error" in r:
        raise HTTPException(400, r["error"])
    return r


@app.get("/api/drift")
def drift_status():
    from . import drift

    cmp_ = drift.compare(drift.activity(7))
    last = drift.last_report()
    return {"compare": cmp_, "priorities": drift.priorities(),
            "last_report": {"created_at": last["created_at"]} if last else None,
            "settings": {k: settings.get()[k] for k in ("drift_weekly", "drift_day")}}


@app.post("/api/drift/report")
def drift_report():
    from . import drift

    drift.start_report(7)
    return {"ok": True}


@app.delete("/api/drift/priorities")
def drift_clear():
    from . import drift

    drift.PATH.unlink(missing_ok=True)
    drift._cache.clear()
    return {"ok": True}


@app.delete("/api/reminders/{rid}")
def cancel_reminder(rid: int):
    from . import reminders

    reminders.set_status(rid, "cancelled")
    return {"ok": True}


@app.post("/api/reminders/{rid}/snooze")
def snooze_reminder(rid: int, body: dict):
    from . import reminders

    r = reminders.snooze(rid, int(body.get("minutes", 10)))
    return {"ok": bool(r), "when": reminders.human_time(r["due_at"]) if r else None}


@app.post("/api/mail/check")
def mail_check():
    from . import mail

    if not mail.configured():
        raise HTTPException(400, "Gmail no está configurado")
    try:
        items = mail.check_now()
    except Exception as e:
        raise HTTPException(502, f"No pude revisar Gmail: {e}")
    return {"new": len(items), **mail.status()}


@app.get("/api/spotify/login")
def spotify_login():
    from fastapi.responses import RedirectResponse

    from . import spotify

    if not spotify.configured():
        raise HTTPException(400, "Falta SPOTIFY_CLIENT_ID en el archivo .env")
    return RedirectResponse(spotify.login_url())


@app.get("/api/spotify/callback")
def spotify_callback(code: str = "", state: str = "", error: str = ""):
    from fastapi.responses import HTMLResponse

    from . import spotify

    def page(title, msg):
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>Mimir · Spotify</title>"
            "<body style='background:#050b14;color:#d6e7f5;font:16px system-ui;display:grid;"
            "place-items:center;height:100vh;margin:0'><div style='text-align:center'>"
            f"<h2 style='color:#35d0ff'>{title}</h2><p>{msg}</p></div></body>")

    if error:
        return page("Conexión cancelada", f"Spotify respondió: {error}. Puedes cerrar esta pestaña.")
    try:
        spotify.finish_login(code, state)
    except Exception as e:
        return page("No se pudo conectar", str(e))
    events.publish({"type": "skills_changed"})
    return page("✅ Spotify conectado", "Ya puedes cerrar esta pestaña y volver con Mimir.")


@app.post("/api/spotify/logout")
def spotify_logout():
    from . import spotify

    spotify.logout()
    return {"ok": True}


# ---------------------------------------------------------------- tareas por proyecto

@app.get("/api/tasks")
def tasks_list():
    from . import tasks

    return {"pending": [tasks.public(t) for t in tasks.list_tasks()],
            "done": [tasks.public(t) for t in tasks.list_recent_done(days=3, limit=10)],
            "projects": tasks.projects()}


@app.post("/api/tasks")
def tasks_create(body: dict):
    from . import tasks

    try:
        t, created = tasks.create(body.get("titulo", ""), body.get("proyecto"), body.get("prioridad", "media"),
                                  body.get("fecha", ""), body.get("notas", ""), source="ui")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "created": created, "tarea": tasks.public(t)}


@app.post("/api/tasks/{tid}")
def tasks_update(tid: int, body: dict):
    from . import tasks

    try:
        t = tasks.update(tid, body.get("estado"), body.get("prioridad"), body.get("fecha"),
                         body.get("titulo"), body.get("proyecto"), body.get("notas"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not t:
        raise HTTPException(404, "No existe esa tarea")
    return {"ok": True, "tarea": tasks.public(t)}


# ---------------------------------------------------------------- Átomo (red de notas)

@app.get("/api/atomo/graph")
def atomo_graph(sync: bool = True):
    from . import atomo

    if sync:
        try:
            atomo.sync()  # como mucho cada 5 min; rápido si no hay cambios
        except Exception as e:
            log.warning("Átomo: no se pudo sincronizar: %s", e)
    return atomo.graph()


@app.post("/api/atomo/sync")
def atomo_sync():
    from . import atomo

    return atomo.sync(force=True)


@app.get("/api/atomo/note")
def atomo_note(title: str):
    from . import atomo

    n = atomo.read(title)
    if not n:
        raise HTTPException(404, "No existe esa nota")
    return {"title": n["title"], "content": n["content"], "tipo": n["tipo"],
            "links": atomo.links_in(n["body"]), "backlinks": atomo.backlinks(n["title"]),
            "updated": n["updated"]}


@app.post("/api/atomo/note")
def atomo_create(body: dict):
    from . import atomo

    try:
        n = atomo.create(body.get("title", ""), body.get("body", ""), body.get("tipo", "nota"),
                         body.get("related") or [], by="usuario")
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"title": n["title"]}


@app.put("/api/atomo/note")
def atomo_save(body: dict):
    from . import atomo

    try:
        n = atomo.save(body.get("title", ""), body.get("content", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"title": n["title"], "links": atomo.links_in(n["body"])}


@app.delete("/api/atomo/note")
def atomo_delete(title: str):
    from . import atomo

    try:
        return {"ok": atomo.trash(title)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/atomo/open-folder")
def atomo_open_folder():
    import os

    from . import atomo

    atomo._ensure()
    os.startfile(atomo.VAULT)  # abre la carpeta en el Explorador (Obsidian puede usarla como bóveda)
    return {"ok": True, "path": str(atomo.VAULT)}


# ---------------------------------------------------------------- Google Calendar

@app.get("/api/calendar")
def calendar_status():
    from datetime import date

    from . import gcal

    out = {"configured": gcal.configured(), "connected": gcal.connected(),
           "redirect_uri": gcal.redirect_uri(), "events": [], "drafts": gcal.drafts(), "error": ""}
    if out["connected"]:
        try:
            s, _ = gcal._day_bounds(date.today())
            from datetime import timedelta

            out["events"] = [gcal.public(e) for e in gcal.events_between(s, s + timedelta(days=2))]
        except Exception as e:
            out["error"] = str(e)
    return out


@app.get("/api/calendar/login")
def calendar_login():
    from . import gcal

    if not gcal.configured():
        raise HTTPException(400, "Faltan GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en el archivo .env")
    return RedirectResponse(gcal.login_url())


@app.get("/api/calendar/callback")
def calendar_callback(code: str = "", state: str = "", error: str = ""):
    from fastapi.responses import HTMLResponse

    from . import gcal

    def page(title, msg):
        import html

        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>Mimir · Google Calendar</title>"
            "<body style='background:#050b14;color:#d6e7f5;font:16px system-ui;display:grid;"
            "place-items:center;height:100vh;margin:0'><div style='text-align:center;max-width:520px'>"
            f"<h2 style='color:#35d0ff'>{html.escape(title)}</h2><p>{html.escape(msg)}</p></div></body>")

    if error:
        return page("Conexión cancelada", f"Google respondió: {error}. Puedes cerrar esta pestaña.")
    try:
        gcal.finish_login(code, state)
    except Exception as e:
        return page("No se pudo conectar", str(e))
    events.publish({"type": "skills_changed"})
    return page("✅ Google Calendar conectado", "Ya puedes cerrar esta pestaña y volver con Mimir.")


@app.post("/api/calendar/logout")
def calendar_logout():
    from . import gcal

    gcal.logout()
    return {"ok": True}


@app.post("/api/calendar/drafts/{did}/confirm")
def calendar_confirm(did: str):
    """Solo una persona pulsando el botón confirma: Mimir no tiene herramienta para esto."""
    from . import gcal

    try:
        return gcal.confirm(did)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(502, str(e))


@app.post("/api/calendar/drafts/{did}/discard")
def calendar_discard(did: str):
    from . import gcal

    return {"ok": gcal.discard(did)}


@app.post("/api/tts")
async def tts(req: TTSIn):
    from . import tts as tts_engine

    text = req.text.strip()[:3000]
    if not text:
        raise HTTPException(400, "Texto vacío")
    try:
        audio, mime = await tts_engine.synthesize(text, req.preview)
    except Exception as e:
        log.warning("TTS falló: %s", e)
        raise HTTPException(503, f"No se pudo generar la voz: {e}")
    return Response(audio, media_type=mime)


@app.get("/api/settings")
def get_settings():
    from . import tts as tts_engine
    from . import voice

    try:
        mics = voice.input_devices()
    except Exception as e:
        log.warning("No se pudieron listar micrófonos: %s", e)
        mics = []
    return {
        "settings": settings.get(),
        "options": {
            "edge_voices": tts_engine.EDGE_VOICES,
            "piper_voices": tts_engine.piper_voices(),
            "presets": tts_engine.PRESETS,
            "mics": mics,
            "stt_models": {"base": "Rápido (base)", "small": "Preciso (small)"},
        },
        "wake_running": voice.wake.running,
        "conversation_running": voice.conversation.running,
    }


@app.patch("/api/settings")
def patch_settings(changes: dict, request: Request):
    from . import voice

    if not remote.is_local(request):  # el micrófono del PC no se toca desde el celular
        changes = {k: v for k, v in changes.items() if k not in remote.LOCAL_ONLY_SETTINGS}
    before = settings.get()
    after = settings.update(changes)
    if voice.conversation.running:
        pass  # la palabra de activación se restablece sola al terminar la conversación
    elif after["wake_word"] != before["wake_word"]:
        voice.wake.set_enabled(after["wake_word"])
    elif after["mic_device"] != before["mic_device"] and after["wake_word"]:
        voice.wake.restart()
    return {"settings": after}


# La app de escritorio asigna aquí las funciones que muestran/ocultan su ventana y el orbe.
desktop_show = None
desktop_hide = None
desktop_orb_open = None
desktop_orb_close = None


@app.post("/api/desktop/orb")
def open_orb():
    if desktop_orb_open is None:
        raise HTTPException(404, "No se está ejecutando como app de escritorio")
    desktop_orb_open()
    return {"ok": True}


@app.post("/api/desktop/orb/close")
def close_orb():
    if desktop_orb_close is None:
        raise HTTPException(404, "No se está ejecutando como app de escritorio")
    desktop_orb_close()
    return {"ok": True}


@app.post("/api/desktop/hide")
def hide_desktop_window():
    if desktop_hide is None:
        raise HTTPException(404, "No se está ejecutando como app de escritorio")
    desktop_hide()
    return {"ok": True}


@app.post("/api/desktop/show")
def show_desktop_window():
    if desktop_show is None:
        raise HTTPException(404, "No se está ejecutando como app de escritorio")
    desktop_show()
    return {"ok": True}


@app.get("/api/facts")
def facts():
    from . import relationship

    s = settings.get()
    return {
        "categories": memory.FACT_CATEGORIES,
        "facts": memory.list_facts(),
        "relationship": relationship.current(),
        "personality": {"sarcasm": s["sarcasm"], "evolve_relationship": s["evolve_relationship"]},
    }


@app.post("/api/facts")
def add_fact(f: FactIn):
    if not f.content.strip():
        raise HTTPException(400, "El hecho está vacío")
    fid = memory.add_fact(f.category, f.content, f.project, f.importance, source="manual")
    return memory.get_fact(fid)


@app.patch("/api/facts/{fact_id}")
def patch_fact(fact_id: int, f: FactPatch):
    if not memory.update_fact(fact_id, f.content, f.importance, f.category, f.project):
        raise HTTPException(404, "Hecho no encontrado")
    return memory.get_fact(fact_id)


@app.delete("/api/facts/{fact_id}")
def delete_fact(fact_id: int):
    memory.delete_fact(fact_id)
    return {"ok": True}


@app.post("/api/chat")
async def chat(req: ChatRequest):
    text = req.message.strip()
    if not text:
        raise HTTPException(400, "Mensaje vacío")
    if not req.conversation or req.mode != "general":
        _last.update(mode=req.mode, web=req.web_search)  # el orbe hereda el último modo usado

    # Etapa de entrenamiento: todo va al chat único (texto, voz, orbe, concentración).
    conv_id = memory.main_conversation_id()
    memory.add_message(conv_id, "user", text, hidden=req.hidden)

    history = memory.get_messages(conv_id, limit=config.HISTORY_LIMIT)
    system = personality.build_system_prompt(req.mode, req.conversation)

    async def events():
        def emit(obj):
            return json.dumps(obj, ensure_ascii=False) + "\n"

        yield emit({"type": "meta", "conversation_id": conv_id})
        reply, sources = [], []
        try:
            async for chunk in get_brain().stream(system, history, req.web_search, req.mode,
                                                   voice=req.conversation):
                if chunk.text:
                    reply.append(chunk.text)
                    yield emit({"type": "text", "text": chunk.text})
                if chunk.sources:
                    sources.extend(chunk.sources)
                if chunk.notice:
                    yield emit({"type": "notice", "message": chunk.notice})
        except Exception as e:  # mostramos el error en el chat en vez de romper
            yield emit({"type": "error", "message": str(e)})
        if sources:
            yield emit({"type": "sources", "sources": sources})

        full = "".join(reply)
        if sources:
            full += "\n\n**Fuentes:**\n" + "\n".join(f"- [{s['title']}]({s['url']})" for s in sources)
        if full:
            memory.add_message(conv_id, "assistant", full)
        # La respuesta ya está completa: el usuario puede seguir escribiendo
        # mientras Mimir aprende del intercambio.
        yield emit({"type": "reply_end"})

        if full:
            try:
                changes = await learning.learn(conv_id, text, "".join(reply))
                if any(changes.values()):
                    yield emit({"type": "memory", **changes})
            except Exception as e:  # aprender nunca debe romper el chat
                log.warning("No se pudo aprender de este intercambio: %s", e)
        yield emit({"type": "done"})

    return StreamingResponse(events(), media_type="application/x-ndjson")


app.mount("/static", StaticFiles(directory=config.WEB_DIR), name="static")
