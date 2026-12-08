; Instalador do PowerMonitor Pro (Inno Setup 6)
;
; Empacota o serviço do Windows, que serve o dashboard web. A interface
; gráfica (PowerMonitor.exe) não é instalada: o dashboard é a interface do
; produto. O código-fonte continua no ZIP portátil para quem quiser rodar
; `python main.py` ou `python main.py --web`.
;
; Build local, no Windows:
;   python package_service.py
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\PowerMonitor.iss

#define AppName "PowerMonitor Pro"
#define AppVersion "1.0.20"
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
UninstallDisplayIcon={app}\service\PowerMonitorService.exe

[Tasks]
Name: "desktopicon"; Description: "Criar atalho do dashboard na área de trabalho"; GroupDescription: "Atalhos:"; Flags: unchecked

[Files]
Source: "..\dist\PowerMonitorService\*"; DestDir: "{app}\service"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Atualização de uma instalação antiga: a GUI não faz parte do produto e o
; executável/runtime dela ficariam órfãos na raiz de {app}. `data\` não é
; tocada.
Type: files; Name: "{app}\PowerMonitor.exe"
Type: filesandordirs; Name: "{app}\_internal"

; O serviço grava histórico/configuração em `data\` ao lado de `{app}`.
; Sem as permissões abaixo, um usuário comum não conseguiria gravar em
; Arquivos de Programas.
[Dirs]
Name: "{app}\data"; Permissions: users-modify

; O serviço roda em {app}\service e, sem isto, gravaria em service\data: a
; configuração/histórico do dashboard ficaria em outro lugar. O arquivo é lido
; por modules/paths.py (POWERMONITOR_DATA_DIR tem precedência).
[INI]
Filename: "{app}\service\data_dir.txt"; Section: "dados"; Key: "pasta"; String: "{app}\data"

[Icons]
; Atalho de URL (e não `--web`): o serviço é quem serve o dashboard na 9090.
Name: "{group}\PowerMonitor"; Filename: "http://127.0.0.1:9090"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PowerMonitor"; Filename: "http://127.0.0.1:9090"; Tasks: desktopicon

[Run]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "install"; Flags: runhidden waituntilterminated; StatusMsg: "Instalando o serviço do Windows..."
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "start"; Flags: runhidden waituntilterminated; StatusMsg: "Iniciando o serviço..."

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
var
  ErrorCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    if not ServiceIsRunning then
      MsgBox('O servico foi instalado mas nao esta em execucao: o dashboard nao vai responder.' + #13#10 +
             'Veja ' + ExpandConstant('{app}\data\logs\service.log') + ' e rode' + #13#10 +
             '"PowerMonitorService.exe debug" num prompt como Administrador.',
             mbError, MB_OK)
    else if not WizardSilent then
      { [Run] já instalou/iniciou o serviço; aqui só abrimos o dashboard.
        AsOriginalUser evita abrir o navegador com o token elevado do Setup. }
      ShellExecAsOriginalUser('open', 'http://127.0.0.1:9090', '', '',
                              SW_SHOWNORMAL, ewNoWait, ErrorCode);
  end;
end;

[UninstallRun]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated; RunOnceId: "pararServico"
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "remove"; Flags: runhidden waituntilterminated; RunOnceId: "removerServico"

; Histórico e configuração em data\ ficam de propósito: desinstalar não deve
; apagar o consumo acumulado do usuário.
