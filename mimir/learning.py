"""Fase 2: Mimir aprende del usuario a partir de las conversaciones.

Tras cada respuesta, un modelo secundario revisa el último intercambio y decide
qué hechos duraderos guardar, actualizar u olvidar en la tabla `facts`.
"""

import logging
import re

from . import commitments, config, memory
from .brain import get_brain

log = logging.getLogger("mimir.learning")

SCHEMA = {
    "type": "object",
    "properties": {
        "add": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": list(memory.FACT_CATEGORIES)},
                    "project": {"type": "string", "description": "Nombre del proyecto, si aplica"},
                    "content": {"type": "string"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 3},
                },
                "required": ["category", "content", "importance"],
            },
        },
        "update": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "content": {"type": "string"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 3},
                },
                "required": ["id", "content"],
            },
        },
        "delete": {"type": "array", "items": {"type": "integer"}},
        "compromisos": commitments.EXTRACTION_SCHEMA,
    },
    "required": ["add", "update", "delete", "compromisos"],
}

PROMPT = """\
Eres el módulo de memoria de M.I.M.I.R, la IA mentora personal de {user}.
Tu trabajo: decidir qué información DURADERA sobre {user} merece recordarse a partir \
del último intercambio, para que Mimir le conozca cada vez mejor.

## Lo que Mimir ya sabe (id · categoría · proyecto · contenido)
{facts}

## Último intercambio
{user_upper}: {user_msg}

MIMIR: {reply}

## Reglas
- Guarda solo lo que siga siendo útil en semanas o meses: quién es {user}, su profesión, \
habilidades y nivel, sus proyectos (nombre, de qué tratan, fase, decisiones tomadas, clientes, \
stack, presupuesto), sus objetivos, cómo prefiere trabajar o que le hablen, y contexto relevante.
- Categoría "complicidad": lo que humaniza la relación. Bromas internas que surjan, \
anécdotas compartidas ("la vez que…"), lo que le hace reír o le molesta del humor, apodos \
acordados, manías simpáticas, momentos importantes que vivisteis juntos (un lanzamiento, un \
cliente difícil, una noche de bugs). Guárdalos aunque parezcan triviales si dan pie a recordarlos.
- Lo que cuenta {user} vale más que lo que dice Mimir. De las respuestas de Mimir guarda solo \
decisiones que {user} haya aceptado.
- NO guardes: preguntas puntuales, datos de la web, temas pasajeros, saludos, obviedades \
sobre su relación con Mimir (p. ej. "es el usuario de Mimir"), ni datos sensibles \
(contraseñas, claves, datos bancarios, documentos de identidad, salud).
- Si algo nuevo corrige o amplía un hecho existente, usa "update" con su id (reescribe el \
hecho completo) en lugar de crear un duplicado.
- Si {user} pide olvidar algo, o un hecho ha dejado de ser cierto, ponlo en "delete".
- Cada hecho: una frase breve, autocontenida, en tercera persona (p. ej. "Está desarrollando \
CafeLink, una tienda online de café de especialidad de Veracruz").
- importance: 3 = esencial (identidad, proyecto principal, objetivo clave), 2 = útil, 1 = detalle.
- Lo normal es que NO haya nada nuevo: entonces devuelve las tres listas vacías.

{commitment_rules}"""

# Mensajes demasiado cortos rara vez contienen algo que aprender: ahorramos cuota.
MIN_CHARS = 25
FORCE = re.compile(r"\b(recuerda|recuérdalo|apunta|anota|olvida|olvídalo|ya no)\b", re.IGNORECASE)
# Frases cortas que suelen ser compromisos o su cierre ("mañana lo mando", "ya lo hice").
COMMIT_HINT = re.compile(r"\b(hoy|mañana|lunes|martes|miércoles|jueves|viernes|sábado|domingo|semana|"
                         r"termin\w*|entreg\w*|mand\w*|envi\w*|hice|hecho|listo|quedó|muevo|dejo)\b",
                         re.IGNORECASE)


def _now() -> str:
    from .personality import _now_text

    return _now_text()


def _format_facts(facts: list[dict]) -> str:
    if not facts:
        return "(nada todavía)"
    return "\n".join(
        f"{f['id']} · {f['category']} · {f['project'] or '-'} · {f['content']}" for f in facts
    )


async def learn(conversation_id: int, user_msg: str, reply: str) -> dict:
    """Analiza un intercambio y actualiza la memoria. Devuelve los cambios hechos."""
    changes = {"added": [], "updated": [], "deleted": []}
    if not config.LEARNING:
        return changes
    if len(user_msg) < MIN_CHARS and not FORCE.search(user_msg) and not COMMIT_HINT.search(user_msg):
        return changes

    facts = memory.list_facts()
    user = config.USER_NAME or "el usuario"
    prompt = PROMPT.format(
        user=user,
        user_upper=user.upper(),
        facts=_format_facts(facts),
        user_msg=user_msg[:4000],
        reply=reply[:2500],
        commitment_rules=commitments.EXTRACTION_RULES.format(
            user=user, now=_now(), pending=commitments.extraction_context()),
    )
    result = await get_brain().complete_json(prompt, SCHEMA, config.MEMORY_MODELS)

    known = {f["id"]: f for f in facts}
    existing_texts = {f["content"].strip().lower() for f in facts}

    for item in result.get("add", [])[:8]:
        content = (item.get("content") or "").strip()
        if not content or content.lower() in existing_texts:
            continue
        memory.add_fact(
            item.get("category", "contexto"), content, item.get("project"),
            item.get("importance", 2), "auto", conversation_id,
        )
        existing_texts.add(content.lower())
        changes["added"].append(content)

    for item in result.get("update", [])[:8]:
        fid, content = item.get("id"), (item.get("content") or "").strip()
        old = known.get(fid)
        # Los hechos que escribiste tú a mano no se modifican automáticamente.
        if not old or not content or old["source"] == "manual" or content == old["content"]:
            continue
        memory.update_fact(fid, content=content, importance=item.get("importance"))
        changes["updated"].append(content)

    for fid in result.get("delete", [])[:8]:
        old = known.get(fid)
        if old and old["source"] != "manual":
            memory.delete_fact(fid)
            changes["deleted"].append(old["content"])

    try:
        done = commitments.apply_extraction(result.get("compromisos") or {}, conversation_id)
        changes["commitments"] = done["nuevos"]
        changes["commitments_closed"] = done["cerrados"]
    except Exception:
        log.exception("Compromisos")

    if any(changes.values()):
        log.info("memoria actualizada: %s", changes)
    return changes
