@echo off
setlocal
title PowerMonitor Pro - instalador

rem Instalador portátil (não precisa compilar nada): copia o projeto para
rem %LOCALAPPDATA%\PowerMonitor, instala as dependências e, se pedido, registra
rem o dashboard como serviço do Windows. Requer Python 3.9+ no PATH.

set "DESTINO=%LOCALAPPDATA%\PowerMonitor"
set "ORIGEM=%~dp0"

echo ============================================
echo  PowerMonitor Pro - instalacao
echo ============================================
echo.

python --version >nul 2>nul
if errorlevel 1 (
    echo [ERRO] Python 3.9+ nao encontrado no PATH.
    echo        Instale em https://www.python.org/downloads/ e rode este arquivo de novo.
    pause
    exit /b 1
)

echo Copiando arquivos para "%DESTINO%" ...
if not exist "%DESTINO%" mkdir "%DESTINO%"
xcopy "%ORIGEM%*" "%DESTINO%\" /E /I /Y /Q >nul
if errorlevel 1 goto falha_copia

echo Instalando dependencias, pode levar alguns minutos ...
python -m pip install --quiet --disable-pip-version-check -r "%DESTINO%\requirements-windows.txt"
if errorlevel 1 goto falha_pip

echo.
set "RESPOSTA="
set /p RESPOSTA=Instalar o dashboard como servico do Windows [s/N]? 
if /i "%RESPOSTA%"=="s" (
    python "%DESTINO%\service_windows.py" install
    python "%DESTINO%\service_windows.py" start
    echo Servico instalado: http://127.0.0.1:9090
)

echo.
echo Criando atalho no Menu Iniciar ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut([Environment]::GetFolderPath('Programs')+'\PowerMonitor.lnk'); $s.TargetPath='pythonw.exe'; $s.Arguments='\"%DESTINO%\main.py\"'; $s.WorkingDirectory='%DESTINO%'; $s.Save()"

echo.
echo Pronto. Instalado em "%DESTINO%".
echo   Interface:   python main.py
echo   Dashboard:   python main.py --web   ^(http://127.0.0.1:9090^)
echo   Desinstalar: installer\desinstalar.bat
echo.
pause
exit /b 0

:falha_copia
echo [ERRO] Falha ao copiar os arquivos.
pause
exit /b 1

:falha_pip
echo [ERRO] Falha ao instalar as dependencias. Verifique sua conexao.
pause
exit /b 1
