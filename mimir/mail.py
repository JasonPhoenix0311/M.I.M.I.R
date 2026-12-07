"""Gmail por IMAP: avisos de correos nuevos y lectura bajo demanda.

- Usa una "contraseña de aplicación" de Google (se guarda solo en tu .env).
- Vigila la bandeja PRINCIPAL (ignora Promociones/Social) y avisa de lo nuevo.
- Nunca marca correos como leídos (usa BODY.PEEK) y nunca envía nada.
- El contenido de un correo solo se lee (y se envía al modelo) cuando tú lo pides.
"""

import email
import email.policy
import imaplib
import json
import logging
import re
import threading
import time
from datetime import datetime
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

from . import config, notify, settings

log = logging.getLogger("mimir.mail")

STATE_PATH = config.DATA_DIR / "mail_state.json"
WATCH_QUERY = "category:primary is:unread newer_than:2d"


def configured() -> bool:
    return bool(config.GMAIL_ADDRESS and config.GMAIL_APP_PASSWORD)


# ---------------------------------------------------------------- IMAP

def _connect() -> imaplib.IMAP4_SSL:
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=25)
    m.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD.replace(" ", ""))
    m.select("INBOX", readonly=True)  # solo lectura: no cambia nada en tu buzón
    return m


def _search(m, gmail_query: str) -> list[int]:
    """Búsqueda con la misma sintaxis que el buscador de Gmail (from:, newer_than:, is:unread…)."""
    typ, data = m.uid("SEARCH", "X-GM-RAW", '"' + gmail_query.replace('"', "'") + '"')
    if typ != "OK" or not data or not data[0]:
        return []
    return sorted(int(x) for x in data[0].split())


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _summaries(m, uids: list[int]) -> list[dict]:
    if not uids:
        return []
    out = []
    ids = ",".join(str(u) for u in uids)
    typ, data = m.uid("FETCH", ids, "(X-GM-MSGID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
    if typ != "OK":
        return []
    for item in data:
        if not isinstance(item, tuple):
            continue
        meta, raw = item[0].decode(errors="ignore"), item[1]
        uid = re.search(r"UID (\d+)", meta)
        msgid = re.search(r"X-GM-MSGID (\d+)", meta)
        msg = email.message_from_bytes(raw)
        name, addr = parseaddr(_decode(msg.get("From")))
        try:
            date = parsedate_to_datetime(msg.get("Date")).astimezone().strftime("%d/%m %H:%M")
        except Exception:
            date = ""
        out.append({
            "uid": int(uid.group(1)) if uid else None,
            "de": name or addr,
            "correo": addr,
            "asunto": _decode(msg.get("Subject")) or "(sin asunto)",
            "fecha": date,
            "link": f"https://mail.google.com/mail/u/0/#all/{int(msgid.group(1)):x}" if msgid else
                    "https://mail.google.com/mail/u/0/#inbox",
        })
    out.sort(key=lambda x: x["uid"] or 0, reverse=True)
    return out


def _body_text(raw: bytes) -> str:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        # Salto de línea solo tras bloques (párrafos, listas…), no tras negritas o enlaces.
        for tag in soup.find_all(["p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table"]):
            tag.append("\n")
        text = soup.get_text(" ")
    text = "\n".join(re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ---------------------------------------------------------------- vigilante

def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state: dict):
    STATE_PATH.write_text(json.dumps(state), encoding="utf-8")


_status = {"ok": None, "error": "", "last_check": 0.0, "unread": 0}


def status() -> dict:
    return {"configured": configured(), "address": config.GMAIL_ADDRESS, **_status}


def check_now(announce: bool = True) -> list[dict]:
    """Revisa si hay correos nuevos en Principal y avisa de los que no había visto."""
    state = _load_state()
    m = _connect()
    try:
        uids = _search(m, WATCH_QUERY)
        _status.update(ok=True, error="", last_check=time.time(), unread=len(uids))
        last = state.get("last_uid")
        if last is None:  # primera vez: no inundar con avisos de lo que ya estaba
            state["last_uid"] = max(uids) if uids else 0
            _save_state(state)
            return []
        new = [u for u in uids if u > last]
        if not new:
            return []
        state["last_uid"] = max(new)
        _save_state(state)
        items = _summaries(m, new[-10:])
    finally:
        try:
            m.logout()
        except Exception:
            pass

    if announce and items and settings.get()["mail_notify"]:
        if len(items) == 1:
            it = items[0]
            notify.send("mail", f"📧 {it['de']}", it["asunto"],
                        speak=f"Tienes un correo nuevo de {it['de']}: {it['asunto']}",
                        url=it["link"], data=it)
        else:
            lines = " · ".join(f"{i['de']}: {i['asunto']}" for i in items[:3])
            notify.send("mail", f"📧 {len(items)} correos nuevos", lines,
                        speak=f"Tienes {len(items)} correos nuevos. El más reciente es de {items[0]['de']}.",
                        url="https://mail.google.com/mail/u/0/#inbox", data={"items": items})
    return items


def _loop():
    time.sleep(10)  # deja arrancar el resto de Mimir
    while True:
        if configured() and settings.get()["mail_notify"]:
            try:
                check_now()
            except imaplib.IMAP4.error as e:
                msg = str(e)
                _status.update(ok=False, error="Google rechazó el acceso: revisa la contraseña de aplicación."
                               if "AUTHENTICATIONFAILED" in msg or "Invalid credentials" in msg else msg)
                log.warning("Gmail: %s", msg)
            except Exception as e:
                _status.update(ok=False, error=f"Sin conexión con Gmail ({type(e).__name__})")
                log.warning("Gmail: %s", e)
        time.sleep(max(1.0, float(settings.get()["mail_check_minutes"])) * 60)


_started = False


def start():
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_loop, daemon=True, name="gmail").start()


