"""Canal de eventos del servidor hacia la interfaz (Server-Sent Events).

Permite que cosas que ocurren fuera de una petición (p. ej. el atajo de voz
global) lleguen a la ventana de Mimir.
"""

import asyncio
import time

_subscribers: set[asyncio.Queue] = set()
_loop: asyncio.AbstractEventLoop | None = None
# Eventos importantes publicados sin nadie escuchando (p. ej. la ventana aún
# se está abriendo): se entregan al siguiente que se conecte.
_pending: list[tuple[float, dict]] = []
PENDING_TTL = 30


def bind(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def publish(event: dict, sticky: bool = False) -> None:
    """Publica un evento. Se puede llamar desde cualquier hilo."""
    if _loop is None:
        return
    if not _subscribers:
        if sticky:
            _pending.append((time.time(), event))
        return
    for q in list(_subscribers):
        _loop.call_soon_threadsafe(q.put_nowait, event)


async def subscribe():
    q: asyncio.Queue = asyncio.Queue()
    now = time.time()
    for ts, ev in _pending:
        if now - ts < PENDING_TTL:
            q.put_nowait(ev)
    _pending.clear()
    _subscribers.add(q)
    try:
        while True:
            try:
                yield await asyncio.wait_for(q.get(), timeout=15)
            except asyncio.TimeoutError:
                yield None  # latido para mantener viva la conexión
    finally:
        _subscribers.discard(q)
