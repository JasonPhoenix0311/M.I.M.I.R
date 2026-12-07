"""Bitácora de trabajo: Mimir acompaña en silencio tus sesiones en VS Code.

- Detecta cuándo abres/cierras VS Code (sesión de trabajo).
- Cada 20 s mira qué proyecto y archivo tienes al frente (título de la ventana).
- Cada cierto tiempo y al terminar, redacta notas breves de los avances con el modelo
  secundario: archivos modificados, commits de git, tiempo por proyecto y lo que hablaste
  con Mimir. Nunca lee ni envía el contenido de tu código.
- "Luz Nocturna": retroalimentación hablada del día (solo voz), con su personalidad.
"""

import ctypes
import json
import logging
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from . import config, events, memory, settings

log = logging.getLogger("mimir.work")

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  REAL NOT NULL,
    ended_at    REAL,
    stats       TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS work_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES work_sessions(id) ON DELETE CASCADE,
    created_at  REAL NOT NULL,
    content     TEXT NOT NULL
);
"""

SAMPLE_SECONDS = 20
END_GRACE = 120            # VS Code cerrado este tiempo = fin de la sesión
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next",
                ".idea", ".vscode", "data", "coverage", ".cache", "target", "bin", "obj"}
VSCODE_STORAGE = Path(os.environ.get("APPDATA", "")) / "Code" / "User" / "globalStorage" / "storage.json"


def init():
    with memory._db() as conn:
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------- observar VS Code

def _vscode_running() -> bool:
    import psutil

    return any((p.info["name"] or "").lower() == "code.exe" for p in psutil.process_iter(["name"]))


def _foreground_vscode_title() -> str | None:
    """Título de la ventana activa si es VS Code (si no, None)."""
    import psutil

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        if psutil.Process(pid.value).name().lower() != "code.exe":
            return None
    except Exception:
        return None
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _parse_title(title: str) -> tuple[str | None, str | None]:
    """'● app.js - Atlas - Visual Studio Code' -> ('app.js', 'Atlas')."""
    parts = [p.strip() for p in title.replace("●", "").split(" - ")]
    if parts and parts[-1].startswith("Visual Studio Code"):
        parts = parts[:-1]
    if not parts:
        return None, None
    if len(parts) == 1:
        return None, parts[0]
    # Área de trabajo con varias carpetas: si el título incluye la carpeta activa
    # ("archivo - carpeta - Untitled (Workspace)"), el proyecto es esa carpeta.
    if len(parts) >= 3 and "(workspace)" in parts[-1].lower():
        return parts[0], parts[-2]
    return parts[0], parts[-1]


def _workspace_paths() -> dict[str, Path]:
    """Nombre de carpeta -> ruta, a partir de los proyectos recientes de VS Code."""
    try:
        raw = VSCODE_STORAGE.read_text(encoding="utf-8")
    except Exception:
        return {}
    out = {}
    for uri in re.findall(r"file:///([^\"]+)", raw):
        p = Path(unquote(uri))
        if p.is_dir():
            out.setdefault(p.name.lower(), p)
    return out


def _changed_files(root: Path, since: float, limit: int = 40) -> list[str]:
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")]
        for f in filenames:
            p = Path(dirpath) / f
            try:
                if p.stat().st_mtime > since:
                    found.append(str(p.relative_to(root)).replace("\\", "/"))
            except OSError:
                pass
        if len(found) >= limit:
            break
    return found[:limit]


def _git_commits(root: Path, since: float) -> list[str]:
    if not (root / ".git").exists():
        return []
    try:
        r = subprocess.run(["git", "-C", str(root), "log", f"--since=@{int(since)}", "--pretty=format:%h %s"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return [x for x in r.stdout.splitlines() if x.strip()][:20]
    except Exception:
        return []


# ---------------------------------------------------------------- sesión

class Tracker:
    def __init__(self):
        self.session: dict | None = None
        self.closed_since: float | None = None
        self.lock = threading.Lock()

    # --- ciclo de vida
    def _start(self):
        now = time.time()
        with memory._db() as conn:
            sid = conn.execute("INSERT INTO work_sessions (started_at) VALUES (?)", (now,)).lastrowid
        self.session = {"id": sid, "start": now, "focused": 0.0, "projects": {}, "files": {},
                        "last_note": now, "last_save": now}
        log.info("Sesión de trabajo iniciada (VS Code abierto)")
        events.publish({"type": "work_session", "on": True})

    def _save(self):
        s = self.session
        stats = {k: s[k] for k in ("focused", "projects", "files")}
        with memory._db() as conn:
            conn.execute("UPDATE work_sessions SET stats = ? WHERE id = ?", (json.dumps(stats), s["id"]))
        s["last_save"] = time.time()

    def _end(self):
        s = self.session
        self._save()
        try:
            self.write_note(final=True)
        except Exception:
            log.exception("Nota final de la sesión")
        with memory._db() as conn:
            conn.execute("UPDATE work_sessions SET ended_at = ? WHERE id = ?", (time.time(), s["id"]))
        log.info("Sesión de trabajo terminada (%.0f min al frente)", s["focused"] / 60)
        self.session = None
        events.publish({"type": "work_session", "on": False})

    # --- bucle
    def loop(self):
        while True:
            try:
                from . import profile

                if settings.get()["work_tracking"] and not profile.hibernating():
                    self._tick()
                elif self.session:
                    self._end()
            except Exception:
                log.exception("Bitácora de trabajo")
            time.sleep(SAMPLE_SECONDS)

    def _tick(self):
        running = _vscode_running()
        with self.lock:
            if running:
                self.closed_since = None
                if not self.session:
                    self._start()
                title = _foreground_vscode_title()
                if title:
                    file, project = _parse_title(title)
                    s = self.session
                    s["focused"] += SAMPLE_SECONDS
                    if project:
                        s["projects"][project] = s["projects"].get(project, 0) + SAMPLE_SECONDS
                    if file:
                        key = f"{project}/{file}" if project else file
                        s["files"][key] = s["files"].get(key, 0) + SAMPLE_SECONDS
                    try:  # «¿dónde me quedé?» al volver a un proyecto tras horas sin tocarlo
                        from . import reentry

                        reentry.on_focus(project, s["id"])
                    except Exception:
                        log.exception("¿Dónde me quedé?")
                if time.time() - self.session["last_save"] > 120:
                    self._save()
                interval = float(settings.get()["work_notes_minutes"]) * 60
                if time.time() - self.session["last_note"] > interval:
                    threading.Thread(target=self._safe_note, daemon=True).start()
            elif self.session:
                self.closed_since = self.closed_since or time.time()
                if time.time() - self.closed_since > END_GRACE:
                    self._end()

    def _safe_note(self):
        try:
            self.write_note()
        except Exception:
            log.exception("Nota de trabajo")

    # --- notas
    def digest(self, since: float) -> dict:
        """Lo observado desde `since`: tiempo, proyectos, archivos cambiados, commits y charlas con Mimir."""
        s = self.session or {}
        paths = _workspace_paths()
        changed, commits = {}, {}
        for project in list(s.get("projects", {}))[:6]:
            root = paths.get(project.lower())
            if not root:
                continue
            files = _changed_files(root, since)
            if files:
                changed[project] = files
            log_ = _git_commits(root, since)
            if log_:
                commits[project] = log_
        from .voice import _prompt_leak

        with memory._db() as conn:
            chats = [r[0][:160] for r in conn.execute(
                "SELECT content FROM messages WHERE role = 'user' AND created_at > ? ORDER BY id LIMIT 20",
                (since,)).fetchall()
                if len(r[0]) > 8 and not _prompt_leak(r[0])][:15]  # sin frases sueltas ni transcripciones basura
        top = lambda d: {k: round(v / 60) for k, v in sorted(d.items(), key=lambda x: -x[1])[:8] if v >= 60}
        return {
            "minutos_al_frente": round(s.get("focused", 0) / 60),
            "minutos_por_proyecto": top(s.get("projects", {})),
            "minutos_por_archivo": top(s.get("files", {})),
            "archivos_modificados": changed,
            "commits": commits,
            "lo_que_hablo_con_mimir": chats,
        }

    def write_note(self, final: bool = False):
        s = self.session
        if not s:
            return
        since = s["last_note"]
        s["last_note"] = time.time()
        d = self.digest(since)
        if not (d["archivos_modificados"] or d["commits"] or d["lo_que_hablo_con_mimir"]
                or d["minutos_al_frente"] >= 10):
            return  # nada que anotar
        with memory._db() as conn:
            previous = [r[0] for r in conn.execute(
                "SELECT content FROM work_notes WHERE session_id = ? ORDER BY id", (s["id"],)).fetchall()]
        user = config.USER_NAME or "el usuario"
        prompt = (
            f"Eres el módulo de bitácora de Mimir, el mentor IA de {user}. Redacta notas breves de sus "
            f"AVANCES en esta parte de su sesión de programación, a partir de lo observado (no inventes nada "
            f"que no se deduzca de los datos). Español, frases cortas, en tercera persona, concretas: qué "
            f"proyecto, qué parte (deduce por nombres de archivos), qué se logró o en qué se atascó. "
            f"{'Es el cierre de la sesión: añade una nota de balance.' if final else ''}\n\n"
            f"Notas ya escritas en esta sesión (no las repitas):\n{json.dumps(previous, ensure_ascii=False)}\n\n"
            f"Observado:\n{json.dumps(d, ensure_ascii=False, indent=1)}"
        )
        from .brain import get_brain

        result = get_brain().complete_json_sync(
            prompt, {"type": "object", "properties": {"notas": {"type": "array", "items": {"type": "string"}}},
                     "required": ["notas"]}, config.MEMORY_MODELS)
        notes = [n.strip() for n in result.get("notas", []) if n.strip()][:6]
        if notes:
            with memory._db() as conn:
                conn.execute("INSERT INTO work_notes (session_id, created_at, content) VALUES (?, ?, ?)",
                             (s["id"], time.time(), "\n".join(f"- {n}" for n in notes)))
            log.info("Bitácora: %d nota(s) nuevas", len(notes))


tracker = Tracker()
_started = False


def start():
    global _started
    if not _started:
        _started = True
        init()
        threading.Thread(target=tracker.loop, daemon=True, name="bitacora").start()


# ---------------------------------------------------------------- consultas

def today(since_hours: float = 18) -> list[dict]:
    """Sesiones de trabajo recientes (por defecto, las de hoy) con sus notas."""
    init()
    since = time.time() - since_hours * 3600
    with memory._db() as conn:
        sessions = [dict(r) for r in conn.execute(
            "SELECT * FROM work_sessions WHERE started_at > ? OR ended_at IS NULL ORDER BY started_at",
            (since,)).fetchall()]
        for s in sessions:
            s["stats"] = json.loads(s["stats"] or "{}")
            if tracker.session and tracker.session["id"] == s["id"]:
                s["stats"] = {k: tracker.session[k] for k in ("focused", "projects", "files")}
            s["notes"] = [r[0] for r in conn.execute(
                "SELECT content FROM work_notes WHERE session_id = ? ORDER BY id", (s["id"],)).fetchall()]
    return sessions


# ---------------------------------------------------------------- Luz Nocturna

NIGHT_PROMPT = """\
{user} acaba de decirte «Luz Nocturna»: es vuestro ritual de cierre del día. Dale una \
RETROALIMENTACIÓN HABLADA sobre su jornada de trabajo, como si estuvierais charlando al final del día.

