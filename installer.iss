; תוכנת ההתקנה (Inno Setup 6). נבנית אוטומטית ב-GitHub Actions.
#ifndef AppVersion
  #define AppVersion "2.0"
#endif

[Setup]
AppId={{388ABC0D-1F59-4E16-91A6-AF87DD57E08E}
AppName=מציג PDF מתקדם
AppVersion={#AppVersion}
AppPublisher=יאיר דניאל
DefaultDirName={autopf}\AdvancedPDF
DefaultGroupName=מציג PDF מתקדם
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=dist
OutputBaseFilename=Setup_AdvancedPDF
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\AdvancedPDF.exe

[Languages]
Name: "hebrew"; MessagesFile: "compiler:Languages\Hebrew.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\AdvancedPDF\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\מציג PDF מתקדם"; Filename: "{app}\AdvancedPDF.exe"
Name: "{autodesktop}\מציג PDF מתקדם"; Filename: "{app}\AdvancedPDF.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AdvancedPDF.exe"; Description: "{cm:LaunchProgram,מציג PDF מתקדם}"; Flags: nowait postinstall skipifsilent
