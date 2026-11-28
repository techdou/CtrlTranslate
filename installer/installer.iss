; CtrlTranslate Inno Setup 安装器
;
; 构建（在仓库根目录）：
;   iscc /DAppVersion=1.6.0 installer\installer.iss   → dist\installer\CtrlTranslate-Setup-1.6.0.exe
;
; 应用的设置与数据位于 ~/.ctrltrans。
;
; 中文语言文件（ChineseSimplified.isl）不在 Inno 官方捆绑清单里——存在则
; 自动启用，不存在回退英文（CI 与本地行为一致，不因语言文件缺失而挂构建）。

; 版本号由构建方注入（iscc /DAppVersion=x.y.z）；本地直接双击编译时兜底
#ifndef AppVersion
#define AppVersion "0.0.0"
#endif

#define AppName "CtrlTranslate"
#define AppExeName "CtrlTranslate.exe"
#ifndef SourceRoot
#define SourceRoot "..\dist\CtrlTranslate"
#endif
#define AppId "{{7A1C4E92-5B3D-4E8F-9C2A-1D6B8E5F4A73}"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=techdou
AppPublisherURL=https://github.com/techdou/CtrlTranslate
AppUpdatesURL=https://github.com/techdou/CtrlTranslate/releases
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
UninstallDisplayName={#AppName}
CloseApplications=yes
RestartApplications=no
OutputDir=..\dist\installer
OutputBaseFilename={#AppName}-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
SetupIconFile=..\assets\icon.ico
VersionInfoVersion={#AppVersion}.0
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
MinVersion=10.0

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
#if FileExists(CompilerPath + "Languages\ChineseSimplified.isl")
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
Type: files; Name: "{app}\_internal\PySide6\Qt6WebEngine*.dll"
Type: files; Name: "{app}\_internal\PySide6\QtWebEngine*.pyd"
Type: files; Name: "{app}\_internal\PySide6\QtWebEngineProcess.exe"
Type: files; Name: "{app}\_internal\PySide6\resources\qtwebengine*.pak"
Type: files; Name: "{app}\_internal\PySide6\resources\icudtl.dat"
Type: files; Name: "{app}\_internal\PySide6\translations\qtwebengine_locales\*.pak"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
