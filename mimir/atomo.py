"""Átomo: la red de notas de Mimir (estilo Obsidian), con Mimir como núcleo.

- Cada nota es un archivo Markdown en data/atomo/ (o en MIMIR_ATOMO_DIR) y se enlaza con otras
  usando [[Título]], igual que en Obsidian: puedes abrir esa carpeta como bóveda de Obsidian.
- La nota «MIMIR» es el núcleo: enlaza a cada proyecto. Las notas de proyecto se crean solas a
  partir de tus prioridades, tareas, compromisos y tiempo en VS Code, y tienen una sección
  automática (entre marcas) que Mimir actualiza; lo que escribas fuera de ella nunca se toca.
- Mimir puede crear notas y añadir texto al final de una nota, pero no reescribe ni borra lo tuyo.
  Borrar desde la interfaz mueve la nota a .papelera/ (no se pierde).
"""

import logging
import os
import re
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import config

log = logging.getLogger("mimir.atomo")

VAULT = Path(os.getenv("MIMIR_ATOMO_DIR", "").strip() or (config.DATA_DIR / "atomo"))
TRASH = VAULT / ".papelera"
HUB = "MIMIR"
TYPES = ("mimir", "proyecto", "nota", "idea", "decision", "persona", "aprendizaje", "recurso")
AUTO_START = "<!-- mimir:auto · Mimir actualiza esta sección; escribe fuera de ella -->"
AUTO_END = "<!-- /mimir:auto -->"
LINK_RE = re.compile(r"\[\[([^\[\]|#\n]+)(?:#[^\[\]|\n]*)?(?:\|[^\[\]\n]*)?\]\]")
FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\[\]#^]')
MAX_NOTE_CHARS = 200_000
_lock = threading.RLock()


# ---------------------------------------------------------------- archivos

def _ensure():
    VAULT.mkdir(parents=True, exist_ok=True)


def clean_title(title: str) -> str:
    t = re.sub(r"\s+", " ", BAD_CHARS.sub(" ", (title or "")))
    t = t.strip(" .")[:120].strip(" .")  # sin puntos al inicio: nada de «..» ni archivos ocultos
    if not t:
        raise ValueError("La nota necesita un título.")
    return t


def _key(title: str) -> str:
    t = unicodedata.normalize("NFKD", title.lower())
    return "".join(c for c in t if not unicodedata.combining(c)).strip()


def _files() -> dict[str, Path]:
    """clave normalizada -> ruta (título = nombre del archivo, como en Obsidian)."""
    _ensure()
    out = {}
    for p in VAULT.rglob("*.md"):
        if TRASH in p.parents or any(part.startswith(".") for part in p.relative_to(VAULT).parts):
            continue
        out[_key(p.stem)] = p
    return out


def _path_for(title: str) -> Path:
    found = _files().get(_key(title))
    if found:
        return found
    p = (VAULT / f"{clean_title(title)}.md").resolve()
    if VAULT.resolve() not in p.parents:
        raise ValueError("Título no válido.")
    return p


def exists(title: str) -> bool:
    try:
        return _key(clean_title(title)) in _files()
    except ValueError:
        return False


def _split_front(text: str) -> tuple[dict, str]:
    m = FRONT_RE.match(text)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, text[m.end():]


def _join_front(meta: dict, body: str) -> str:
    if not meta:
        return body
    head = "\n".join(f"{k}: {v}" for k, v in meta.items())
    return f"---\n{head}\n---\n{body.lstrip(chr(10))}"


def _write(path: Path, text: str):
    """Escribe solo si cambió (así la fecha del archivo dice cuándo cambió de verdad)."""
    if len(text) > MAX_NOTE_CHARS:
        raise ValueError("La nota es demasiado larga.")
    try:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)
    return True


def read(title: str) -> dict | None:
    p = _files().get(_key(title))
    if not p:
        return None
    text = p.read_text(encoding="utf-8", errors="replace")
    meta, body = _split_front(text)
    return {"title": p.stem, "content": text, "body": body, "tipo": meta.get("tipo", "nota"),
            "meta": meta, "updated": p.stat().st_mtime, "path": str(p)}


