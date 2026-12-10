"""Bienvenida de primera vez: Mimir se presenta y conoce a su nuevo usuario.

Solo aparece en una instalación nueva (sin conversaciones ni recuerdos). Mimir hace unas
pocas preguntas, una a una, y con las respuestas arranca todo lo demás: prioridades (detector
de desvío), tareas, notas en Átomo y un perfil (data/perfil.md) que lee en cada mensaje.

Estado en la tabla meta, clave «bienvenida»: activa | hecha | omitida (sin valor = pendiente).
"""

import logging
import re
import time

from . import config, memory

log = logging.getLogger("mimir.welcome")

KEY = "bienvenida"
STARTED_KEY = "bienvenida_inicio"
START_MESSAGE = "[Inicio de la bienvenida]"  # mensaje oculto que la arranca
MAX_TURNS = 30          # si nunca la cierra, se da por hecha
MAX_DAYS = 3


def _get(key: str) -> str:
    memory.init()
    with memory._db() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else ""


def _set(key: str, value: str) -> None:
    memory.init()
    with memory._db() as conn:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def status() -> str:
    """pendiente | activa | hecha | omitida."""
    s = _get(KEY)
    if s:
        return s
    # Nunca marcada: solo es «nueva» si Mimir aún no sabe nada. Quien ya lo usaba antes de que
    # existiera la bienvenida no la ve.
    cid = memory.main_conversation_id()
    if memory.get_messages(cid, limit=1) or memory.list_facts():
        _set(KEY, "hecha")
        return "hecha"
    return "pendiente"


NAME_KEY = "bienvenida_sin_nombre"


def start() -> None:
    _set(KEY, "activa")
    _set(STARTED_KEY, str(time.time()))
    _set(NAME_KEY, "" if _has_name() else "1")  # sin nombre hay una pregunta más


def _answers() -> int:
    """Respuestas del usuario desde que empezó la bienvenida (sin contar el arranque oculto)."""
    started = float(_get(STARTED_KEY) or time.time())
    cid = memory.main_conversation_id()
    with memory._db() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user' AND hidden = 0 "
            "AND created_at >= ?", (cid, started)).fetchone()[0]


def skip() -> None:
    _set(KEY, "omitida")


def _active() -> bool:
    if _get(KEY) != "activa":
        return False
    # Red de seguridad: si Mimir nunca la cerró, no la arrastramos para siempre.
    try:
        started = float(_get(STARTED_KEY) or time.time())
        cid = memory.main_conversation_id()
        with memory._db() as conn:
            turns = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user' AND created_at >= ?",
                (cid, started)).fetchone()[0]
        if turns > MAX_TURNS or time.time() - started > MAX_DAYS * 86400:
            _set(KEY, "hecha")
            return False
    except Exception:
        pass
    return True


def _has_name() -> bool:
    return bool(config.USER_NAME)


PROMPT = """PRIMER ENCUENTRO — BIENVENIDA. Es la primera vez que hablas con {who}; no sabes nada de esta persona{name_note}.
Tu objetivo: conocerla en unos cinco minutos para ser útil desde el primer día. Sé tú mismo (ingenioso, cálido, directo), pero breve: es una conversación, no un formulario.
No sabes su género: usa formas neutras (p. ej. «¿en qué estás trabajando?», no «metido/metida») hasta que lo deje claro.

Cuando recibas «{start}» (lo envía la app al pulsar «Empecemos»; no lo menciones):
- Preséntate en 3-4 frases: quién eres y qué harás por {who} — recuerdas y aprendes de cada conversación; mantienes Átomo, su mapa de proyectos e ideas; llevas tareas, compromisos y prioridades y avisas si su tiempo se desvía; con su permiso puedes conectar correo, calendario y música; puede hablarte por voz, también desde el celular. Todo se queda en su computadora.
- Di que harás unas pocas preguntas para empezar con buen pie y haz SOLO la primera.

Las preguntas, de UNA en UNA (reacciona en una frase a cada respuesta antes de la siguiente; si una respuesta ya cubre otra pregunta, sáltala):
{name_question}1. ¿A qué se dedica? (trabajo, estudios, en qué es bueno)
2. ¿En qué proyectos está ahora mismo?
3. De esos, ¿cuál es la prioridad este mes? → guárdala con `fijar_prioridades` (de más a menos importante).
4. ¿Cómo trabaja mejor? Horarios, qué lo distrae, y si prefiere que lo empujes de frente o con tacto.
5. ¿En qué quiere que le ayudes primero?

Mientras tanto, guarda lo útil EN EL MISMO TURNO en que lo cuenta, sin interrumpir la charla (menciónalo en media frase, sin detalles técnicos):
- Cada entrega, fecha o pendiente concreto → `crear_tarea` con su proyecto (y la fecha si la dijo).
- Cuando describa sus proyectos → UNA nota por proyecto con `atomo_guardar`, titulada exactamente con el nombre corto del proyecto (el mismo que usarás en prioridades y tareas, p. ej. «Brote», no «Proyecto Brote»): de qué va, para quién, en qué punto está. Si ya existe, usa modo «anadir»; no la repitas al final.
- REGLA: nunca digas que guardaste, anotaste o «vas a» guardar algo si no llamas a la herramienta en ese mismo turno.

Llama a `terminar_bienvenida` SOLO después de su respuesta a la última pregunta (o antes si quiere parar: respétalo y cierra con lo que tengas). Ese mismo turno, cierra con un resumen de 2-3 frases de lo que entendiste y una primera propuesta concreta para hoy, y dile que puede corregirte cuando quiera."""


