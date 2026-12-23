; Inno Setup script to build DeskPilot-Setup.exe (adds deskpilot to PATH + Start Menu shortcut)
; Compile with Inno Setup Compiler (ISCC): iscc packaging\windows\installer.iss

#define MyAppName "DeskPilot"
#define MyAppVersion "0.2.0"
#define MyAppPublisher "DeskPilot"
#define MyAppExeName "deskpilot.exe"

[Setup]
AppId={{8F3B4D2E-1C7A-4F90-B6A1-4499DE5F9001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=DeskPilot-Setup
Compression=lzma2
SolidCompression=yes
ChangesEnvironment=yes

[Files]
Source: "..\..\dist\DeskPilot\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\DeskPilot"; Filename: "{app}\deskpilot-gui.exe"; Parameters: "ui"
Name: "{group}\DeskPilot (Console)"; Filename: "{app}\{#MyAppExeName}"; Parameters: "run"
Name: "{group}\DeskPilot Setup"; Filename: "{app}\{#MyAppExeName}"; Parameters: "setup"
Name: "{group}\DeskPilot Doctor"; Filename: "{app}\{#MyAppExeName}"; Parameters: "doctor"

[Registry]
; Add {app} to the user's PATH so `deskpilot run` works from any CMD/PowerShell window.
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Check: NeedsAddPath('{app}')

[Code]
function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Param + ';', ';' + OrigPath + ';') = 0;
end;