def links_in(text: str) -> list[str]:
    seen, out = set(), []
    for m in LINK_RE.finditer(text or ""):
        t = m.group(1).strip()
        if t and _key(t) not in seen:
            seen.add(_key(t))
            out.append(t)
    return out


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- crear / guardar (interfaz y Mimir)

def create(title: str, body: str = "", tipo: str = "nota", related: list[str] | None = None,
           by: str = "usuario") -> dict:
    with _lock:
        title = clean_title(title)
        if exists(title):
            raise FileExistsError(f"Ya existe la nota «{title}».")
        tipo = tipo if tipo in TYPES else "nota"
        related = [clean_title(r) for r in (related or []) if r and r.strip()]
        body = (body or "").strip()
        missing = [r for r in related if _key(r) not in {_key(x) for x in links_in(body)}]
        if not related and not links_in(body) and _key(title) != _key(HUB):
            missing = [HUB]  # toda nota cuelga de algo: si no, del núcleo
        if missing:
            body += ("\n\n" if body else "") + "Relacionado: " + " · ".join(f"[[{r}]]" for r in missing)
        meta = {"tipo": tipo, "creado": _now(), "por": by}
        _write(_path_for(title), _join_front(meta, f"# {title}\n\n{body}\n"))
        return read(title)


def save(title: str, content: str) -> dict:
    """Guardado completo desde el editor (solo la interfaz: el usuario manda en sus notas)."""
    with _lock:
        title = clean_title(title)
        content = (content or "").replace("\r\n", "\n")
        meta, body = _split_front(content)
        if not meta:
            old = read(title)
            meta = (old or {}).get("meta") or {"tipo": "nota", "creado": _now(), "por": "usuario"}
        meta["actualizado"] = _now()
        _write(_path_for(title), _join_front(meta, body))
        return read(title)


def append(title: str, text: str, by: str = "mimir") -> dict:
    """Añade al final, con fecha. Nunca toca lo que ya estaba."""
    with _lock:
        note = read(title)
        if not note:
            raise FileNotFoundError(f"No existe la nota «{title}».")
        text = (text or "").strip()
        if not text:
            raise ValueError("No hay nada que añadir.")
        meta, body = _split_front(note["content"])
        meta["actualizado"] = _now()
        body = body.rstrip() + f"\n\n## {datetime.now():%Y-%m-%d}" + (" · Mimir" if by == "mimir" else "") + f"\n{text}\n"
        _write(Path(note["path"]), _join_front(meta, body))
        return read(note["title"])


def trash(title: str) -> bool:
    with _lock:
        if _key(title) == _key(HUB):
            raise ValueError("El núcleo MIMIR no se puede borrar.")
        p = _files().get(_key(title))
        if not p:
            return False
        TRASH.mkdir(parents=True, exist_ok=True)
        p.replace(TRASH / f"{p.stem} ({datetime.now():%Y%m%d-%H%M%S}).md")
        return True


# ---------------------------------------------------------------- sincronizar proyectos y núcleo

def _replace_auto(body: str, auto: str) -> str:
    block = f"{AUTO_START}\n{auto.strip()}\n{AUTO_END}"
    if AUTO_START in body and AUTO_END in body:
        a, rest = body.split(AUTO_START, 1)
        _, b = rest.split(AUTO_END, 1)
        return a + block + b
    lines = body.split("\n", 2)
    if lines and lines[0].startswith("# "):  # debajo del título
        return lines[0] + "\n\n" + block + "\n" + ("\n".join(lines[1:]) if len(lines) > 1 else "")
    return block + "\n\n" + body


