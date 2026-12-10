; ============================================================================
;  Art Agent - instalador (Inno Setup 6)
;  Compile este arquivo no Inno Setup depois de rodar install.cmd
;  (o install.cmd gera dist\ArtAgent.exe).
; ============================================================================

#define MyAppName "Art Agent"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Art Agent"
#define MyAppExeName "ArtAgent.exe"

[Setup]
AppId={{8D4C2E51-9A17-4F6B-B2C3-71A5E9D04F27}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Instalação por usuário: não exige administrador e a pasta do programa é
; gravável, então o Art consegue criar data\ ao lado do executável.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=dist
OutputBaseFilename=ArtAgent-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=data\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"; Flags: unchecked
Name: "startupicon"; Description: "Iniciar o Art Agent junto com o Windows"; GroupDescription: "Inicialização:"; Flags: unchecked

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Desinstalar {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startupicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Executar o {#MyAppName} agora"; Flags: nowait postinstall skipifsilent
