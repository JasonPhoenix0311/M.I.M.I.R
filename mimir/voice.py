"""Voz de Mimir: escuchar.

- Orden: micrófono (sounddevice) + Whisper local (faster-whisper). El audio no sale
  de tu PC. El modelo se carga al usarlo y se libera tras un rato sin uso.
- Palabra de activación: "Mimir" en segundo plano (Whisper tiny, solo cuando hay voz).
- Comandos: se reconocen en local (no gastan cuota): "modo investigación", "silencio"...
- La síntesis de voz (hablar) está en tts.py.
"""

import gc
import logging
import os
import re
import threading
import time
import unicodedata

import numpy as np

from . import config, events, memory, settings

log = logging.getLogger("mimir.voice")

RATE = 16000
BLOCK = 0.1  # segundos por bloque de audio


# ================================================================ comandos locales

def _norm(s: str) -> str:
    """Minúsculas y sin acentos, conservando la longitud (para recortar el original)."""
    return "".join(unicodedata.normalize("NFD", c)[0].lower() for c in s)


_END = r"(?=[\s,.;:!?]|$)"
# Separadores entre comandos: puntuación y conectores ("modo desarrollo y activa la web").
_SKIP = re.compile(r"(?:[\s,.;:!?¡¿]|\b(?:y|e|luego|despues|entonces)\b)*")
# Whisper a veces oye "Minir", "Mimi"...: aceptamos variantes de la palabra de activación.
_WAKE = re.compile(r"(?:oye |hey |ok |okay )?(?:mimir|minir|mimi|mi mir|nimir|mimer|mimar|mimil)" + _END)

COMMANDS = [
    (r"(?:cambia(?:r)? (?:a |al )|pasa(?:r)? (?:a |al )|activa(?:r)? (?:el )?|pon(?:er)? (?:el )?|entra(?:r)? (?:en |al )(?:el )?)?"
     r"modo (general|desarrollo|investigacion|emprendimiento)",
     lambda m: {"action": "mode", "value": m.group(1)}),
    (r"(?:activa|enciende|prende|habilita|conecta)(?:r)? (?:la |el )?(?:web|busqueda(?: web)?|internet|buscador)",
     lambda m: {"action": "web", "value": True}),
    (r"(?:desactiva|apaga|deshabilita|quita|desconecta)(?:r)? (?:la |el )?(?:web|busqueda(?: web)?|internet|buscador)",
     lambda m: {"action": "web", "value": False}),
    (r"(?:nueva|otra) conversacion|empecemos de nuevo|borron y cuenta nueva",
     lambda m: {"action": "new_chat"}),
    (r"(?:abre|muestra|muestrame|ensename)(?: la| tu)? memoria",
     lambda m: {"action": "memory", "value": True}),
    (r"(?:cierra|oculta)(?: la)? memoria",
     lambda m: {"action": "memory", "value": False}),
    (r"silencio|callate|deja de hablar|para de hablar|detente|basta",
     lambda m: {"action": "stop_speaking"}),
    (r"repite(?:lo|me)?|repitemelo",
     lambda m: {"action": "repeat"}),
    (r"(?:activa|enciende) (?:la |tu )?voz",
     lambda m: {"action": "voice", "value": True}),
    (r"(?:desactiva|apaga) (?:la |tu )?voz|modo silencio",
     lambda m: {"action": "voice", "value": False}),
    (r"ocultate|escondete|minimizate|minimiza(?:te)?|oculta la ventana",
     lambda m: {"action": "hide"}),
    (r"(?:activa(?:r)? |entra(?:r)? (?:en |al )|inicia(?:r)? |pon(?:er)? )?(?:el )?modo (?:concentracion|conversacion)"
     r"|conversemos|hablemos en vivo|empecemos a trabajar",
     lambda m: {"action": "conversation", "value": True}),
    (r"(?:termina|finaliza|sal|desactiva|apaga|cierra)(?:r)?(?: del?| la| el)? (?:modo )?(?:conversacion|concentracion)"
     r"|fin de la conversacion|eso es todo por ahora|hasta luego mimir",
     lambda m: {"action": "conversation", "value": False}),
    # --- Ritual nocturno: retroalimentación hablada del día.
    (r"(?:activa(?:r)? |enciende |modo )?(?:la )?luz nocturna|sesion nocturna|resumen nocturno",
     lambda m: {"action": "night_review"}),
    # --- Música (Spotify): se ejecutan aquí mismo, sin pasar por el modelo.
    (r"(?:pausa|pausar|deten|detener|para|parar|quita|apaga)(?:r)?(?: la| el)? (?:musica|cancion|spotify|rola)"
     r"|pausa(?: la musica)?$",
     lambda m: {"action": "music", "op": "pausa"}),
    (r"(?:reanuda|continua|sigue con|quita la pausa a)(?: la| el)? (?:musica|cancion|spotify)",
     lambda m: {"action": "music", "op": "reanudar"}),
    (r"(?:siguiente|pasa(?:le)?(?: a la)?(?: siguiente)?|salta(?:te)?(?: esta)?|cambia(?:le)?)(?: la| esta| el)? "
     r"(?:cancion|tema|rola)|siguiente cancion|la siguiente",
     lambda m: {"action": "music", "op": "siguiente"}),
    (r"(?:cancion|tema|rola) anterior|(?:regresa|vuelve) (?:a )?la (?:cancion|rola) anterior",
     lambda m: {"action": "music", "op": "anterior"}),
    (r"(?:pon(?:le)?|sube(?:le)?|baja(?:le)?)(?: el)? volumen(?: (?:a|al|en) (\d{1,3})(?: por ciento|%)?)?"
     r"|volumen (?:a|al|en) (\d{1,3})(?: por ciento|%)?",
     lambda m: {"action": "music", "op": "volumen",
                "value": int(m.group(1) or m.group(2)) if (m.group(1) or m.group(2)) else None,
                "dir": "baja" if m.group(0).startswith("baj") else "sube"}),
    # "reproduce X" / "toca X" / "pon (música|algo de|la canción) X" / "pon X en spotify".
    # Whisper a veces oye "le produce" en vez de "reproduce".
    (r"(?:reproduce(?:me)?|reproducir|le produce|toca(?:me)?)\s+(.+)"
     r"|pon(?:me|le)?\s+((?:musica|algo de|la cancion|una cancion|la playlist|mi playlist|el album|a\s).*)"
     r"|pon(?:me|le)?\s+(.+?)\s+en spotify|pon(?:me)? spotify|pon(?:me)? (?:la )?musica",
     lambda m: {"action": "music", "op": "play", "query": (m.group(1) or m.group(2) or m.group(3) or "").strip()}),
    (r"cancela(?:r)?|olvidalo|no importa",
     lambda m: {"action": "cancel"}),
]
COMMANDS = [(re.compile(p + _END), build) for p, build in COMMANDS]


