"""Perfil con el que arrancó Mimir (lo eliges en el menú al encender el PC).

No se guarda en los ajustes: en cada arranque se vuelve a preguntar.
- "normal":        uso habitual (abriste Mimir tú).
- "trabajo":       segundo plano, solo bitácora de VS Code + recordatorios.
- "concentracion": interfaz abierta en modo Investigación con la web activada.
- "hibernacion":   sin voz ni micrófono ni bitácora; solo avisos de texto
                   (recordatorios, correos y noticias importantes).
"""

current = "normal"
# Ajuste de la interfaz para el primer arranque (se entrega una sola vez).
start_ui: dict | None = None

LABELS = {
    "normal": "Normal",
    "trabajo": "Segundo plano (trabajo)",
    "concentracion": "Concentración",
    "hibernacion": "Hibernación",
}


def set(value: str):
    global current, start_ui
    current = value if value in LABELS else "normal"
    if current == "concentracion":
        start_ui = {"mode": "investigacion", "web": True}


def take_start_ui() -> dict | None:
    global start_ui
    value, start_ui = start_ui, None
    return value


def hibernating() -> bool:
    return current == "hibernacion"
