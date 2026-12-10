"""Herramientas que Mimir puede usar: búsqueda web y lectura de páginas.

La búsqueda prueba varios buscadores en cadena hasta que uno responde:
Tavily (si hay clave) -> Yahoo -> DuckDuckGo -> Wikipedia.
"""

import logging
import re
from urllib.parse import unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from . import config

log = logging.getLogger("mimir.tools")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "es-ES,es;q=0.9,en;q=0.8"}
MAX_PAGE_CHARS = 12_000


# ---------------------------------------------------------------- buscadores

def _tavily(query: str, n: int) -> list[dict]:
    if not config.TAVILY_API_KEY:
        return []
    r = httpx.post(
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {config.TAVILY_API_KEY}"},
        json={"query": query, "max_results": n, "search_depth": "basic"},
        timeout=20,
    )
    r.raise_for_status()
    return [
        {"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")[:500]}
        for x in r.json().get("results", [])
    ]


def _duckduckgo(query: str, n: int) -> list[dict]:
    from ddgs import DDGS

    res = DDGS(timeout=8).text(query, region="es-es", max_results=n, backend="duckduckgo")
    return [{"title": x["title"], "url": x["href"], "snippet": x.get("body", "")} for x in res]


def _yahoo_real_url(href: str) -> str | None:
    """Yahoo envuelve los enlaces orgánicos en r.search.yahoo.com/.../RU=<url>/RK=..."""
    if "r.search.yahoo.com" not in href:
        return href
    if "/rdclks/" in href:  # anuncio: lo descartamos
        return None
    m = re.search(r"/RU=([^/]+)/R[KS]=", href)
    return unquote(m.group(1)) if m else None


def _yahoo(query: str, n: int) -> list[dict]:
    # Yahoo a veces devuelve una página sin resultados; un segundo intento suele bastar.
    for _ in range(2):
        results = _yahoo_once(query, n)
        if results:
            return results
    return []


def _yahoo_once(query: str, n: int) -> list[dict]:
    r = httpx.get(
        "https://search.yahoo.com/search",
        params={"p": query},
        headers=HEADERS, timeout=15, follow_redirects=True,
    )
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out, seen = [], set()
    for h3 in soup.select("h3.title"):
        a = h3.find("a") or h3.find_parent("a")
        url = _yahoo_real_url(a["href"]) if a and a.get("href") else None
        if not url or url in seen or "yahoo.com" in urlparse(url).netloc:
            continue
        seen.add(url)
        box = h3.find_parent("div", class_="algo") or h3.find_parent("li")
        snip = box.select_one(".compText") if box else None
        out.append({
            "title": h3.get_text(" ", strip=True),
            "url": url,
            "snippet": snip.get_text(" ", strip=True)[:400] if snip else "",
        })
        if len(out) >= n:
            break
    return out


def _wikipedia(query: str, n: int) -> list[dict]:
    r = httpx.get(
        "https://es.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search", "srsearch": query,
                "srlimit": min(n, 5), "format": "json"},
        headers=HEADERS, timeout=15,
    )
    r.raise_for_status()
    return [
        {
            "title": f"Wikipedia: {x['title']}",
            "url": "https://es.wikipedia.org/wiki/" + x["title"].replace(" ", "_"),
            "snippet": re.sub(r"<[^>]+>", "", x.get("snippet", "")),
        }
        for x in r.json().get("query", {}).get("search", [])
    ]


# Orden de preferencia. DuckDuckGo suele pedir captcha a programas automáticos,
# por eso va detrás de Yahoo; si algún día responde, se usará solo.
ENGINES = [("Tavily", _tavily), ("Yahoo", _yahoo), ("DuckDuckGo", _duckduckgo), ("Wikipedia", _wikipedia)]


def buscar_web(consulta: str, max_resultados: int = 6) -> dict:
    n = max(1, min(int(max_resultados or 6), 10))
    errores = []
    for name, engine in ENGINES:
        try:
            results = engine(consulta, n)
        except Exception as e:  # buscador caído o bloqueado: probamos el siguiente
            errores.append(f"{name}: {type(e).__name__}")
            log.info("Buscador %s falló: %s", name, e)
            continue
        if results:
            return {"buscador": name, "resultados": results}
    return {"error": "Ningún buscador devolvió resultados.", "detalles": errores}


# ---------------------------------------------------------------- páginas

def leer_pagina(url: str) -> dict:
    if not url.startswith(("http://", "https://")):
        return {"error": "La URL debe empezar por http:// o https://"}
    try:
        r = httpx.get(url, headers=HEADERS, timeout=20, follow_redirects=True)
        r.raise_for_status()
    except Exception as e:
        return {"error": f"No se pudo abrir la página: {type(e).__name__} {e}"[:300]}

    ctype = r.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype:
        return {"error": f"Tipo de contenido no soportado aún: {ctype or 'desconocido'}"}

    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else url
    main = soup.find("article") or soup.find("main") or soup.body or soup
    # Un bloque por párrafo/título/elemento de lista, sin partir frases en líneas sueltas.
    blocks = []
    for el in main.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "pre", "blockquote"]):
        if el.find_parent(["li", "td", "blockquote"]) and el.name != "pre":
            continue  # ya incluido en su contenedor
        t = el.get_text(" ", strip=True)
        if t:
            blocks.append(("## " if el.name in ("h1", "h2", "h3", "h4") else "") + t)
    text = "\n".join(blocks) or re.sub(r"\s+", " ", main.get_text(" ", strip=True))
    truncated = len(text) > MAX_PAGE_CHARS
    return {
        "titulo": title,
        "url": str(r.url),
        "contenido": text[:MAX_PAGE_CHARS],
        "truncado": truncated,
    }