def parse(text: str) -> tuple[list[dict], str]:
    """Separa los comandos del principio de la frase y el resto (la pregunta).

    "Mimir, modo investigación. Busca tendencias de..." ->
        ([{"action": "mode", "value": "investigacion"}], "Busca tendencias de...")
    """
    original = text.strip()
    n = _norm(original)
    pos = _SKIP.match(n, 0).end()
    m = _WAKE.match(n, pos)
    if m:
        pos = m.end()
    cmds = []
    while True:
        pos = _SKIP.match(n, pos).end()
        for regex, build in COMMANDS:
            m = regex.match(n, pos)
            if m:
                cmds.append(build(m))
                pos = m.end()
                break
        else:
            break
    rest = original[pos:].strip(" ,.;:").lstrip("¡¿ ") if pos < len(original) else ""
    if rest and rest[0].islower():
        rest = rest[0].upper() + rest[1:]
    # Si solo quedó una palabra suelta tras un comando, suele ser ruido.
    if cmds and len(rest.split()) <= 1 and len(rest) < 8:
        rest = ""
    return cmds, rest


# ================================================================ acciones locales (música)

_PLAY_PREFIX = re.compile(
    r"^(?:(musica de|algo de|a)\s+|(la cancion|una cancion)\s+|(la playlist|mi playlist)\s+|(el album)\s+)")


