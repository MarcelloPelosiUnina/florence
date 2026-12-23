@echo off
rem Avvia il viewer Firenze 3D con il Python del venv del progetto.
setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Non trovo %PY% - uso il python di sistema.
  set "PY=python"
)
"%PY%" "%~dp0serve.py" %*
endlocal
