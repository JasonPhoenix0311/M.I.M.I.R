@echo off
cd /d "%~dp0"
if not exist .venv (
    echo Creando entorno virtual...
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements.txt
)
if not exist .env (
    copy .env.example .env >nul
    echo.
    echo  Se creo el archivo .env. Abrelo, pega tu GEMINI_API_KEY y vuelve a ejecutar.
    notepad .env
    pause
    exit /b
)
.venv\Scripts\python.exe run.py
pause
