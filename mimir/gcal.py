"""Google Calendar: Mimir ve tu agenda, te avisa antes de cada evento y propone eventos.

- Conexión oficial de Google (OAuth con PKCE). Tus credenciales van en .env y el token en
  data/gcal_token.json (nunca se sube a GitHub).
- Mimir NUNCA crea ni mueve eventos por su cuenta: prepara una propuesta y tú la confirmas con
  un botón (en el PC o en el celular). Tampoco borra eventos.
- Solo usa tu calendario principal (o el que indiques en GCAL_CALENDAR_ID).
"""

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

import httpx

from . import config, notify, settings

log = logging.getLogger("mimir.gcal")

TOKEN_PATH = config.DATA_DIR / "gcal_token.json"
API = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def calendar_id() -> str:
    return config.GCAL_CALENDAR_ID or "primary"


def redirect_uri() -> str:
    return f"http://127.0.0.1:{config.PORT}/api/calendar/callback"


def configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def connected() -> bool:
    return configured() and TOKEN_PATH.exists()


# ---------------------------------------------------------------- OAuth

_pending: dict[str, str] = {}  # state -> code_verifier


def login_url() -> str:
    verifier = secrets.token_urlsafe(64)[:100]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _pending[state] = verifier
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": config.GOOGLE_CLIENT_ID, "response_type": "code", "redirect_uri": redirect_uri(),
        "scope": SCOPE, "state": state, "access_type": "offline", "prompt": "consent",
        "include_granted_scopes": "true", "code_challenge_method": "S256", "code_challenge": challenge,
    })


def _load_token() -> dict:
    try:
        return json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_token(data: dict):
    old = _load_token()
    TOKEN_PATH.write_text(json.dumps({
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or old.get("refresh_token"),
        "expires_at": time.time() + int(data.get("expires_in", 3600)) - 60,
    }), encoding="utf-8")


def finish_login(code: str, state: str):
    verifier = _pending.pop(state, None)
    if not verifier:
        raise RuntimeError("La sesión de inicio caducó; vuelve a pulsar «Conectar Google Calendar».")
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
        "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        "code_verifier": verifier,
    }, timeout=20)
    if r.status_code >= 400:
        raise RuntimeError(f"Google rechazó el inicio de sesión: {r.text[:200]}")
    data = r.json()
    if not data.get("refresh_token") and not _load_token().get("refresh_token"):
        raise RuntimeError("Google no entregó permiso permanente; quita el acceso de Mimir en "
                           "myaccount.google.com/permissions y vuelve a conectar.")
    _save_token(data)
    _cache.clear()


def logout():
    tok = _load_token()
    if tok.get("refresh_token"):
        try:  # revoca el permiso en Google, no solo en tu PC
            httpx.post("https://oauth2.googleapis.com/revoke", data={"token": tok["refresh_token"]}, timeout=10)
        except Exception:
            pass
    TOKEN_PATH.unlink(missing_ok=True)
    _cache.clear()


