"""Compromisos: lo que dices que vas a hacer, Mimir te lo cobra.

- Se detectan solos en la conversación ("el viernes termino la landing", "mañana le mando la
  cotización a Luis"): los extrae el módulo de memoria (learning.py) en la misma llamada.
- Al vencer, Mimir busca evidencia en tu actividad real (notas de la bitácora de VS Code y
  commits de git desde que lo prometiste). Si ve que lo hiciste, lo marca como cumplido;
  si no, te pregunta: «¿lo hiciste, lo movemos o lo descartamos?».
- Los pendientes y tu tasa de cumplimiento van en el contexto de Mimir, para que te pida
  cuentas con naturalidad (y con el sarcasmo que toque).
"""

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import config, memory, notify

log = logging.getLogger("mimir.commitments")

SCHEMA = """
CREATE TABLE IF NOT EXISTS commitments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    text            TEXT NOT NULL,
    project         TEXT,
    due_at          REAL NOT NULL,
    has_time        INTEGER NOT NULL DEFAULT 0,      -- 0 = solo día (vence a DAY_END_HOUR)
    status          TEXT NOT NULL DEFAULT 'pending', -- pending, done, dropped
    source          TEXT NOT NULL DEFAULT 'auto',    -- auto (detectado), tool, manual
    conversation_id INTEGER,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    resolved_at     REAL,
    evidence        TEXT,
    nudges          INTEGER NOT NULL DEFAULT 0,
    last_nudge_at   REAL,
    times_moved     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_commitments_status ON commitments(status, due_at);
"""

DAY_END_HOUR = 18          # un compromiso "para el viernes" se revisa el viernes a esta hora
CHECK_SECONDS = 60
RENUDGE_HOURS = 24         # si no respondes, vuelve a preguntar al día siguiente…
MAX_NUDGES = 2             # …como mucho dos veces: luego queda como vencido en su contexto
QUIET = (23, 8)            # no molesta de 23:00 a 8:00
STATUSES = {"pending", "done", "dropped"}
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def init():
    with memory._db() as conn:
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------- fechas

def parse_due(value: str) -> tuple[float, bool]:
    """'2026-12-11' -> (ese día a las 18:00, False); '2026-12-11 10:00' -> (…, True)."""
    value = (value or "").strip().replace("T", " ")
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Fecha no válida: {value!r}. Usa AAAA-MM-DD o AAAA-MM-DD HH:MM") from None
    has_time = len(value) > 10
    if not has_time:
        d = d.replace(hour=DAY_END_HOUR, minute=0)
    return d.replace(tzinfo=None).timestamp(), has_time


def human_due(ts: float, has_time: bool = True) -> str:
    d = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    delta = (d.date() - today).days
    if delta == 0:
        day = "hoy"
    elif delta == 1:
        day = "mañana"
    elif delta == -1:
        day = "ayer"
    elif 1 < delta < 7:
        day = f"el {DIAS[d.weekday()]}"
    else:
        day = f"el {DIAS[d.weekday()]} {d.day:02d}/{d.month:02d}"
    return f"{day} a las {d:%H:%M}" if has_time else day


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


# ---------------------------------------------------------------- operaciones

def get(cid: int) -> dict | None:
    with memory._db() as conn:
        row = conn.execute("SELECT * FROM commitments WHERE id = ?", (cid,)).fetchone()
    return dict(row) if row else None


def list_pending() -> list[dict]:
    with memory._db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM commitments WHERE status = 'pending' ORDER BY due_at").fetchall()]


def list_recent_closed(days: int = 14, limit: int = 15) -> list[dict]:
    with memory._db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM commitments WHERE status != 'pending' AND resolved_at > ? "
            "ORDER BY resolved_at DESC LIMIT ?", (time.time() - days * 86400, limit)).fetchall()]


