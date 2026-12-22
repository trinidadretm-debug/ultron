; =====================================================================
;  Instalador de U.L.T.R.O.N.  —  Inno Setup 7 (la versión llega desde build_installer.py)
;  Compilar con:  python installer\build_installer.py
;  Toda la ventana en modo oscuro (fondo, botones y barra de título) con acentos naranja.
; =====================================================================
#define AppName    "U.L.T.R.O.N."
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppExe     "Ultron.exe"
#ifndef Stage
  #define Stage "..\build\stage"
#endif

[Setup]
AppId={{76A827B7-829F-452A-B8C7-66E3FED9D16D}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Ultron
DefaultDirName={localappdata}\Programs\Ultron
DefaultGroupName=Ultron
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\build
OutputBaseFilename=Ultron-Setup-{#AppVersion}
SetupIconFile=..\assets\utron.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/normal
SolidCompression=no
LZMAUseSeparateProcess=yes
; --- diseño: ventana completamente oscura ---
WizardStyle=modern dark hidebevels includetitlebar
WizardBackColor=#070300
WizardImageFile=welcome.bmp,welcome@2x.bmp
WizardSmallImageFile=small.bmp,small@2x.bmp
WizardImageStretch=no
WizardSizePercent=110
DisableWelcomePage=no
ShowLanguageDialog=no
CloseApplications=force
; --- actualizaciones: si ya existe, se instala encima sin preguntar ---
DirExistsWarning=no
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousSetupType=yes
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription=Instalador de {#AppName}

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Messages]
es.WelcomeLabel1=Bienvenido a {#AppName}
es.WelcomeLabel2=Este asistente instalará {#AppName} {#AppVersion}, su asistente de inteligencia artificial para Windows 11.%n%nIncluye:%n  • La interfaz holográfica nativa%n  • El motor neuronal llama.cpp con CUDA (NVIDIA) y CPU%n  • Voz en español latino y palabra clave «Ultron»%n%nNo requiere permisos de administrador.
es.FinishedHeadingLabel={#AppName} está listo
es.FinishedLabel=La instalación ha terminado.%n%nAl abrir {#AppName}, pulse el engranaje ⚙ de la barra superior para elegir la carpeta de sus modelos .gguf y cargar uno.
es.BeveledLabel={#AppName} · Asistente de IA para Windows 11

[Types]
Name: "completa"; Description: "Instalación completa (recomendada)"
Name: "personalizada"; Description: "Personalizada"; Flags: iscustom

[Components]
Name: "app";  Description: "{#AppName}: interfaz, núcleo, voz y motor neuronal para CPU"; Types: completa personalizada; Flags: fixed
Name: "cuda"; Description: "Motores llama.cpp e ik_llama.cpp (respaldo) para GPU NVIDIA, CUDA 12 incluido"; Types: completa

[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "{#Stage}\app\*";          DestDir: "{app}";                    Components: app;  Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Stage}\motor\cpu\*";    DestDir: "{app}\motor\ik_llama\cpu";  Components: app;  Flags: ignoreversion recursesubdirs
Source: "{#Stage}\motor\LICENCIAS.txt"; DestDir: "{app}\motor\ik_llama"; Components: app;  Flags: ignoreversion
Source: "{#Stage}\motor\llama\*";  DestDir: "{app}\motor\llama\cuda";    Components: cuda; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\motor\cuda\*";   DestDir: "{app}\motor\ik_llama\cuda"; Components: cuda; Flags: ignoreversion recursesubdirs

[Icons]
; nombres sin punto final: Windows no admite carpetas que terminen en «.»
Name: "{group}\Ultron";                Filename: "{app}\{#AppExe}"; Comment: "{#AppName} {#AppVersion}"
Name: "{group}\Ultron (navegador)";    Filename: "{app}\{#AppExe}"; Parameters: "--browser"
Name: "{group}\Desinstalar Ultron";    Filename: "{uninstallexe}"
Name: "{userdesktop}\Ultron";          Filename: "{app}\{#AppExe}"; Comment: "{#AppName} {#AppVersion}"; Tasks: escritorio

[Run]
Filename: "{app}\{#AppExe}"; Description: "Iniciar {#AppName} ahora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM {#AppExe} /F"; Flags: runhidden; RunOnceId: "CerrarUltron"

[InstallDelete]
; al actualizar se reemplaza por completo la aplicación (evita restos de versiones anteriores);
; los ajustes, la memoria y los modelos están en otras carpetas y no se tocan
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\motor\llama"
Type: files; Name: "{app}\Desinstalar.exe"
Type: files; Name: "{userdesktop}\U.L.T.R.O.N..lnk"
Type: filesandordirs; Name: "{userprograms}\U.L.T.R.O.N"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\motor"

[Code]
const
  NARANJA = $1E8AFF;   { #FF8A1E en formato BGR de Delphi }
  AMBAR   = $66B0FF;   { #FFB066 }

function TieneNvidia: Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\nvcuda.dll'));
end;

function VersionAnterior: String;
begin
  Result := '';
  if not RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1',
                             'DisplayVersion', Result) then
    if RegKeyExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\Ultron') then
      Result := '1.0.0 (instalador anterior)';
end;

procedure InitializeWizard;
var
  Anterior: String;
begin
  Anterior := VersionAnterior;
  if Anterior <> '' then
  begin
    WizardForm.WelcomeLabel1.Caption := 'Actualizar {#AppName}';
    WizardForm.WelcomeLabel2.Caption := 'Se actualizará {#AppName} de la versión ' + Anterior + ' a la {#AppVersion}.' + #13#10#13#10 +
      'Sus ajustes, la memoria de Ultron y sus modelos se conservan. Si Ultron está abierto, se cerrará automáticamente.';
  end;
  { acentos naranja sobre el fondo oscuro }
  WizardForm.WelcomeLabel1.Font.Color := NARANJA;
  WizardForm.FinishedHeadingLabel.Font.Color := NARANJA;
  WizardForm.PageNameLabel.Font.Color := NARANJA;
  WizardForm.PageDescriptionLabel.Font.Color := AMBAR;
  { sin GPU NVIDIA, el motor CUDA no se marca por defecto (se puede marcar a mano) }
  if not TieneNvidia then
    WizardSelectComponents('!cuda');
end;

{ Antes de copiar: cerrar Ultron y su motor, y retirar la instalación antigua hecha con NSIS }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM {#AppExe} /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  { su motor se cierra solo con Ultron (Job Object); no se tocan otros llama-server }
  Sleep(800);
  if RegKeyExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\Ultron') then
  begin
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\Ultron');
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Ultron');
    DelTree(ExpandConstant('{userprograms}\{#AppName}'), True, True, True);
  end;
  Result := '';
end;

function InitializeUninstall: Boolean;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM {#AppExe} /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := True;
end;
