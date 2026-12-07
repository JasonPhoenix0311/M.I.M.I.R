"""Acceso de SOLO LECTURA a las carpetas que el usuario autoriza.

- Las carpetas se autorizan solo desde la interfaz (data/folders.json). Mimir no puede
  darse permisos a sí mismo: las herramientas solo leen dentro de esas carpetas.
- Índice local (data/docs.db, SQLite FTS5) con el texto de los documentos para buscar sin
  gastar cuota. Se actualiza en segundo plano y solo relee lo que cambió.
- Nunca escribe, mueve ni borra nada. Ignora archivos sensibles (.env, claves, contraseñas…).
"""

import fnmatch
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from . import config

log = logging.getLogger("mimir.documents")

FOLDERS_PATH = config.DATA_DIR / "folders.json"
DB_PATH = config.DATA_DIR / "docs.db"

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".xml", ".html", ".htm", ".css", ".scss", ".py", ".js", ".jsx", ".ts", ".tsx", ".vue",
    ".svelte", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".php", ".rb",
    ".swift", ".dart", ".sql", ".sh", ".ps1", ".bat", ".ipynb", ".tex", ".log",
}
DOC_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".pptx"}
SUPPORTED = TEXT_EXT | DOC_EXT

SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".next", ".nuxt", "dist", "build", "out", "target", "bin", "obj", ".idea",
    ".vs", ".vscode", ".cache", ".gradle", "site-packages", "vendor", "coverage", ".turbo",
    "$recycle.bin", "system volume information", "appdata", "webview", "webview-orb",
}
# Nunca se leen (ni se indexan): secretos y credenciales.
SENSITIVE = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "id_rsa*", "id_ed25519*",
    "*credential*", "*secret*", "*password*", "*contraseña*", "*token*.json", "*.sqlite", "*.db",
]
# Carpetas demasiado amplias o del sistema: no se pueden autorizar enteras.
FORBIDDEN_ROOTS = [Path(os.environ.get("SystemRoot", r"C:\Windows")), Path(r"C:\Program Files"),
                   Path(r"C:\Program Files (x86)"), Path(r"C:\ProgramData")]

MAX_FILE_MB = 20          # archivos más grandes se listan pero no se leen
INDEX_CHARS = 60_000      # texto que se guarda por archivo en el índice
PART_CHARS = 14_000       # tamaño de cada "parte" al leer un documento
MAX_FILES_PER_ROOT = 15_000
RESCAN_MINUTES = 30

_lock = threading.Lock()
_state = {"indexing": False, "last_scan": 0.0, "error": ""}
_wake = threading.Event()


# ---------------------------------------------------------------- carpetas autorizadas

def folders() -> list[str]:
    try:
        return json.loads(FOLDERS_PATH.read_text(encoding="utf-8")).get("folders", [])
    except Exception:
        return []


def _save_folders(items: list[str]) -> None:
    FOLDERS_PATH.write_text(json.dumps({"folders": items}, ensure_ascii=False, indent=2), encoding="utf-8")


def add_folder(path: str) -> str:
    p = Path(path.strip().strip('"')).expanduser()
    if not p.is_absolute() or not p.is_dir():
        raise ValueError("Esa carpeta no existe.")
    p = p.resolve()
    home = Path.home().resolve()
    if p == Path(p.anchor) or p == home or p == home / "OneDrive":
        raise ValueError("Es demasiado amplia: elige carpetas concretas (por ejemplo, la de tus proyectos).")
    if any(p == f or p.is_relative_to(f) for f in FORBIDDEN_ROOTS if f.exists()):
        raise ValueError("Es una carpeta del sistema: Mimir no la necesita.")
    if p.is_relative_to(config.DATA_DIR.resolve()):
        raise ValueError("Esa es la carpeta de datos de Mimir.")
    items = folders()
    if str(p) not in items:
        items.append(str(p))
        _save_folders(items)
    _wake.set()  # indexar ya
    return str(p)


def remove_folder(path: str) -> None:
    items = [f for f in folders() if f != path]
    _save_folders(items)
    with _db() as conn:
        conn.execute("DELETE FROM docs WHERE root = ?", (path,))
    _wake.set()


def configured() -> bool:
    return bool(folders())


def _roots() -> list[Path]:
    return [Path(f) for f in folders() if Path(f).is_dir()]


