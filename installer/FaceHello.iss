; FaceHello 安装器(Inno Setup 6.3+)
; ------------------------------------------------------------------------
; 把 build_release.py 产出的便携包打成单文件 setup.exe:
;   1) uv run python scripts/build_release.py      生成便携包(默认 %LOCALAPPDATA%\FaceHello-build\FaceHello)
;   2) iscc installer\FaceHello.iss                编译出 installer\Output\FaceHello-Setup-x.y.z.exe
; 便携包路径可用 /DBuildDir=D:\path\FaceHello 覆盖。
;
; 装的内容:便携 CPython + 分发依赖 + face_hello/app 源码 + 模型 + CP DLL,装到
;   C:\Program Files\FaceHello。安装结束自动:注册并启动 LocalSystem 服务、注册
;   锁屏 Credential Provider、建 ProgramData 数据/头像目录。无需用户碰 uv / 命令行。
; 卸载:停服务 → 删服务 → 注销 CP → 清 LSA 登录密码 + 人脸库 → 删全部文件(完全干净)。
;
; 安全红线:本安装器会注册 Credential Provider。真机首次安装务必先打系统还原点 /
;   快照、保留一个备用管理员账户;绝不替换系统密码 / PIN 提供程序(CP 只新增磁贴)。
; ------------------------------------------------------------------------

#ifndef BuildDir
  #define BuildDir GetEnv("LOCALAPPDATA") + "\FaceHello-build\FaceHello"
#endif

#define MyAppName "FaceHello"
; 版本号可被编译命令 /DMyAppVersion=... 覆盖(release.yml 用 git tag 注入)
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppPublisher "FaceHello"
#define PyExe "{app}\python\python.exe"
#define PyWExe "{app}\python\pythonw.exe"

