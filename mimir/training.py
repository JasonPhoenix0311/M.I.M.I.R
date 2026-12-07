"""Entrenamiento guiado: Mimir entrevista al usuario por temas para conocerlo a fondo.

El progreso se guarda en data/training.json. Mimir marca los temas con la herramienta
`registrar_avance_entrenamiento` (solo disponible en el modo Entrenamiento). Lo que aprende
de cada respuesta lo guarda el módulo de memoria como siempre (tabla facts).
"""

import json
import threading
import time

from . import config

PATH = config.DATA_DIR / "training.json"
_lock = threading.Lock()

AREAS = [
    {"id": "historia", "title": "Quién eres", "emoji": "🧭",
     "goal": "su historia, formación, de dónde viene, qué le trajo hasta aquí y qué le mueve de verdad"},
    {"id": "trabajo", "title": "Cómo trabajas", "emoji": "⚙️",
     "goal": "horarios y energía a lo largo del día, cómo se organiza, herramientas, qué le distrae, "
             "cómo toma decisiones y qué le hace procrastinar"},
    {"id": "proyectos", "title": "Tus proyectos", "emoji": "🚀",
     "goal": "cada proyecto activo: problema que resuelve, cliente, estado, stack, próximo hito, bloqueos "
             "y en qué carpeta del disco está (para analizarla si está autorizada)"},
    {"id": "negocio", "title": "Negocio y clientes", "emoji": "💼",
     "goal": "qué servicios vende, precios, clientes actuales e ideales, cómo consigue clientes, "
             "ingresos y gastos aproximados, competencia"},
    {"id": "habilidades", "title": "Habilidades y stack", "emoji": "🛠️",
     "goal": "lenguajes, frameworks y herramientas que domina y su nivel real, en qué es fuerte, "
             "qué le cuesta y qué quiere aprender"},
    {"id": "objetivos", "title": "Objetivos", "emoji": "🎯",
     "goal": "metas a 90 días, 1 año y 5 años, cómo medirá el éxito y qué está dispuesto a sacrificar"},
    {"id": "asesoria", "title": "Cómo quieres que te asesore", "emoji": "🧠",
     "goal": "cuándo retarle y cuándo apoyarle, cómo darle malas noticias, qué hacer si procrastina, "
             "límites del humor, formato de respuestas, temas que no quiere tocar"},
    {"id": "vida", "title": "Tu mundo (opcional)", "emoji": "🌱",
     "goal": "rutinas, intereses, lo que le recarga, personas importantes; SOLO lo que quiera compartir"},
]
AREA_IDS = [a["id"] for a in AREAS]
STATUS = {"pendiente": "Pendiente", "en_curso": "En curso", "cubierto": "Cubierto"}


def _load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def state() -> list[dict]:
    data = _load()
    return [{**a, "status": data.get(a["id"], {}).get("status", "pendiente"),
             "summary": data.get(a["id"], {}).get("summary", ""),
             "updated": data.get(a["id"], {}).get("updated", 0)} for a in AREAS]


def progress() -> int:
    s = state()
    pts = sum(1 if a["status"] == "cubierto" else 0.4 if a["status"] == "en_curso" else 0 for a in s)
    return round(100 * pts / len(s))


def set_area(area: str, status: str, summary: str = "") -> dict:
    if area not in AREA_IDS:
        return {"error": f"Tema desconocido. Usa uno de: {', '.join(AREA_IDS)}"}
    if status not in STATUS:
        status = "en_curso"
    with _lock:
        data = _load()
        prev = data.get(area, {})
        data[area] = {"status": status, "summary": (summary or prev.get("summary", "")).strip()[:600],
                      "updated": time.time()}
        PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    from . import events

    events.publish({"type": "training_changed"})
    return {"ok": True, "tema": area, "estado": status, "progreso_total": f"{progress()}%"}


def reset_area(area: str) -> None:
    with _lock:
        data = _load()
        data.pop(area, None)
        PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def next_area() -> dict | None:
    s = state()
    return next((a for a in s if a["status"] == "en_curso"), None) or \
        next((a for a in s if a["status"] == "pendiente"), None)


def prompt_block(user: str) -> str:
    lines = []
    for a in state():
        mark = {"pendiente": "☐", "en_curso": "◐", "cubierto": "☑"}[a["status"]]
        lines.append(f"{mark} {a['id']} — {a['title']}: {a['goal']}"
                     + (f"\n    Resumen hasta ahora: {a['summary']}" if a["summary"] else ""))
    nxt = next_area()
    from . import documents

    folders = documents.folders()
    return f"""\
Modo ENTRENAMIENTO: es una sesión guiada para que conozcas a fondo a {user}. Tú llevas la entrevista, \
como un mentor que acaba de llegar y quiere entender a quién va a asesorar. Aún no estás para dar \
consejos largos: escucha, pregunta y entiende (un comentario breve o una pulla está bien).

Cómo llevar la sesión:
- Una pregunta a la vez (como mucho dos muy relacionadas). Reacciona a lo que responde antes de \
la siguiente: comenta, conecta con lo que ya sabes, muestra que escuchas.
- Profundiza en vez de pasar lista: pide ejemplos concretos, números, el porqué. Si responde con \
evasivas o generalidades, insiste con elegancia.
- No preguntes lo que ya sabes (ver "Lo que has aprendido"); si dudas de algo, confírmalo en una frase.
- Cada 4–6 respuestas, resume en 2–3 líneas lo que entendiste y pide que te corrija.
- Cuando un tema esté bien cubierto, llama a `registrar_avance_entrenamiento` (estado "cubierto" y un \
resumen de 2–4 frases) y propón el siguiente. Al empezar un tema, regístralo como "en_curso".
- Si {user} quiere hablar de otro tema, síguele. Los temas personales son opcionales: si no quiere \
contar algo, respétalo sin insistir.
- Proyectos y documentos: pregunta en qué carpeta está cada proyecto. Si está dentro de las carpetas \
autorizadas, analízala con `resumen_carpeta` (y `leer_documento` para lo importante) y pregúntale \
sobre lo que veas, en lugar de pedirle que te lo explique todo. Si no está autorizada, dile que la \
añada en 🎓 Entrenamiento → Carpetas (tú no puedes darte permisos).
- Si es por voz, sé más breve todavía.

Carpetas autorizadas ahora: {", ".join(folders) if folders else "ninguna todavía"}.

Temario (☐ pendiente · ◐ en curso · ☑ cubierto). Progreso total: {progress()}%.
{chr(10).join(lines)}

{"Siguiente tema sugerido: " + nxt["id"] + " (" + nxt["title"] + ")." if nxt else "Todos los temas están cubiertos: repasa lo que sabes, detecta huecos o contradicciones y pregunta por ellos."}"""


def registrar_avance_entrenamiento(tema: str, estado: str, resumen: str = "") -> dict:
    return set_area(tema, estado, resumen)


DECLARATIONS = [{
    "name": "registrar_avance_entrenamiento",
    "description": "Marca el avance de un tema del entrenamiento guiado (para que el usuario vea su progreso).",
    "parameters_json_schema": {
        "type": "object",
        "properties": {
            "tema": {"type": "string", "enum": AREA_IDS},
            "estado": {"type": "string", "enum": list(STATUS)},
            "resumen": {"type": "string", "description": "2–4 frases con lo que aprendiste de este tema."},
        },
        "required": ["tema", "estado"],
    },
}]
FUNCTIONS = {"registrar_avance_entrenamiento": registrar_avance_entrenamiento}