# ---------------------------------------------------------------- memoria

def buscar_memoria(consulta: str) -> dict:
    from datetime import datetime

    from . import memory

    hits = memory.search_messages(consulta, limit=8)
    if not hits:
        return {"resultados": [], "nota": "No hay conversaciones pasadas que coincidan."}
    return {
        "resultados": [
            {
                "conversacion": h["title"],
                "fecha": datetime.fromtimestamp(h["created_at"]).strftime("%d/%m/%Y"),
                "quien": "usuario" if h["role"] == "user" else "Mimir",
                "fragmento": h["fragmento"],
            }
            for h in hits
        ]
    }


# ---------------------------------------------------------------- registro

MEMORY_DECLARATIONS = [
    {
        "name": "buscar_memoria",
        "description": "Busca en las conversaciones pasadas con el usuario (todas, no solo la "
        "actual). Úsala cuando mencione algo que hablasteis antes y no esté en el contexto.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"consulta": {"type": "string", "description": "Palabras clave."}},
            "required": ["consulta"],
        },
    },
]

DECLARATIONS = [
    {
        "name": "buscar_web",
        "description": "Busca en internet información actual (noticias, precios, mercado, "
        "competencia, documentación técnica, tendencias). Devuelve títulos, URLs y extractos.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "consulta": {"type": "string", "description": "Términos de búsqueda, concretos."},
                "max_resultados": {"type": "integer", "description": "Entre 1 y 10. Por defecto 6."},
            },
            "required": ["consulta"],
        },
    },
    {
        "name": "leer_pagina",
        "description": "Abre una URL y devuelve su texto principal. Úsala para profundizar "
        "en un resultado de búsqueda o en un enlace que te dé el usuario.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "URL completa."}},
            "required": ["url"],
        },
    },
]

FUNCTIONS = {"buscar_web": buscar_web, "leer_pagina": leer_pagina, "buscar_memoria": buscar_memoria}

# Texto que ve el usuario mientras Mimir usa cada herramienta.
LABELS = {
    "terminar_bienvenida": "Guardando tu perfil",
    "buscar_web": "Buscando", "leer_pagina": "Leyendo", "buscar_memoria": "Recordando",
    "crear_recordatorio": "Creando recordatorio", "listar_recordatorios": "Revisando recordatorios",
    "cancelar_recordatorio": "Cancelando recordatorio",
    "revisar_correo": "Revisando tu correo", "leer_correo": "Leyendo correo",
    "spotify_que_suena": "Mirando qué suena", "spotify_mis_gustos": "Analizando tus gustos musicales",
    "spotify_mis_playlists": "Revisando tus playlists", "spotify_ver_playlist": "Abriendo playlist",
    "spotify_buscar": "Buscando en Spotify", "spotify_reproducir": "Poniendo música",
    "spotify_control": "Controlando Spotify", "spotify_en_cola": "Añadiendo a la cola",
    "spotify_crear_playlist": "Creando playlist",
    "explorar_carpetas": "Explorando carpetas", "buscar_en_documentos": "Buscando en tus documentos",
    "leer_documento": "Leyendo documento", "resumen_carpeta": "Analizando carpeta",
    "registrar_avance_entrenamiento": "Anotando avance del entrenamiento",
    "listar_compromisos": "Revisando tus compromisos", "actualizar_compromiso": "Actualizando compromiso",
    "crear_compromiso": "Anotando compromiso",
    "donde_me_quede": "Buscando dónde te quedaste",
    "balance_de_tiempo": "Revisando dónde se fue tu tiempo", "fijar_prioridades": "Guardando tus prioridades",
    "crear_tarea": "Anotando tarea", "listar_tareas": "Revisando tus tareas", "actualizar_tarea": "Actualizando tarea",
    "ver_agenda": "Mirando tu agenda", "planear_dia": "Planeando tu día",
    "proponer_eventos": "Preparando eventos", "mover_evento": "Preparando el cambio de horario",
    "atomo_buscar": "Buscando en Átomo", "atomo_leer": "Leyendo en Átomo", "atomo_guardar": "Guardando en Átomo",
}


def _skill_modules():
    from . import (atomo, commitments, documents, drift, gcal, mail, reentry, reminders, spotify, tasks,
                   training, welcome)

    return [reminders, commitments, tasks, gcal, atomo, drift, reentry, mail, spotify, documents, training,
            welcome]


def active_declarations(web_search: bool, mode: str = "general") -> list[dict]:
    """Herramientas disponibles ahora: memoria y habilidades siempre; la web si está activada.

    Las habilidades que necesitan una cuenta (correo, Spotify) solo aparecen si están configuradas.
    """
    decls = list(MEMORY_DECLARATIONS)
    from . import training

    for mod in _skill_modules():
        if mod is training:
            if mode == "entrenamiento":
                decls += training.DECLARATIONS
            continue
        decls += mod.DECLARATIONS if not hasattr(mod, "declarations") else mod.declarations()
    if web_search:
        decls += DECLARATIONS
    return decls


def get_function(name: str):
    if name in FUNCTIONS:
        return FUNCTIONS[name]
    for mod in _skill_modules():
        if name in mod.FUNCTIONS:
            return mod.FUNCTIONS[name]
    return None
