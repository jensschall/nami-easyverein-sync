@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Die Python-Umgebung fehlt. Bitte zuerst im Programmverzeichnis "uv sync" ausfuehren.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "app.py"
if errorlevel 1 (
    echo Die Anwendung konnte nicht gestartet werden oder wurde mit einem Fehler beendet.
    pause
    exit /b 1
)