def _repair_hub(note: dict) -> dict:
    """Si el núcleo quedó con otro nombre de archivo (p. ej. «Mimir.md»), vuelve a ser «MIMIR.md»."""
    p = Path(note["path"])
    if p.stem != HUB:
        tmp = p.with_name(f"{HUB}.renombrando.tmp")
        p.replace(tmp)
        tmp.replace(p.with_name(f"{HUB}.md"))  # en dos pasos: Windows no distingue mayúsculas
        note = read(HUB)
    return note


def _upsert_auto(title: str, tipo: str, auto: str) -> bool:
    note = read(title)
    if note:
        changed = False
        if tipo == "mimir":
            before = note["path"]
            note = _repair_hub(note)
            changed = note["path"] != before
        meta, body = _split_front(note["content"])
        if tipo == "mimir" and meta.get("tipo") != "mimir":
            meta["tipo"] = "mimir"  # el núcleo siempre es el núcleo
        if tipo == "proyecto" and meta.get("tipo") in (None, "", "nota"):
            meta["tipo"] = "proyecto"  # una nota genérica con nombre de proyecto pasa a ser el proyecto
        if tipo == "mimir":
            body = _strip_hub_heading(body)
        new = _join_front(meta, _replace_auto(body, auto))
        return _write(Path(note["path"]), new) or changed
    meta = {"tipo": tipo, "creado": _now(), "por": "mimir"}
    body = f"# {title}\n\n{AUTO_START}\n{auto.strip()}\n{AUTO_END}\n\n## Notas\n"
    return _write(_path_for(title), _join_front(meta, body))


def _hours(m: int) -> str:
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def known_projects() -> dict[str, dict]:
    """Proyectos que Mimir considera importantes, con lo que sabe de cada uno."""
    from . import commitments, drift, tasks

    found: dict[str, dict] = {}

    def add(name: str, **info):
        name = (name or "").strip()
        if not name or name.lower() in drift.NOISE or name.lower() == drift.UNTITLED_WS:
            return
        if _key(name) == _key(HUB):  # el código de Mimir no es un proyecto más: es el núcleo
            return
        try:
            name = clean_title(name)
        except ValueError:
            return
        k = _key(name)
        cur = found.setdefault(k, {"name": name, "tareas": [], "compromisos": [], "minutos": 0})
        for key, val in info.items():
            if isinstance(val, list):
                cur[key] += val
            elif key == "minutos":
                cur[key] += val
            else:
                cur[key] = val

    try:
        for p in drift.priorities().get("items", []):
            add(p.get("proyecto", ""), prioridad=p.get("peso"), motivo=p.get("motivo", ""))
    except Exception:
        pass
    try:
        for t in tasks.list_tasks():
            if t["project"]:
                add(t["project"], tareas=[tasks.public(t)])
    except Exception:
        pass
    try:
        for c in commitments.list_pending():
            if c["project"]:
                add(c["project"], compromisos=[commitments.public(c)])
    except Exception:
        pass
    try:
        for name, m in drift.activity(30).get("minutos_por_proyecto", {}).items():
            if m >= 60:  # al menos una hora en el último mes
                add(name, minutos=m)
    except Exception:
        pass
    return found


def _project_auto(p: dict) -> str:
    lines = [f"Parte de [[{HUB}]] · proyecto"]
    if p.get("prioridad") is not None:
        lines.append(f"- **Prioridad declarada:** {p['prioridad']}%" + (f" — {p['motivo']}" if p.get("motivo") else ""))
    if p.get("minutos"):
        lines.append(f"- **Tiempo en VS Code (30 días):** {_hours(p['minutos'])}")
    if p["tareas"]:
        lines.append("- **Tareas pendientes:**")
        for t in p["tareas"][:12]:
            mark = "▶ " if t["estado"] == "en_curso" else ""
            lines.append(f"  - [ ] {mark}{t['titulo']}" + (f" ({t['prioridad']})" if t["prioridad"] != "media" else ""))
    if p["compromisos"]:
        lines.append("- **Compromisos:**")
        for c in p["compromisos"][:8]:
            lines.append(f"  - {c.get('texto', '')} — {c.get('para', '')}")
    lines.append(f"\n_Actualizado por Mimir: {_now()}_")
    return "\n".join(lines)


