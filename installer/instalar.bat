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
echo  Origem : %ORIGEM%
echo  Destino: %DESTINO%
echo.

rem Rodar este arquivo direto de dentro do ZIP faz o Windows extrair só o .bat
rem para uma pasta temporária; aí não existe projeto para copiar.
if not exist "%ORIGEM%main.py" goto erro_zip
if not exist "%ORIGEM%requirements-windows.txt" goto erro_zip

python --version >nul 2>nul
if errorlevel 1 goto erro_python

echo Copiando arquivos ...
if not exist "%DESTINO%" mkdir "%DESTINO%"
robocopy "%ORIGEM%." "%DESTINO%" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto erro_copia
if not exist "%DESTINO%\main.py" goto erro_copia
if not exist "%DESTINO%\requirements-windows.txt" goto erro_copia

echo Instalando dependencias, pode levar alguns minutos ...
python -m pip install --quiet --disable-pip-version-check -r "%DESTINO%\requirements-windows.txt"
if errorlevel 1 goto erro_pip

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
echo   Desinstalar: "%DESTINO%\desinstalar.bat"
echo.
pause
exit /b 0

:erro_zip
echo [ERRO] O projeto nao esta nesta pasta.
echo        Voce executou o instalar.bat de dentro do ZIP.
echo        Clique com o botao direito no ZIP, escolha "Extrair Tudo",
echo        abra a pasta extraida e rode o instalar.bat de la.
echo.
pause
exit /b 1

:erro_python
echo [ERRO] Python 3.9+ nao encontrado no PATH.
echo        Instale em https://www.python.org/downloads/ e rode este arquivo de novo.
echo        Durante a instalacao, marque "Add python.exe to PATH".
echo.
pause
exit /b 1

:erro_copia
echo [ERRO] A copia dos arquivos falhou ou ficou incompleta.
echo        Verifique se "%DESTINO%" existe e se voce tem permissao de escrita.
echo.
pause
exit /b 1

:erro_pip
echo [ERRO] Falha ao instalar as dependencias. Verifique sua conexao e tente:
echo        python -m pip install -r "%DESTINO%\requirements-windows.txt"
echo.
pause
exit /b 1
