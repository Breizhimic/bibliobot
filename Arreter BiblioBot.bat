@echo off
setlocal
rem Arrete le serveur BiblioBot, qu'il tourne en fenetre ou en arriere-plan.
rem Seul le programme Python qui ecoute sur le port 8000 est arrete : Ollama,
rem Tailscale et ton bot (port 8393) ne sont pas touches.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue;" ^
  "$p = $c | ForEach-Object { Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue } | Where-Object { $_.ProcessName -like 'python*' } | Select-Object -Unique;" ^
  "if (-not $p) { Write-Host ''; Write-Host ' BiblioBot ne tournait pas.'; exit 0 }" ^
  "$p | Stop-Process -Force; Write-Host ''; Write-Host ' BiblioBot arrete.'"

echo.
echo  Pour le relancer : "Lancer BiblioBot.bat" (avec fenetre)
echo  ou "BiblioBot en arriere-plan.vbs" (sans fenetre).
echo.
pause
