"""Detector de desvío: lo que dices que es prioridad frente a dónde se va tu tiempo de verdad.

- Prioridades: las declaras hablando con Mimir ("este mes lo importante es Phoenix Office") y él
  las guarda con `fijar_prioridades` en data/priorities.json. Si aún no hay, usa los objetivos
  y proyectos que aprendió de ti.
- Actividad real: minutos por proyecto en VS Code (bitácora), commits de git y compromisos
  (cumplidos, descartados, vencidos).
- Cada semana (por defecto el lunes desde las 9:00) Mimir escribe un balance con su personalidad:
  dónde fue tu tiempo, cuánto se desvió de tus prioridades, la pregunta incómoda y ajustes.
- Además, un resumen corto va siempre en su contexto para que lo saque cuando venga a cuento.

Limitación honesta: solo ve el tiempo en VS Code. Ventas, llamadas o prospección no aparecen;
el balance lo dice y pregunta en vez de suponer.
"""

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import config, memory, notify, settings

log = logging.getLogger("mimir.drift")

PATH = config.DATA_DIR / "priorities.json"
SCHEMA = """
CREATE TABLE IF NOT EXISTS drift_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    week        TEXT NOT NULL,          -- semana ISO del balance automático (p. ej. 2026-W50) o 'manual'
    created_at  REAL NOT NULL,
    days        INTEGER NOT NULL,
    data        TEXT NOT NULL,
    text        TEXT                    -- NULL = se omitió por falta de datos
);
"""
# Títulos de VS Code que no son un proyecto.
NOISE = {"add folder to workspace", "welcome", "bienvenida", "settings", "configuración",
         "keyboard shortcuts", "extension", "release notes", "get started"}
UNTITLED_WS = "untitled (workspace)"
MIN_MINUTES = 5            # menos tiempo que esto en un proyecto es ruido
MIN_TOTAL_FOR_REPORT = 60  # sin al menos 1 h de actividad la semana no da para balance
CHECK_SECONDS = 900
_lock = threading.Lock()


def init():
    with memory._db() as conn:
        conn.executescript(SCHEMA)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower()
                  .translate(str.maketrans("áéíóúüñ", "aeiouun")))


# ---------------------------------------------------------------- prioridades

def priorities() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data.setdefault("items", [])
    data.setdefault("fuera_del_codigo", [])
    return data


def set_priorities(items: list[dict], fuera_del_codigo: list[str] | None = None, periodo: str = "") -> dict:
    clean = []
    for it in items[:6]:
        name = (it.get("proyecto") or "").strip()
        if not name:
            continue
        clean.append({
            "proyecto": name,
            "carpetas": [c.strip() for c in (it.get("carpetas") or []) if c and c.strip()][:5],
            "peso": max(0, min(int(it.get("peso") or 0), 100)),
            "motivo": (it.get("motivo") or "").strip()[:300],
        })
    # Sin pesos: se reparten por orden (la primera es la más importante).
    if clean and not any(c["peso"] for c in clean):
        default = {1: [100], 2: [65, 35], 3: [50, 30, 20]}.get(len(clean))
        default = default or [round(100 / len(clean))] * len(clean)
        for c, w in zip(clean, default):
            c["peso"] = w
    data = {"items": clean, "fuera_del_codigo": [f.strip() for f in (fuera_del_codigo or []) if f.strip()][:6],
            "periodo": periodo.strip(), "updated": time.time()}
    with _lock:
        PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _cache.clear()  # los commits a revisar dependen de las prioridades
    return data


def _matches(project: str, prio: dict) -> bool:
    n = _norm(project)
    if not n:
        return False
    names = [prio["proyecto"], *prio.get("carpetas", [])]
    for name in names:
        m = _norm(name)
        if m and (m == n or (len(n) >= 4 and n in m) or (len(m) >= 4 and m in n)):
            return True
    if prio.get("carpetas"):
        return False  # con carpetas explícitas no se adivina por palabras sueltas
    # "Phoenix Office / Orion" ~ "Phoenix-Office": alguna palabra significativa en común.
    words = {_norm(w) for w in re.split(r"[\s/|,()\-_]+", prio["proyecto"]) if len(w) >= 4}
    return any(w and w in n for w in words)