def _access_token() -> str:
    tok = _load_token()
    if not tok:
        raise RuntimeError("Google Calendar no está conectado. Conéctalo en ⚡ Habilidades.")
    if time.time() >= tok.get("expires_at", 0):
        r = httpx.post("https://oauth2.googleapis.com/token", data={
            "grant_type": "refresh_token", "refresh_token": tok.get("refresh_token", ""),
            "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        }, timeout=20)
        if r.status_code in (400, 401):
            TOKEN_PATH.unlink(missing_ok=True)
            raise RuntimeError("El permiso de Google Calendar caducó o se revocó; vuelve a conectarlo en ⚡ Habilidades.")
        r.raise_for_status()
        _save_token(r.json())
        tok = _load_token()
    return tok["access_token"]


class CalendarError(Exception):
    pass


def api(method: str, path: str, params: dict | None = None, body: dict | None = None, timeout: float = 20):
    r = httpx.request(method, API + path, params=params, json=body, timeout=timeout,
                      headers={"Authorization": f"Bearer {_access_token()}"})
    if r.status_code == 204 or not r.content:
        return None
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except Exception:
            msg = r.text
        raise CalendarError(f"Google Calendar ({r.status_code}): {msg[:200]}")
    return r.json()


def _cal_path() -> str:
    return f"/calendars/{quote(calendar_id(), safe='')}"


# ---------------------------------------------------------------- lectura

def _local_tz():
    return datetime.now().astimezone().tzinfo


def _parse_dt(value: str) -> datetime:
    """'2026-12-09 10:00' (hora local) o ISO con zona -> datetime con zona."""
    value = (value or "").strip().replace("T", " ")
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Fecha/hora no válida: {value!r}. Usa AAAA-MM-DD HH:MM") from None
    return d if d.tzinfo else d.replace(tzinfo=_local_tz())


def _event(e: dict) -> dict:
    start, end = e.get("start", {}), e.get("end", {})
    all_day = "date" in start and "dateTime" not in start
    if all_day:
        s = datetime.fromisoformat(start["date"]).replace(tzinfo=_local_tz())
        f = datetime.fromisoformat(end.get("date", start["date"])).replace(tzinfo=_local_tz())
    else:
        s = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")).astimezone()
        f = datetime.fromisoformat(end.get("dateTime", start["dateTime"]).replace("Z", "+00:00")).astimezone()
    meet = e.get("hangoutLink") or next(
        (p.get("uri") for p in e.get("conferenceData", {}).get("entryPoints", []) if p.get("entryPointType") == "video"), None)
    return {
        "id": e["id"], "titulo": e.get("summary") or "(sin título)",
        "inicio": s, "fin": f, "todo_el_dia": all_day,
        "lugar": e.get("location") or "", "videollamada": meet or "",
        "descripcion": (e.get("description") or "")[:300],
        "link": e.get("htmlLink") or "", "asistentes": len(e.get("attendees") or []),
    }


_cache: dict = {}
_cache_lock = threading.Lock()
CACHE_SECONDS = 180


def events_between(start: datetime, end: datetime, fresh: bool = False, timeout: float = 20) -> list[dict]:
    key = (start.isoformat(), end.isoformat())
    with _cache_lock:
        hit = _cache.get(key)
        if hit and not fresh and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    data = api("GET", _cal_path() + "/events", params={
        "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
        "orderBy": "startTime", "maxResults": 250,
    }, timeout=timeout)
    items = [_event(e) for e in (data or {}).get("items", []) if e.get("status") != "cancelled"]
    with _cache_lock:
        if len(_cache) > 50:
            _cache.clear()
        _cache[key] = (time.time(), items)
    return items


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    s = datetime.combine(d, datetime.min.time()).replace(tzinfo=_local_tz())
    return s, s + timedelta(days=1)


def human_day(d: date) -> str:
    today = date.today()
    if d == today:
        return "hoy"
    if d == today + timedelta(days=1):
        return "mañana"
    return f"{DIAS[d.weekday()]} {d.day:02d}/{d.month:02d}"


def public(ev: dict) -> dict:
    out = {"id": ev["id"], "titulo": ev["titulo"], "dia": human_day(ev["inicio"].date())}
    if ev["todo_el_dia"]:
        out["hora"] = "todo el día"
    else:
        out["hora"] = f"{ev['inicio']:%H:%M}–{ev['fin']:%H:%M}"
    for k in ("lugar", "videollamada", "descripcion"):
        if ev[k]:
            out[k] = ev[k]
    if ev["asistentes"]:
        out["asistentes"] = ev["asistentes"]
    return out


def free_slots(d: date, day_start: int = 9, day_end: int = 19, min_minutes: int = 30) -> list[dict]:
    s, e = _day_bounds(d)
    lo, hi = s.replace(hour=day_start), s.replace(hour=day_end)
    if d == date.today():
        now = datetime.now().astimezone()
        lo = max(lo, (now + timedelta(minutes=15 - now.minute % 15)).replace(second=0, microsecond=0))
    busy = sorted((ev["inicio"], ev["fin"]) for ev in events_between(s, e) if not ev["todo_el_dia"])
    out, cur = [], lo
    for b0, b1 in busy:
        if b0 > cur and (min(b0, hi) - cur).total_seconds() >= min_minutes * 60:
            out.append((cur, min(b0, hi)))
        cur = max(cur, b1)
        if cur >= hi:
            break
    if (hi - cur).total_seconds() >= min_minutes * 60:
        out.append((cur, hi))
    return [{"desde": f"{a:%H:%M}", "hasta": f"{b:%H:%M}", "minutos": int((b - a).total_seconds() // 60)} for a, b in out]


# ---------------------------------------------------------------- propuestas (tú confirmas)

DRAFT_TTL = 24 * 3600
_drafts: dict[str, dict] = {}
_drafts_lock = threading.Lock()


def _event_body(item: dict) -> dict:
    title = (item.get("titulo") or "").strip()
    if not title:
        raise ValueError("Cada evento necesita un título.")
    s = _parse_dt(item.get("inicio", ""))
    if item.get("fin"):
        f = _parse_dt(item["fin"])
    else:
        f = s + timedelta(minutes=int(item.get("duracion_min") or 60))
    if f <= s:
        raise ValueError(f"«{title}» termina antes de empezar.")
    body = {"summary": title, "start": {"dateTime": s.isoformat()}, "end": {"dateTime": f.isoformat()}}
    if item.get("descripcion"):
        body["description"] = item["descripcion"]
    if item.get("lugar"):
        body["location"] = item["lugar"]
    if item.get("con_videollamada"):
        body["conferenceData"] = {"createRequest": {"requestId": secrets.token_hex(8),
                                                    "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
    return body


def _describe(body: dict) -> str:
    s = datetime.fromisoformat(body["start"]["dateTime"]).astimezone()
    f = datetime.fromisoformat(body["end"]["dateTime"]).astimezone()
    return f"{body['summary']} — {human_day(s.date())} {s:%H:%M}–{f:%H:%M}"


def _purge():
    now = time.time()
    for k in [k for k, d in _drafts.items() if now - d["created"] > DRAFT_TTL]:
        _drafts.pop(k, None)


def _new_draft(kind: str, items: list, lines: list[str]) -> dict:
    did = secrets.token_hex(4)
    d = {"id": did, "kind": kind, "items": items, "lines": lines, "created": time.time()}
    with _drafts_lock:
        _purge()
        _drafts[did] = d
    title = "📅 ¿Lo agendo?" if kind == "create" else "📅 ¿Muevo el evento?"
    if kind == "create" and len(items) > 1:
        title = f"📅 ¿Agendo estos {len(items)} eventos?"
    notify.send("calendar_draft", title, "\n".join(lines), data={"draft_id": did}, toast=False)
    return d


def drafts() -> list[dict]:
    with _drafts_lock:
        _purge()
        return [{"id": d["id"], "tipo": d["kind"], "lineas": d["lines"]} for d in _drafts.values()]


def propose_create(items: list[dict]) -> dict:
    if not items:
        raise ValueError("No hay eventos que proponer.")
    if len(items) > 10:
        raise ValueError("Máximo 10 eventos por propuesta.")
    bodies = [_event_body(i) for i in items]
    return _new_draft("create", bodies, [_describe(b) for b in bodies])


def propose_move(event_id: str, new_start: str, new_end: str = "", minutes: int = 0) -> dict:
    ev = _event(api("GET", f"{_cal_path()}/events/{quote(event_id, safe='')}"))
    if ev["todo_el_dia"]:
        raise ValueError("Ese evento dura todo el día; muévelo desde Google Calendar.")
    s = _parse_dt(new_start)
    dur = timedelta(minutes=minutes) if minutes else ev["fin"] - ev["inicio"]
    f = _parse_dt(new_end) if new_end else s + dur
    if f <= s:
        raise ValueError("El evento terminaría antes de empezar.")
    patch = {"start": {"dateTime": s.isoformat()}, "end": {"dateTime": f.isoformat()}}
    line = (f"{ev['titulo']}: de {human_day(ev['inicio'].date())} {ev['inicio']:%H:%M} "
            f"a {human_day(s.date())} {s:%H:%M}–{f:%H:%M}")
    return _new_draft("move", [{"id": ev["id"], "patch": patch}], [line])


def confirm(draft_id: str) -> dict:
    with _drafts_lock:
        d = _drafts.pop(draft_id, None)
    if not d:
        raise ValueError("Esa propuesta ya no existe (caducó, ya se confirmó o se descartó).")
    done = []
    try:
        for item in d["items"]:
            if d["kind"] == "create":
                params = {"conferenceDataVersion": 1} if "conferenceData" in item else None
                e = api("POST", _cal_path() + "/events", params=params, body=item)
            else:
                e = api("PATCH", f"{_cal_path()}/events/{quote(item['id'], safe='')}", body=item["patch"])
            done.append(public(_event(e)))
    finally:
        _cache.clear()
    if done:
        what = "Agendado" if d["kind"] == "create" else "Movido"
        notify.send("calendar", f"✅ {what} en Google Calendar",
                    "\n".join(f"{x['titulo']} — {x['dia']} {x['hora']}" for x in done))
    return {"ok": True, "eventos": done}


def discard(draft_id: str) -> bool:
    with _drafts_lock:
        return _drafts.pop(draft_id, None) is not None


# ---------------------------------------------------------------- avisos antes de cada evento

_alerted: set[str] = set()


def _check_upcoming():
    s = settings.get()
    if not s.get("calendar_alerts", True):
        return
    lead = max(1, int(s.get("calendar_alert_minutes", 10)))
    now = datetime.now().astimezone()
    for ev in events_between(now - timedelta(minutes=1), now + timedelta(hours=3)):
        if ev["todo_el_dia"]:
            continue
        mins = (ev["inicio"] - now).total_seconds() / 60
        key = f"{ev['id']}@{ev['inicio'].isoformat()}"
        if 0 <= mins <= lead and key not in _alerted:
            _alerted.add(key)
            n = max(1, round(mins))
            where = ev["videollamada"] and "videollamada" or ev["lugar"]
            notify.send("calendar", f"📅 En {n} min: {ev['titulo']}",
                        f"{ev['inicio']:%H:%M}–{ev['fin']:%H:%M}" + (f" · {where}" if where else ""),
                        speak=f"En {n} minutos tienes {ev['titulo']}.",
                        url=ev["videollamada"] or ev["link"] or None)
    if len(_alerted) > 500:
        _alerted.clear()


def _loop():
    time.sleep(20)
    while True:
        try:
            if connected():
                _check_upcoming()
        except Exception as e:
            log.warning("Calendario: %s", e)
        time.sleep(60)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="calendario").start()


# ---------------------------------------------------------------- contexto para Mimir

def prompt_block(user: str) -> str:
    if not connected():
        return ""
    try:
        today = date.today()
        s, _ = _day_bounds(today)
        evs = events_between(s, s + timedelta(days=2), timeout=5)  # no frena el chat si Google tarda
    except Exception as e:
        return f"Agenda de Google Calendar: no disponible ahora ({str(e)[:80]})."
    now = datetime.now().astimezone()
    lines = [f"Agenda de {user} (Google Calendar):"]
    for d in (today, today + timedelta(days=1)):
        day = [e for e in evs if e["inicio"].date() == d]
        if not day:
            lines.append(f"- {human_day(d).capitalize()}: libre.")
            continue
        lines.append(f"- {human_day(d).capitalize()}:")
        for e in day:
            hora = "todo el día" if e["todo_el_dia"] else f"{e['inicio']:%H:%M}–{e['fin']:%H:%M}"
            flag = " (ya pasó)" if not e["todo_el_dia"] and e["fin"] < now else ""
            lines.append(f"  · {hora} {e['titulo']}{flag}")
    pend = drafts()
    if pend:
        lines.append(f"Hay {len(pend)} propuesta(s) de calendario esperando su confirmación.")
    lines.append(
        "Cómo usarla: ten en cuenta sus reuniones al planear o al proponer horarios. Para agendar o mover algo "
        "usa `proponer_eventos` o `mover_evento`: eso solo PREPARA la propuesta y él la confirma con un botón; "
        "nunca digas que ya quedó agendado hasta que lo confirme. Para planear su día usa `planear_dia`."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- herramientas para Mimir

def _parse_day(value: str) -> date:
    value = (value or "").strip().lower()
    if value in ("", "hoy"):
        return date.today()
    if value in ("mañana", "manana"):
        return date.today() + timedelta(days=1)
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ValueError(f"Día no válido: {value!r}. Usa AAAA-MM-DD, «hoy» o «mañana».") from None


def tool_agenda(desde: str = "", dias: int = 1) -> dict:
    try:
        d0 = _parse_day(desde)
        dias = max(1, min(int(dias or 1), 31))
        s, _ = _day_bounds(d0)
        evs = events_between(s, s + timedelta(days=dias))
    except (ValueError, RuntimeError, CalendarError) as e:
        return {"error": str(e)}
    out = {"desde": human_day(d0), "dias": dias, "eventos": [public(e) for e in evs]}
    if not evs:
        out["nota"] = "No hay eventos en ese periodo."
    return out


def tool_planear(dia: str = "", inicio_jornada: int = 9, fin_jornada: int = 19) -> dict:
    from . import commitments, tasks

    try:
        d = _parse_day(dia)
        s, e = _day_bounds(d)
        evs = events_between(s, e)
        slots = free_slots(d, int(inicio_jornada), int(fin_jornada))
    except (ValueError, RuntimeError, CalendarError) as err:
        return {"error": str(err)}
    end_ts = e.timestamp()
    due = [commitments.public(c) for c in commitments.list_pending() if c["due_at"] < end_ts]
    task_list = [tasks.public(t) for t in tasks.list_tasks(limit=15)]
    return {
        "dia": human_day(d),
        "eventos": [public(x) for x in evs],
        "huecos_libres": slots,
        "compromisos_que_vencen": due,
        "tareas_pendientes": task_list,
        "instrucciones": "Propón un plan realista: lo urgente (compromisos que vencen) primero, bloques de "
        "trabajo profundo en los huecos más largos, descansos, y no llenes cada minuto. Si le gusta el plan, "
        "ofrécele agendar los bloques con `proponer_eventos` (él confirma).",
    }


def tool_proponer(eventos: list) -> dict:
    try:
        d = propose_create(list(eventos or []))
    except (ValueError, RuntimeError, CalendarError) as e:
        return {"error": str(e)}
    return {"ok": True, "propuesta": d["lines"],
            "nota": "Propuesta enviada: le aparece un botón para confirmarla. Aún NO está en su calendario."}


def tool_mover(id_evento: str, nuevo_inicio: str, nuevo_fin: str = "", duracion_min: int = 0) -> dict:
    try:
        d = propose_move(id_evento, nuevo_inicio, nuevo_fin, int(duracion_min or 0))
    except (ValueError, RuntimeError, CalendarError) as e:
        return {"error": str(e)}
    return {"ok": True, "propuesta": d["lines"],
            "nota": "Propuesta enviada: le aparece un botón para confirmarla. Aún NO se ha movido."}


_EVENT_SCHEMA = {
    "type": "object",
    "properties": {
        "titulo": {"type": "string"},
        "inicio": {"type": "string", "description": "AAAA-MM-DD HH:MM (hora local)."},
        "fin": {"type": "string", "description": "AAAA-MM-DD HH:MM. Si falta, usa duracion_min."},
        "duracion_min": {"type": "integer", "description": "Duración en minutos (por defecto 60)."},
        "descripcion": {"type": "string"},
        "lugar": {"type": "string"},
        "con_videollamada": {"type": "boolean", "description": "Crear enlace de Google Meet."},
    },
    "required": ["titulo", "inicio"],
}

DECLARATIONS = []  # solo se ofrecen si el calendario está conectado (ver declarations())


def declarations() -> list[dict]:
    if not connected():
        return []
    return [
        {
            "name": "ver_agenda",
            "description": "Lee los eventos del Google Calendar del usuario desde un día y durante N días.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {
                    "desde": {"type": "string", "description": "AAAA-MM-DD, «hoy» o «mañana» (por defecto hoy)."},
                    "dias": {"type": "integer", "description": "Cuántos días (1–31, por defecto 1)."},
                },
            },
        },
        {
            "name": "planear_dia",
            "description": "Reúne lo necesario para planear un día: eventos, huecos libres, compromisos que "
            "vencen y tareas pendientes. Úsala cuando pida organizar su día o su jornada.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {
                    "dia": {"type": "string", "description": "AAAA-MM-DD, «hoy» o «mañana»."},
                    "inicio_jornada": {"type": "integer", "description": "Hora de inicio (por defecto 9)."},
                    "fin_jornada": {"type": "integer", "description": "Hora de fin (por defecto 19)."},
                },
            },
        },
        {
            "name": "proponer_eventos",
            "description": "Prepara uno o varios eventos para su Google Calendar. NO los crea: el usuario los "
            "confirma con un botón. Úsala cuando pida agendar algo o acepte un plan con horarios.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {"eventos": {"type": "array", "items": _EVENT_SCHEMA}},
                "required": ["eventos"],
            },
        },
        {
            "name": "mover_evento",
            "description": "Prepara el cambio de horario de un evento existente (id de `ver_agenda`). NO lo "
            "mueve: el usuario lo confirma con un botón.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {
                    "id_evento": {"type": "string"},
                    "nuevo_inicio": {"type": "string", "description": "AAAA-MM-DD HH:MM"},
                    "nuevo_fin": {"type": "string", "description": "Opcional; si falta conserva la duración."},
                    "duracion_min": {"type": "integer"},
                },
                "required": ["id_evento", "nuevo_inicio"],
            },
        },
    ]


FUNCTIONS = {"ver_agenda": tool_agenda, "planear_dia": tool_planear,
             "proponer_eventos": tool_proponer, "mover_evento": tool_mover}