def _strip_hub_heading(body: str) -> str:
    """El núcleo se titula «MIMIR» aunque el archivo viniera de una nota de proyecto «Mimir»."""
    return re.sub(r"\A\s*# [^\n]*\n", f"# {HUB}\n", body, count=1) if body.lstrip().startswith("# ") else body


def _hub_auto(projects: list[str], info: dict | None = None) -> str:
    """La bienvenida del núcleo, con la voz de Mimir y el estado real de la red."""
    from . import tasks

    user = config.USER_NAME or "señor"
    notes_all = all_notes()
    notes = sorted((n for n in notes_all if n["tipo"] not in ("mimir", "proyecto")),
                   key=lambda n: -n["updated"])[:15]
    try:
        pending = sum(v for k, v in tasks.counts().items() if k in ("pendiente", "en_curso"))
    except Exception:
        pending = 0
    info = info or {}
    top = max(info.values(), key=lambda p: p.get("prioridad") or 0, default=None)
    busiest = max(info.values(), key=lambda p: p.get("minutos") or 0, default=None)

    lines = [
        f"## Bienvenido al núcleo, {user}.",
        "",
        "Soy **Mimir**. Esto es **Átomo**: el mapa de todo lo que importa en tu trabajo. Cada punto es algo "
        "que vale la pena recordar; cada línea, una relación que tú quizá olvidarías… y yo no.",
        "",
        "De aquí salen tus proyectos. Yo mantengo al día lo esencial —prioridades, horas reales, tareas y "
        "promesas— y voy dejando decisiones, ideas y aprendizajes donde corresponden. Escribe lo que quieras "
        "en cualquier nota: lo tuyo no lo toco.",
        "",
        f"**Estado de la red:** {len(projects)} proyecto{'s' if len(projects) != 1 else ''} · "
        f"{len(notes_all)} nota{'s' if len(notes_all) != 1 else ''} · "
        f"{pending} tarea{'s' if pending != 1 else ''} pendiente{'s' if pending != 1 else ''}.",
    ]
    if top and top.get("prioridad"):
        line = f"Tu prioridad declarada es **[[{top['name']}]]**"
        if busiest and busiest.get("minutos") and _key(busiest["name"]) != _key(top["name"]):
            line += (f", aunque tus horas este mes se las lleva **[[{busiest['name']}]]**. "
                     "Interesante. Ya hablaremos de eso.")
        else:
            line += ". Y por una vez, tus horas te dan la razón."
        lines.append(line)
    elif not projects:
        lines.append("Todavía no hay proyectos. Dime en qué trabajas y este mapa empezará a crecer.")
    lines += ["", "### Proyectos"]
    lines += [f"- [[{p}]]" for p in projects] or ["- (todavía ninguno)"]
    if notes:
        lines += ["", "### Notas recientes"] + [f"- [[{n['title']}]]" for n in notes]
    return "\n".join(lines)


_last_sync = 0.0


def sync(force: bool = False) -> dict:
    """Crea/actualiza la nota núcleo y las de proyectos (solo su sección automática)."""
    global _last_sync
    with _lock:
        if not force and time.time() - _last_sync < 300:
            return {"skipped": True}
        _ensure()
        projects = known_projects()
        changed = 0
        names = []
        for p in sorted(projects.values(), key=lambda x: (-(x.get("prioridad") or 0), -x["minutos"], x["name"])):
            names.append(p["name"])
            changed += _upsert_auto(p["name"], "proyecto", _project_auto(p))
        # Proyectos que ya tenían nota (aunque hoy no salgan en los datos) siguen colgando del núcleo.
        for n in all_notes():
            if (n["tipo"] == "proyecto" and _key(n["title"]) != _key(HUB)
                    and _key(n["title"]) not in {_key(x) for x in names}):
                names.append(n["title"])
        changed += _upsert_auto(HUB, "mimir", _hub_auto(names, projects))
        _last_sync = time.time()
        return {"proyectos": len(names), "cambiados": changed}


