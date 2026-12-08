@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Environnement absent. Cree-le :
  echo     py -3.11 -m venv .venv
  echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m bibliobot %*