[Setup]
; AppId 唯一标识本程序(升级 / 卸载靠它),一经发布不要改
AppId={{A4E1F0D2-7C3B-4E5A-9F18-2B6C0D5E3A77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\FaceHello
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UninstallDisplayName={#MyAppName}
; Older uninstall logs contain a recursive delete of {app}. This is a full-payload installer.
UninstallLogMode=overwrite
; 自定义图标(app\assets\facehello.ico 随 app\ 打包);缺文件时 Windows 回退默认图标
UninstallDisplayIcon={app}\app\assets\facehello.ico
OutputDir=Output
OutputBaseFilename=FaceHello-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 仅 64 位;CP DLL 与便携 python 都是 x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 注册服务 / CP / 写 Program Files 都需要管理员
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
RestartIfNeededByRun=no

; 代码签名(可选):加 /DSign 编译并用 /Sfacehello=... 提供签名命令,即对 setup.exe
; 与卸载器签名。不传 /DSign 时是无签名构建(CI 默认),行为完全不变。命令见 SIGNING.md:
;   iscc /DSign "/Sfacehello=signtool sign /fd sha256 /f <pfx> /p <pwd> /tr <ts> /td sha256 $f" ...
#ifdef Sign
SignTool=facehello
SignedUninstaller=yes
#endif

[Languages]
; 简体中文为默认;ChineseSimplified.isl 随仓库附带(Inno 不自带中文),路径相对 .iss 所在目录
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.InstallFailedHeading=安装未完成
chinesesimplified.InstallFailedBody=FaceHello 配置或验收失败。请查看错误信息和安装日志，保留恢复备份及验收基线。
english.InstallFailedHeading=Installation incomplete
english.InstallFailedBody=FaceHello configuration or acceptance failed. Review the error and setup log; keep any recovery backup and acceptance baseline.
chinesesimplified.UnsafeInstallDir=无法确认安装位置安全。请使用默认位置或受保护的专用目录；升级请使用原安装目录。
english.UnsafeInstallDir=Choose the default location or a protected application folder. For an upgrade, use the original installation folder.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Dirs]
; 数据 + 锁屏头像目录(SYSTEM 服务与提权 GUI 共享;CP 硬编码读 ProgramData\FaceHello)
Name: "{commonappdata}\FaceHello"; Permissions: admins-full system-full
Name: "{commonappdata}\FaceHello\data"; Permissions: admins-full system-full

[Files]
; Extract only to Setup's private directory. The destination is not trusted yet.
Source: "{#BuildDir}\..\FaceHelloPathCheck.exe"; Flags: dontcopy
; 便携包整目录原样拷入安装根(含 python\、models\、face_hello\、app\、版本化 CP DLL)
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\FaceHello 管理台"; Filename: "{#PyWExe}"; Parameters: "-E -s -m app.main"; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\facehello.ico"
Name: "{group}\卸载 FaceHello"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FaceHello 管理台"; Filename: "{#PyWExe}"; Parameters: "-E -s -m app.main"; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\facehello.ico"; Tasks: desktopicon

[Run]
; configure 统一检查 ACL、服务、版本化 CP 与命名管道 readiness；非零退出码由 [Code] 阻止完成安装。
; 收尾页可选:立即打开管理台(管理台会按需请求 UAC 提权)
Filename: "{#PyWExe}"; Parameters: "-E -s -m app.main"; WorkingDir: "{app}"; Description: "立即打开 FaceHello 管理台"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: CanLaunchConsole

[UninstallRun]
; 删文件前(此时 {app}\python 与脚本都还在):停服务 → 删服务 → 注销 CP → 清敏感数据。
; 每条独立 RunOnceId;失败不阻断卸载。
Filename: "{#PyExe}"; Parameters: "-E -s winservice_main.py stop"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; RunOnceId: "StopSvc"
Filename: "{#PyExe}"; Parameters: "-E -s winservice_main.py remove"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveSvc"
Filename: "{#PyExe}"; Parameters: "-E -s install_maintenance.py uninstall"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; RunOnceId: "UnregCP"
; 完全干净:清 LSA 登录密码 + 删人脸库(此刻 .installed 还在,清理脚本走安装态路径)
Filename: "{#PyExe}"; Parameters: "-E -s uninstall_cleanup.py"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; RunOnceId: "WipeSecrets"

[UninstallDelete]
; Inno removes the payload it installed. Only remove known runtime files in addition.
Type: files; Name: "{app}\.installed"
Type: files; Name: "{commonappdata}\FaceHello\data\faces.dat"
Type: files; Name: "{commonappdata}\FaceHello\data\faces.dat.lock"
Type: files; Name: "{commonappdata}\FaceHello\data\service.log"
Type: files; Name: "{commonappdata}\FaceHello\data\service.log.1"
Type: files; Name: "{commonappdata}\FaceHello\data\service.log.2"
Type: files; Name: "{commonappdata}\FaceHello\data\service.log.3"
Type: files; Name: "{commonappdata}\FaceHello\lang.txt"
Type: files; Name: "{commonappdata}\FaceHello\hotkey.txt"
Type: files; Name: "{commonappdata}\FaceHello\unlock_start_mode.txt"
Type: files; Name: "{commonappdata}\FaceHello\auth_scope.txt"
Type: dirifempty; Name: "{commonappdata}\FaceHello\data"
Type: dirifempty; Name: "{commonappdata}\FaceHello"
Type: dirifempty; Name: "{app}"

[Code]
function OpenProcess(dwDesiredAccess: Cardinal; bInheritHandle: Boolean;
  dwProcessId: Cardinal): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function OpenSCManager(lpMachineName: String; lpDatabaseName: String;
  dwDesiredAccess: Cardinal): THandle;
  external 'OpenSCManagerW@advapi32.dll stdcall';
function OpenService(hSCManager: THandle; lpServiceName: String;
  dwDesiredAccess: Cardinal): THandle;
  external 'OpenServiceW@advapi32.dll stdcall';

type
  TServiceStatus = record
    dwServiceType: Cardinal;
    dwCurrentState: Cardinal;
    dwControlsAccepted: Cardinal;
    dwWin32ExitCode: Cardinal;
    dwServiceSpecificExitCode: Cardinal;
    dwCheckPoint: Cardinal;
    dwWaitHint: Cardinal;
  end;

function QueryServiceStatus(hService: THandle; var lpServiceStatus: TServiceStatus): Boolean;
  external 'QueryServiceStatus@advapi32.dll stdcall';

var
  ServiceExisted: Boolean;
  ServiceWasRunning: Boolean;
  ParentPID: Cardinal;
  BackupDir: String;
  BaselinePath: String;
  PostInstallSucceeded: Boolean;
  PreviousCP: String;

function BackupExistingInstall(): Boolean;
var
  ResultCode, Attempt: Integer;
  Root, Candidate: String;
begin
  Result := False;
  BackupDir := '';
  if not DirExists(ExpandConstant('{app}')) then
    exit;
  Root := ExpandConstant('{commonappdata}\FaceHello\upgrade-backups');
  if not ForceDirectories(Root) then exit;
  Attempt := 0;
  repeat
    Attempt := Attempt + 1;
    Candidate := Root + '\attempt-' + IntToStr(Attempt);
  until not (DirExists(Candidate) or FileExists(Candidate) or FileExists(Candidate + '-baseline.json'));
  if not CreateDir(Candidate) then exit;
  BackupDir := Candidate;
  Log('FaceHello upgrade backup: ' + BackupDir);
  Result := Exec(ExpandConstant('{sys}\robocopy.exe'), '"' + ExpandConstant('{app}') +
    '" "' + BackupDir + '" /E /XJ /R:1 /W:1 /NFL /NDL /NJH /NJS /NP', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode) and (ResultCode <= 7);
end;

function RestoreExistingInstall(): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if (BackupDir = '') or (not DirExists(BackupDir)) then
    exit;
  Result := Exec(ExpandConstant('{sys}\robocopy.exe'), '"' + BackupDir + '" "' +
    ExpandConstant('{app}') + '" /MIR /XJ /R:1 /W:1 /NFL /NDL /NJH /NJS /NP', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode) and (ResultCode <= 7);
end;

function InitializeSetup(): Boolean;
var
  I: Integer;
  Param: String;
begin
  ParentPID := 0;
  for I := 1 to ParamCount do begin
    Param := ParamStr(I);
    if Pos('/FaceHelloParentPID=', Param) = 1 then
      ParentPID := StrToIntDef(Copy(Param, Length('/FaceHelloParentPID=') + 1, MaxInt), 0);
  end;
  Result := True;
end;

function ProcessExists(PID: Cardinal): Boolean;
var
  Handle: THandle;
begin
  if PID = 0 then begin
    Result := False;
    exit;
  end;
  Handle := OpenProcess($00100000, False, PID); { SYNCHRONIZE }
  if Handle = 0 then
    Result := False
  else begin
    Result := WaitForSingleObject(Handle, 0) = $00000102; { WAIT_TIMEOUT }
    CloseHandle(Handle);
  end;
end;

function WaitForParent(): Boolean;
var
  I: Integer;
begin
  Result := True;
  if ParentPID = 0 then
    exit;
  for I := 1 to 240 do begin
    if not ProcessExists(ParentPID) then
      exit;
    Sleep(500);
  end;
  Result := False;
end;

function ServiceExists(): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\sc.exe'), 'query FaceHello', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function ServiceState(): Cardinal;
var
  Manager: THandle;
  Service: THandle;
  Status: TServiceStatus;
begin
  Result := 0;
  Manager := OpenSCManager('', '', $0001); { SC_MANAGER_CONNECT }
  if Manager = 0 then
    exit;
  Service := OpenService(Manager, 'FaceHello', $0004); { SERVICE_QUERY_STATUS }
  if Service <> 0 then begin
    if QueryServiceStatus(Service, Status) then
      Result := Status.dwCurrentState;
    CloseHandle(Service);
  end;
  CloseHandle(Manager);
end;

function ServiceRunning(): Boolean;
begin
  Result := ServiceState() = 4; { SERVICE_RUNNING }
end;

function ServiceStopped(): Boolean;
begin
  Result := ServiceState() = 1; { SERVICE_STOPPED }
end;

function WaitForServiceRunning(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to 120 do begin
    if ServiceStopped() then
      exit;
    if ServiceRunning() and (I >= 30) then begin
      Result := True; { old service survived normal model warm-up window }
      exit;
    end;
    Sleep(1000);
  end;
end;

function StopServiceAndWait(): Boolean;
var
  ResultCode: Integer;
  I: Integer;
begin
  Result := True;
  if not ServiceExists() then
    exit;
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop FaceHello', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode);
  for I := 1 to 120 do begin
    if ServiceStopped() or (not ServiceExists()) then
      exit;
    Sleep(1000);
  end;
  Result := False;
end;

procedure PrepareAcceptanceBaseline();
begin
  if BackupDir <> '' then
    BaselinePath := BackupDir + '-baseline.json'
  else
    BaselinePath := ExpandConstant('{commonappdata}\FaceHello\doctor-baseline.json');
end;

const
  CPClass = 'SOFTWARE\Classes\CLSID\{E071A7CE-5D7F-4063-9A10-AE39AEC64EE8}\InprocServer32';
  CPTile = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\{E071A7CE-5D7F-4063-9A10-AE39AEC64EE8}';

function CapturePreviousCP(): Boolean;
var
  Name: String;
begin
  PreviousCP := '';
  if not RegKeyExists(HKLM64, CPClass) then begin
    Result := not RegKeyExists(HKLM64, CPTile);
    exit;
  end;
  Result := RegQueryStringValue(HKLM64, CPClass, '', PreviousCP);
  if not Result then exit;
  Name := Lowercase(ExtractFileName(PreviousCP));
  Result := RegKeyExists(HKLM64, CPTile) and FileExists(PreviousCP) and
    (CompareText(ExtractFileDir(PreviousCP), ExpandConstant('{app}')) = 0) and
    ((Name = 'facehellocp.dll') or ((Pos('facehellocp-', Name) = 1) and (ExtractFileExt(Name) = '.dll')));
end;

function RestorePreviousCP(): Boolean;
var
  Current: String;
  ResultCode: Integer;
begin
  if PreviousCP = '' then begin
    Result := not RegKeyExists(HKLM64, CPClass) and not RegKeyExists(HKLM64, CPTile);
    exit;
  end;
  Result := FileExists(PreviousCP) and
    Exec(ExpandConstant('{sys}\regsvr32.exe'), '/s "' + PreviousCP + '"', '', SW_HIDE,
         ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) and
    RegQueryStringValue(HKLM64, CPClass, '', Current) and (CompareText(Current, PreviousCP) = 0) and
    RegKeyExists(HKLM64, CPTile);
end;

function CheckInstallLocation(): String;
var
  PreviousDir, Mode, Checker, Report: String;
  Lines: TArrayOfString;
  ResultCode: Integer;
begin
  Result := CustomMessage('UnsafeInstallDir');
  Mode := 'new';
  if RegQueryStringValue(HKLM64,
    'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{A4E1F0D2-7C3B-4E5A-9F18-2B6C0D5E3A77}_is1',
    'Inno Setup: App Path', PreviousDir) then begin
    if CompareText(PreviousDir, ExpandConstant('{app}')) <> 0 then exit;
    Mode := 'upgrade';
  end else if ServiceExisted then exit;
  Checker := ExpandConstant('{tmp}\FaceHelloPathCheck.exe');
  Report := ExpandConstant('{tmp}\path-check.txt');
  if not FileExists(Checker) then ExtractTemporaryFile('FaceHelloPathCheck.exe');
  DeleteFile(Report);
  if Exec(Checker, '"' + ExpandConstant('{app}') + '" ' + Mode + ' "' +
    ExpandConstant('{commonappdata}\FaceHello\upgrade-backups') + '" "' + Report + '"',
    ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) then
    Result := ''
  else if LoadStringsFromFile(Report, Lines) then begin
    if GetArrayLength(Lines) > 0 then Result := Result + #13#10 + Lines[0];
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  if not WaitForParent() then begin
    Result := 'FaceHello 管理台仍在运行。请关闭后重试。';
    exit;
  end;
  ServiceExisted := ServiceExists();
  Result := CheckInstallLocation();
  if Result <> '' then begin
    Log(Result);
    exit;
  end;
  ServiceWasRunning := ServiceExisted and ServiceRunning();
  if ServiceExisted and not CapturePreviousCP() then
    Result := '无法确认原刷脸磁贴及其安装目录，安装尚未修改文件。'
  else if ServiceExisted and not StopServiceAndWait() then
    Result := '无法停止 FaceHello 服务。安装尚未修改文件，请稍后重试。'
  else if ServiceExisted and not BackupExistingInstall() then begin
    if ServiceWasRunning then
      Exec(ExpandConstant('{sys}\sc.exe'), 'start FaceHello', '', SW_HIDE,
        ewWaitUntilTerminated, ResultCode);
    Result := '无法备份当前 FaceHello，安装尚未修改文件。请检查磁盘空间后重试。';
  end
  else
    Result := '';
end;

function ServiceInstallCommand(Param: String): String;
begin
  if ServiceExisted then
    Result := 'update'
  else
    Result := 'install';
end;

function ShouldStartService(): Boolean;
begin
  Result := (not ServiceExisted) or ServiceWasRunning;
end;

function RunPostInstall(): Boolean;
var
  ResultCode: Integer;
  StartValue: String;
begin
  PostInstallSucceeded := False;
  Result := SaveStringToFile(ExpandConstant('{app}\.installed'), '', False);
  if not Result then
    exit;
  PrepareAcceptanceBaseline();
  if ShouldStartService() then
    StartValue := 'yes'
  else
    StartValue := 'no';
  Result := Exec(ExpandConstant('{#PyExe}'),
    '-E -s install_maintenance.py configure --service-command ' + ServiceInstallCommand('') +
    ' --start ' + StartValue + ' --acceptance-baseline "' + BaselinePath + '"',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) and
    (ResultCode = 0);
  PostInstallSucceeded := Result;
end;

function GetCustomSetupExitCode(): Integer;
begin
  { ssPostInstall 的异常只会显示提示;必须显式把配置/验收失败传给调用方。 }
  if PostInstallSucceeded then
    Result := 0
  else
    Result := 1001;
end;

function CanLaunchConsole(): Boolean;
begin
  Result := PostInstallSucceeded;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and (not PostInstallSucceeded) then begin
    WizardForm.FinishedHeadingLabel.Caption := CustomMessage('InstallFailedHeading');
    WizardForm.FinishedLabel.Caption := CustomMessage('InstallFailedBody');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Restored: Boolean;
  RecoveryReady: Boolean;
begin
  if (CurStep = ssPostInstall) and (not RunPostInstall()) then begin
    Restored := False;
    RecoveryReady := False;
    if ServiceExisted then begin
      if StopServiceAndWait() then begin
        Restored := RestoreExistingInstall();
        if Restored then begin
          RecoveryReady := RestorePreviousCP();
          if ServiceWasRunning then begin
            if not (Exec(ExpandConstant('{sys}\sc.exe'), 'start FaceHello', '', SW_HIDE,
              ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) and WaitForServiceRunning()) then
              RecoveryReady := False;
          end;
        end;
      end;
    end;
    if Restored and RecoveryReady then begin
      DelTree(BackupDir, True, True, True);
      RaiseException('FaceHello 自动验收或安装配置失败，已恢复并验证上一版本；验收基线保留在 ' + BaselinePath + '；人脸数据和系统密码/PIN 未被删除。');
    end
    else if ServiceExisted then
      RaiseException('FaceHello 自动验收或安装配置失败，未能确认上一版本已恢复。恢复备份保留在 ' + BackupDir + '，验收基线保留在 ' + BaselinePath + '；人脸数据和系统密码/PIN 未被删除。')
    else
      RaiseException('FaceHello 自动验收或安装配置失败。安装未完成；验收基线保留在 ' + BaselinePath + '；人脸数据和系统密码/PIN 未被删除。');
  end;
  if (CurStep = ssDone) and PostInstallSucceeded and (BackupDir <> '') then
    DelTree(BackupDir, True, True, True);
end;
