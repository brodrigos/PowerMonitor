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
#define AppVersion "1.0.2"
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
Name: "servico"; Description: "Instalar como serviço do Windows (dashboard sempre no ar em http://127.0.0.1:9090)"; GroupDescription: "Serviço:"; Flags: unchecked
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"; GroupDescription: "Atalhos:"; Flags: unchecked

[Files]
Source: "..\dist\PowerMonitor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\PowerMonitorService\*"; DestDir: "{app}\service"; Flags: ignoreversion recursesubdirs createallsubdirs

; Os dois executáveis gravam histórico/configuração em `data\` ao lado deles.
; Sem as permissões abaixo, um usuário comum não conseguiria gravar em
; Arquivos de Programas.
[Dirs]
Name: "{app}\data"; Permissions: users-modify
Name: "{app}\service\data"; Permissions: users-modify

[Icons]
Name: "{group}\PowerMonitor"; Filename: "{app}\PowerMonitor.exe"
Name: "{group}\Dashboard web"; Filename: "{app}\PowerMonitor.exe"; Parameters: "--web"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PowerMonitor"; Filename: "{app}\PowerMonitor.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "install"; Flags: runhidden waituntilterminated; Tasks: servico; StatusMsg: "Instalando o serviço do Windows..."
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "start"; Flags: runhidden waituntilterminated; Tasks: servico; StatusMsg: "Iniciando o serviço..."
Filename: "{app}\PowerMonitor.exe"; Description: "Abrir o {#AppName} agora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated; RunOnceId: "pararServico"
Filename: "{app}\service\PowerMonitorService.exe"; Parameters: "remove"; Flags: runhidden waituntilterminated; RunOnceId: "removerServico"

; Histórico e configuração em data\ ficam de propósito: desinstalar não deve
; apagar o consumo acumulado do usuário.