def _sensitive(name: str) -> bool:
    n = name.lower()
    return any(fnmatch.fnmatch(n, pat) for pat in SENSITIVE)


def _resolve(ruta: str) -> Path:
    """Convierte la ruta que pide Mimir en una ruta real DENTRO de las carpetas autorizadas."""
    roots = _roots()
    if not roots:
        raise PermissionError("No hay carpetas autorizadas. El usuario debe añadirlas en 🎓 Entrenamiento → Carpetas.")
    ruta = (ruta or "").strip().strip('"')
    candidates = []
    p = Path(ruta)
    if p.is_absolute():
        candidates.append(p)
    else:
        for r in roots:
            candidates.append(r / ruta)
            # "Orion/README.md" cuando la raíz autorizada se llama "Orion"
            parts = Path(ruta).parts
            if parts and parts[0].lower() == r.name.lower():
                candidates.append(r.joinpath(*parts[1:]))
    for c in candidates:
        try:
            c = c.resolve()
        except OSError:
            continue
        if c.exists() and any(c == r or c.is_relative_to(r) for r in roots):
            if any(_sensitive(part) for part in c.parts[-1:]):
                raise PermissionError("Ese archivo parece contener secretos o contraseñas: no lo leo.")
            return c
    raise FileNotFoundError(f"No encuentro «{ruta}» dentro de las carpetas autorizadas.")


# ---------------------------------------------------------------- extracción de texto

def extract_text(path: Path, max_chars: int | None = None, max_pages: int | None = None) -> str:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        if ext == ".ipynb":
            nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            cells = ["".join(c.get("source", [])) for c in nb.get("cells", [])]
            text = "\n\n".join(cells)
        else:
            raw = path.read_bytes()[: (max_chars or 2_000_000) * 2]
            from charset_normalizer import from_bytes

            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                best = from_bytes(raw).best()
                text = str(best) if best else raw.decode("latin-1", errors="replace")
    elif ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages = reader.pages[: max_pages] if max_pages else reader.pages
        text = "\n\n".join(f"[Página {i + 1}]\n{(pg.extract_text() or '').strip()}" for i, pg in enumerate(pages))
    elif ext == ".docx":
        import docx

        d = docx.Document(str(path))
        def _is_heading(par) -> bool:
            try:
                return bool(par.style and par.style.name.lower().startswith(("heading", "título")))
            except Exception:
                return False

        lines = [("## " if _is_heading(par) else "") + par.text for par in d.paragraphs if par.text.strip()]
        for t in d.tables:
            for row in t.rows:
                lines.append(" | ".join(c.text.strip() for c in row.cells))
        text = "\n".join(lines)
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"## Hoja: {ws.title}")
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 400:
                    out.append("… (más filas)")
                    break
                vals = ["" if v is None else str(v) for v in row]
                if any(vals):
                    out.append(" | ".join(vals).rstrip(" |"))
        wb.close()
        text = "\n".join(out)
    elif ext == ".pptx":
        from pptx import Presentation

        prs = Presentation(str(path))
        out = []
        for i, slide in enumerate(prs.slides, 1):
            texts = [sh.text_frame.text for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
            out.append(f"## Diapositiva {i}\n" + "\n".join(texts))
        text = "\n\n".join(out)
    else:
        raise ValueError(f"Tipo de archivo no soportado: {ext}")
    return text[:max_chars] if max_chars else text


# ---------------------------------------------------------------- índice local

def _db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return _Conn(conn)


class _Conn:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc, *_):
        if not exc:
            self.conn.commit()
        self.conn.close()