def create(text: str, due: str, project: str | None = None, source: str = "auto",
           conversation_id: int | None = None) -> dict | None:
    """Crea un compromiso. Devuelve None si ya existe uno pendiente igual."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Falta el texto del compromiso")
    ts, has_time = parse_due(due)
    n = _norm(text)
    for c in list_pending():
        if _norm(c["text"]) == n:
            return None
    now = time.time()
    with memory._db() as conn:
        cid = conn.execute(
            "INSERT INTO commitments (text, project, due_at, has_time, source, conversation_id, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (text, (project or "").strip() or None, ts, int(has_time), source, conversation_id, now, now),
        ).lastrowid
    log.info("Compromiso nuevo #%d: %s (%s)", cid, text, human_due(ts, has_time))
    return get(cid)


def resolve(cid: int, status: str, evidence: str | None = None) -> dict | None:
    if status not in STATUSES:
        raise ValueError(f"Estado no válido: {status}")
    now = time.time()
    with memory._db() as conn:
        if status == "pending":
            conn.execute("UPDATE commitments SET status = 'pending', resolved_at = NULL, updated_at = ? "
                         "WHERE id = ?", (now, cid))
        else:
            conn.execute("UPDATE commitments SET status = ?, resolved_at = ?, evidence = COALESCE(?, evidence), "
                         "updated_at = ? WHERE id = ?", (status, now, evidence, now, cid))
    return get(cid)


def move(cid: int, due: str) -> dict | None:
    ts, has_time = parse_due(due)
    with memory._db() as conn:
        conn.execute(
            "UPDATE commitments SET due_at = ?, has_time = ?, status = 'pending', nudges = 0, "
            "last_nudge_at = NULL, resolved_at = NULL, times_moved = times_moved + 1, updated_at = ? "
            "WHERE id = ?", (ts, int(has_time), time.time(), cid))
    return get(cid)


def stats(days: int = 30) -> dict:
    """Cumplimiento de los compromisos de los últimos `days` días: los que vencieron y los que
    cerró antes de su fecha."""
    now = time.time()
    start = now - days * 86400
    with memory._db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT status, times_moved FROM commitments WHERE due_at BETWEEN ? AND ? "
            "OR (status != 'pending' AND resolved_at > ?)", (start, now, start)).fetchall()]
    done = sum(r["status"] == "done" for r in rows)
    dropped = sum(r["status"] == "dropped" for r in rows)
    overdue = sum(r["status"] == "pending" for r in rows)
    closed = done + dropped + overdue
    return {"evaluados": closed, "cumplidos": done, "descartados": dropped,
            "sin_cerrar": overdue, "movidos_alguna_vez": sum(r["times_moved"] > 0 for r in rows),
            "tasa_cumplimiento": round(100 * done / closed) if closed else None}


def public(c: dict) -> dict:
    """Forma compacta para la interfaz y las herramientas."""
    overdue = c["status"] == "pending" and c["due_at"] < time.time()
    return {"id": c["id"], "texto": c["text"], "proyecto": c["project"] or "",
            "para": human_due(c["due_at"], bool(c["has_time"])), "estado": c["status"],
            "vencido": overdue, "movido": c["times_moved"], "evidencia": c["evidence"] or ""}


# ---------------------------------------------------------------- evidencia

def _project_roots(project: str | None) -> list[Path]:
    """Carpetas donde buscar commits: el proyecto indicado o, si no hay, los recientes de VS Code."""
    from . import documents, worksession

    roots: dict[str, Path] = dict(worksession._workspace_paths())
    for f in documents.folders():
        p = Path(f)
        roots.setdefault(p.name.lower(), p)
    if project:
        key = _norm(project).replace(" ", "")
        hits = [p for name, p in roots.items() if key and (key in name.replace("-", "").replace("_", "").replace(" ", "")
                                                           or name.replace("-", "") in key)]
        if hits:
            return hits[:3]
    return []


def gather_evidence(c: dict) -> dict:
    from . import worksession

    since = c["created_at"] - 3600  # por si lo hizo justo antes de decirlo
    with memory._db() as conn:
        try:
            notes = [r[0] for r in conn.execute(
                "SELECT content FROM work_notes WHERE created_at > ? ORDER BY id DESC LIMIT 25",
                (since,)).fetchall()]
        except Exception:
            notes = []
        chats = [r[0][:200] for r in conn.execute(
            "SELECT content FROM messages WHERE role = 'user' AND created_at > ? ORDER BY id DESC LIMIT 30",
            (c["created_at"],)).fetchall()]
    commits = {}
    for root in _project_roots(c["project"]):
        log_ = worksession._git_commits(root, since)
        if log_:
            commits[root.name] = log_
    return {"notas_bitacora": notes, "commits": commits, "lo_que_dijo_despues": chats}


CHECK_PROMPT = """\
Eres el módulo de seguimiento de Mimir. {user} se comprometió a esto:
«{text}»{project}, para {due}. Ya venció.

