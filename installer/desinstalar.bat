@echo off
setlocal
title PowerMonitor Pro - desinstalador

set "DESTINO=%LOCALAPPDATA%\PowerMonitor"

echo Removendo o servico, se estiver instalado ...
if not exist "%DESTINO%\service_windows.py" goto arquivos
net session >nul 2>&1
if not errorlevel 1 goto remover_servico
fltmc >nul 2>&1
if not errorlevel 1 goto remover_servico
echo [AVISO] Sem privilegios de Administrador: o servico NAO sera removido.
echo         Rode este arquivo como Administrador se quiser remove-lo.
echo.
goto arquivos

:remover_servico
python "%DESTINO%\service_windows.py" stop >nul 2>nul
python "%DESTINO%\service_windows.py" remove >nul 2>nul

:arquivos
echo Removendo arquivos de "%DESTINO%" ...
if exist "%DESTINO%" rmdir /S /Q "%DESTINO%"

echo Removendo atalho ...
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\PowerMonitor.lnk" >nul 2>nul

echo.
echo PowerMonitor Pro removido.
pause