# ---------------------------------------------------------------- actividad real

def _known_roots() -> dict[str, Path]:
    from . import documents, worksession

    roots = dict(worksession._workspace_paths())
    for f in documents.folders():
        p = Path(f)
        roots.setdefault(p.name.lower(), p)
    return roots


_cache: dict[int, tuple[float, dict]] = {}
CACHE_SECONDS = 300


def activity(days: int = 7, fresh: bool = False) -> dict:
    """Lo que de verdad pasó en los últimos `days` días (cacheado 5 min: va en cada mensaje)."""
    hit = _cache.get(days)
    if hit and not fresh and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    data = _activity(days)
    _cache[days] = (time.time(), data)
    return data


def _activity(days: int) -> dict:
    from . import worksession

    worksession.init()
    start = time.time() - days * 86400
    projects: dict[str, float] = {}
    focused, dates, sessions = 0.0, set(), 0
    with memory._db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, started_at, stats FROM work_sessions WHERE started_at > ? OR ended_at > ? OR ended_at IS NULL",
            (start, start)).fetchall()]
    live = worksession.tracker.session
    for r in rows:
        st = json.loads(r["stats"] or "{}")
        if live and live["id"] == r["id"]:
            st = {k: live[k] for k in ("focused", "projects")}
        if not st.get("focused"):
            continue
        sessions += 1
        focused += st.get("focused", 0)
        dates.add(datetime.fromtimestamp(r["started_at"]).date())
        for k, v in st.get("projects", {}).items():
            projects[k] = projects.get(k, 0) + v

    minutes = {}
    noise = 0.0
    for k, v in projects.items():
        if k.strip().lower() in NOISE:
            noise += v
            continue
        minutes[k] = round(v / 60)
    minutes = {k: v for k, v in sorted(minutes.items(), key=lambda x: -x[1]) if v >= MIN_MINUTES}
    unidentified = sum(v for k, v in minutes.items() if k.lower() == UNTITLED_WS)

    # Commits: de los proyectos con tiempo y de las carpetas de tus prioridades.
    roots = _known_roots()
    wanted = {k.lower() for k in minutes}
    for p in priorities()["items"]:
        wanted |= {c.lower() for c in p.get("carpetas", [])}
        wanted |= {name for name in roots if _matches(name, p)}
    commits = {}
    for name in list(wanted)[:12]:
        root = roots.get(name)
        if root:
            log_ = worksession._git_commits(root, start)
            if log_:
                commits[root.name] = log_[:8] if len(log_) <= 8 else log_[:8] + [f"… y {len(log_) - 8} más"]

    com = {"cumplidos": [], "descartados": [], "vencidos_sin_cerrar": [], "movidos": []}
    try:
        with memory._db() as conn:
            for c in conn.execute(
                    "SELECT text, status, due_at, times_moved FROM commitments "
                    "WHERE due_at > ? OR resolved_at > ? OR created_at > ?", (start, start, start)).fetchall():
                if c["status"] == "done":
                    com["cumplidos"].append(c["text"])
                elif c["status"] == "dropped":
                    com["descartados"].append(c["text"])
                elif c["due_at"] < time.time():
                    com["vencidos_sin_cerrar"].append(c["text"])
                if c["times_moved"]:
                    com["movidos"].append(f"{c['text']} ({c['times_moved']}×)")
    except Exception:
        pass  # la tabla de compromisos aún no existe

    return {
        "dias": days,
        "minutos_totales_vscode": round(focused / 60),
        "dias_con_actividad": len(dates),
        "sesiones": sessions,
        "minutos_por_proyecto": minutes,
        "minutos_sin_identificar": unidentified,
        "commits": commits,
        "compromisos": com,
    }