¿Hay EVIDENCIA CLARA en su actividad de que lo cumplió? Solo responde "si" si los datos lo \
muestran sin lugar a dudas (un commit, una nota de la bitácora o algo que él mismo dijo después \
que lo confirme). Si hay avances parciales o nada relacionado, responde "no". Si los datos no \
permiten saberlo (p. ej. es una tarea fuera del ordenador, como una llamada), responde "incierto".

Actividad desde que lo prometió:
{data}
"""


def check(c: dict) -> dict:
    from .brain import get_brain

    data = gather_evidence(c)
    if not any(data.values()):
        return {"cumplido": "incierto", "evidencia": ""}
    user = config.USER_NAME or "el usuario"
    prompt = CHECK_PROMPT.format(
        user=user, text=c["text"], project=f" (proyecto {c['project']})" if c["project"] else "",
        due=human_due(c["due_at"], bool(c["has_time"])),
        data=json.dumps(data, ensure_ascii=False, indent=1)[:12000])
    return get_brain().complete_json_sync(prompt, {
        "type": "object",
        "properties": {
            "cumplido": {"type": "string", "enum": ["si", "no", "incierto"]},
            "evidencia": {"type": "string", "description": "Una frase: qué dato lo demuestra (o qué falta)."},
        },
        "required": ["cumplido", "evidencia"],
    }, config.MEMORY_MODELS)


# ---------------------------------------------------------------- vigilante

def _quiet_now() -> bool:
    h = datetime.now().hour
    return h >= QUIET[0] or h < QUIET[1]


def _nudge(c: dict):
    when = human_due(c["due_at"], bool(c["has_time"]))
    first = c["nudges"] == 0
    title = "📌 ¿Cumpliste?" if first else "📌 Sigue pendiente"
    body = f"{c['text']} (era para {when})"
    speak = (f"Oye, {c['text']} era para {when}. ¿Lo hiciste, lo movemos o lo descartamos?" if first
             else f"Sigo esperando noticias de esto: {c['text']}.")
    notify.send("commitment", title, body, speak=speak, data={"id": c["id"]})
    # Queda escrito en el chat único, para que tu respuesta tenga contexto.
    notify.post_to_chat(f"📌 Compromiso vencido: **{c['text']}** (era para {when}). "
                        "¿Lo hiciste, lo movemos o lo descartamos?")
    with memory._db() as conn:
        conn.execute("UPDATE commitments SET nudges = nudges + 1, last_nudge_at = ? WHERE id = ?",
                     (time.time(), c["id"]))


def _process(c: dict):
    if c["nudges"] == 0:
        try:
            verdict = check(c)
        except Exception as e:
            log.warning("No se pudo revisar la evidencia del compromiso #%d: %s", c["id"], e)
            verdict = {"cumplido": "incierto"}
        if verdict.get("cumplido") == "si":
            ev = (verdict.get("evidencia") or "").strip()
            resolve(c["id"], "done", evidence=ev or "detectado en tu actividad")
            notify.send("commitment_done", "✅ Compromiso cumplido", f"{c['text']}" + (f" — {ev}" if ev else ""),
                        data={"id": c["id"]})
            log.info("Compromiso #%d cumplido según la evidencia: %s", c["id"], ev)
            return
    _nudge(c)


def _loop():
    while True:
        try:
            if not _quiet_now():
                now = time.time()
                for c in list_pending():
                    if c["due_at"] > now:
                        break
                    due_for_nudge = c["nudges"] == 0 or (
                        c["nudges"] < MAX_NUDGES and now - (c["last_nudge_at"] or 0) > RENUDGE_HOURS * 3600)
                    if due_for_nudge:
                        _process(c)
        except Exception:
            log.exception("Vigilante de compromisos")
        time.sleep(CHECK_SECONDS)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    init()
    threading.Thread(target=_loop, daemon=True, name="compromisos").start()


# ---------------------------------------------------------------- contexto para Mimir

def prompt_block(user: str) -> str:
    pending = list_pending()
    st = stats()
    if not pending and not st["evaluados"]:
        return ""
    now = time.time()
    lines = [f"Compromisos de {user} (lo que dijo que haría; tú le pides cuentas):"]
    for c in pending[:12]:
        when = human_due(c["due_at"], bool(c["has_time"]))
        flag = "⚠️ VENCIDO" if c["due_at"] < now else "para " + when
        extra = f", movido {c['times_moved']} vez/veces" if c["times_moved"] else ""
        proj = f" [{c['project']}]" if c["project"] else ""
        lines.append(f"- #{c['id']} {c['text']}{proj} — {flag}{' (era ' + when + ')' if c['due_at'] < now else ''}{extra}")
    if st["tasa_cumplimiento"] is not None:
        lines.append(f"Últimos 30 días: cumplió {st['cumplidos']} de {st['evaluados']} "
                     f"({st['tasa_cumplimiento']}%), descartó {st['descartados']}, "
                     f"{st['sin_cerrar']} sin cerrar.")
    lines.append(
        "Cómo usarlo: si hay alguno vencido que no ha mencionado, sácalo una vez en un momento "
        "oportuno (sin sermones; tu sarcasmo encaja aquí, salvo que esté agobiado). Si dice que ya lo "
        "hizo, que lo mueve o que lo deja, usa `actualizar_compromiso`. Si mueve el mismo compromiso "
        "una y otra vez, pregúntale qué lo está bloqueando de verdad. Cuando proponga planes, ten en "
        "cuenta lo que ya tiene comprometido y su tasa de cumplimiento."
    )
    return "\n".join(lines)


def extraction_context() -> str:
    """Pendientes en formato corto para el módulo de memoria (para cerrar o no duplicar)."""
    items = list_pending()
    if not items:
        return "(ninguno)"
    return "\n".join(f"{c['id']} · {c['text']} · para {human_due(c['due_at'], bool(c['has_time']))}"
                     for c in items)


def apply_extraction(result: dict, conversation_id: int | None) -> dict:
    """Aplica lo que detectó el módulo de memoria: compromisos nuevos y cerrados."""
    out = {"nuevos": [], "cerrados": []}
    for item in (result.get("nuevos") or [])[:4]:
        try:
            c = create(item.get("texto", ""), item.get("fecha", ""), item.get("proyecto"), "auto", conversation_id)
        except ValueError as e:
            log.debug("Compromiso descartado: %s", e)
            continue
        if c:
            out["nuevos"].append(f"{c['text']} ({human_due(c['due_at'], bool(c['has_time']))})")
    for item in (result.get("actualizados") or [])[:6]:
        c = get(int(item.get("id") or 0))
        if not c or c["status"] != "pending":
            continue
        estado = item.get("estado")
        if estado == "hecho":
            resolve(c["id"], "done", evidence="lo dijo en la conversación")
            out["cerrados"].append(f"✓ {c['text']}")
        elif estado == "descartado":
            resolve(c["id"], "dropped")
            out["cerrados"].append(f"✕ {c['text']}")
        elif estado == "movido" and item.get("nueva_fecha"):
            try:
                m = move(c["id"], item["nueva_fecha"])
                out["cerrados"].append(f"→ {c['text']} ({human_due(m['due_at'], bool(m['has_time']))})")
            except ValueError:
                pass
    return out


EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "nuevos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "texto": {"type": "string", "description": "Qué hará, breve, en infinitivo."},
                    "proyecto": {"type": "string"},
                    "fecha": {"type": "string", "description": "AAAA-MM-DD, o AAAA-MM-DD HH:MM si dio hora."},
                },
                "required": ["texto", "fecha"],
            },
        },
        "actualizados": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "estado": {"type": "string", "enum": ["hecho", "descartado", "movido"]},
                    "nueva_fecha": {"type": "string"},
                },
                "required": ["id", "estado"],
            },
        },
    },
    "required": ["nuevos", "actualizados"],
}

EXTRACTION_RULES = """\
## Compromisos (campo "compromisos")
Además de los hechos, detecta COMPROMISOS: cosas concretas que {user} dice que VA A HACER con un \
plazo ("el viernes termino la landing", "mañana le mando la cotización a Luis", "esta semana \
publico el post"). Fecha y hora actual: {now}.
- Solo si lo dice {user} (o acepta claramente un plan con fecha que propuso Mimir). Calcula la \
fecha exacta: "esta semana" = el viernes; "fin de mes" = el último día; "mañana" = mañana. \
Pon hora solo si la dijo.
- NO son compromisos: deseos vagos sin plazo ("algún día quiero…"), tareas que pide que Mimir le \
recuerde (eso son recordatorios), ni lo que Mimir promete hacer.
- No dupliques uno que ya esté en la lista de pendientes.
- En "actualizados": si {user} dice que ya hizo uno de los pendientes → "hecho"; que lo deja → \
"descartado"; que lo pasa a otro día → "movido" con nueva_fecha.
- Lo normal es que no haya ninguno: listas vacías.