# ---------------------------------------------------------------- herramientas para Mimir

def tool_revisar(consulta: str = "in:inbox is:unread", max_resultados: int = 10) -> dict:
    try:
        m = _connect()
        try:
            uids = _search(m, consulta or "in:inbox is:unread")
            items = _summaries(m, uids[-max(1, min(int(max_resultados or 10), 25)):])
        finally:
            m.logout()
    except Exception as e:
        return {"error": f"No pude acceder a Gmail: {e}"}
    for it in items:
        it.pop("link", None)
    return {"consulta": consulta, "total_coincidencias": len(uids), "correos": items}


def tool_leer(uid: int) -> dict:
    try:
        m = _connect()
        try:
            typ, data = m.uid("FETCH", str(int(uid)), "(BODY.PEEK[])")
            raw = next((x[1] for x in data if isinstance(x, tuple)), None)
            if not raw:
                return {"error": f"No encontré el correo {uid}"}
            head = _summaries(m, [int(uid)])
        finally:
            m.logout()
    except Exception as e:
        return {"error": f"No pude acceder a Gmail: {e}"}
    info = head[0] if head else {}
    info.pop("link", None)
    text = _body_text(raw)
    return {**info, "contenido": text[:6000], "truncado": len(text) > 6000}


def declarations() -> list[dict]:
    if not configured():
        return []
    return [
        {
            "name": "revisar_correo",
            "description": "Lista correos del Gmail del usuario (remitente, asunto, fecha) usando la "
            "sintaxis de búsqueda de Gmail. Ejemplos: 'in:inbox is:unread', 'category:primary newer_than:1d', "
            "'from:cliente@empresa.com', 'subject:factura newer_than:7d'. No marca nada como leído.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "description": "Búsqueda de Gmail. Por defecto 'in:inbox is:unread'."},
                    "max_resultados": {"type": "integer", "description": "Entre 1 y 25. Por defecto 10."},
                },
            },
        },
        {
            "name": "leer_correo",
            "description": "Lee el contenido de un correo concreto (por su uid, obtenido con revisar_correo) "
            "para resumirlo o responder preguntas sobre él. Úsala solo cuando el usuario lo pida.",
            "parameters_json_schema": {
                "type": "object",
                "properties": {"uid": {"type": "integer"}},
                "required": ["uid"],
            },
        },
    ]


DECLARATIONS = []  # se calculan con declarations() según si Gmail está configurado
FUNCTIONS = {"revisar_correo": tool_revisar, "leer_correo": tool_leer}
