"""Notificaciones de Mimir: aviso nativo de Windows + aviso dentro de la app (+ voz).

Cualquier habilidad (recordatorios, correo, Spotify…) llama a `send()` y Mimir
se encarga de mostrarlo donde corresponda.
"""

import logging
import threading

from . import config, events

log = logging.getLogger("mimir.notify")

ICON = config.ROOT / "web" / "mimir.ico"


def _windows_toast(title: str, body: str, url: str | None):
    try:
        from win11toast import notify

        kwargs = {"title": title, "body": body, "app_id": "M.I.M.I.R"}
        if ICON.exists():
            kwargs["icon"] = {"src": str(ICON), "placement": "appLogoOverride"}
        if url:
            kwargs["on_click"] = url
        try:
            notify(**kwargs)
        except Exception:
            # Algunos Windows no muestran avisos con un app_id no registrado: usamos el genérico.
            kwargs["app_id"] = "Python"
            notify(**kwargs)
    except Exception as e:
        log.warning("No se pudo mostrar la notificación de Windows: %s", e)


def post_to_chat(text: str):
    """Mimir escribe por iniciativa propia en el chat único (balance, seguimiento…)."""
    from . import memory

    cid = memory.main_conversation_id()
    memory.add_message(cid, "assistant", text)
    events.publish({"type": "chat_message", "role": "assistant", "text": text, "conversation_id": cid},
                   sticky=True)


def send(kind: str, title: str, body: str = "", speak: str | None = None,
         url: str | None = None, data: dict | None = None, toast: bool = True):
    """Avisa al usuario.

    kind: "reminder" | "mail" | "music" | ... (la interfaz elige icono y estilo)
    speak: texto que Mimir dirá en voz alta si la voz está activada (None = no hablar).
    """
    log.info("Notificación [%s] %s — %s", kind, title, body)
    events.publish({"type": "notification", "kind": kind, "title": title, "body": body,
                    "speak": speak, "url": url, "data": data or {}}, sticky=True)
    if toast:
        threading.Thread(target=_windows_toast, args=(title, body, url), daemon=True).start()
