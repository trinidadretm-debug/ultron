@echo off
rem Lanzador de ULTRON para Windows 11 (crea el entorno la primera vez).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ULTRON] Preparando entorno Python 3.12 por primera vez...
    py -3.12 -m venv .venv || python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
start "" ".venv\Scripts\pythonw.exe" -m utron_core %*