Se va a leer en voz alta, así que:
- Habla de forma natural, como en una conversación, de 1 a 2 minutos (unas 150–260 palabras).
- Sin listas, títulos, emojis ni Markdown. Frases con ritmo, como hablarías.
- Tu personalidad completa, incluido tu nivel de sarcasmo, pero con criterio: si el día fue duro \
o se le nota cansado, más calidez y menos pulla.

Qué cubrir (con lo que de verdad se deduce de los datos, sin inventar):
1. Un balance honesto del día: en qué proyectos estuvo y qué avanzó de verdad.
2. Lo que no avanzó o los patrones que veas (saltar entre proyectos, muchas horas en el mismo \
archivo, cambios sin commits, trabajar hasta tarde…).
3. Dos o tres puntos concretos para mañana.
4. Termina con una pregunta corta o un cierre con chispa, para que pueda responderte si quiere.

Si hoy no hubo sesiones de trabajo, díselo con gracia y pregúntale qué tal le fue.

Datos de hoy:
{data}
"""


def night_review_text() -> str:
    """Genera la retroalimentación nocturna (texto para leer en voz alta)."""
    from . import personality
    from .brain import get_brain

    sessions = today()
    data = []
    for s in sessions:
        st = s["stats"]
        data.append({
            "inicio": datetime.fromtimestamp(s["started_at"]).strftime("%H:%M"),
            "fin": datetime.fromtimestamp(s["ended_at"]).strftime("%H:%M") if s["ended_at"] else "sigue abierta",
            "minutos_al_frente": round(st.get("focused", 0) / 60),
            "proyectos_min": {k: round(v / 60) for k, v in st.get("projects", {}).items() if v >= 60},
            "archivos_mas_trabajados": sorted(st.get("files", {}), key=lambda k: -st["files"][k])[:6],
            "notas": s["notes"],
        })
    # Si la sesión sigue abierta, añadimos lo observado desde la última nota.
    if tracker.session:
        data.append({"desde_la_ultima_nota": tracker.digest(tracker.session["last_note"])})
    user = config.USER_NAME or "el usuario"
    system = personality.build_system_prompt("general", conversation=True)
    msg = NIGHT_PROMPT.format(user=user, data=json.dumps(data, ensure_ascii=False, indent=1) if data else
                              "(hoy no hubo sesiones de VS Code registradas)")

    return get_brain().generate_sync(system, msg)


def start_night_review(owner: str):
    """Prepara la Luz Nocturna en segundo plano y la envía para que se diga en voz alta."""
    def job():
        from . import voice

        events.publish({"type": "voice_state", "state": "transcribing"})
        try:
            text = night_review_text()
        except Exception as e:
            log.exception("Luz Nocturna")
            text = "Quise prepararte la luz nocturna, pero mi cerebro no responde ahora mismo. Inténtalo en un rato."
        # Se guarda en el chat único como mensaje OCULTO: no aparece como texto, pero Mimir
        # lo recuerda y puedes seguir hablándole del tema.
        cid = memory.main_conversation_id()
        memory.add_message(cid, "user", "Luz nocturna (por voz)", hidden=True)
        memory.add_message(cid, "assistant", text, hidden=True)
        resume = voice.conversation.running
        if resume:  # que el micrófono abierto no oiga a Mimir mientras habla
            voice.conversation.paused = True
            voice.conversation.pause_deadline = time.time() + 400
        events.publish({"type": "speak", "text": text, "client": owner, "kind": "night",
                        "resume": resume, "conversation_id": cid}, sticky=True)
        events.publish({"type": "voice_state", "state": "idle"})

    threading.Thread(target=job, daemon=True, name="luz-nocturna").start()
