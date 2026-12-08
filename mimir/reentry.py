"""«¿Dónde me quedé?»: un resumen de 20 segundos al volver a un proyecto.

- Automático: cuando pones al frente en VS Code un proyecto que no tocabas desde hace horas
  (por defecto 12), Mimir te deja en el chat dónde lo dejaste: qué hacías, en qué archivos,
  qué quedó sin commit, qué tienes comprometido y por dónde empezar.
- A demanda: pregúntale «¿dónde me quedé?» (o «¿dónde me quedé con Rangokit?») y usa la
  herramienta `donde_me_quede`.

Como la bitácora, nunca lee el contenido de tu código: solo nombres de archivo, estadísticas de
git (rama, commits, cambios pendientes), notas de la bitácora y lo que hablaste con Mimir.
"""

import json
import logging
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from . import config, memory, notify, settings

log = logging.getLogger("mimir.reentry")

IGNORED = {"untitled (workspace)", "add folder to workspace", "welcome", "bienvenida", "settings",
           "configuración", "keyboard shortcuts", "release notes", "get started"}
_last_seen: dict[str, float] = {}     # proyecto -> última vez que estuvo al frente
_briefing: set[str] = set()           # resúmenes en preparación (evita duplicados)
_lock = threading.Lock()


# ---------------------------------------------------------------- git (solo metadatos)

def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.rstrip() if r.returncode == 0 else ""  # sin lstrip: "git status" empieza por espacio
    except Exception:
        return ""


def git_state(root: Path) -> dict:
    if not (root / ".git").exists():
        return {}
    status = [l for l in _git(root, "status", "--porcelain").splitlines() if l.strip()]
    commits = _git(root, "log", "-6", "--date=format:%d/%m %H:%M", "--pretty=format:%h · %ad · %s")
    return {
        "rama": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "ultimos_commits": commits.splitlines(),
        "cambios_sin_commit": len(status),
        "archivos_sin_commit": [l[3:] for l in status[:12]],
        "resumen_cambios": _git(root, "diff", "--shortstat", "HEAD"),
        "stash": len(_git(root, "stash", "list").splitlines()),
    }


# ---------------------------------------------------------------- datos del proyecto