def prompt_block(user: str) -> str:
    if not _active():
        return ""
    has_name = _has_name()
    return PROMPT.format(
        who=user if has_name else "tu nuevo usuario",
        name_note="" if has_name else " (ni siquiera su nombre)",
        name_question="" if has_name else "0. ¿Cómo quiere que lo llames? (guárdalo en `terminar_bienvenida` → nombre)\n",
        start=START_MESSAGE,
    )


# ---------------------------------------------------------------- herramienta

def _save_name(name: str) -> None:
    """Guarda el nombre en .env (solo la línea MIMIR_USER_NAME) y lo aplica sin reiniciar."""
    name = re.sub(r"[\r\n=]", " ", name).strip()[:40]
    if not name:
        return
    env = config.ROOT / ".env"
    try:
        lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
        for i, line in enumerate(lines):
            if line.startswith("MIMIR_USER_NAME="):
                lines[i] = f"MIMIR_USER_NAME={name}"
                break
        else:
            lines.append(f"MIMIR_USER_NAME={name}")
        env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as e:
        log.warning("No pude guardar el nombre en .env: %s", e)
    config.USER_NAME = name


def tool_terminar(perfil: str, nombre: str = "", quiere_parar: bool = False) -> dict:
    perfil = (perfil or "").strip()
    if not perfil:
        return {"error": "Escribe el perfil (aunque sea corto) antes de cerrar la bienvenida."}
    need = 6 if _get(NAME_KEY) else 5
    got = _answers()
    if got < need and not quiere_parar:
        # El modelo tiende a cerrar antes de tiempo: no lo dejamos salvo que el usuario pida parar.
        return {"error": f"Todavía no: lleva {got} de {need} respuestas. NO cierres ni digas que terminaste; "
                         "haz la siguiente pregunta pendiente. Llama a terminar_bienvenida después de la última "
                         "respuesta (o con quiere_parar=true si el usuario pidió parar)."}
    if nombre and not _has_name():
        _save_name(nombre)
    user = config.USER_NAME or "el usuario"
    stamp = time.strftime("%Y-%m-%d")
    path = config.PROFILE_PATH
    try:
        old = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        if old:
            text = f"{old}\n\n## Lo que me contó en la bienvenida ({stamp})\n\n{perfil}\n"
        else:
            text = (f"# Perfil de {user}\n\n_Lo escribió Mimir en la bienvenida ({stamp}). Corrígelo o "
                    f"amplíalo cuando quieras: Mimir lo lee en cada conversación._\n\n{perfil}\n")
        path.write_text(text, encoding="utf-8")
    except OSError as e:
        return {"error": f"No pude guardar el perfil: {e}"}
    _set(KEY, "hecha")
    return {"ok": True, "perfil_guardado_en": str(path.name),
            "nota": "Bienvenida terminada. Cierra con el resumen y una primera propuesta concreta."}


DECLARATIONS: list[dict] = []
FUNCTIONS = {"terminar_bienvenida": tool_terminar}

_DECL = {
    "name": "terminar_bienvenida",
    "description": "Cierra la bienvenida de primera vez y guarda el perfil del usuario (Mimir lo leerá en "
    "cada conversación). Úsala al final de las preguntas o si el usuario quiere parar.",
    "parameters_json_schema": {
        "type": "object",
        "properties": {
            "perfil": {"type": "string", "description": "Markdown breve, en tercera persona: a qué se dedica, "
                       "proyectos, prioridad, cómo trabaja mejor, cómo prefiere que le hables y qué espera de Mimir."},
            "nombre": {"type": "string", "description": "Cómo quiere que lo llames (solo si no lo sabías)."},
            "quiere_parar": {"type": "boolean", "description": "true solo si el usuario pidió terminar antes."},
        },
        "required": ["perfil"],
    },
}


def declarations() -> list[dict]:
    try:
        return [_DECL] if _active() else []
    except Exception:
        return []