Compromisos pendientes (id · texto · plazo):
{pending}
"""


# ---------------------------------------------------------------- herramientas para Mimir

def tool_listar(incluir_cerrados: bool = False) -> dict:
    items = [public(c) for c in list_pending()]
    out = {"pendientes": items, "estadisticas_30_dias": stats()}
    if incluir_cerrados:
        out["cerrados_recientes"] = [public(c) for c in list_recent_closed()]
    if not items:
        out["nota"] = "No tiene compromisos pendientes."
    return out


def tool_actualizar(id: int, estado: str, nueva_fecha: str = "") -> dict:
    c = get(int(id))
    if not c:
        return {"error": f"No existe el compromiso {id}"}
    try:
        if estado == "hecho":
            c = resolve(c["id"], "done", evidence="lo confirmó en la conversación")
        elif estado == "descartado":
            c = resolve(c["id"], "dropped")
        elif estado == "pendiente":
            c = resolve(c["id"], "pending")
        elif estado == "movido":
            if not nueva_fecha:
                return {"error": "Para moverlo necesito nueva_fecha (AAAA-MM-DD o AAAA-MM-DD HH:MM)."}
            c = move(c["id"], nueva_fecha)
        else:
            return {"error": f"Estado no válido: {estado}"}
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "compromiso": public(c)}


def tool_crear(texto: str, fecha: str, proyecto: str = "") -> dict:
    try:
        c = create(texto, fecha, proyecto, "tool", memory.main_conversation_id())
    except ValueError as e:
        return {"error": str(e)}
    if not c:
        return {"ok": True, "nota": "Ya estaba anotado."}
    return {"ok": True, "compromiso": public(c)}


DECLARATIONS = [
    {
        "name": "listar_compromisos",
        "description": "Lista los compromisos del usuario (lo que dijo que haría y para cuándo), los "
        "vencidos y su tasa de cumplimiento. Úsala para planificar, hacer balance o pedirle cuentas.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"incluir_cerrados": {"type": "boolean", "description": "Incluir los cumplidos/descartados recientes."}},
        },
    },
    {
        "name": "actualizar_compromiso",
        "description": "Marca un compromiso como hecho, descartado o pendiente, o lo mueve a otra fecha. "
        "Úsala cuando el usuario diga que ya lo hizo, que lo deja o que lo pasa a otro día.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "estado": {"type": "string", "enum": ["hecho", "descartado", "movido", "pendiente"]},
                "nueva_fecha": {"type": "string", "description": "Solo si estado=movido: AAAA-MM-DD o AAAA-MM-DD HH:MM."},
            },
            "required": ["id", "estado"],
        },
    },
    {
        "name": "crear_compromiso",
        "description": "Anota un compromiso del usuario con su plazo (normalmente se detectan solos; úsala "
        "si te pide expresamente que lo apuntes como compromiso o al cerrar un plan con fechas).",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "Qué hará, breve, en infinitivo."},
                "fecha": {"type": "string", "description": "AAAA-MM-DD o AAAA-MM-DD HH:MM."},
                "proyecto": {"type": "string"},
            },
            "required": ["texto", "fecha"],
        },
    },
]

FUNCTIONS = {"listar_compromisos": tool_listar, "actualizar_compromiso": tool_actualizar,
             "crear_compromiso": tool_crear}
