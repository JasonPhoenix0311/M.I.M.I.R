"""Tareas por proyecto: la lista de cosas por hacer de cada proyecto (el «backlog»).

Diferencia con los compromisos: un compromiso es algo que dijiste que harías PARA una fecha
(Mimir te pide cuentas); una tarea es trabajo pendiente de un proyecto, con o sin fecha.
Todo se guarda en la base local (data/mimir.db). Mimir las crea, ordena y cierra con herramientas.
"""

import re
import time
import unicodedata

from . import memory
from .commitments import human_due, parse_due

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    project     TEXT,
    status      TEXT NOT NULL DEFAULT 'todo',     -- todo, doing, done, dropped
    priority    TEXT NOT NULL DEFAULT 'media',    -- alta, media, baja
    due_at      REAL,
    has_time    INTEGER NOT NULL DEFAULT 0,
    notes       TEXT,
    source      TEXT NOT NULL DEFAULT 'tool',     -- tool (Mimir), ui (tú)
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    done_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, project);
"""

STATUS_IN = {"pendiente": "todo", "en_curso": "doing", "hecha": "done", "descartada": "dropped"}
STATUS_OUT = {v: k for k, v in STATUS_IN.items()}
PRIORITIES = ("alta", "media", "baja")
_PRIO_ORDER = "CASE priority WHEN 'alta' THEN 0 WHEN 'media' THEN 1 ELSE 2 END"
_inited = False


def init():
    global _inited
    if _inited:
        return
    with memory._db() as conn:
        conn.executescript(SCHEMA)
    _inited = True


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _clean_project(project: str | None) -> str | None:
    p = (project or "").strip()
    return p or None


def get(tid: int) -> dict | None:
    init()
    with memory._db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
    return dict(row) if row else None


def list_tasks(project: str | None = None, include_closed: bool = False, limit: int = 200) -> list[dict]:
    init()
    where, args = [], []
    if not include_closed:
        where.append("status IN ('todo', 'doing')")
    if project:
        where.append("LOWER(project) = LOWER(?)")
        args.append(project.strip())
    sql = "SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "")
    sql += (f" ORDER BY CASE status WHEN 'doing' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, {_PRIO_ORDER},"
            " COALESCE(due_at, 9e12), created_at LIMIT ?")
    with memory._db() as conn:
        return [dict(r) for r in conn.execute(sql, (*args, limit)).fetchall()]


def list_recent_done(days: int = 7, limit: int = 20) -> list[dict]:
    init()
    since = time.time() - days * 86400
    with memory._db() as conn:
        rows = conn.execute("SELECT * FROM tasks WHERE status IN ('done', 'dropped') AND done_at >= ? "
                            "ORDER BY done_at DESC LIMIT ?", (since, limit)).fetchall()
    return [dict(r) for r in rows]


def projects() -> list[str]:
    init()
    with memory._db() as conn:
        rows = conn.execute("SELECT DISTINCT project FROM tasks WHERE project IS NOT NULL "
                            "AND status IN ('todo', 'doing') ORDER BY project").fetchall()
    return [r[0] for r in rows]


def create(title: str, project: str | None = None, priority: str = "media", due: str = "",
           notes: str = "", source: str = "tool") -> tuple[dict, bool]:
    """Devuelve (tarea, creada). Si ya existe una igual pendiente en el mismo proyecto, no la duplica."""
    init()
    title = (title or "").strip()
    if not title:
        raise ValueError("La tarea necesita un título.")
    project = _clean_project(project)
    priority = priority if priority in PRIORITIES else "media"
    due_at, has_time = parse_due(due) if due else (None, False)
    key = _norm(title)
    for t in list_tasks(project):
        if _norm(t["title"]) == key and (t["project"] or "").lower() == (project or "").lower():
            return t, False
    now = time.time()
    with memory._db() as conn:
        cur = conn.execute(
            "INSERT INTO tasks (title, project, priority, due_at, has_time, notes, source, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (title, project, priority, due_at, int(has_time), notes.strip() or None, source, now, now))
        tid = cur.lastrowid
    return get(tid), True


def update(tid: int, status: str | None = None, priority: str | None = None, due: str | None = None,
           title: str | None = None, project: str | None = None, notes: str | None = None) -> dict | None:
    """status en español (pendiente/en_curso/hecha/descartada); due "" quita la fecha."""
    t = get(tid)
    if not t:
        return None
    fields: dict = {}
    if status:
        if status not in STATUS_IN:
            raise ValueError(f"Estado no válido: {status}")
        fields["status"] = STATUS_IN[status]
        fields["done_at"] = time.time() if fields["status"] in ("done", "dropped") else None
    if priority:
        if priority not in PRIORITIES:
            raise ValueError(f"Prioridad no válida: {priority}")
        fields["priority"] = priority
    if due is not None:
        if due.strip():
            fields["due_at"], has_time = parse_due(due)
            fields["has_time"] = int(has_time)
        else:
            fields["due_at"], fields["has_time"] = None, 0
    if title and title.strip():
        fields["title"] = title.strip()
    if project is not None:
        fields["project"] = _clean_project(project)
    if notes is not None:
        fields["notes"] = notes.strip() or None
    if not fields:
        return t
    fields["updated_at"] = time.time()
    sets = ", ".join(f"{k} = ?" for k in fields)
    with memory._db() as conn:
        conn.execute(f"UPDATE tasks SET {sets} WHERE id = ?", (*fields.values(), tid))
    return get(tid)


def public(t: dict) -> dict:
    out = {
        "id": t["id"], "titulo": t["title"], "proyecto": t["project"] or "",
        "estado": STATUS_OUT.get(t["status"], t["status"]), "prioridad": t["priority"],
    }
    if t["due_at"]:
        out["para"] = human_due(t["due_at"], bool(t["has_time"]))
        out["vencida"] = t["status"] in ("todo", "doing") and t["due_at"] < time.time()
    if t["notes"]:
        out["notas"] = t["notes"]
    return out


def counts() -> dict:
    init()
    with memory._db() as conn:
        rows = conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall()
    return {STATUS_OUT.get(s, s): n for s, n in rows}


# ---------------------------------------------------------------- contexto para Mimir

def prompt_block(user: str) -> str:
    items = list_tasks(limit=40)
    if not items:
        return ""
    by_project: dict[str, list[dict]] = {}
    for t in items:
        by_project.setdefault(t["project"] or "Sin proyecto", []).append(t)
    lines = [f"Tareas pendientes de {user} por proyecto (en curso primero, luego por prioridad):"]
    shown = 0
    for proj, ts in by_project.items():
        if shown >= 18:
            lines.append(f"- … y {len(items) - shown} más (usa `listar_tareas`).")
            break
        lines.append(f"{proj}:")
        for t in ts[:6]:
            p = public(t)
            bits = ["▶ en curso" if t["status"] == "doing" else None,
                    f"prioridad {t['priority']}" if t["priority"] != "media" else None,
                    ("⚠️ vencida, era " if p.get("vencida") else "para ") + p["para"] if p.get("para") else None]
            extra = ", ".join(b for b in bits if b)
            lines.append(f"  - #{t['id']} {t['title']}" + (f" ({extra})" if extra else ""))
            shown += 1
    lines.append(
        "Cómo usarlas: cuando hable de qué hacer, de un proyecto o de planear su día, apóyate en esta lista "
        "(no inventes tareas). Si menciona trabajo pendiente concreto de un proyecto, ofrécele anotarlo con "
        "`crear_tarea` (o anótalo si te lo pide). Si dice que terminó o empezó algo de la lista, actualízalo con "
        "`actualizar_tarea`. Una tarea no es un compromiso: los compromisos tienen plazo y le pides cuentas."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- herramientas para Mimir

def tool_crear(titulo: str, proyecto: str = "", prioridad: str = "media", fecha: str = "", notas: str = "") -> dict:
    try:
        t, created = create(titulo, proyecto, prioridad, fecha, notas, "tool")
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "tarea": public(t)} if created else {"ok": True, "nota": "Ya estaba en la lista.", "tarea": public(t)}


def tool_listar(proyecto: str = "", incluir_hechas: bool = False) -> dict:
    items = [public(t) for t in list_tasks(proyecto or None)]
    out = {"pendientes": items, "proyectos": projects()}
    if incluir_hechas:
        out["hechas_ultimos_7_dias"] = [public(t) for t in list_recent_done()]
    if not items:
        out["nota"] = "No hay tareas pendientes" + (f" en {proyecto}." if proyecto else ".")
    return out


def tool_actualizar(id: int, estado: str = "", prioridad: str = "", fecha: str | None = None,
                    titulo: str = "", proyecto: str | None = None, notas: str | None = None) -> dict:
    try:
        t = update(int(id), estado or None, prioridad or None, fecha, titulo or None, proyecto, notas)
    except ValueError as e:
        return {"error": str(e)}
    if not t:
        return {"error": f"No existe la tarea {id}"}
    return {"ok": True, "tarea": public(t)}


DECLARATIONS = [
    {
        "name": "crear_tarea",
        "description": "Añade una tarea a la lista de un proyecto del usuario (trabajo pendiente, con o sin fecha). "
        "Úsala cuando te pida anotar algo por hacer o cuando, al planear, acuerden pasos concretos.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "titulo": {"type": "string", "description": "Qué hay que hacer, breve y accionable (infinitivo)."},
                "proyecto": {"type": "string", "description": "Nombre del proyecto (usa uno existente si encaja)."},
                "prioridad": {"type": "string", "enum": list(PRIORITIES)},
                "fecha": {"type": "string", "description": "Opcional: AAAA-MM-DD o AAAA-MM-DD HH:MM."},
                "notas": {"type": "string", "description": "Opcional: detalles o contexto."},
            },
            "required": ["titulo"],
        },
    },
    {
        "name": "listar_tareas",
        "description": "Lista las tareas pendientes (todas o de un proyecto), ordenadas por estado y prioridad.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "proyecto": {"type": "string", "description": "Filtra por proyecto (vacío = todos)."},
                "incluir_hechas": {"type": "boolean", "description": "Incluir lo terminado en los últimos 7 días."},
            },
        },
    },
    {
        "name": "actualizar_tarea",
        "description": "Cambia una tarea: estado (pendiente, en_curso, hecha, descartada), prioridad, fecha "
        "(\"\" la quita), título, proyecto o notas. Úsala cuando diga que empezó, terminó o deja algo.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "estado": {"type": "string", "enum": list(STATUS_IN)},
                "prioridad": {"type": "string", "enum": list(PRIORITIES)},
                "fecha": {"type": "string", "description": "AAAA-MM-DD o AAAA-MM-DD HH:MM; vacío quita la fecha."},
                "titulo": {"type": "string"},
                "proyecto": {"type": "string"},
                "notas": {"type": "string"},
            },
            "required": ["id"],
        },
    },
]

FUNCTIONS = {"crear_tarea": tool_crear, "listar_tareas": tool_listar, "actualizar_tarea": tool_actualizar}
