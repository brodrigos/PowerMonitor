; Instalador do PowerMonitor Pro (Inno Setup 6)
;
; Empacota os dois builds do PyInstaller:
;   dist\PowerMonitor\         -> interface gráfica + dashboard web
;   dist\PowerMonitorService\  -> serviço do Windows (dashboard sempre no ar)
;
; Build local, no Windows:
;   python package.py
;   python package_service.py
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\PowerMonitor.iss

#define AppName "PowerMonitor Pro"
#define AppVersion "1.0.17"
#define AppPublisher "brodrigos"
#define AppUrl "https://github.com/brodrigos/PowerMonitor"

[Setup]
AppId={{8F4E3C1B-9A2D-4E7F-B6C5-1D2E3F4A5B6C}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
DefaultDirName={autopf}\PowerMonitor
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=PowerMonitorSetup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\PowerMonitor.exe

[Tasks]
Name: "servico"; Description: "Instalar como serviço do Windows (dashboard sempre no ar em http://localhost:9090 e no IP da máquina)"; GroupDescription: "Serviço:"; Flags: unchecked
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"; GroupDescription: "Atalhos:"; Flags: unchecked

[Files]
Source: "..\dist\PowerMonitor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\PowerMonitorService\*"; DestDir: "{app}\service"; Flags: ignoreversion recursesubdirs createallsubdirs

; Os dois executáveis gravam histórico/configuração em `data\` ao lado deles.
; Sem as permissões abaixo, um usuário comum não conseguiria gravar em
; Arquivos de Programas.
[Dirs]
Name: "{app}\data"; Permissions: users-modify

; O serviço roda em {app}\service e, sem isto, gravaria em service\data: a
; configuração/histórico da interface não valeria para ele. O arquivo é lido
; por modules/paths.py (POWERMONITOR_DATA_DIR tem precedência).
[INI]
Filename: "{app}\service\data_dir.txt"; Section: "dados"; Key: "pasta"; String: "{app}\data"; Tasks: servico

[Icons]
Name: "{group}\PowerMonitor"; Filename: "{app}\PowerMonitor.exe"
Name: "{group}\Dashboard web"; Filename: "http://127.0.0.1:9090"
; Atalho de URL (e não `--web`): com o serviço instalado a porta 9090 já está
; ocupada, e um segundo servidor falharia em silêncio no executável --windowed.
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PowerMonitor"; Filename: "{app}\PowerMonitor.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "install"; Flags: runhidden waituntilterminated; Tasks: servico; StatusMsg: "Instalando o serviço do Windows..."
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "start"; Flags: runhidden waituntilterminated; Tasks: servico; StatusMsg: "Iniciando o serviço..."
Filename: "{app}\PowerMonitor.exe"; Description: "Abrir o {#AppName} agora"; Flags: nowait postinstall skipifsilent

[Code]
{ Numa atualização o serviço está rodando e os arquivos vão ser
  sobrescritos: parar antes evita falha de cópia e garante que ele suba de
  novo já com o executável novo. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  if FileExists(ExpandConstant('{app}\service\PowerMonitorService.exe')) then
    Exec(ExpandConstant('{app}\service\PowerMonitorService.exe'), 'stop', '',
         SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

{ O servico pode ser criado e morrer logo depois (porta ocupada, import).
  Sem esta checagem o instalador terminaria dizendo que deu tudo certo. }
function ServiceIsRunning: Boolean;
var
  ResultCode: Integer;
  Attempt: Integer;
begin
  Result := False;
  for Attempt := 1 to 5 do
  begin
    if Exec(ExpandConstant('{app}\service\PowerMonitorService.exe'), 'status', '',
            SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(1000);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('servico') and not ServiceIsRunning then
    MsgBox('O servico foi instalado mas nao esta em execucao: o dashboard nao vai responder.' + #13#10 +
           'Veja ' + ExpandConstant('{app}\data\logs\service.log') + ' e rode' + #13#10 +
           '"PowerMonitorService.exe debug" num prompt como Administrador.',
           mbError, MB_OK);
end;

[UninstallRun]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated; RunOnceId: "pararServico"
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "remove"; Flags: runhidden waituntilterminated; RunOnceId: "removerServico"

; Histórico e configuração em data\ ficam de propósito: desinstalar não deve
; apagar o consumo acumulado do usuário.
