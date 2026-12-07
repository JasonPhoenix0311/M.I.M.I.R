"""Mimir como aplicación de escritorio de Windows.

Arquitectura pensada para gastar poca RAM:
- NÚCLEO (este proceso, siempre activo, ~120 MB): servidor + cerebro + icono en la
  bandeja + atajo global Ctrl+Alt+M.
- VENTANA (proceso aparte, solo cuando la usas, ~200 MB): WebView2 de Windows.
  Al ocultarla, si no la vuelves a abrir en unos minutos, se cierra del todo y
  libera su memoria. Reabrirla tarda 1-2 s.

Ejecutar sin consola:  .venv\\Scripts\\pythonw.exe desktop.py
"""

import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

# Con pythonw no hay consola: stdout/stderr son None y algunas librerías fallan al escribir.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from mimir import config  # noqa: E402

logging.basicConfig(
    filename=config.DATA_DIR / "mimir.log", level=logging.INFO, encoding="utf-8",
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("mimir.desktop")

URL = f"http://127.0.0.1:{config.PORT}"
ICON_PATH = ROOT / "web" / "mimir.ico"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
STARTUP_LNK = Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\Startup\Mimir.lnk"
HOTKEY_LABEL = "Ctrl+Alt+M"
VOICE_HOTKEY_LABEL = "Ctrl+Alt+Espacio"
FOCUS_HOTKEY_LABEL = "Ctrl+Alt+C"
# Minutos que la ventana oculta se mantiene en memoria antes de liberarla (0 = al instante).
IDLE_MINUTES = float(os.getenv("MIMIR_WINDOW_IDLE_MINUTES", "5"))

# Opciones de WebView2 para reducir memoria: sin GPU, un único proceso de render.
WEBVIEW_ARGS = (
    "--disable-gpu --disable-gpu-compositing --renderer-process-limit=1 "
    "--disable-extensions --disable-background-networking --disable-component-update "
    "--js-flags=--max-old-space-size=96 "
    "--autoplay-policy=no-user-gesture-required"  # que pueda hablar tras el atajo de voz
)


def message_box(text: str, flags: int = 0x40) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "M.I.M.I.R", flags)


APP_ID = "Mimir.MIMIR.Asistente"


def set_app_identity() -> None:
    """Le dice a Windows que esta ventana es «Mimir» y no un programa de Python más.

    Sin esto, la barra de tareas agrupa la ventana con Python y muestra su icono.
    """
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def apply_window_icon(hwnd: int) -> None:
    """Asigna el icono de Mimir a la ventana (barra de tareas, Alt+Tab y título)."""
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
    for kind, size in ((1, 256), (0, 32)):  # ICON_BIG, ICON_SMALL
        h = user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, size, size, LR_LOADFROMFILE)
        if h:
            user32.SendMessageW(hwnd, WM_SETICON, kind, h)


def _hwnd_of(window, title: str) -> int:
    try:
        return int(window.native.Handle.ToInt64())
    except Exception:
        return ctypes.windll.user32.FindWindowW(None, title) or 0


# ================================================================ PROCESO VENTANA

def run_window() -> None:
    """Proceso hijo: solo la ventana. Recibe órdenes del núcleo por stdin."""
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = WEBVIEW_ARGS
    set_app_identity()
    import webview

    state = {"visible": True, "timer": None, "quitting": False}

    window = webview.create_window(
        "M.I.M.I.R", URL, width=1150, height=780, min_size=(420, 500),
        background_color="#050b14", text_select=True,
    )

    def cancel_timer():
        if state["timer"]:
            state["timer"].cancel()
            state["timer"] = None

    def release():
        state["quitting"] = True
        window.destroy()

    def show():
        cancel_timer()
        window.show()
        window.restore()
        window.on_top = True   # truco para traerla al frente
        window.on_top = False
        state["visible"] = True

    def hide():
        window.hide()
        state["visible"] = False
        cancel_timer()
        state["timer"] = threading.Timer(IDLE_MINUTES * 60, release)
        state["timer"].daemon = True
        state["timer"].start()

    def on_closing():
        if state["quitting"]:
            return True
        hide()  # la X oculta; la memoria se libera tras el tiempo de espera
        return False

    def read_commands():
        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "toggle":
                hide() if state["visible"] else show()
            elif cmd == "show":
                show()
            elif cmd == "hide":
                hide()
            elif cmd == "quit":
                release()
                return

    window.events.closing += on_closing
    window.events.shown += lambda: apply_window_icon(_hwnd_of(window, "M.I.M.I.R"))
    threading.Thread(target=read_commands, daemon=True).start()
    webview.start(private_mode=False, storage_path=str(config.DATA_DIR / "webview"),
                  icon=str(ICON_PATH))
    os._exit(0)


