"""Noticias importantes: unas pocas veces al día, solo lo que de verdad te importa.

Busca noticias recientes de tus temas (Tavily en modo noticias si hay clave; si no,
el buscador normal), y el modelo secundario elige como mucho 3 relevantes para ti.
Te avisa con una notificación de texto; nunca repite una noticia ya enviada.
"""

import json
import logging
import threading
import time
from datetime import datetime

import httpx

from . import config, memory, notify, profile, settings

log = logging.getLogger("mimir.news")

STATE_PATH = config.DATA_DIR / "news_state.json"
DEFAULT_TOPICS = "inteligencia artificial, emprendimiento y startups en México, tecnología y desarrollo de software"
HOURS = (9, 14, 19)  # momentos del día en que revisa (si Mimir está abierto)


def enabled() -> bool:
    return settings.get()["news_notify"] or profile.hibernating()


def _topics() -> list[str]:
    raw = settings.get()["news_topics"] or DEFAULT_TOPICS
    return [t.strip() for t in raw.split(",") if t.strip()][:5]


def _search(topic: str) -> list[dict]:
    if config.TAVILY_API_KEY:
        try:
            r = httpx.post("https://api.tavily.com/search",
                           headers={"Authorization": f"Bearer {config.TAVILY_API_KEY}"},
                           json={"query": topic, "topic": "news", "days": 2, "max_results": 6}, timeout=25)
            r.raise_for_status()
            return [{"titulo": x.get("title", ""), "url": x.get("url", ""),
                     "extracto": (x.get("content") or "")[:300]} for x in r.json().get("results", [])]
        except Exception as e:
            log.warning("Noticias (Tavily) fallaron: %s", e)
    from . import tools

    res = tools.buscar_web(f"noticias {topic} hoy", 6).get("resultados", [])
    return [{"titulo": x["title"], "url": x["url"], "extracto": x.get("snippet", "")[:300]} for x in res]


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"sent": [], "last_slot": ""}


def _save_state(state: dict):
    state["sent"] = state["sent"][-300:]
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def check_now(force: bool = False) -> list[dict]:
    state = _load_state()
    candidates = []
    for topic in _topics():
        for item in _search(topic):
            if item["url"] and item["url"] not in state["sent"]:
                candidates.append({**item, "tema": topic})
    if not candidates:
        return []
    # Contexto del usuario para juzgar la importancia.
    facts = [f["content"] for f in memory.list_facts()[:25]]
    user = config.USER_NAME or "el usuario"
    prompt = (
        f"Eres el filtro de noticias de Mimir, el mentor IA de {user}. De estas noticias recientes, elige "
        f"COMO MUCHO 3 que de verdad le importen por su trabajo, proyectos o intereses (o que sean noticias "
        f"de gran impacto en su sector). Descarta lo repetido, promocional, irrelevante o de relleno. Si "
        f"ninguna merece la pena, devuelve una lista vacía (es lo normal muchas veces).\n"
        f"Para cada una: titular breve en español y por qué le importa en una frase.\n\n"
        f"Lo que sabes de {user}:\n" + "\n".join(f"- {x}" for x in facts) +
        f"\n\nNoticias:\n{json.dumps(candidates[:30], ensure_ascii=False, indent=1)}"
    )
    from .brain import get_brain

    result = get_brain().complete_json_sync(prompt, {
        "type": "object",
        "properties": {"noticias": {"type": "array", "items": {
            "type": "object",
            "properties": {"titular": {"type": "string"}, "por_que": {"type": "string"}, "url": {"type": "string"}},
            "required": ["titular", "por_que", "url"]}}},
        "required": ["noticias"]}, config.MEMORY_MODELS)
    picked = result.get("noticias", [])[:3]
    for n in picked:
        notify.send("news", f"📰 {n['titular']}", n["por_que"], url=n.get("url") or None)
    state["sent"] += [c["url"] for c in candidates]  # no volver a evaluar las mismas
    _save_state(state)
    log.info("Noticias: %d candidatas, %d enviadas", len(candidates), len(picked))
    return picked


def _loop():
    time.sleep(60)
    while True:
        try:
            if enabled():
                now = datetime.now()
                slot = next((f"{now:%Y-%m-%d}-{h}" for h in reversed(HOURS) if now.hour >= h), None)
                state = _load_state()
                if slot and state.get("last_slot") != slot:
                    state["last_slot"] = slot
                    _save_state(state)
                    check_now()
        except Exception:
            log.exception("Noticias")
        time.sleep(300)


_started = False


def start():
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_loop, daemon=True, name="noticias").start()
