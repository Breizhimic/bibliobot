@echo off
setlocal
cd /d "%~dp0"

rem --- Mode /fond : lance sans fenetre au demarrage de Windows (voir
rem     "BiblioBot en arriere-plan.vbs"). Pas de pause, ecoute sur ce PC seul :
rem     Tailscale y accede, le reseau Wi-Fi local non.
set "FOND="
if /i "%~1"=="/fond" set "FOND=1"
set "HOTE=0.0.0.0"
if defined FOND set "HOTE=127.0.0.1"
if not defined FOND title BiblioBot - serveur actif ^(fermer cette fenetre pour l'arreter^)
if defined FOND echo [%date% %time%] demarrage en arriere-plan

if not exist ".venv\Scripts\python.exe" (
    echo Environnement Python introuvable dans .venv
    echo Voir README.md, section Installation.
    if not defined FOND pause
    exit /b 1
)

rem --- Deja lance ? On cherche un socket EN ECOUTE sur le port 8000 (adresse
rem     distante 0.0.0.0:0), en fenetre ou en arriere-plan. On ne cherche pas
rem     "LISTENING" : Windows en francais affiche "ECOUTE".
netstat -ano -p tcp | findstr /R /C:"0\.0\.0\.0:8000  *0\.0\.0\.0:0 " /C:"127\.0\.0\.1:8000  *0\.0\.0\.0:0 " >nul
if not errorlevel 1 (
    echo.
    echo  BiblioBot tourne deja, en fenetre ou en arriere-plan.
    echo  Utilise directement l'app sur l'iPhone.
    echo  Pour l'arreter : "Arreter BiblioBot.bat".
    echo.
    if not defined FOND pause
    exit /b 0
)

rem --- Ollama porte la lecture IA des tranches. S'il ne tourne pas, on le lance. ---
netstat -ano -p tcp | findstr /R /C:"127\.0\.0\.1:11434  *0\.0\.0\.0:0 " >nul
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama app.exe" (
        echo Demarrage d'Ollama pour la lecture IA...
        start "" "%LOCALAPPDATA%\Programs\Ollama\ollama app.exe"
        rem ping plutot que timeout, qui echoue sans console visible
        ping -n 7 127.0.0.1 >nul
    ) else (
        echo  Ollama introuvable : lecture OCR, bien moins fiable.
    )
)

rem --- Publication Tailscale sur le port 8443, seulement si absente. ---
rem     Le reste de ta config (ton bot sur 443) n'est jamais modifie.
set "TS=C:\Program Files\Tailscale\tailscale.exe"
if exist "%TS%" (
    "%TS%" serve status 2>nul | findstr /C:":8443" >nul
    if errorlevel 1 (
        echo Activation de l'acces Tailscale sur le port 8443...
        "%TS%" serve --bg --https=8443 8000 >nul
    )
)

set PYTHONUNBUFFERED=1
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" -m bibliobot serve --port 8000 --host %HOTE%

echo.
echo  Serveur arrete.
if not defined FOND pause
