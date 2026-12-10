@echo off
rem Instalador de M.I.M.I.R: doble clic. Mimir empieza desde cero (usuario y memoria nuevos).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
echo.
pause