def _music(c: dict) -> str:
    from . import spotify

    if not spotify.connected():
        return "Spotify no está conectado (⚡ Habilidades)."
    op = c["op"]
    if op in ("pausa", "reanudar", "siguiente", "anterior"):
        r = spotify.tool_control(accion=op)
        return r.get("error") or {"pausa": "⏸ Música en pausa", "reanudar": "▶ Música reanudada",
                                  "siguiente": "⏭ Siguiente canción", "anterior": "⏮ Canción anterior"}[op]
    if op == "volumen":
        value = c.get("value")
        if value is None:  # "sube/baja el volumen" sin número: ±15 sobre el actual
            try:
                cur = ((spotify.api("GET", "/me/player") or {}).get("device") or {}).get("volume_percent", 50)
            except Exception:
                cur = 50
            value = cur - 15 if c.get("dir") == "baja" else cur + 15
        value = max(0, min(int(value), 100))
        r = spotify.tool_control(accion="volumen", volumen=value)
        return r.get("error") or f"🔊 Volumen al {value}%"
    # op == "play"
    q = re.sub(r"\s+en spotify$", "", c.get("query", "")).strip(" .,")
    if q in ("", "spotify", "musica", "la musica"):
        r = spotify.tool_reproducir()
        return r.get("error") or "▶ Música reanudada"
    m = _PLAY_PREFIX.match(q)
    tipo = "track"
    if m:
        tipo = "artist" if m.group(1) else "playlist" if m.group(3) else "album" if m.group(4) else "track"
        q = q[m.end():]
    r = spotify.tool_reproducir(consulta=q, tipo=tipo)
    return r.get("error") or f"▶ {r.get('reproduciendo', q)}"


def run_local_actions(cmds: list[dict]) -> list[dict]:
    """Ejecuta en el momento las órdenes que no necesitan al modelo (música, Luz Nocturna)."""
    for c in cmds:
        if c.get("action") == "night_review":
            from . import worksession

            worksession.start_night_review(owner)
            c["result"] = "🌙 Preparando tu luz nocturna…"
            continue
        if c.get("action") == "music":
            try:
                c["result"] = _music(c)
            except Exception as e:
                c["result"] = f"No pude controlar Spotify: {e}"
            log.info("música: %s -> %s", c, c["result"])
    return cmds


# ================================================================ micrófono

def input_devices() -> list[dict]:
    """Micrófonos disponibles (sin duplicados entre APIs de audio de Windows)."""
    import sounddevice as sd

    default_api = sd.query_hostapis(sd.default.hostapi)["name"] if sd.default.hostapi >= 0 else None
    out, seen = [], set()
    for d in sd.query_devices():
        if d["max_input_channels"] <= 0:
            continue
        api = sd.query_hostapis(d["hostapi"])["name"]
        if default_api and api != default_api:
            continue
        if d["name"] in seen:
            continue
        seen.add(d["name"])
        out.append({"name": d["name"]})
    return out


def _device_index(name: str):
    if not name:
        return None
    import sounddevice as sd

    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and d["name"] == name:
            return i
    log.warning("Micrófono '%s' no encontrado; uso el predeterminado", name)
    return None


def _open_stream():
    """Abre el micrófono elegido a 16 kHz (o a su frecuencia nativa si no la acepta)."""
    import sounddevice as sd

    device = _device_index(settings.get()["mic_device"])
    try:
        return sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                              blocksize=int(RATE * BLOCK), device=device), RATE
    except Exception:
        info = sd.query_devices(device if device is not None else sd.default.device[0])
        rate = int(info["default_samplerate"])
        return sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                              blocksize=int(rate * BLOCK), device=device), rate


def _to_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return audio
    x = np.linspace(0, len(audio), int(len(audio) * RATE / rate), endpoint=False)
    return np.interp(x, np.arange(len(audio)), audio).astype(np.float32)


def clean_audio(a: np.ndarray) -> np.ndarray:
    """Quita zumbidos graves y nivela el volumen: ayuda mucho con micrófonos de laptop."""
    a = a - float(np.mean(a))
    k = int(RATE * 0.008)  # filtro paso alto aproximado (~60 Hz)
    a = a - np.convolve(a, np.ones(k, np.float32) / k, mode="same")
    peak = float(np.max(np.abs(a))) or 1.0
    return (a * min(0.9 / peak, 20.0)).astype(np.float32)


def _rms(block: np.ndarray) -> float:
    return float(np.sqrt(np.mean(block ** 2)))


# Se asigna desde la app de escritorio: muestra la ventana al activarse por voz.
on_activate = None
# El guardián del micrófono (micguard.py) lo pone a True mientras otra app (Discord, Meet…)
# usa el micrófono: la palabra de activación no arranca hasta que lo suelte.
mic_blocked = False

