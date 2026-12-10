"""El 'cerebro' de Mimir: interfaz común para modelos de IA.

Hoy usa Gemini/Gemma con rotación de modelos y herramientas propias
(búsqueda web y lectura de páginas). Para cambiar de proveedor basta con
crear otra clase que implemente `stream()` y devolverla en `get_brain()`.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from google import genai
from google.genai import errors, types

from . import config, tools

log = logging.getLogger("mimir.brain")

# Segundos máximos hasta el primer fragmento de respuesta; después, se prueba otro modelo.
FIRST_RESPONSE_TIMEOUT = 15
# Al último modelo que queda no lo cortamos tan pronto: lento es mejor que ninguna respuesta
# (gemma-4-31b puede tardar ~20 s en empezar cuando Google está saturado).
LAST_RESORT_TIMEOUT = 60
# En voz (llamada / modo concentración) cada segundo se nota: si un modelo no empieza en 7 s,
# saltamos al siguiente. Un modelo que no respondió descansa unos minutos para no volver a
# esperarlo en el siguiente turno de la conversación.
VOICE_FIRST_RESPONSE_TIMEOUT = 7
SLOW_MODEL_REST = 300


@dataclass
class Chunk:
    """Fragmento de respuesta: texto incremental, fuentes web y/o avisos de estado."""

    text: str = ""
    sources: list[dict] = field(default_factory=list)
    notice: str = ""


class BrainError(Exception):
    """Error con mensaje entendible para mostrar en el chat."""


class Brain:
    async def stream(
        self, system: str, history: list[dict], web_search: bool
    ) -> AsyncIterator[Chunk]:
        raise NotImplementedError


def _friendly(e: Exception, model: str) -> str:
    code = getattr(e, "code", None)
    if code is None:
        return ("Ningún modelo respondió a tiempo (Gemini está saturado o sin conexión). "
                "Intenta de nuevo en un momento.")
    if code == 429:
        return ("Se agotó la cuota gratuita de todos los modelos por ahora. "
                "Espera un minuto (límite por minuto) o hasta mañana (límite diario). "
                "Consumo: https://aistudio.google.com/rate-limit")
    if code == 503:
        return "Los modelos de Gemini están saturados ahora mismo. Intenta en unos segundos."
    if code in (401, 403):
        return "Google rechazó la clave. Revisa GEMINI_API_KEY en el archivo .env."
    if code == 404:
        return f"El modelo `{model}` no existe para tu cuenta. Revisa MIMIR_MODELS en .env."
    return f"Error de Gemini con `{model}` ({code}): {getattr(e, 'message', e)}"


def _cooldown_for(e: errors.APIError) -> float:
    """Cuánto tiempo dejar 'descansar' un modelo tras un error."""
    import re

    code = getattr(e, "code", None)
    text = str(e)
    if code == 429:
        # Google dice cuánto falta para que se libere (en el diario, hasta la medianoche del
        # Pacífico): no tiene sentido volver a intentarlo antes.
        m = re.search(r"retryDelay['\"]?:\s*['\"](\d+(?:\.\d+)?)s", text)
        if m:
            return max(60.0, float(m.group(1)))
        return 3600 if "PerDay" in text or "per day" in text.lower() else 60
    if code in (500, 502, 503, 504):
        return 30
    if code == 404:
        return 24 * 3600
    return 0


def _short(args: dict) -> str:
    v = str(args.get("consulta") or args.get("url") or args.get("texto") or args.get("nombre") or "")
    return v if len(v) <= 70 else v[:67] + "…"


class GeminiBrain(Brain):
    RETRYABLE = {429, 500, 502, 503, 504, 404}

    def __init__(self, api_key: str, models: list[str]):
        # Sin reintentos automáticos largos: preferimos saltar al siguiente modelo.
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=60_000, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        self.models = models
        self.resting: dict[str, float] = {}  # modelo -> timestamp hasta el que no se usa

    def _available(self, models: list[str] | None = None) -> list[str]:
        models = models or self.models
        now = time.time()
        ready = [m for m in models if self.resting.get(m, 0) <= now]
        # Si todos están descansando, probamos igualmente el que antes se libera.
        return ready or sorted(models, key=lambda m: self.resting.get(m, 0))[:1]

    async def stream(self, system, history, web_search, mode: str = "general", voice: bool = False):
        # En voz: cadena de modelos rápidos y paciencia corta con el primero que no arranca.
        models = config.VOICE_MODELS if voice else self.models
        first_timeout = VOICE_FIRST_RESPONSE_TIMEOUT if voice else FIRST_RESPONSE_TIMEOUT
        contents = [
            types.Content(
                role="model" if m["role"] == "assistant" else "user",
                parts=[types.Part(text=m["content"])],
            )
            for m in history
        ]
        # Memoria y habilidades siempre disponibles; la web solo si el usuario la activa.
        tool_list = [types.Tool(function_declarations=tools.active_declarations(web_search, mode))]
        if web_search:
            system += (
                "\n\nTienes acceso a internet mediante las herramientas `buscar_web` y "
                "`leer_pagina`. Úsalas cuando necesites datos actuales o verificar algo; "
                "lee las páginas más relevantes antes de concluir y cita las fuentes con enlaces."
            )

        sources: dict[str, str] = {}
        for step in range(config.MAX_TOOL_STEPS + 1):
            last = step == config.MAX_TOOL_STEPS
            cfg = types.GenerateContentConfig(
                system_instruction=system,
                temperature=0.7,
                tools=tool_list,
                # En la última ronda obligamos a responder sin más herramientas.
                tool_config=types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="NONE")
                ) if (tool_list and last) else None,
            )

            parts: list[types.Part] = []
            calls: list[types.FunctionCall] = []
            async for item in self._step(contents, cfg, models, first_timeout):
                if isinstance(item, Chunk):
                    yield item
                    continue
                parts.append(item)
                if item.function_call:
                    calls.append(item.function_call)
                elif item.text and not item.thought:
                    yield Chunk(text=item.text)

            if not calls:
                break

            # El modelo pidió herramientas: las ejecutamos y le devolvemos el resultado.
            contents.append(types.Content(role="model", parts=parts))
            responses = []
            for call in calls:
                args = dict(call.args or {})
                label = tools.LABELS.get(call.name, "Trabajando")
                detail = _short(args)
                yield Chunk(notice=f"{label}: {detail}" if detail else f"{label}…")
                fn = tools.get_function(call.name)
                try:
                    result = await asyncio.to_thread(fn, **args) if fn else {"error": "Herramienta desconocida"}
                except Exception as e:
                    result = {"error": f"{type(e).__name__}: {e}"[:300]}
                log.info("tool %s(%s) -> %s", call.name, args, json.dumps(result, ensure_ascii=False)[:200])

                if call.name == "leer_pagina" and "url" in result:
                    sources[result["url"]] = result.get("titulo") or result["url"]
                responses.append(types.Part.from_function_response(name=call.name, response=result))
            contents.append(types.Content(role="user", parts=responses))

        if sources:
            yield Chunk(sources=[{"title": t, "url": u} for u, t in sources.items()])

    async def complete_json(self, prompt: str, schema: dict, models: list[str]) -> dict:
        """Petición corta con salida JSON estructurada (para tareas internas como la memoria).

        Usa su propia cadena de modelos para no gastar la cuota del cerebro principal.
        """
        cfg = types.GenerateContentConfig(
            response_mime_type="application/json", response_json_schema=schema, temperature=0.2
        )
        now = time.time()
        order = [m for m in models if self.resting.get(m, 0) <= now] or models[:1]
        last_error = None
        for model in order:
            try:
                r = await self.client.aio.models.generate_content(model=model, contents=prompt, config=cfg)
                return json.loads(r.text or "{}")
            except errors.APIError as e:
                last_error = e
                self.resting[model] = time.time() + _cooldown_for(e)
                log.warning("memoria: %s falló (%s)", model, getattr(e, "code", e))
            except json.JSONDecodeError as e:
                last_error = e
                log.warning("memoria: %s devolvió JSON inválido", model)
        raise BrainError(f"No se pudo completar la tarea interna: {last_error}")

    # --- versiones síncronas, para hilos en segundo plano (bitácora, Luz Nocturna)
    def _sync_call(self, models: list[str], contents, cfg):
        now = time.time()
        order = [m for m in models if self.resting.get(m, 0) <= now] or models[:1]
        last_error = None
        for model in order:
            try:
                return self.client.models.generate_content(model=model, contents=contents, config=cfg)
            except errors.APIError as e:
                last_error = e
                self.resting[model] = time.time() + _cooldown_for(e)
                log.warning("(sync) %s falló (%s)", model, getattr(e, "code", e))
            except Exception as e:  # tiempo agotado / red
                last_error = e
                self.resting[model] = time.time() + 60
                log.warning("(sync) %s no respondió (%s)", model, type(e).__name__)
        raise BrainError(_friendly(last_error, order[-1]) if last_error else "Sin modelos disponibles")

    def complete_json_sync(self, prompt: str, schema: dict, models: list[str]) -> dict:
        cfg = types.GenerateContentConfig(response_mime_type="application/json",
                                          response_json_schema=schema, temperature=0.2)
        return json.loads(self._sync_call(models, prompt, cfg).text or "{}")

    def generate_sync(self, system: str, message: str, models: list[str] | None = None) -> str:
        cfg = types.GenerateContentConfig(system_instruction=system, temperature=0.8)
        return (self._sync_call(models or self.models, message, cfg).text or "").strip()

    async def _step(self, contents, cfg, models: list[str] | None = None,
                    patience: float = FIRST_RESPONSE_TIMEOUT):
        """Una llamada al modelo, con rotación si el actual falla antes de responder."""
        tried = []
        last_error: Exception | None = None
        while True:
            candidates = [m for m in self._available(models) if m not in tried]
            if not candidates:
                raise BrainError(_friendly(last_error, tried[-1]))
            model = candidates[0]
            tried.append(model)
            started = False
            last_chance = len(candidates) == 1
            first_timeout = LAST_RESORT_TIMEOUT if last_chance else patience
            try:
                # Si un modelo saturado no empieza a responder pronto, no esperamos: al siguiente.
                stream = await asyncio.wait_for(
                    self.client.aio.models.generate_content_stream(model=model, contents=contents, config=cfg),
                    timeout=first_timeout,
                )
                it = stream.__aiter__()
                first = True
                while True:
                    try:
                        resp = await (asyncio.wait_for(it.__anext__(), timeout=first_timeout)
                                      if first else it.__anext__())
                    except StopAsyncIteration:
                        break
                    first = False
                    for cand in resp.candidates or []:
                        for part in (cand.content.parts if cand.content else None) or []:
                            started = True
                            yield part
                return
            except errors.APIError as e:
                last_error = e
                code = getattr(e, "code", None)
                if started or code not in self.RETRYABLE:
                    raise BrainError(_friendly(e, model)) from e
                self.resting[model] = time.time() + _cooldown_for(e)
                log.warning("%s falló (%s); probando el siguiente modelo", model, code)
                yield Chunk(notice=f"{model} sin cuota o saturado ({code}); cambiando de modelo…")
            except (TimeoutError, asyncio.TimeoutError, OSError) as e:
                # El modelo no respondió a tiempo o falló la red: también pasamos al siguiente.
                if started:
                    raise BrainError(f"Se cortó la conexión con `{model}` a mitad de respuesta.") from e
                last_error = e
                self.resting[model] = time.time() + SLOW_MODEL_REST
                log.warning("%s no respondió (%s); probando el siguiente modelo", model, type(e).__name__)
                yield Chunk(notice=f"{model} no responde; cambiando de modelo…")
            except Exception as e:
                # Errores de red de la librería (aiohttp/httpx) que no heredan de OSError.
                if started or "Client" not in type(e).__name__ and "Connect" not in type(e).__name__:
                    raise
                last_error = e
                self.resting[model] = time.time() + 60
                log.warning("%s: error de red (%s); probando el siguiente modelo", model, type(e).__name__)
                yield Chunk(notice=f"{model} no responde; cambiando de modelo…")


_brain: Brain | None = None


def get_brain() -> Brain:
    global _brain
    if _brain is None:
        if not config.GEMINI_API_KEY or config.GEMINI_API_KEY == "pega_tu_clave_aqui":
            raise BrainError(
                "Falta GEMINI_API_KEY. Copia .env.example como .env y pega tu clave "
                "de https://aistudio.google.com/apikey"
            )
        _brain = GeminiBrain(config.GEMINI_API_KEY, config.MODELS)
    return _brain
