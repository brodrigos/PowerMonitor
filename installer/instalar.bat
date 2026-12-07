@echo off
setlocal
title PowerMonitor Pro - instalador

rem Instalador portátil (não precisa compilar nada): copia o projeto para
rem %LOCALAPPDATA%\PowerMonitor, instala as dependências e, se pedido, registra
rem o dashboard como serviço do Windows (o que exige Administrador).
rem Requer Python 3.9+ no PATH.

set "DESTINO=%LOCALAPPDATA%\PowerMonitor"
set "ORIGEM=%~dp0"
rem Aceita tambem ser executado da subpasta installer\ que vem no ZIP.
if not exist "%ORIGEM%main.py" if exist "%ORIGEM%..\main.py" set "ORIGEM=%ORIGEM%..\"

rem Segunda passada: relançado elevado (UAC) só para instalar o serviço.
if /i "%~1"=="/servico" set "AUTO_SERVICO=1"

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
rem Exclui o que so existe num checkout de desenvolvimento (.git, .venv) e a
rem pasta data do usuario, que nao deve ser sobrescrita pela instalacao.
robocopy "%ORIGEM%." "%DESTINO%" /E /XD "%ORIGEM%.git" "%ORIGEM%.venv" "%ORIGEM%venv" "%ORIGEM%dist" "%ORIGEM%build" "%ORIGEM%data" "%ORIGEM%__pycache__" /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto erro_copia
if not exist "%DESTINO%\main.py" goto erro_copia
if not exist "%DESTINO%\requirements-windows.txt" goto erro_copia

echo Instalando dependencias, pode levar alguns minutos ...
python -m pip install --quiet --disable-pip-version-check -r "%DESTINO%\requirements-windows.txt"
if errorlevel 1 goto erro_pip

if defined AUTO_SERVICO goto instalar_servico

echo.
set "RESPOSTA="
set /p RESPOSTA=Instalar o dashboard como servico do Windows [s/N]? 
if /i "%RESPOSTA%"=="s" goto servico
goto atalho

:servico
rem Dois testes: "net session" falha em algumas versoes; "fltmc" so falha sem admin.
net session >nul 2>&1
if not errorlevel 1 goto instalar_servico
fltmc >nul 2>&1
if not errorlevel 1 goto instalar_servico
goto elevar

:elevar
echo.
echo O servico do Windows so pode ser instalado com privilegios de Administrador.
echo Vou reabrir este instalador pedindo a elevacao (janela do UAC)...
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '/servico' -Verb RunAs"
echo Se a janela nao apareceu, clique com o botao direito neste arquivo e escolha
echo "Executar como administrador".
pause
exit /b 0

:instalar_servico
echo.
rem Refaz o pip agora, ja elevado: num Python instalado para todos os usuarios,
rem o pip da etapa anterior pode ter gravado no site do USUARIO, e o servico
rem roda como LocalSystem (que nao enxerga essa pasta).
echo Conferindo dependencias do servico ...
python -m pip install --quiet --disable-pip-version-check -r "%DESTINO%\requirements-windows.txt"
if errorlevel 1 goto erro_pip

echo Instalando o servico ...
python "%DESTINO%\service_windows.py" install
if errorlevel 1 goto erro_servico

echo Iniciando o servico ...
python "%DESTINO%\service_windows.py" start
if errorlevel 1 goto erro_servico

rem status devolve 0 so quando o servico esta mesmo EM EXECUCAO: assim o
rem instalador nao anuncia sucesso quando o servico sobe e morre em seguida.
python "%DESTINO%\service_windows.py" status
if errorlevel 1 goto erro_servico
echo Dashboard: http://127.0.0.1:9090
goto atalho

:atalho
echo.
echo Criando atalho no Menu Iniciar ...
rem pythonw.exe absoluto: o atalho nao herda o PATH deste processo.
set "PYTHONW="
for /f "delims=" %%P in ('where pythonw 2^>nul') do if not defined PYTHONW set "PYTHONW=%%P"
if not defined PYTHONW set "PYTHONW=pythonw.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $q=[char]34; $s=$w.CreateShortcut([Environment]::GetFolderPath('Programs')+'\PowerMonitor.lnk'); $s.TargetPath='%PYTHONW%'; $s.Arguments=$q+'%DESTINO%\main.py'+$q; $s.WorkingDirectory='%DESTINO%'; $s.Save()"

echo.
echo Pronto. Instalado em "%DESTINO%".
echo   Interface:   python main.py
echo   Dashboard:   python main.py --web   ^(http://127.0.0.1:9090^)
echo   Desinstalar: "%DESTINO%\desinstalar.bat"
echo.
pause
exit /b 0

:erro_servico
echo.
echo [ERRO] O servico nao foi instalado ou nao iniciou.
echo        O app esta instalado e a interface funciona; so o servico falhou.
echo        Para ver o motivo:
echo          python "%DESTINO%\service_windows.py" install
echo          python "%DESTINO%\service_windows.py" start
echo          type "%DESTINO%\data\logs\service.log"
echo        (rode esses comandos num prompt como Administrador)
echo.
pause
exit /b 1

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