def init() -> None:
    with _db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, root TEXT NOT NULL,
            name TEXT NOT NULL, ext TEXT, size INTEGER, mtime REAL, text TEXT, error TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            name, text, content='docs', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
        );
        CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
            INSERT INTO docs_fts(rowid, name, text) VALUES (new.id, new.name, new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, name, text) VALUES ('delete', old.id, old.name, old.text);
        END;
        CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, name, text) VALUES ('delete', old.id, old.name, old.text);
            INSERT INTO docs_fts(rowid, name, text) VALUES (new.id, new.name, new.text);
        END;
        """)


def _walk(root: Path):
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if _sensitive(f):
                continue
            p = Path(dirpath) / f
            if p.suffix.lower() in SUPPORTED:
                yield p
                n += 1
                if n >= MAX_FILES_PER_ROOT:
                    return


def scan() -> dict:
    """Actualiza el índice: añade lo nuevo, relee lo modificado y quita lo borrado."""
    init()
    stats = {"added": 0, "updated": 0, "removed": 0}
    _state["indexing"] = True
    try:
        roots = _roots()
        with _db() as conn:
            # Los que fallaron al leerse se reintentan (puede que ya sepamos leerlos).
            known = {r["path"]: (r["mtime"], r["size"]) if not r["error"] or r["error"] == "demasiado grande"
                     else None for r in conn.execute("SELECT path, mtime, size, error FROM docs")}
            valid = {str(r) for r in roots}
            for path in [p for p, in conn.execute("SELECT DISTINCT root FROM docs") if p not in valid]:
                conn.execute("DELETE FROM docs WHERE root = ?", (path,))
        seen = set()
        for root in roots:
            for i, p in enumerate(_walk(root)):
                if i % 25 == 0 and str(root) not in folders():
                    break  # le quitaste el permiso mientras se indexaba
                sp = str(p)
                seen.add(sp)
                try:
                    st = p.stat()
                except OSError:
                    continue
                if known.get(sp) == (st.st_mtime, st.st_size):
                    continue
                text, err = "", ""
                if st.st_size <= MAX_FILE_MB * 1_048_576:
                    try:
                        text = extract_text(p, max_chars=INDEX_CHARS, max_pages=40)
                    except Exception as e:
                        err = f"{type(e).__name__}: {e}"[:200]
                else:
                    err = "demasiado grande"
                with _db() as conn:
                    conn.execute(
                        "INSERT INTO docs (path, root, name, ext, size, mtime, text, error) VALUES (?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
                        "text=excluded.text, error=excluded.error",
                        (sp, str(root), p.name, p.suffix.lower(), st.st_size, st.st_mtime, text, err))
                stats["updated" if sp in known else "added"] += 1
                time.sleep(0.005)  # no acaparar la CPU
        valid = {str(r) for r in _roots()}
        gone = [p for p in known if p not in seen]
        with _db() as conn:  # restos de carpetas retiradas durante el escaneo
            for path in [r for r, in conn.execute("SELECT DISTINCT root FROM docs") if r not in valid]:
                conn.execute("DELETE FROM docs WHERE root = ?", (path,))
        with _db() as conn:
            for p in gone:
                conn.execute("DELETE FROM docs WHERE path = ?", (p,))
        stats["removed"] = len(gone)
        _state["error"] = ""
    except Exception as e:
        _state["error"] = str(e)
        log.exception("Error indexando documentos")
    finally:
        _state["indexing"] = False
        _state["last_scan"] = time.time()
    if any(stats.values()):
        log.info("índice de documentos: %s", stats)
    return stats


def _loop():
    time.sleep(20)  # deja arrancar a Mimir primero
    while True:
        if _roots():
            scan()
        _wake.wait(RESCAN_MINUTES * 60)
        _wake.clear()


_started = False


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    init()
    threading.Thread(target=_loop, name="mimir-docs", daemon=True).start()


def reindex() -> None:
    _wake.set()


def status() -> dict:
    init()
    with _db() as conn:
        per_root = {r["root"]: {"files": r["n"], "readable": r["ok"]} for r in conn.execute(
            "SELECT root, COUNT(*) n, SUM(CASE WHEN text != '' THEN 1 ELSE 0 END) ok FROM docs GROUP BY root")}
    return {
        "folders": [{"path": f, "exists": Path(f).is_dir(), **per_root.get(f, {"files": 0, "readable": 0})}
                    for f in folders()],
        "indexing": _state["indexing"], "last_scan": _state["last_scan"], "error": _state["error"],
    }


def pick_folder() -> str:
    """Abre el selector de carpetas nativo de Windows (encima de todo). Devuelve "" si se cancela."""
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$f=New-Object System.Windows.Forms.Form -Property @{TopMost=$true;ShowInTaskbar=$false};"
        "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
        "$d.Description='Elige una carpeta que Mimir podrá LEER (nunca modificar)';"
        "$d.UseDescriptionForTitle=$true;"
        "if($d.ShowDialog($f) -eq 'OK'){$d.SelectedPath}"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True,
                       timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout.decode("utf-8", errors="replace").strip()


# ---------------------------------------------------------------- herramientas para Mimir

def _rel(p: Path) -> str:
    for r in _roots():
        if p == r or p.is_relative_to(r):
            return str(Path(r.name) / p.relative_to(r)) if p != r else r.name
    return str(p)


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y")


def explorar_carpetas(ruta: str = "") -> dict:
    roots = _roots()
    if not roots:
        return {"error": "No hay carpetas autorizadas. Pide al usuario que las añada en 🎓 Entrenamiento → Carpetas."}
    if not ruta.strip():
        return {"carpetas_autorizadas": [{"nombre": r.name, "ruta": str(r)} for r in roots]}
    p = _resolve(ruta)
    if p.is_file():
        st = p.stat()
        return {"archivo": _rel(p), "tamaño_kb": round(st.st_size / 1024), "modificado": _when(st.st_mtime)}
    dirs, files = [], []
    try:
        entries = sorted(p.iterdir(), key=lambda x: x.name.lower())
    except OSError as e:
        return {"error": f"No pude abrir la carpeta: {e}"}
    for e in entries:
        if e.name.startswith(".") or _sensitive(e.name):
            continue
        try:
            if e.is_dir():
                if e.name.lower() not in SKIP_DIRS:
                    dirs.append(e.name + "/")
            else:
                st = e.stat()
                files.append({"nombre": e.name, "kb": round(st.st_size / 1024), "modificado": _when(st.st_mtime),
                              "legible": e.suffix.lower() in SUPPORTED})
        except OSError:
            continue
    return {"carpeta": _rel(p), "subcarpetas": dirs[:80], "archivos": files[:150],
            "nota": "Listado recortado" if len(dirs) > 80 or len(files) > 150 else ""}


def buscar_en_documentos(consulta: str, carpeta: str = "") -> dict:
    import re

    init()
    words = [w for w in re.findall(r"\w+", consulta, flags=re.UNICODE) if len(w) > 1]
    if not words:
        return {"error": "Consulta vacía"}
    q = " OR ".join(f'"{w}"*' for w in words)
    root_filter = str(_resolve(carpeta)) if carpeta.strip() else None
    with _db() as conn:
        rows = conn.execute(
            "SELECT d.path, d.mtime, snippet(docs_fts, 1, '«', '»', ' … ', 30) frag "
            "FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid WHERE docs_fts MATCH ? "
            "AND (? IS NULL OR d.path LIKE ? || '%') ORDER BY bm25(docs_fts, 5.0, 1.0) LIMIT 12",
            (q, root_filter, root_filter)).fetchall()
    allowed = _roots()
    out = [{"archivo": _rel(Path(r["path"])), "modificado": _when(r["mtime"]), "fragmento": r["frag"]}
           for r in rows if any(Path(r["path"]).is_relative_to(a) for a in allowed)]
    if not out:
        return {"resultados": [], "nota": "Nada en el índice. Prueba otras palabras o usa explorar_carpetas."
                + (" (El índice aún se está construyendo.)" if _state["indexing"] else "")}
    return {"resultados": out}


def leer_documento(ruta: str, parte: int = 1) -> dict:
    p = _resolve(ruta)
    if p.is_dir():
        return {"error": "Es una carpeta: usa explorar_carpetas o resumen_carpeta."}
    if p.suffix.lower() not in SUPPORTED:
        return {"error": f"No sé leer archivos {p.suffix or 'sin extensión'} (imágenes, audio y binarios no)."}
    if p.stat().st_size > MAX_FILE_MB * 1_048_576:
        return {"error": f"El archivo pesa más de {MAX_FILE_MB} MB."}
    text = extract_text(p)
    import re

    if not re.sub(r"\[Página \d+\]|\s", "", text):
        return {"archivo": _rel(p), "contenido": "", "nota": "No tiene texto extraíble (¿PDF escaneado o solo imágenes?)."}
    total = max(1, -(-len(text) // PART_CHARS))
    parte = max(1, min(int(parte or 1), total))
    chunk = text[(parte - 1) * PART_CHARS: parte * PART_CHARS]
    return {"archivo": _rel(p), "modificado": _when(p.stat().st_mtime), "parte": parte, "de": total,
            "contenido": chunk,
            "nota": f"Hay {total - parte} parte(s) más: pide parte={parte + 1}." if parte < total else ""}


KEY_FILES = ["readme.md", "readme.txt", "readme", "package.json", "requirements.txt", "pyproject.toml",
             "composer.json", "cargo.toml", "go.mod", "pubspec.yaml", "docker-compose.yml", "todo.md",
             "roadmap.md", "notas.md", "notes.md", "changelog.md"]


def resumen_carpeta(ruta: str) -> dict:
    """Radiografía de una carpeta/proyecto para que Mimir lo entienda de un vistazo."""
    root = _resolve(ruta)
    if root.is_file():
        return leer_documento(ruta)
    tree, counts, recent = [], {}, []
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith("."))
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth >= 3:
            dirnames[:] = []
        if len(tree) < 120:
            tree.append("  " * depth + (Path(dirpath).name + "/"))
        for f in sorted(filenames):
            if _sensitive(f) or f.startswith("."):
                continue
            p = Path(dirpath) / f
            ext = p.suffix.lower() or "(sin ext.)"
            counts[ext] = counts.get(ext, 0) + 1
            try:
                recent.append((p.stat().st_mtime, p))
            except OSError:
                pass
            if depth < 2 and len(tree) < 120:
                tree.append("  " * (depth + 1) + f)
            n += 1
        if n > 20_000:
            break
    recent.sort(reverse=True)
    key_docs, budget = [], 9_000
    candidates = [root / k for k in KEY_FILES]
    candidates += sorted([p for p in root.glob("*") if p.suffix.lower() in (".md", ".docx", ".pdf", ".txt")
                          and p.name.lower() not in KEY_FILES], key=lambda p: -p.stat().st_mtime)[:4]
    for c in candidates:
        if budget <= 0:
            break
        if c.is_file() and not _sensitive(c.name):
            try:
                t = extract_text(c, max_chars=min(3_000, budget), max_pages=5).strip()
            except Exception:
                continue
            if t:
                key_docs.append({"archivo": c.name, "extracto": t})
                budget -= len(t)
    git = ""
    if (root / ".git").exists():
        try:
            r = subprocess.run(["git", "-C", str(root), "log", "--date=short", "--pretty=%ad %s", "-n", "15"],
                               capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            git = r.stdout.decode("utf-8", errors="replace").strip()
        except Exception:
            pass
    return {
        "carpeta": _rel(root),
        "total_archivos": n,
        "tipos": dict(sorted(counts.items(), key=lambda x: -x[1])[:15]),
        "estructura": "\n".join(tree),
        "modificados_recientemente": [f"{_when(t)} {_rel(p)}" for t, p in recent[:12]],
        "documentos_clave": key_docs,
        "ultimos_commits": git,
    }


DECLARATIONS = [
    {
        "name": "explorar_carpetas",
        "description": "Lista las carpetas que el usuario te autorizó (sin ruta) o el contenido de una "
        "subcarpeta. Solo lectura.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"ruta": {"type": "string", "description": "Ruta absoluta o relativa a una carpeta "
                                    "autorizada (p. ej. 'Orion/docs'). Vacía = carpetas autorizadas."}},
        },
    },
    {
        "name": "buscar_en_documentos",
        "description": "Busca palabras dentro del texto y los nombres de los documentos del usuario "
        "(PDF, Word, Excel, PowerPoint, Markdown, código…). Rápido: usa un índice local.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "consulta": {"type": "string", "description": "Palabras clave."},
                "carpeta": {"type": "string", "description": "Opcional: limitar a esta carpeta."},
            },
            "required": ["consulta"],
        },
    },
    {
        "name": "leer_documento",
        "description": "Lee el texto de un documento del usuario (por partes si es largo).",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "ruta": {"type": "string", "description": "Ruta del archivo (como la devuelven las otras herramientas)."},
                "parte": {"type": "integer", "description": "Parte a leer (1, 2, 3…). Por defecto 1."},
            },
            "required": ["ruta"],
        },
    },
    {
        "name": "resumen_carpeta",
        "description": "Radiografía de una carpeta o proyecto: estructura, tipos de archivo, lo modificado "
        "recientemente, README y documentos clave, y últimos commits. Úsala para entender un proyecto.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"ruta": {"type": "string", "description": "Carpeta a analizar."}},
            "required": ["ruta"],
        },
    },
]

FUNCTIONS = {
    "explorar_carpetas": explorar_carpetas, "buscar_en_documentos": buscar_en_documentos,
    "leer_documento": leer_documento, "resumen_carpeta": resumen_carpeta,
}


def declarations() -> list[dict]:
    return DECLARATIONS if configured() else []