def compare(act: dict | None = None) -> dict:
    """Cruza la actividad con las prioridades declaradas."""
    act = act or activity()
    pr = priorities()
    total = sum(act["minutos_por_proyecto"].values()) or 0
    used = set()
    rows = []
    for p in pr["items"]:
        mins = 0
        hit_projects = []
        for k, v in act["minutos_por_proyecto"].items():
            if k not in used and _matches(k, p):
                mins += v
                used.add(k)
                hit_projects.append(k)
        commits = sum(len([x for x in v if not x.startswith("…")]) for name, v in act["commits"].items()
                      if _matches(name, p))
        real = round(100 * mins / total) if total else 0
        rows.append({"prioridad": p["proyecto"], "peso_objetivo": p["peso"], "minutos": mins,
                     "porcentaje_real": real, "desvio": real - p["peso"], "commits": commits,
                     "proyectos_vscode": hit_projects, "motivo": p.get("motivo", "")})
    other = {k: v for k, v in act["minutos_por_proyecto"].items() if k not in used}
    return {
        "prioridades": rows,
        "fuera_de_prioridades": other,
        "porcentaje_fuera": round(100 * sum(other.values()) / total) if total else 0,
        "fuera_del_codigo": pr["fuera_del_codigo"],
        "periodo_prioridades": pr.get("periodo", ""),
        "hay_prioridades": bool(pr["items"]),
        "actividad": act,
    }


def _hours(m: int) -> str:
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


# ---------------------------------------------------------------- contexto para Mimir

def prompt_block(user: str) -> str:
    """Una o dos líneas baratas (sin modelo) para que Mimir lo tenga presente."""
    try:
        cmp_ = compare()
    except Exception:
        log.exception("Resumen de desvío")
        return ""
    act = cmp_["actividad"]
    total = sum(act["minutos_por_proyecto"].values())
    lines = []
    if total >= MIN_TOTAL_FOR_REPORT:
        top = ", ".join(f"{k} {round(100 * v / total)}%" for k, v in list(act["minutos_por_proyecto"].items())[:5])
        lines.append(f"Tiempo de {user} en VS Code los últimos 7 días: {_hours(total)} ({top}).")
    if cmp_["hay_prioridades"]:
        pr = "; ".join(f"{r['prioridad']} objetivo {r['peso_objetivo']}% → real {r['porcentaje_real']}%"
                       + (" ⚠️" if r["desvio"] <= -25 else "") for r in cmp_["prioridades"])
        lines.append(f"Prioridades que declaró{(' (' + cmp_['periodo_prioridades'] + ')') if cmp_['periodo_prioridades'] else ''}: {pr}."
                     + (f" Fuera del código: {', '.join(cmp_['fuera_del_codigo'])} (no lo ves; pregunta)."
                        if cmp_["fuera_del_codigo"] else ""))
        lines.append("Si hay un desvío grande (⚠️), señálalo cuando venga a cuento (planes, quejas de falta de "
                     "tiempo, una idea nueva), no en cada mensaje. Si cambia sus prioridades, usa `fijar_prioridades`.")
    else:
        lines.append(f"{user} aún no ha declarado sus prioridades actuales. Cuando hablen de planes u objetivos, "
                     "pregúntale (una vez) cuáles son sus 1–3 prioridades del mes y guárdalas con `fijar_prioridades`.")
    return "Desvío (lo que dice vs. lo que hace):\n" + "\n".join(lines)


# ---------------------------------------------------------------- balance semanal