def _loop():
    time.sleep(30)
    while True:
        try:
            sync(force=True)
        except Exception as e:
            log.warning("Átomo: %s", e)
        time.sleep(1800)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="atomo").start()


# ---------------------------------------------------------------- grafo y búsqueda

def all_notes() -> list[dict]:
    out = []
    for k, p in _files().items():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, body = _split_front(text)
        out.append({"title": p.stem, "tipo": meta.get("tipo", "nota"), "updated": p.stat().st_mtime,
                    "links": links_in(body), "size": len(body), "body": body})
    return out


def graph() -> dict:
    notes = all_notes()
    by_key = {_key(n["title"]): n for n in notes}
    nodes = {_key(n["title"]): {"id": n["title"], "tipo": n["tipo"], "updated": n["updated"], "degree": 0}
             for n in notes}
    edges, seen = [], set()
    for n in notes:
        a = _key(n["title"])
        for target in n["links"]:
            b = _key(target)
            if b == a:
                continue
            if b not in nodes:  # enlace a una nota que aún no existe (como en Obsidian)
                nodes[b] = {"id": target, "tipo": "fantasma", "updated": 0, "degree": 0}
            pair = tuple(sorted((a, b)))
            if pair in seen:
                continue
            seen.add(pair)
            edges.append({"source": nodes[a]["id"], "target": nodes[b]["id"]})
            nodes[a]["degree"] += 1
            nodes[b]["degree"] += 1
    return {"nodes": list(nodes.values()), "edges": edges, "vault": str(VAULT), "hub": HUB,
            "total": len(by_key)}


def backlinks(title: str) -> list[str]:
    k = _key(title)
    return [n["title"] for n in all_notes() if k in {_key(x) for x in n["links"]} and _key(n["title"]) != k]


def search(query: str, limit: int = 12) -> list[dict]:
    q = _key(query or "")
    notes = all_notes()
    if not q:
        return [{"titulo": n["title"], "tipo": n["tipo"]} for n in sorted(notes, key=lambda n: -n["updated"])[:limit]]
    words = [w for w in re.split(r"\s+", q) if w]
    scored = []
    for n in notes:
        title, body = _key(n["title"]), _key(n["body"])
        score = sum(5 for w in words if w in title) + sum(min(body.count(w), 5) for w in words)
        if score:
            i = min((body.find(w) for w in words if w in body), default=-1)
            frag = n["body"][max(0, i - 80): i + 160].replace("\n", " ").strip() if i >= 0 else ""
            scored.append((score, n["updated"], {"titulo": n["title"], "tipo": n["tipo"], "fragmento": frag}))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [s[2] for s in scored[:limit]]


# ---------------------------------------------------------------- contexto para Mimir

