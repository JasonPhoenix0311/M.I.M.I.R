"""Arranca Mimir: python run.py  ->  abre http://localhost:8000"""

import threading
import webbrowser

import uvicorn

from mimir import config

if __name__ == "__main__":
    url = f"http://localhost:{config.PORT}"
    print(f"\n  M.I.M.I.R en línea -> {url}\n  (Ctrl+C para apagar)\n")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("mimir.server:app", host="127.0.0.1", port=config.PORT, log_level="warning")
