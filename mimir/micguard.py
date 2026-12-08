"""Cede el micrófono cuando otra app lo usa (Discord, Meet, Teams, Zoom, OBS…).

Windows anota en el registro qué programas están usando el micrófono en este momento (es lo
mismo que alimenta el icono 🎙️ de la barra de tareas): en
HKCU\\...\\CapabilityAccessManager\\ConsentStore\\microphone, una app lo está usando si su
`LastUsedTimeStop` vale 0.

- Si otra app empieza a usarlo: Mimir apaga su palabra de activación y el modo concentración y
  suelta el micrófono.
- Cuando esa app lo suelta (sales del canal de voz, cuelgas): espera unos segundos y vuelve a
  activar lo que estaba activo.

Las órdenes explícitas (Ctrl+Alt+Espacio, el botón del micro) siguen funcionando mientras tanto.
"""

import logging
import sys
import threading
import time
import winreg
from pathlib import Path

from . import config, events, notify, settings

log = logging.getLogger("mimir.micguard")

KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
POLL_SECONDS = 2.0
RELEASE_SECONDS = 6.0      # la otra app debe soltarlo este tiempo seguido antes de retomarlo

# Nombres legibles para el aviso.
FRIENDLY = {"discord": "Discord", "brave": "Brave", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
            "msteams": "Teams", "teams": "Teams", "zoom": "Zoom", "obs64": "OBS", "obs32": "OBS",
            "slack": "Slack", "whatsapp": "WhatsApp", "telegram": "Telegram", "skype": "Skype",
            "steam": "Steam", "steamwebhelper": "Steam", "audacity": "Audacity",
            "windowssoundrecorder": "Grabadora de sonido"}


def _own_paths() -> set[str]:
    """Rutas de los ejecutables de Mimir, como las escribe Windows en el registro (con '#')."""
    paths = {sys.executable, getattr(sys, "_base_executable", "") or ""}
    for p in list(paths):
        if p:
            paths.add(str(Path(p).with_name("pythonw.exe")))
            paths.add(str(Path(p).with_name("python.exe")))
    return {p.replace("\\", "#").lower() for p in paths if p}


OWN = _own_paths()
ROOT_TAG = str(config.ROOT).replace("\\", "#").lower()


def _is_own(name: str) -> bool:
    n = name.lower()
    return n in OWN or n.startswith(ROOT_TAG)


def friendly(name: str) -> str:
    """'C:#…#Discord.exe' -> 'Discord'; 'MSTeams_8wekyb3d8bbwe' -> 'Teams'."""
    if "#" in name:
        base = name.rsplit("#", 1)[-1]          # app de escritorio: nombre del .exe
    else:
        base = name.split("_", 1)[0]            # app de la Tienda: quitamos el sufijo del editor
    stem = base.lower().removesuffix(".exe").replace(".", "")
    for k, v in FRIENDLY.items():
        if stem == k or stem.startswith(k) or k in stem.replace(".", ""):
            return v
    return base.removesuffix(".exe")


def _in_use(key) -> bool:
    try:
        stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
        start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
        return stop == 0 and start != 0
    except OSError:
        return False


def others_using_mic() -> list[str]:
    """Programas (que no son Mimir) que están usando el micrófono ahora mismo."""
    found = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY)
    except OSError:
        return []
    with root:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            with winreg.OpenKey(root, name) as sub:
                if name == "NonPackaged":  # apps de escritorio: una subclave por ejecutable
                    j = 0
                    while True:
                        try:
                            exe = winreg.EnumKey(sub, j)
                        except OSError:
                            break
                        j += 1
                        if _is_own(exe):
                            continue
                        with winreg.OpenKey(sub, exe) as k:
                            if _in_use(k):
                                found.append(exe)
                elif _in_use(sub):  # apps de la Tienda (Teams, Grabadora…)
                    found.append(name)
    return found


class Guard:
    def __init__(self):
        self.yielded = False
        self.apps: list[str] = []
        self.saved: dict = {}
        self.free_since: float | None = None
        self.thread = None

    def status(self) -> dict:
        return {"yielded": self.yielded, "apps": [friendly(a) for a in self.apps],
                "enabled": settings.get()["mic_yield"]}

    def _yield(self, apps: list[str]):
        from . import voice

        self.saved = {"wake": voice.wake.running, "conv": voice.conversation.running,
                      "conv_idle": voice.conversation.idle_timeout}
        self.yielded = True
        self.apps = apps
        voice.mic_blocked = True
        if voice.conversation.running:
            voice.conversation.stop()
        if voice.wake.running:
            voice.wake.set_enabled(False)
        names = ", ".join(sorted({friendly(a) for a in apps}))
        log.info("Micrófono cedido a: %s (estaba activo: %s)", names, self.saved)
        events.publish({"type": "mic_yield", "on": True, "apps": names}, sticky=True)
        if self.saved["wake"] or self.saved["conv"]:
            notify.send("voice", "🎙️ Micrófono cedido", f"{names} está usando el micrófono. Lo retomo cuando termines.",
                        toast=True)

    def _restore(self):
        from . import profile, voice

        self.yielded = False
        voice.mic_blocked = False
        names = ", ".join(sorted({friendly(a) for a in self.apps})) or "la otra app"
        self.apps = []
        restored = []
        if self.saved.get("conv"):
            voice.conversation.start(idle_timeout=self.saved.get("conv_idle"))
            restored.append("el modo concentración")
        elif (self.saved.get("wake") or settings.get()["wake_word"]) and not profile.hibernating():
            voice.wake.set_enabled(True)
            restored.append("la palabra de activación")
        log.info("Micrófono recuperado de %s; reactivado: %s", names, restored or "nada")
        events.publish({"type": "mic_yield", "on": False}, sticky=True)
        if restored:
            notify.send("voice", "🎙️ Micrófono de vuelta", f"{names} ya lo soltó. Reactivé {' y '.join(restored)}.",
                        toast=True)
        self.saved = {}

    def tick(self):
        if not settings.get()["mic_yield"]:
            if self.yielded:
                self._restore()
            return
        apps = others_using_mic()
        if apps:
            self.free_since = None
            if not self.yielded:
                self._yield(apps)
            else:
                self.apps = apps
        elif self.yielded:
            self.free_since = self.free_since or time.time()
            if time.time() - self.free_since >= RELEASE_SECONDS:
                self.free_since = None
                self._restore()

    def loop(self):
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("Guardián del micrófono")
            time.sleep(POLL_SECONDS)


guard = Guard()
_started = False


def start():
    global _started
    if not _started:
        _started = True
        guard.thread = threading.Thread(target=guard.loop, daemon=True, name="guardian-micro")
        guard.thread.start()