# Quién atiende lo que dices: "main" (ventana de Mimir) u "orb" (orbe de la esquina).
# Así nunca responden los dos a la misma frase.
owner = "main"


def set_owner(value: str):
    global owner
    owner = value
    events.publish({"type": "voice_owner", "owner": value})


def _activate():
    if on_activate:
        try:
            on_activate()
        except Exception:
            log.exception("on_activate")


# ================================================================ escuchar (orden)

def _prompt_leak(text: str) -> bool:
    """Con ruido o silencio, Whisper a veces 'repite' la pista que le damos en vez de transcribir."""
    n = _norm(text)
    return "mi asistente" in n or "vocabulario" in n or n.startswith("conversacion en espanol")


def _vocabulary_prompt() -> str:
    words = ["Spotify"] + [w.strip() for w in settings.get()["vocabulary"].split(",") if w.strip()]
    words += sorted({f["project"] for f in memory.list_facts() if f.get("project")})
    prompt = "Conversación en español con Mimir, mi asistente."
    if words:
        prompt += " Vocabulario: " + ", ".join(dict.fromkeys(words))[:400] + "."
    return prompt


class Listener:
    def __init__(self):
        self.model = None
        self.model_name = None
        self.model_lock = threading.Lock()
        self.busy = False
        self.stop_flag = threading.Event()
        self.last_used = 0.0
        threading.Thread(target=self._unloader, daemon=True, name="voz-descarga").start()

    # --- modelo Whisper (carga perezosa y descarga por inactividad)
    def get_model(self):
        wanted = settings.get()["stt_model"] or "base"
        with self.model_lock:
            if self.model is None or self.model_name != wanted:
                from faster_whisper import WhisperModel

                os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
                self.model = None
                gc.collect()
                t = time.time()
                self.model = WhisperModel(wanted, device="cpu", compute_type="int8",
                                          cpu_threads=max(1, min(4, (os.cpu_count() or 2) - 1)))
                self.model_name = wanted
                log.info("Whisper '%s' cargado en %.1fs", wanted, time.time() - t)
            self.last_used = time.time()
            return self.model

    def _unloader(self):
        while True:
            time.sleep(30)
            with self.model_lock:
                if self.model and not self.busy and time.time() - self.last_used > config.STT_IDLE_MINUTES * 60:
                    self.model = None
                    gc.collect()
                    log.info("Whisper descargado de memoria por inactividad")

    # --- control
    def toggle(self) -> str:
        """Empieza a escuchar, o si ya está escuchando, termina la grabación."""
        if self.busy:
            self.stop_flag.set()
            return "stopping"
        self.busy = True
        self.stop_flag.clear()
        threading.Thread(target=self._run, daemon=True, name="voz").start()
        return "listening"

    def _run(self):
        try:
            threading.Thread(target=self.get_model, daemon=True).start()  # carga mientras hablas
            events.publish({"type": "voice_state", "state": "listening"})
            audio = self._record()
            if audio is None or len(audio) < RATE * 0.4:
                events.publish({"type": "voice_state", "state": "idle", "message": "No te escuché.", "silent": True})
                return
            events.publish({"type": "voice_state", "state": "transcribing"})
            self.deliver(self.transcribe(audio))
        except Exception as e:
            log.exception("Error de voz")
            events.publish({"type": "voice_state", "state": "idle", "message": f"Error de voz: {e}"})
        finally:
            self.busy = False

    def deliver(self, text: str):
        if not text:
            events.publish({"type": "voice_state", "state": "idle", "message": "No entendí lo que dijiste."})
            return
        cmds, rest = parse(text)
        run_local_actions(cmds)
        log.info("voz: %r -> comandos=%s resto=%r", text, cmds, rest)
        events.publish({"type": "voice_text", "text": text, "commands": cmds, "message": rest,
                        "client": owner}, sticky=True)
        events.publish({"type": "voice_state", "state": "idle"})

    def _record(self):
        stream, rate = _open_stream()
        blocks, speaking, silent, elapsed, levels = [], False, 0.0, 0.0, []
        with stream:
            # Avisa de que el micrófono YA está abierto (antes se perdía la primera palabra).
            events.publish({"type": "voice_state", "state": "listening", "ready": True})
            while not self.stop_flag.is_set():
                data, _ = stream.read(int(rate * BLOCK))
                block = data[:, 0].copy()
                blocks.append(block)
                elapsed += BLOCK
                rms = _rms(block)
                levels.append(rms)
                if elapsed < 0.4:  # se graba, pero ignoramos el propio tono de aviso
                    continue
                # Ruido de fondo = los bloques más silenciosos de los últimos 3 s.
                # Así no se desajusta si empiezas a hablar nada más pulsar.
                floor = float(np.percentile(levels[-30:], 15))
                threshold = max(0.010, 2.5 * floor)
                if rms > threshold:
                    speaking, silent = True, 0.0
                else:
                    silent += BLOCK
                if speaking and silent >= config.VOICE_SILENCE_SECONDS:
                    break  # terminaste de hablar
                if not speaking and elapsed > 7:
                    return None  # no dijiste nada
                if elapsed > config.VOICE_MAX_SECONDS:
                    break
        return _to_16k(np.concatenate(blocks), rate)

    def transcribe(self, audio: np.ndarray) -> str:
        model = self.get_model()
        segments, _ = model.transcribe(
            clean_audio(audio), language="es", beam_size=5 if self.model_name == "small" else 3,
            vad_filter=True, initial_prompt=_vocabulary_prompt(), condition_on_previous_text=False,
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        self.last_used = time.time()
        if _prompt_leak(text):
            log.info("Transcripción descartada (repetía la pista): %r", text)
            return ""
        return text


listener = Listener()


# ================================================================ palabra de activación

_WAKE_SEARCH = re.compile(r"\b(?:mimir|minir|mimi|mi mir|nimir|mimer|mimar|mimil|mimis|mimiro)\b")


class WakeWord:
    """Escucha en segundo plano y se activa al oír "Mimir".

    Solo transcribe cuando detecta voz (con Whisper 'tiny', ~75 MB), así que en
    silencio apenas consume CPU.
    """

    def __init__(self):
        self.thread = None
        self.stop_evt = threading.Event()
        self.model = None

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def set_enabled(self, on: bool):
        if on and mic_blocked:
            log.info("Palabra de activación en espera: otra app está usando el micrófono")
            return
        if on and not self.running:
            self.stop_evt.clear()
            self.thread = threading.Thread(target=self._run, daemon=True, name="palabra-activacion")
            self.thread.start()
        elif not on and self.running:
            self.stop_evt.set()

    def restart(self):
        """Reinicia la escucha (p. ej. al cambiar de micrófono)."""
        if self.running:
            self.stop_evt.set()
            self.thread.join(timeout=3)
            self.set_enabled(True)

    def _run(self):
        from collections import deque

        from faster_whisper import WhisperModel

        try:
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            self.model = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=2)
            stream, rate = _open_stream()
            log.info("Palabra de activación activa")
            events.publish({"type": "wake_state", "on": True})
            pre = deque(maxlen=4)
            seg, in_seg, silent, noise = [], False, 0.0, 0.01
            with stream:
                while not self.stop_evt.is_set():
                    data, _ = stream.read(int(rate * BLOCK))
                    block = data[:, 0].copy()
                    if listener.busy:  # ya está escuchando una orden
                        seg, in_seg = [], False
                        pre.clear()
                        continue
                    rms = _rms(block)
                    threshold = max(0.012, 3.0 * noise)
                    if not in_seg:
                        noise = 0.95 * noise + 0.05 * min(rms, 0.05)  # nivel del ruido de fondo
                        pre.append(block)
                        if rms > threshold:
                            seg, in_seg, silent = list(pre), True, 0.0
                        continue
                    seg.append(block)
                    silent = 0.0 if rms > threshold else silent + BLOCK
                    if silent >= 0.7 or len(seg) * BLOCK > 12:
                        audio = _to_16k(np.concatenate(seg), rate)
                        seg, in_seg = [], False
                        pre.clear()
                        self._process(audio)
        except Exception as e:
            log.exception("Palabra de activación")
            events.publish({"type": "voice_state", "state": "idle", "message": f"Palabra de activación: {e}"})
        finally:
            self.model = None
            gc.collect()
            events.publish({"type": "wake_state", "on": False})
            log.info("Palabra de activación detenida")

    @staticmethod
    def _heard(model, head: np.ndarray, prompt: str | None) -> str:
        segments, _ = model.transcribe(head, language="es", beam_size=1, initial_prompt=prompt,
                                       condition_on_previous_text=False, without_timestamps=True)
        return _norm(" ".join(s.text for s in segments))

    def detect(self, audio: np.ndarray) -> tuple[bool, str]:
        """Dos filtros para no activarse por error con palabras parecidas ("mañana", "mira"):

        1. Whisper tiny CON la pista "Mimir": rápido y no se le escapa casi nada,
           pero a veces imagina "Mimir" donde no lo hay.
        2. Si cree oírlo, lo confirma el modelo principal SIN pista, que es preciso.
        """
        head = clean_audio(audio[: int(RATE * 3)])
        first = self._heard(self.model, head, "Mimir.")
        if not _WAKE_SEARCH.search(first[:40]):
            return False, first
        second = self._heard(listener.get_model(), head, None)
        return bool(_WAKE_SEARCH.search(second[:40])), second

    @staticmethod
    def _has_speech(audio: np.ndarray) -> bool:
        """Silero VAD (~20 ms): descarta ventilador, tecleo, música… antes de transcribir."""
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        ts = get_speech_timestamps(audio, VadOptions(threshold=0.5, min_speech_duration_ms=200))
        return sum(x["end"] - x["start"] for x in ts) / RATE >= 0.25

    def _process(self, audio: np.ndarray):
        dur = len(audio) / RATE
        if dur < 0.35 or not self._has_speech(audio):
            return
        ok, heard = self.detect(audio)
        if not ok:
            return
        log.info("Activado por voz: %r", heard)
        events.publish({"type": "wake"})
        _activate()
        if dur > 1.3:  # dijo algo más después de "Mimir": lo entendemos todo de una vez
            listener.busy = True
            try:
                events.publish({"type": "voice_state", "state": "transcribing"})
                text = listener.transcribe(audio)
                cmds, rest = parse(text)
                if cmds or rest:
                    listener.deliver(text)
                    return
            finally:
                listener.busy = False
        listener.toggle()  # solo dijo "Mimir": escuchamos la orden