def _norm(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def resolve_root(project: str) -> Path | None:
    from . import documents, worksession

    roots = dict(worksession._workspace_paths())
    for f in documents.folders():
        roots.setdefault(Path(f).name.lower(), Path(f))
    n = _norm(project)
    for name, p in roots.items():
        if _norm(name) == n:
            return p
    for name, p in roots.items():
        m = _norm(name)
        if len(n) >= 4 and (n in m or m in n):
            return p
    return None


def _sessions_with(project: str, exclude_id: int | None = None, limit: int = 3) -> list[dict]:
    """Últimas sesiones de trabajo en las que el proyecto tuvo tiempo al frente."""
    from . import worksession

    worksession.init()
    out = []
    key = project.lower()
    with memory._db() as conn:
        for r in conn.execute("SELECT * FROM work_sessions ORDER BY started_at DESC LIMIT 200").fetchall():
            if exclude_id and r["id"] == exclude_id:
                continue
            st = json.loads(r["stats"] or "{}")
            secs = next((v for k, v in st.get("projects", {}).items() if k.lower() == key), 0)
            if secs < 120:
                continue
            files = {k.split("/", 1)[1]: v for k, v in st.get("files", {}).items()
                     if "/" in k and k.split("/", 1)[0].lower() == key}
            notes = [n[0] for n in conn.execute(
                "SELECT content FROM work_notes WHERE session_id = ? ORDER BY id", (r["id"],)).fetchall()]
            out.append({"id": r["id"], "inicio": r["started_at"], "fin": r["ended_at"] or r["started_at"],
                        "minutos": round(secs / 60),
                        "archivos": [f for f, _ in sorted(files.items(), key=lambda x: -x[1])[:6]],
                        "notas": notes})
            if len(out) >= limit:
                break
    return out


def last_seen(project: str, exclude_id: int | None = None) -> float | None:
    s = _sessions_with(project, exclude_id, limit=1)
    return s[0]["fin"] if s else None


def _ago(ts: float) -> str:
    h = (time.time() - ts) / 3600
    if h < 1:
        return "hace menos de una hora"
    if h < 36:
        return f"hace {round(h)} h"
    return f"hace {round(h / 24)} días"


def gather(project: str, exclude_id: int | None = None) -> dict:
    """Todo lo que sabemos de dónde quedó el proyecto (sin contenido de código)."""
    from . import worksession

    sessions = _sessions_with(project, exclude_id)
    root = resolve_root(project)
    data: dict = {"proyecto": project, "carpeta": str(root) if root else None}
    if sessions:
        last = sessions[0]
        data["ultima_vez"] = f"{datetime.fromtimestamp(last['fin']):%d/%m %H:%M} ({_ago(last['fin'])})"
        data["sesiones_recientes"] = [
            {"fecha": f"{datetime.fromtimestamp(s['inicio']):%d/%m}", "minutos": s["minutos"],
             "archivos_mas_trabajados": s["archivos"], "notas_bitacora": s["notas"]} for s in sessions]
    else:
        data["ultima_vez"] = "sin sesiones registradas en la bitácora"
    if root:
        data["git"] = git_state(root)
        if sessions:  # cambios hechos fuera de VS Code (o en otra herramienta) desde la última sesión
            data["modificados_despues"] = worksession._changed_files(root, sessions[0]["fin"] + 60, limit=10)

    since = time.time() - 30 * 86400
    hits = [h for h in memory.search_messages(project.replace("-", " "), limit=10) if h["created_at"] > since]
    data["lo_que_hablo_con_mimir"] = [
        f"{datetime.fromtimestamp(h['created_at']):%d/%m} {'él' if h['role'] == 'user' else 'Mimir'}: {h['fragmento']}"
        for h in sorted(hits, key=lambda h: -h["created_at"])[:6]]

    n = _norm(project)
    try:
        from . import commitments

        def related(c: dict) -> bool:
            cp = _norm(c["project"] or "")
            return bool(n) and ((bool(cp) and (n in cp or cp in n)) or n in _norm(c["text"]))

        data["compromisos_pendientes"] = [commitments.public(c) for c in commitments.list_pending() if related(c)]
    except Exception:
        data["compromisos_pendientes"] = []
    data["lo_que_sabes_del_proyecto"] = [
        f["content"] for f in memory.list_facts()
        if f["project"] and (n in _norm(f["project"]) or _norm(f["project"]) in n)][:6]
    return data


# ---------------------------------------------------------------- resumen

BRIEF_PROMPT = """\
{user} acaba de volver a «{project}» después de un tiempo. Dale el resumen «¿dónde me quedé?»: \
lo que necesita para retomar en 20 segundos de lectura. Va al chat como mensaje tuyo.

Formato (Markdown, 70–150 palabras, sin relleno ni saludo largo):
**↩️ {project}** — última vez {when}.
- **Estabas en:** qué hacía, deducido de las notas, archivos y commits.
- **Quedó a medias:** cambios sin commit, rama, stash, lo que se ve inconcluso. Omite si no hay nada.
- **Pendiente:** compromisos o cosas que dijo que haría con este proyecto. Omite si no hay.
- **Primer paso:** una acción concreta y pequeña para arrancar ya.

Una pincelada de tu personalidad está bien (una frase), pero lo importante es que sea útil. \
No inventes nada que no salga de los datos; si hay pocos, dilo en una línea.

Datos:
{data}
"""


def brief(project: str, exclude_id: int | None = None) -> str:
    from . import personality
    from .brain import get_brain

    data = gather(project, exclude_id)
    msg = BRIEF_PROMPT.format(user=config.USER_NAME or "el usuario", project=project,
                              when=data["ultima_vez"], data=json.dumps(data, ensure_ascii=False, indent=1))
    return get_brain().generate_sync(personality.build_system_prompt("desarrollo"), msg, config.BACKGROUND_MODELS)


def _deliver(project: str, exclude_id: int | None, gap_h: float):
    try:
        text = brief(project, exclude_id)
        if text:
            notify.post_to_chat(text)
            notify.send("reentry", f"↩️ De vuelta en {project}",
                        f"Llevabas {round(gap_h)} h sin tocarlo. Te dejé en el chat dónde te quedaste.",
                        data={"project": project})
            log.info("Resumen de regreso a %s (%.0f h sin tocarlo)", project, gap_h)
    except Exception:
        log.exception("Resumen «¿dónde me quedé?»")
    finally:
        with _lock:
            _briefing.discard(project.lower())


def on_focus(project: str | None, session_id: int | None):
    """La bitácora lo llama en cada muestra con el proyecto al frente."""
    if not project or project.strip().lower() in IGNORED:
        return
    key = project.lower()
    now = time.time()
    with _lock:
        seen = _last_seen.get(key)
        _last_seen[key] = now
        if key in _briefing:
            return
    if seen is None:  # primera vez en este arranque: lo buscamos en sesiones anteriores
        seen = last_seen(project, exclude_id=session_id)
        if seen is None:
            return  # proyecto nuevo: no hay dónde haberse quedado
    s = settings.get()
    gap_h = (now - seen) / 3600
    if not s["reentry_brief"] or gap_h < float(s["reentry_hours"]):
        return
    with _lock:
        _briefing.add(key)
    threading.Thread(target=_deliver, args=(project, session_id, gap_h), daemon=True,
                     name="donde-me-quede").start()


# ---------------------------------------------------------------- herramienta para Mimir

def _current_project() -> str | None:
    from . import worksession

    s = worksession.tracker.session
    if s and s.get("projects"):
        candidates = {k: v for k, v in s["projects"].items() if k.lower() not in IGNORED}
        if candidates:
            # el que estuvo al frente más recientemente
            recent = max(candidates, key=lambda k: _last_seen.get(k.lower(), 0))
            return recent
    with memory._db() as conn:
        for r in conn.execute("SELECT stats FROM work_sessions ORDER BY started_at DESC LIMIT 20").fetchall():
            projects = {k: v for k, v in json.loads(r["stats"] or "{}").get("projects", {}).items()
                        if k.lower() not in IGNORED}
            if projects:
                return max(projects, key=projects.get)
    return None


def tool_donde(proyecto: str = "") -> dict:
    project = (proyecto or "").strip() or _current_project()
    if not project:
        return {"error": "No sé de qué proyecto hablas y la bitácora no tiene sesiones. Pregúntale cuál."}
    root = resolve_root(project)
    if root and root.name.lower() != project.lower():
        # usa el nombre de carpeta, que es como lo registra la bitácora
        if _sessions_with(root.name, limit=1):
            project = root.name
    from . import worksession

    live = worksession.tracker.session
    data = gather(project, exclude_id=live["id"] if live else None)
    data["instrucciones"] = ("Responde como un resumen «¿dónde me quedé?»: estabas en / quedó a medias / "
                             "pendiente / primer paso. Breve. No inventes.")
    return data


DECLARATIONS = [
    {
        "name": "donde_me_quede",
        "description": "Reúne dónde dejó el usuario un proyecto: últimas sesiones y notas de la bitácora, "
        "archivos trabajados, estado de git (rama, commits, cambios sin commit), compromisos y lo hablado. "
        "Úsala cuando pregunte «¿dónde me quedé?», «¿en qué iba?» o quiera retomar un proyecto.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"proyecto": {"type": "string", "description": "Nombre o carpeta del proyecto; vacío = el actual/último."}},
        },
    },
]

FUNCTIONS = {"donde_me_quede": tool_donde}