# ================================================================ PROCESO ORBE

ORB_SIZE = 150  # tamaño lógico (se escala con el DPI de la pantalla)


def _place_orb(hwnd: int):
    """Recorta la ventana en círculo, la ancla abajo a la derecha y la quita de la barra de tareas."""
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    # Tipos explícitos: en Windows de 64 bits, HWND_TOPMOST (-1) pasado como entero
    # de 32 bits llega mal y SetWindowPos falla en silencio.
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
    gdi32.CreateEllipticRgn.restype = wintypes.HANDLE
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # medir en píxeles reales
    except Exception:
        pass
    try:
        scale = user32.GetDpiForWindow(hwnd) / 96
    except Exception:
        scale = 1.0
    w = h = int(ORB_SIZE * scale)
    # Área de trabajo (sin la barra de tareas) del monitor donde está la ventana.
    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    work = mi.rcWork
    margin = int(18 * scale)
    # Sin botón en la barra de tareas (ventana de herramienta) y siempre encima.
    GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = -20, 0x80, 0x40000
    user32.ShowWindow(hwnd, 0)
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
    HWND_TOPMOST, SWP_NOACTIVATE = wintypes.HWND(-1), 0x10
    user32.SetWindowPos(hwnd, HWND_TOPMOST, work.right - w - margin, work.bottom - h - margin, w, h, SWP_NOACTIVATE)
    # Esquinas redondeadas nativas de Windows 11 y borde fino cian (en Windows 10 se ignora).
    # (WebView2 sin aceleración gráfica no admite fondos transparentes ni recortes de ventana.)
    try:
        dwm = ctypes.windll.dwmapi
        corner, border = ctypes.c_int(2), wintypes.DWORD(0x00FFD035)  # DWMWCP_ROUND · COLORREF BGR
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(corner), 4)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 34, ctypes.byref(border), 4)
    except Exception:
        pass
    user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: no le roba el foco a lo que estés haciendo
    after = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(after))
    log.info("Orbe colocado: destino (%d,%d) %dx%d, real (%d,%d)",
             work.right - w - margin, work.bottom - h - margin, w, h, after.left, after.top)


def run_orb() -> None:
    """Proceso hijo: el orbe animado de la esquina (modo solo voz)."""
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = WEBVIEW_ARGS
    set_app_identity()
    import webview

    window = webview.create_window(
        "Mimir · orbe", f"{URL}/orb", width=ORB_SIZE, height=ORB_SIZE, min_size=(ORB_SIZE, ORB_SIZE),
        frameless=True, resizable=False, on_top=True, focus=False, shadow=True, easy_drag=True,
        background_color="#050b14",
    )

    def on_shown():
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            hwnd = ctypes.windll.user32.FindWindowW(None, "Mimir · orbe")
        if hwnd:
            # La librería termina de colocar la ventana justo después de mostrarla:
            # nos colocamos un instante más tarde para que no nos mueva.
            def place():
                try:
                    _place_orb(hwnd)
                except Exception:
                    log.exception("No se pudo colocar el orbe")

            for delay in (0.3, 1.2):
                threading.Timer(delay, place).start()

    def read_commands():
        for line in sys.stdin:
            if line.strip() == "quit":
                window.destroy()
                return

    window.events.shown += on_shown
    threading.Thread(target=read_commands, daemon=True).start()
    webview.start(private_mode=False, storage_path=str(config.DATA_DIR / "webview-orb"))
    os._exit(0)


# ================================================================ PROCESO NÚCLEO

def ensure_icon() -> None:
    """Genera el icono de Mimir (el orbe de la interfaz) si no existe."""
    if ICON_PATH.exists():
        return
    from mimir.icon import save_ico

    save_ico(ICON_PATH)


def already_running(action: str = "show") -> bool:
    """Si Mimir ya está abierto, le pide que muestre la ventana (o el orbe) y devuelve True."""
    try:
        r = httpx.post(f"{URL}/api/desktop/{action}", timeout=2)
    except Exception:
        return False  # nadie escucha en el puerto: arrancamos normalmente
    if r.status_code != 200:
        message_box(f"El puerto {config.PORT} ya está en uso (¿Mimir abierto en modo web?).\n"
                    "Ciérralo o cambia MIMIR_PORT en .env.", 0x30)
    return True