REPORT_PROMPT = """\
Escribe el BALANCE SEMANAL de {user}: lo que dice que es prioridad frente a dónde se fue su tiempo \
de verdad estos {days} días. Va al chat como un mensaje tuyo.

Formato (Markdown, 150–280 palabras, nada de relleno):
**📊 Balance semanal** y una frase-titular con chispa que resuma la semana.
1. **Dónde se fue tu tiempo**: horas totales y una tabla corta Proyecto | Tiempo | % (| Objetivo % si hay prioridades).
2. **Desvío**: compara con sus prioridades. Si no declaró prioridades, compáralo con sus objetivos y \
proyectos conocidos (abajo) y dilo. Sé concreto con los números.
3. **Compromisos**: cumplidos, descartados, vencidos o movidos varias veces, si los hay.
4. **La pregunta incómoda**: UNA pregunta directa sobre el desvío más grande (p. ej. "¿cambió la \
prioridad o te estás escondiendo en el código?"). Tu sarcasmo encaja aquí, salvo que la semana \
haya sido dura.
5. **Para esta semana**: 2–3 ajustes concretos.

Reglas: solo ves el tiempo en VS Code. Si sus prioridades incluyen trabajo fuera del código \
(ventas, prospección, llamadas), NO asumas que no lo hizo: pregúntalo. Si hay mucho tiempo "sin \
identificar" (Untitled Workspace), menciónalo en una línea. No inventes datos.

Datos:
{data}

Objetivos y proyectos que conoces de {user}:
{facts}
"""


def generate_report(days: int = 7, week: str = "manual") -> str | None:
    """Escribe el balance, lo guarda y lo publica en el chat. None si no hay datos suficientes."""
    from . import personality
    from .brain import get_brain

    init()
    cmp_ = compare(activity(days, fresh=True))
    act = cmp_["actividad"]
    enough = act["minutos_totales_vscode"] >= MIN_TOTAL_FOR_REPORT or any(act["compromisos"].values())
    if not enough:
        with memory._db() as conn:
            conn.execute("INSERT INTO drift_reports (week, created_at, days, data, text) VALUES (?, ?, ?, ?, NULL)",
                         (week, time.time(), days, json.dumps(cmp_, ensure_ascii=False)))
        log.info("Balance semanal omitido: poca actividad (%s min)", act["minutos_totales_vscode"])
        return None
    user = config.USER_NAME or "el usuario"
    facts = [f"- {f['content']}" for f in memory.list_facts() if f["category"] in ("objetivo", "proyecto")][:15]
    msg = REPORT_PROMPT.format(user=user, days=days, data=json.dumps(cmp_, ensure_ascii=False, indent=1),
                               facts="\n".join(facts) or "(ninguno todavía)")
    text = get_brain().generate_sync(personality.build_system_prompt("general"), msg, config.BACKGROUND_MODELS)
    if not text:
        return None
    with memory._db() as conn:
        conn.execute("INSERT INTO drift_reports (week, created_at, days, data, text) VALUES (?, ?, ?, ?, ?)",
                     (week, time.time(), days, json.dumps(cmp_, ensure_ascii=False), text))
    notify.post_to_chat(text)
    worst = min(cmp_["prioridades"], key=lambda r: r["desvio"], default=None)
    body = (f"{worst['prioridad']}: objetivo {worst['peso_objetivo']}%, real {worst['porcentaje_real']}%"
            if worst else f"{_hours(act['minutos_totales_vscode'])} en VS Code esta semana")
    notify.send("drift", "📊 Tu balance semanal está listo", body,
                speak="Tu balance semanal está listo en el chat.")
    return text


def start_report(days: int = 7):
    """Genera el balance en segundo plano (botón de la interfaz)."""
    def job():
        try:
            if generate_report(days) is None:
                notify.send("drift", "📊 Balance semanal", "Todavía no hay suficiente actividad para un balance "
                            "(menos de 1 h en VS Code y sin compromisos).", toast=False)
        except Exception as e:
            log.exception("Balance semanal")
            notify.send("drift", "📊 Balance semanal", f"No pude prepararlo ahora: {e}", toast=False)

    threading.Thread(target=job, daemon=True, name="balance").start()