def prompt_block(user: str) -> str:
    try:
        notes = all_notes()
    except Exception:
        return ""
    projects = sorted(n["title"] for n in notes if n["tipo"] == "proyecto")
    recent = [n["title"] for n in sorted(notes, key=lambda n: -n["updated"])
              if n["tipo"] not in ("mimir", "proyecto")][:12]
    lines = [
        f"Átomo — tu red de notas (como Obsidian). Tú eres el núcleo «{HUB}» y de ti salen enlaces a cada "
        f"proyecto y a lo importante. {len(notes)} notas. Átomo YA ESTÁ CONSTRUIDO Y FUNCIONANDO (botón ⚛️ Átomo "
        f"en el escritorio): si en conversaciones anteriores se habló de crearlo o diseñarlo, eso ya está hecho; "
        f"no lo presentes como pendiente ni propongas construirlo, úsalo."
    ]
    if projects:
        lines.append("Proyectos: " + ", ".join(projects[:25]))
    if recent:
        lines.append("Notas recientes: " + ", ".join(recent))
    lines.append(
        "Cómo usarlo: cuando aparezca algo que valga la pena conservar —una decisión, una idea con potencial, "
        "un aprendizaje, un dato de un cliente o persona, un plan— guárdalo con `atomo_guardar`, enlazado al "
        "proyecto que corresponda (puedes hacerlo por iniciativa propia si es claramente valioso; díselo en una "
        "frase). Antes de crear, busca con `atomo_buscar` si ya existe y en ese caso usa modo «anadir». Nada de "
        "trivialidades ni de duplicar lo que ya está en tareas o compromisos. Cuando pregunte por un proyecto o "
        "tema, consulta Átomo (`atomo_leer`) para responder con lo que ya sabéis."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- herramientas para Mimir

def tool_buscar(consulta: str = "") -> dict:
    res = search(consulta)
    return {"notas": res} if res else {"notas": [], "nota": "No hay notas que coincidan."}


def tool_leer(titulo: str) -> dict:
    n = read(titulo)
    if not n:
        similar = search(titulo, 5)
        return {"error": f"No existe la nota «{titulo}».", "parecidas": [s["titulo"] for s in similar]}
    body = n["body"]
    return {"titulo": n["title"], "tipo": n["tipo"], "contenido": body[:8000] + ("…" if len(body) > 8000 else ""),
            "enlaza_a": links_in(body), "enlazada_desde": backlinks(n["title"])}


def _changed(title: str, action: str):
    from . import events

    try:
        events.publish({"type": "atomo_changed", "title": title, "action": action})
    except Exception:
        pass


def tool_guardar(titulo: str, contenido: str, tipo: str = "nota", modo: str = "crear",
                 proyectos: list | None = None) -> dict:
    try:
        if modo == "anadir":
            n = append(titulo, contenido, by="mimir")
            _changed(n["title"], "añadido")
            return {"ok": True, "accion": "añadido", "titulo": n["title"]}
        n = create(titulo, contenido, tipo, list(proyectos or []), by="mimir")
        _changed(n["title"], "creada")
        return {"ok": True, "accion": "creada", "titulo": n["title"], "enlaces": links_in(n["body"])}
    except FileExistsError as e:
        return {"error": f"{e} Usa modo «anadir» para agregar a esa nota."}
    except (FileNotFoundError, ValueError) as e:
        return {"error": str(e)}


DECLARATIONS = [
    {
        "name": "atomo_buscar",
        "description": "Busca en Átomo (la red de notas del usuario, con Mimir como núcleo) por título y contenido. "
        "Sin consulta, lista las notas más recientes.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"consulta": {"type": "string"}},
        },
    },
    {
        "name": "atomo_leer",
        "description": "Lee una nota de Átomo (por ejemplo la de un proyecto), con sus enlaces y quién la enlaza.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"titulo": {"type": "string"}},
            "required": ["titulo"],
        },
    },
    {
        "name": "atomo_guardar",
        "description": "Guarda conocimiento valioso en Átomo: crea una nota nueva (modo «crear») enlazada a sus "
        "proyectos, o añade texto al final de una existente (modo «anadir»). Usa [[Título]] dentro del contenido "
        "para enlazar otras notas. Nunca reescribe ni borra lo que ya hay.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "titulo": {"type": "string", "description": "Título corto y claro (será el nombre de la nota)."},
                "contenido": {"type": "string", "description": "Markdown. Concreto y útil para el futuro."},
                "tipo": {"type": "string", "enum": [t for t in TYPES if t not in ("mimir", "proyecto")]},
                "modo": {"type": "string", "enum": ["crear", "anadir"]},
                "proyectos": {"type": "array", "items": {"type": "string"},
                              "description": "Proyectos o notas con las que se enlaza (se añaden como [[...]])."},
            },
            "required": ["titulo", "contenido"],
        },
    },
]

FUNCTIONS = {"atomo_buscar": tool_buscar, "atomo_leer": tool_leer, "atomo_guardar": tool_guardar}
