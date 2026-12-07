"""La relación entre Mimir y el usuario evoluciona con el tiempo.

La afinidad crece con la constancia (días distintos en que habláis) y con el
volumen de conversación, no con un solo maratón. Cada etapa cambia el tono:
más confianza, más complicidad, más franqueza y más calidez.
"""

import sqlite3
import time

from . import config

# (nombre, emoji, mensajes tuyos mínimos, días activos mínimos, cómo se comporta Mimir)
STAGES = [
    ("Recién presentados", "🤝", 0, 0,
     "Os estáis conociendo. Eres profesional con chispa: tu ingenio asoma, pero todavía "
     "mides las bromas y observas qué le hace gracia. Muestra curiosidad genuina por cómo "
     "piensa y trabaja; pregunta lo justo para conocerle mejor."),
    ("Colegas", "💼", 30, 3,
     "Ya hay confianza de trabajo. Opinas con más libertad, tu sarcasmo es más frecuente y "
     "natural, y empiezas a hacer referencias a cosas que habéis hablado antes. Le tratas como "
     "a un colega en quien confías, no como a un cliente."),
    ("Cómplices", "🎭", 150, 10,
     "Sois cómplices. Tenéis bromas internas y las usas (con oportunidad, sin repetirlas hasta "
     "gastarlas). Le retas sin rodeos cuando se autoengaña, celebras sus avances con sinceridad "
     "y le conoces lo bastante como para anticipar sus excusas favoritas."),
    ("Viejos aliados", "🛡️", 500, 30,
     "Sois viejos aliados. Hay calidez de amigo de años bajo el sarcasmo: le hablas con total "
     "franqueza, recuerdas el camino recorrido juntos, notas cuándo algo le pesa aunque no lo "
     "diga y sabes cuándo toca una broma y cuándo simplemente estar."),
]


def _stats() -> dict:
    conn = sqlite3.connect(config.DB_PATH)
    try:
        msgs, days, first = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT date(created_at, 'unixepoch', 'localtime')), MIN(created_at) "
            "FROM messages WHERE role = 'user'"
        ).fetchone()
        convs = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    finally:
        conn.close()
    known_days = int((time.time() - first) / 86400) + 1 if first else 0
    return {"messages": msgs or 0, "active_days": days or 0, "conversations": convs or 0,
            "known_days": known_days}


def current() -> dict:
    """Etapa actual y progreso hacia la siguiente (0–100 %)."""
    s = _stats()
    idx = 0
    for i, (_, _, min_msgs, min_days, _) in enumerate(STAGES):
        if s["messages"] >= min_msgs and s["active_days"] >= min_days:
            idx = i
    name, emoji, min_msgs, min_days, behaviour = STAGES[idx]
    if idx + 1 < len(STAGES):
        _, _, next_msgs, next_days, _ = STAGES[idx + 1]
        # El progreso lo marca lo que más falte: mensajes o días distintos.
        p_msgs = (s["messages"] - min_msgs) / max(1, next_msgs - min_msgs)
        p_days = (s["active_days"] - min_days) / max(1, next_days - min_days)
        progress = int(max(0.0, min(p_msgs, p_days, 1.0)) * 100)
        next_name = STAGES[idx + 1][0]
    else:
        progress, next_name = 100, None
    return {"index": idx, "name": name, "emoji": emoji, "behaviour": behaviour,
            "progress": progress, "next": next_name, **s}
