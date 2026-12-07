"""Recordatorios: se guardan en la base de datos local y un vigilante los dispara.

Mimir los crea desde la conversación ("recuérdame llamar a Luis mañana a las 10")
mediante herramientas; si Mimir estaba cerrado a la hora, avisa al abrirse.
"""

import calendar
import logging
import threading
import time
from datetime import datetime, timedelta

from . import memory, notify

log = logging.getLogger("mimir.reminders")

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT NOT NULL,
    due_at      REAL NOT NULL,
    recurrence  TEXT,                    -- NULL, diario, laborables, semanal, mensual
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending, done, cancelled
    created_at  REAL NOT NULL,
    fired_at    REAL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);
"""

RECURRENCES = {"diario", "laborables", "semanal", "mensual"}
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def init():
    with memory._db() as conn:
        conn.executescript(SCHEMA)


def human_time(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    if d.date() == today:
        day = "hoy"
    elif d.date() == today + timedelta(days=1):
        day = "mañana"
    else:
        day = f"el {DIAS[d.weekday()]} {d.day:02d}/{d.month:02d}"
    return f"{day} a las {d:%H:%M}"


def _advance(d: datetime, recurrence: str) -> datetime:
    if recurrence == "diario":
        return d + timedelta(days=1)
    if recurrence == "semanal":
        return d + timedelta(days=7)
    if recurrence == "laborables":
        d += timedelta(days=1)
        while d.weekday() >= 5:  # sábado o domingo
            d += timedelta(days=1)
        return d
    if recurrence == "mensual":
        month = d.month % 12 + 1
        year = d.year + (d.month == 12)
        return d.replace(year=year, month=month, day=min(d.day, calendar.monthrange(year, month)[1]))
    raise ValueError(recurrence)


def _next_due(ts: float, recurrence: str) -> float:
    d = _advance(datetime.fromtimestamp(ts), recurrence)
    # Si Mimir estuvo cerrado varios días, saltamos hasta la próxima fecha futura.
    while d.timestamp() < time.time():
        d = _advance(d, recurrence)
    return d.timestamp()


# ---------------------------------------------------------------- operaciones

def create(text: str, due_at: float, recurrence: str | None = None) -> dict:
    rec = recurrence if recurrence in RECURRENCES else None
    with memory._db() as conn:
        cur = conn.execute(
            "INSERT INTO reminders (text, due_at, recurrence, created_at) VALUES (?, ?, ?, ?)",
            (text.strip(), due_at, rec, time.time()),
        )
        rid = cur.lastrowid
    return get(rid)


def get(rid: int) -> dict | None:
    with memory._db() as conn:
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
    return dict(row) if row else None


def list_pending() -> list[dict]:
    with memory._db() as conn:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE status = 'pending' ORDER BY due_at"
        ).fetchall()
    return [dict(r) for r in rows]


def set_status(rid: int, status: str) -> bool:
    with memory._db() as conn:
        return conn.execute("UPDATE reminders SET status = ? WHERE id = ?", (status, rid)).rowcount > 0


def snooze(rid: int, minutes: int) -> dict | None:
    with memory._db() as conn:
        conn.execute("UPDATE reminders SET due_at = ?, status = 'pending' WHERE id = ?",
                     (time.time() + minutes * 60, rid))
    return get(rid)


# ---------------------------------------------------------------- vigilante

def _fire(r: dict):
    late = time.time() - r["due_at"]
    body = r["text"]
    if late > 600:
        body += f"  (era para {human_time(r['due_at'])})"
    notify.send("reminder", "⏰ Recordatorio", body, speak=f"Recordatorio: {r['text']}",
                data={"id": r["id"], "recurrence": r["recurrence"]})
    with memory._db() as conn:
        if r["recurrence"]:
            conn.execute("UPDATE reminders SET due_at = ?, fired_at = ? WHERE id = ?",
                         (_next_due(r["due_at"], r["recurrence"]), time.time(), r["id"]))
        else:
            conn.execute("UPDATE reminders SET status = 'done', fired_at = ? WHERE id = ?",
                         (time.time(), r["id"]))


def _loop():
    while True:
        try:
            with memory._db() as conn:
                due = [dict(x) for x in conn.execute(
                    "SELECT * FROM reminders WHERE status = 'pending' AND due_at <= ? ORDER BY due_at",
                    (time.time(),),
                ).fetchall()]
            for r in due:
                _fire(r)
        except Exception:
            log.exception("Vigilante de recordatorios")
        time.sleep(15)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    init()
    threading.Thread(target=_loop, daemon=True, name="recordatorios").start()


# ---------------------------------------------------------------- herramientas para Mimir

def _parse_when(value: str) -> float:
    value = value.strip()
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Fecha no válida: {value!r}. Usa el formato AAAA-MM-DD HH:MM") from None
    if len(value) <= 10:  # solo fecha: por la mañana
        d = d.replace(hour=9)
    return d.replace(tzinfo=None).timestamp()


def tool_crear(texto: str, fecha_hora: str, repetir: str = "") -> dict:
    try:
        ts = _parse_when(fecha_hora)
    except ValueError as e:
        return {"error": str(e)}
    if ts < time.time() - 60 and not repetir:
        return {"error": f"Esa fecha ya pasó ({human_time(ts)}). Pide aclaración o usa una fecha futura."}
    r = create(texto, ts, repetir or None)
    rep = f", se repite: {r['recurrence']}" if r["recurrence"] else ""
    return {"ok": True, "id": r["id"], "texto": r["text"], "cuando": human_time(r["due_at"]) + rep}


def tool_listar() -> dict:
    items = list_pending()
    return {"recordatorios": [
        {"id": r["id"], "texto": r["text"], "cuando": human_time(r["due_at"]),
         "repite": r["recurrence"] or "no"} for r in items
    ]} if items else {"recordatorios": [], "nota": "No hay recordatorios pendientes."}


def tool_cancelar(id: int) -> dict:
    r = get(int(id))
    if not r:
        return {"error": f"No existe el recordatorio {id}"}
    set_status(r["id"], "cancelled")
    return {"ok": True, "cancelado": r["text"]}


DECLARATIONS = [
    {
        "name": "crear_recordatorio",
        "description": "Crea un recordatorio que avisará al usuario con una notificación de Windows "
        "(y por voz) a la hora indicada. Úsala cuando pida que le recuerdes algo o cuando acordéis "
        "un seguimiento. Calcula la fecha exacta a partir de la fecha y hora actuales.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "Qué recordar, breve y claro (p. ej. 'Llamar a Luis por la cotización')."},
                "fecha_hora": {"type": "string", "description": "Fecha y hora locales en formato AAAA-MM-DD HH:MM."},
                "repetir": {"type": "string", "enum": ["", "diario", "laborables", "semanal", "mensual"],
                            "description": "Repetición; vacío si es una sola vez."},
            },
            "required": ["texto", "fecha_hora"],
        },
    },
    {
        "name": "listar_recordatorios",
        "description": "Lista los recordatorios pendientes del usuario.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "cancelar_recordatorio",
        "description": "Cancela un recordatorio por su id (usa listar_recordatorios para obtenerlo).",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    },
]

FUNCTIONS = {"crear_recordatorio": tool_crear, "listar_recordatorios": tool_listar,
             "cancelar_recordatorio": tool_cancelar}