def start_server() -> None:
    import uvicorn

    from mimir.server import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=config.PORT,
                                           log_config=None, log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name="servidor").start()
    for _ in range(100):  # espera hasta 10 s a que responda
        try:
            httpx.get(f"{URL}/api/info", timeout=1)
            return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("El servidor de Mimir no arrancó; revisa data/mimir.log")


def autostart_enabled() -> bool:
    return STARTUP_LNK.exists()


def make_shortcut(path: Path) -> None:
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
        "$s.TargetPath=$env:TARGET; $s.Arguments=$env:ARGS;"
        "$s.WorkingDirectory=$env:WDIR; $s.IconLocation=$env:ICON;"
        "$s.Description='M.I.M.I.R'; $s.Save()"
    )
    # Al iniciar con Windows arranca en silencio: solo el icono junto al reloj (sin ventana),
    # listo para la bitácora de VS Code, los recordatorios y la palabra de activación.
    env = dict(os.environ, LNK=str(path), TARGET=str(PYTHONW),
               ARGS=f'"{ROOT / "desktop.py"}" --silencioso', WDIR=str(ROOT), ICON=str(ICON_PATH))
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def toggle_autostart() -> None:
    if autostart_enabled():
        STARTUP_LNK.unlink(missing_ok=True)
    else:
        make_shortcut(STARTUP_LNK)