def last_report() -> dict | None:
    init()
    with memory._db() as conn:
        r = conn.execute("SELECT * FROM drift_reports WHERE text IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def _week_key(d: datetime | None = None) -> str:
    y, w, _ = (d or datetime.now()).isocalendar()
    return f"{y}-W{w:02d}"


def _loop():
    while True:
        try:
            from . import profile

            s = settings.get()
            now = datetime.now()
            if (s["drift_weekly"] and not profile.hibernating()
                    and now.weekday() >= int(s["drift_day"]) and 9 <= now.hour < 22):
                week = _week_key(now)
                with memory._db() as conn:
                    done = conn.execute("SELECT 1 FROM drift_reports WHERE week = ?", (week,)).fetchone()
                if not done:
                    generate_report(7, week)
        except Exception:
            log.exception("Balance semanal automático")
        time.sleep(CHECK_SECONDS)


_started = False


def start():
    global _started
    if not _started:
        _started = True
        init()
        threading.Thread(target=_loop, daemon=True, name="desvio").start()


# ---------------------------------------------------------------- herramientas para Mimir

def tool_balance(dias: int = 7) -> dict:
    dias = max(1, min(int(dias or 7), 60))
    out = compare(activity(dias, fresh=True))
    out["nota"] = "Solo incluye tiempo en VS Code; el trabajo fuera del código no aparece."
    return out


def tool_fijar(prioridades: list, fuera_del_codigo: list | None = None, periodo: str = "") -> dict:
    if not prioridades:
        return {"error": "Necesito al menos una prioridad."}
    data = set_priorities(prioridades, fuera_del_codigo, periodo)
    roots = _known_roots()
    for p in data["items"]:
        p["carpetas_detectadas"] = [r.name for n, r in roots.items() if _matches(n, p)][:5]
    return {"ok": True, "guardadas": data["items"], "fuera_del_codigo": data["fuera_del_codigo"],
            "nota": "Si alguna prioridad no tiene carpetas detectadas, pregúntale en qué carpeta está "
                    "y vuelve a guardarla con 'carpetas'."}


_names_cache: tuple[float, list[str]] = (0.0, [])


def _project_names() -> list[str]:
    """Carpetas conocidas (VS Code recientes + autorizadas), sin tocar git: va en cada mensaje."""
    global _names_cache
    if time.time() - _names_cache[0] < CACHE_SECONDS:
        return _names_cache[1]
    try:
        names = sorted({r.name for r in _known_roots().values()})[:25]
    except Exception:
        names = []
    _names_cache = (time.time(), names)
    return names


def declarations() -> list[dict]:
    known = ", ".join(_project_names()) or "(ninguna aún)"
    return [
        {
            "name": "balance_de_tiempo",
            "description": "Muestra dónde se fue el tiempo real del usuario (minutos por proyecto en VS Code, "
            "commits, compromisos) y lo compara con sus prioridades declaradas. Úsala para hacer balance, "
            "planificar o cuando diga que no le alcanza el tiempo.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {"dias": {"type": "integer", "description": "Días hacia atrás (por defecto 7)."}},
            },
        },
        {
            "name": "fijar_prioridades",
            "description": "Guarda las prioridades ACTUALES del usuario (reemplaza las anteriores), para "
            "detectar si su tiempo se desvía de ellas. Úsala cuando declare o cambie sus prioridades. "
            f"Carpetas de proyectos conocidas en su disco/VS Code: {known}.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {
                    "prioridades": {
                        "type": "array",
                        "description": "De más a menos importante (máx. 6).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "proyecto": {"type": "string"},
                                "carpetas": {"type": "array", "items": {"type": "string"},
                                             "description": "Nombres de carpeta del proyecto (de la lista conocida)."},
                                "peso": {"type": "integer", "description": "% del tiempo de código que quiere dedicarle (opcional)."},
                                "motivo": {"type": "string"},
                            },
                            "required": ["proyecto"],
                        },
                    },
                    "fuera_del_codigo": {"type": "array", "items": {"type": "string"},
                                         "description": "Prioridades que no se hacen en VS Code (ventas, prospección…)."},
                    "periodo": {"type": "string", "description": "Para cuándo valen, p. ej. 'diciembre 2026'."},
                },
                "required": ["prioridades"],
            },
        },
    ]


FUNCTIONS = {"balance_de_tiempo": tool_balance, "fijar_prioridades": tool_fijar}
