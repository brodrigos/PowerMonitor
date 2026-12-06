@echo off
setlocal
title PowerMonitor Pro - desinstalador

set "DESTINO=%LOCALAPPDATA%\PowerMonitor"

echo Removendo o servico, se estiver instalado ...
if exist "%DESTINO%\service_windows.py" (
    python "%DESTINO%\service_windows.py" stop >nul 2>nul
    python "%DESTINO%\service_windows.py" remove >nul 2>nul
)

echo Removendo arquivos de "%DESTINO%" ...
if exist "%DESTINO%" rmdir /S /Q "%DESTINO%"

echo Removendo atalho ...
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\PowerMonitor.lnk" >nul 2>nul

echo.
echo PowerMonitor Pro removido.
pause