class Core:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.orb: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.tray = None

    # --- orbe (modo solo voz)
    def orb_open(self):
        """Muestra el orbe de la esquina y empieza la conversación por voz."""
        from mimir import voice

        voice.set_owner("orb")
        if self.orb is None or self.orb.poll() is not None:
            self.orb = subprocess.Popen([str(PYTHONW), str(ROOT / "desktop.py"), "--orb"],
                                        stdin=subprocess.PIPE, text=True, cwd=ROOT)
            threading.Thread(target=self._watch_orb, args=(self.orb,), daemon=True).start()
        # Termina sola tras 2 minutos sin que hables.
        voice.conversation.start(idle_timeout=120)

    def orb_close(self):
        from mimir import voice

        voice.conversation.stop()
        voice.set_owner("main")
        if self.orb and self.orb.poll() is None:
            try:
                self.orb.stdin.write("quit\n")
                self.orb.stdin.flush()
            except Exception:
                self.orb.kill()

    def _watch_orb(self, proc: subprocess.Popen):
        proc.wait()
        from mimir import voice

        if self.orb is proc:  # se cerró el orbe: la voz vuelve a la ventana principal
            if voice.owner == "orb":
                voice.conversation.stop()
                voice.set_owner("main")

    def _send(self, cmd: str) -> bool:
        try:
            self.proc.stdin.write(cmd + "\n")
            self.proc.stdin.flush()
            return True
        except Exception:
            return False

    def _window_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _spawn(self):
        self.proc = subprocess.Popen(
            [str(PYTHONW), str(ROOT / "desktop.py"), "--window"],
            stdin=subprocess.PIPE, text=True, cwd=ROOT,
        )

    def _wake_up(self):
        """Abrir la ventana durante la hibernación despierta a Mimir (vuelve al modo normal)."""
        from mimir import profile, settings, voice

        if profile.hibernating():
            profile.set("normal")
            if settings.get()["wake_word"]:
                voice.wake.set_enabled(True)
            log.info("Mimir despertó de la hibernación")

    def show(self):
        self._wake_up()
        with self.lock:
            if not (self._window_alive() and self._send("show")):
                self._spawn()

    def toggle(self):
        self._wake_up()
        with self.lock:
            if not (self._window_alive() and self._send("toggle")):
                self._spawn()

    def hide(self):
        with self.lock:
            if self._window_alive():
                self._send("hide")

    def concentrate(self):
        """Atajo del modo concentración: conversación de voz continua."""
        from mimir import voice

        if voice.conversation.running:
            voice.conversation.stop()
        else:
            self.show()
            voice.conversation.start()

    def talk(self):
        """Atajo de voz: muestra Mimir y empieza (o termina) de escuchar."""
        from mimir import voice

        if not voice.listener.busy:
            self.show()
        voice.listener.toggle()

    def quit(self):
        if self.orb and self.orb.poll() is None:
            self.orb.kill()
        with self.lock:
            if self._window_alive():
                self._send("quit")
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        if self.tray:
            self.tray.stop()
        os._exit(0)

    def run_tray(self):
        import pystray
        from PIL import Image

        menu = pystray.Menu(
            pystray.MenuItem(f"Mostrar / ocultar  ({HOTKEY_LABEL})", lambda: self.toggle(), default=True),
            pystray.MenuItem(f"Hablar con Mimir  ({VOICE_HOTKEY_LABEL})", lambda: self.talk()),
            pystray.MenuItem(f"Modo concentración  ({FOCUS_HOTKEY_LABEL})", lambda: self.concentrate()),
            pystray.MenuItem("Modo voz: orbe  (Win+R → mimir)", lambda: self.orb_open()),
            pystray.MenuItem("Iniciar con Windows", lambda: toggle_autostart(),
                             checked=lambda item: autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir de Mimir", lambda: self.quit()),
        )
        self.tray = pystray.Icon("Mimir", Image.open(ICON_PATH), "M.I.M.I.R", menu)
        self.tray.run()  # bloquea: el núcleo vive mientras exista el icono

    def start_hotkey(self):
        def loop():
            user32 = ctypes.windll.user32
            MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, WM_HOTKEY = 0x1, 0x2, 0x4000, 0x0312
            mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
            actions = {1: self.toggle, 2: self.talk, 3: self.concentrate}
            for hk_id, vk, label in [(1, ord("M"), HOTKEY_LABEL), (2, 0x20, VOICE_HOTKEY_LABEL),
                                     (3, ord("C"), FOCUS_HOTKEY_LABEL)]:
                if not user32.RegisterHotKey(None, hk_id, mods, vk):
                    log.warning("No se pudo registrar %s (¿lo usa otro programa?)", label)
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY and msg.wParam in actions:
                    try:
                        actions[msg.wParam]()
                    except Exception:
                        log.exception("Error en atajo")

        threading.Thread(target=loop, daemon=True, name="atajo").start()


def boot_menu() -> int:
    """Menú de arranque en consola. Devuelve 1 trabajo · 2 concentración · 3 hibernación · 4 apagado."""
    python = ROOT / ".venv" / "Scripts" / "python.exe"  # con consola (pythonw no tiene)
    try:
        r = subprocess.run([str(python), "-m", "mimir.startup_menu"], cwd=ROOT,
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
        return r.returncode if r.returncode in (1, 2, 3, 4) else 1
    except Exception:
        log.exception("Menú de arranque")
        return 1


def run_core(voice_mode: bool = False, silent: bool = False) -> None:
    """voice_mode: arrancar solo con el orbe y la conversación por voz (Win+R → mimir).
    silent: arranque con Windows: primero pregunta en un menú cómo quieres empezar."""
    from mimir import profile

    if silent:
        try:  # si ya está abierto, no hacemos nada (ni siquiera mostrar la ventana)
            httpx.get(f"{URL}/api/info", timeout=2)
            return
        except Exception:
            pass
        choice = boot_menu()
        if choice == 4:
            log.info("Arranque: el usuario eligió no iniciar Mimir")
            return
        profile.set({1: "trabajo", 2: "concentracion", 3: "hibernacion"}[choice])
        log.info("Arranque con perfil: %s", profile.current)
    elif already_running("orb" if voice_mode else "show"):
        return
    ensure_icon()
    core = Core()

    from mimir import server
    server.desktop_show = core.show  # una segunda instancia solo muestra la ventana
    server.desktop_hide = core.hide  # comando de voz "ocúltate"
    from mimir import voice
    voice.on_activate = core.show    # al decir "Mimir", aparece la ventana

    try:
        start_server()
    except Exception as e:
        log.exception("Fallo al iniciar")
        message_box(f"Mimir no pudo iniciar:\n{e}", 0x10)
        return
    server.desktop_orb_open = core.orb_open
    server.desktop_orb_close = core.orb_close
    log.info("Mimir de escritorio iniciado en %s%s", URL, " (modo voz)" if voice_mode else "")
    core.start_hotkey()
    if voice_mode:
        core.orb_open()
    elif not silent or profile.current == "concentracion":
        core.show()
    if profile.hibernating():
        notify_hibernation()
    core.run_tray()


def notify_hibernation():
    from mimir import notify

    notify.send("info", "🌙 Mimir en hibernación",
                "Solo te avisaré por texto: recordatorios, correos y noticias importantes. "
                "Haz doble clic en el icono junto al reloj para despertarme.", toast=True)


if __name__ == "__main__":
    if "--window" in sys.argv:
        run_window()
    elif "--orb" in sys.argv:
        run_orb()
    else:
        run_core(voice_mode="--voz" in sys.argv, silent="--silencioso" in sys.argv)
