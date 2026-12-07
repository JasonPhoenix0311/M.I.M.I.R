"""Voz de Mimir: síntesis (Edge online o Piper local) + 'firma' de audio propia.

La firma (tono, timbre IA y eco) se aplica igual a cualquier motor, así Mimir
suena como Mimir aunque cambies la voz base.
"""

import io
import logging
import threading
import time
import wave

import numpy as np

from . import config, settings

log = logging.getLogger("mimir.tts")

VOICES_DIR = config.DATA_DIR / "voices"

EDGE_VOICES = {
    "es-MX-JorgeNeural": "Jorge · México (hombre)",
    "es-MX-DaliaNeural": "Dalia · México (mujer)",
    "es-US-AlonsoNeural": "Alonso · EE. UU. (hombre)",
    "es-CO-GonzaloNeural": "Gonzalo · Colombia (hombre)",
    "es-AR-TomasNeural": "Tomás · Argentina (hombre)",
    "es-ES-AlvaroNeural": "Álvaro · España (hombre)",
    "es-ES-ElviraNeural": "Elvira · España (mujer)",
}

PIPER_LABELS = {
    "es_MX-ald-medium": "Ald · México (hombre) · rápida",
    "es_MX-claude-high": "Claude · México (hombre) · alta calidad",
    "es_ES-davefx-medium": "Davefx · España (hombre) · rápida",
    "es_ES-sharvard-medium": "Sharvard · España (hombre/mujer) · rápida",
    "es_AR-daniela-high": "Daniela · Argentina (mujer) · alta calidad",
}

# Ajustes de partida para la voz propia de Mimir.
PRESETS = {
    "natural": {"voice_pitch": 0.0, "voice_effect": 0.0, "voice_reverb": 0.0, "voice_speed": 1.0},
    "mimir": {"voice_pitch": -2.0, "voice_effect": 0.35, "voice_reverb": 0.25, "voice_speed": 1.0},
    "oraculo": {"voice_pitch": -4.0, "voice_effect": 0.15, "voice_reverb": 0.55, "voice_speed": 0.92},
    "sintetica": {"voice_pitch": -1.0, "voice_effect": 0.75, "voice_reverb": 0.15, "voice_speed": 1.05},
}


def piper_voices() -> dict:
    found = sorted(p.stem for p in VOICES_DIR.glob("*.onnx"))
    return {v: PIPER_LABELS.get(v, v) for v in found}


# ================================================================ motores

class _PiperCache:
    """Mantiene la voz de Piper en memoria mientras se usa; la libera tras 10 min."""

    def __init__(self):
        self.voices: dict = {}
        self.last_used = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self._unloader, daemon=True, name="piper-descarga").start()

    def get(self, name: str):
        with self.lock:
            if name not in self.voices:
                from piper import PiperVoice

                path = VOICES_DIR / f"{name}.onnx"
                if not path.exists():
                    raise RuntimeError(f"No encuentro la voz de Piper '{name}' en data/voices")
                self.voices = {name: PiperVoice.load(str(path))}  # solo una a la vez: menos RAM
            self.last_used = time.time()
            return self.voices[name]

    def _unloader(self):
        while True:
            time.sleep(60)
            with self.lock:
                if self.voices and time.time() - self.last_used > 600:
                    self.voices = {}
                    log.info("Voz de Piper liberada de memoria")


_piper = _PiperCache()


def _piper_synth(text: str, voice: str, length_scale: float) -> tuple[np.ndarray, int]:
    from piper import SynthesisConfig

    v = _piper.get(voice)
    parts = [c.audio_float_array for c in v.synthesize(text, SynthesisConfig(length_scale=length_scale))]
    audio = np.concatenate(parts) if parts else np.zeros(1, np.float32)
    return audio.astype(np.float32), v.config.sample_rate


async def _edge_synth(text: str, voice: str, speed: float) -> bytes:
    import edge_tts

    rate = f"{round((speed - 1) * 100):+d}%"
    comm = edge_tts.Communicate(text, voice, rate=rate)
    out = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            out.extend(chunk["data"])
    return bytes(out)