wake = WakeWord()


# ================================================================ modo concentración

# Frases que Whisper "inventa" con ruido o silencio (vienen de subtítulos de internet).
_HALLUCINATIONS = re.compile(
    r"^(?:gracias(?: por ver(?: el video)?)?|subtitulos? (?:realizados? )?por.*|.*amara\.org.*|"
    r"suscribete.*|musica|\[?musica\]?|\.+|mmm+|eh+|ah+|hmm+)$"
)


def _is_hallucination(text: str, audio: np.ndarray) -> bool:
    n = _norm(text).strip(" .,!¡?¿")
    if len(n) < 2:
        return True
    if "amara.org" in n or "suscribete" in n or n.startswith("subtitulos"):
        return True
    # "Gracias." suelto con muy poca voz suele ser inventado; dicho con claridad, no.
    return bool(_HALLUCINATIONS.match(n)) and len(audio) / RATE < 1.2


class Conversation:
    """Conversación de voz continua (micrófono abierto), como una llamada 1 a 1.

    Detecta el final de cada turno por la pausa, lo transcribe y lo envía. Mientras
    Mimir piensa y habla deja de escuchar (para no oírse a sí mismo por los
    altavoces), salvo que se active "interrumpir hablando" (con auricular).
    """

    def __init__(self):
        self.thread = None
        self.stop_evt = threading.Event()
        self.paused = False        # esperando a que Mimir termine de responder
        self.pause_deadline = 0.0
        self.muted = False
        self._wake_was_on = False
        self.idle_timeout = None
        self.last_activity = 0.0
        self.current_state = "off"

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, idle_timeout: float | None = None):
        """idle_timeout: segundos sin que hables tras los que termina sola (None = nunca)."""
        self.idle_timeout = idle_timeout
        if self.running:
            return
        # La palabra de activación usa el mismo micrófono: se pausa durante la conversación.
        self._wake_was_on = wake.running
        if self._wake_was_on:
            wake.set_enabled(False)
            wake.thread.join(timeout=3)
        self.stop_evt.clear()
        self.paused = self.muted = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="conversacion")
        self.thread.start()

    def stop(self):
        self.stop_evt.set()

    def resume(self):
        """La interfaz avisa de que Mimir terminó de responder: volvemos a escuchar."""
        if self.paused:
            self.paused = False
            self._state("listening")

    def set_muted(self, muted: bool):
        self.muted = muted
        self._state("muted" if muted else "listening")

    def _state(self, state: str, **extra):
        if self.muted and state == "listening":
            state = "muted"  # silenciado manda: no anunciar "escuchando"
        self.current_state = state  # para quien se conecte tarde (p. ej. el orbe al abrirse)
        events.publish({"type": "conversation_state", "on": self.running or state == "preparing",
                        "state": state, **extra})

    def _run(self):
        from collections import deque

        try:
            self._state("preparing")
            listener.get_model()  # que el primer turno no espere a cargar Whisper
            stream, rate = _open_stream()
            log.info("Modo concentración iniciado")
            pre = deque(maxlen=5)
            levels: deque = deque(maxlen=60)
            seg, in_seg, silent, loud, tick = [], False, 0.0, 0, 0
            self.last_activity = time.time()
            with stream:
                self._state("listening")
                while not self.stop_evt.is_set():
                    data, _ = stream.read(int(rate * BLOCK))
                    block = data[:, 0].copy()
                    rms = _rms(block)
                    levels.append(rms)
                    tick += 1
                    if owner == "orb" and tick % 2 == 0 and not self.paused:
                        events.publish({"type": "mic_level", "v": round(rms, 4)})  # anima el orbe
                    if self.paused or in_seg:
                        self.last_activity = time.time()
                    elif self.idle_timeout and time.time() - self.last_activity > self.idle_timeout:
                        log.info("Modo concentración: fin por inactividad")
                        break
                    floor = float(np.percentile(levels, 15)) if len(levels) >= 5 else 0.005
                    threshold = max(0.012, 2.5 * floor)
                    s = settings.get()

                    if self.muted or listener.busy:
                        seg, in_seg = [], False
                        continue

                    if self.paused:
                        if time.time() > self.pause_deadline:  # por si la interfaz no avisó
                            self.paused = False
                            self._state("listening")
                        elif s["conversation_interrupt"]:
                            # Interrumpir hablando: 0,3 s de voz clara mientras Mimir habla.
                            pre.append(block)
                            loud = loud + 1 if rms > threshold * 1.6 else 0
                            if loud >= 3 and WakeWord._has_speech(_to_16k(np.concatenate(pre), rate)):
                                events.publish({"type": "barge_in"})
                                self.paused, in_seg, seg, silent, loud = False, True, list(pre), 0.0, 0
                                self._state("listening")
                        continue

                    if not in_seg:
                        pre.append(block)
                        if rms > threshold:
                            seg, in_seg, silent = list(pre), True, 0.0
                        continue

                    seg.append(block)
                    silent = 0.0 if rms > threshold else silent + BLOCK
                    if silent < s["conversation_silence"] and len(seg) * BLOCK < 60:
                        continue

                    # Fin de tu turno.
                    audio = _to_16k(np.concatenate(seg), rate)
                    seg, in_seg = [], False
                    pre.clear()
                    if len(audio) / RATE < 0.4 or not WakeWord._has_speech(audio):
                        continue
                    self._state("transcribing")
                    text = listener.transcribe(audio)
                    if not text or _is_hallucination(text, audio):
                        log.info("conversación: descartado %r", text)
                        self._state("listening")
                        continue
                    cmds, rest = parse(text)
                    run_local_actions(cmds)
                    log.info("conversación: %r -> comandos=%s resto=%r", text, cmds, rest)
                    if any(c["action"] == "conversation" and not c.get("value") for c in cmds):
                        events.publish({"type": "voice_text", "text": text, "commands": cmds,
                                        "message": "", "conversation": True, "client": owner}, sticky=True)
                        break
                    if rest:
                        self.paused = True
                        self.pause_deadline = time.time() + 180
                    # El estado va ANTES del texto: la interfaz puede reanudar muy rápido.
                    self._state("thinking" if rest else "listening")
                    events.publish({"type": "voice_text", "text": text, "commands": cmds,
                                    "message": rest, "conversation": True, "client": owner}, sticky=True)
        except Exception as e:
            log.exception("Modo concentración")
            events.publish({"type": "voice_state", "state": "idle", "message": f"Modo concentración: {e}"})
        finally:
            self.paused = False
            self.current_state = "off"
            log.info("Modo concentración terminado")
            events.publish({"type": "conversation_state", "on": False, "state": "off"})
            if settings.get()["wake_word"]:
                wake.set_enabled(True)


conversation = Conversation()
