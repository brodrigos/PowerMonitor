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
rem Apagar os arquivos sem remover o servico deixaria o SCM apontando para um
rem exe inexistente; por isso aqui a desinstalacao para em vez de continuar.
echo [ERRO] O servico esta instalado e remove-lo exige Administrador.
echo        Nada foi apagado. Clique com o botao direito neste arquivo e
echo        escolha "Executar como administrador".
pause
exit /b 1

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
rem pause devolve 1 quando nao ha console (CI, script); o resultado real e 0.
exit /b 0