def _decode_mp3(data: bytes) -> tuple[np.ndarray, int]:
    import av

    rate = 24000
    container = av.open(io.BytesIO(data))
    resampler = av.AudioResampler(format="flt", layout="mono", rate=rate)
    frames = [f.to_ndarray().reshape(-1) for fr in container.decode(audio=0) for f in resampler.resample(fr)]
    return (np.concatenate(frames) if frames else np.zeros(1)).astype(np.float32), rate


# ================================================================ firma de Mimir

def _resample(x: np.ndarray, factor: float) -> np.ndarray:
    """Reproduce el audio 'factor' veces más rápido (sube el tono si factor > 1)."""
    n = int(len(x) / factor)
    return np.interp(np.arange(n) * factor, np.arange(len(x)), x).astype(np.float32)


def _delay(x: np.ndarray, samples: int) -> np.ndarray:
    return np.concatenate([np.zeros(samples, np.float32), x[:-samples]]) if samples > 0 else x


def apply_signature(x: np.ndarray, sr: int, pitch_factor: float, effect: float, reverb: float) -> np.ndarray:
    if abs(pitch_factor - 1) > 1e-3:
        x = _resample(x, pitch_factor)

    if effect > 0:
        # Timbre "IA": filtro peine corto (metálico) + coro con modulación lenta.
        comb = _delay(x, int(sr * 0.0035))
        t = np.arange(len(x)) / sr
        mod = (0.012 + 0.002 * np.sin(2 * np.pi * 0.6 * t)) * sr
        idx = np.clip(np.arange(len(x)) - mod, 0, len(x) - 1)
        chorus = np.interp(idx, np.arange(len(x)), x).astype(np.float32)
        x = x + 0.45 * effect * comb + 0.35 * effect * chorus

    if reverb > 0:
        # Eco de sala sencillo: copias retardadas que se desvanecen.
        tail = int(sr * 0.6)
        x = np.concatenate([x, np.zeros(tail, np.float32)])
        wet = np.zeros_like(x)
        for ms, g in [(29, 0.6), (37, 0.5), (53, 0.42), (71, 0.33), (97, 0.25), (131, 0.18), (173, 0.12)]:
            wet += g * _delay(x, int(sr * ms / 1000))
        x = x + 0.55 * reverb * wet

    peak = float(np.max(np.abs(x))) or 1.0
    x = x / peak * 0.9
    fade = min(len(x), int(sr * 0.01))
    x[-fade:] *= np.linspace(1, 0, fade)
    return x.astype(np.float32)


def _to_wav(x: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


# ================================================================ API

async def synthesize(text: str, override: dict | None = None) -> tuple[bytes, str]:
    """Devuelve (audio, tipo MIME) con la voz y la firma configuradas."""
    import asyncio

    s = {**settings.get(), **(override or {})}
    speed = max(0.5, min(float(s["voice_speed"]), 2.0))
    pitch = max(-12.0, min(float(s["voice_pitch"]), 12.0))
    effect = max(0.0, min(float(s["voice_effect"]), 1.0))
    reverb = max(0.0, min(float(s["voice_reverb"]), 1.0))
    pitch_factor = 2 ** (pitch / 12)
    plain = abs(pitch) < 0.05 and effect == 0 and reverb == 0

    if s["tts_engine"] == "piper":
        # Generamos más rápido/lento de lo necesario para que, al cambiar el tono
        # remuestreando, la duración final sea la deseada.
        length_scale = pitch_factor / speed
        audio, sr = await asyncio.to_thread(_piper_synth, text, s["piper_voice"], length_scale)
        if not plain:
            audio = await asyncio.to_thread(apply_signature, audio, sr, pitch_factor, effect, reverb)
        return _to_wav(audio, sr), "audio/wav"

    # Edge: si no hay firma, enviamos el MP3 tal cual (más ligero).
    try:
        mp3 = await _edge_synth(text, s["edge_voice"], speed * (pitch_factor if not plain else 1))
    except Exception as e:
        # Sin internet o Edge caído: seguimos hablando con la voz local.
        if not piper_voices():
            raise
        log.warning("Edge TTS falló (%s); uso Piper", e)
        return await synthesize(text, {**(override or {}), "tts_engine": "piper"})
    if plain:
        return mp3, "audio/mpeg"
    audio, sr = await asyncio.to_thread(_decode_mp3, mp3)
    audio = await asyncio.to_thread(apply_signature, audio, sr, pitch_factor, effect, reverb)
    return _to_wav(audio, sr), "audio/wav"
