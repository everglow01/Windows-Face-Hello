"""Run the actual post-install Pascal code in an isolated, unprivileged Inno installer.

Only service/process operations are stubbed. No real service, CP, registry entry,
shortcut or uninstaller is created. Set ISCC to run this on a developer machine.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from scripts import build_release


INSTALLER = Path(__file__).resolve().parents[1] / "installer" / "FaceHello.iss"


def test_console_launchers_ignore_external_python_packages():
    source = INSTALLER.read_text(encoding="utf-8-sig")
    launchers = [line for line in source.splitlines() if 'Filename: "{#PyWExe}"' in line]
    assert len(launchers) == 3
    for launcher in launchers:
        assert 'Parameters: "-E -s -m app.main"' in launcher
        assert 'WorkingDir: "{app}"' in launcher


@pytest.mark.skipif(os.name != "nt", reason="Windows UAC")
def test_console_elevation_preserves_python_flags(monkeypatch):
    import ctypes

    from app import main

    execute = Mock(return_value=42)
    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", execute)
    assert main._relaunch_elevated()
    execute.assert_called_once_with(
        None, "runas", sys.executable, "-E -s -m app.main", str(main.config.INSTALL_ROOT), 1
    )


def test_console_imports_bundled_pillow_despite_pythonpath(tmp_path):
    # Simulate a shared Pillow installation without a compatible native extension.
    pil = tmp_path / "PIL"
    pil.mkdir()
    (pil / "__init__.py").touch()
    source = INSTALLER.read_text(encoding="utf-8-sig")
    flags = re.search(r'Parameters: "([^"]+) -m app\.main"', source).group(1).split()
    subprocess.run(
        [sys.executable, *flags, "-c", "import app.main; from PIL import Image"],
        cwd=INSTALLER.parents[1], env={**os.environ, "PYTHONPATH": str(tmp_path)},
        check=True, timeout=30,
    )


@pytest.mark.parametrize("installed", [False, True])
def test_console_service_command(monkeypatch, installed):
    from app import main

    monkeypatch.setattr(main.config, "IS_INSTALLED", installed)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(subprocess, "run", run)
    main._run_service("start")
    flags = ["-E", "-s"] if installed else []
    assert run.call_args.args[0] == [
        sys.executable, *flags, str(main.config.ROOT / "winservice_main.py"), "start",
    ]


def test_uninstall_scripts_ignore_external_python_packages():
    source = INSTALLER.read_text(encoding="utf-8-sig")
    commands = re.findall(r'Filename: "{#PyExe}"; Parameters: "([^"]+)"', source)
    assert commands == [
        "-E -s winservice_main.py stop",
        "-E -s winservice_main.py remove",
        "-E -s install_maintenance.py uninstall",
        "-E -s uninstall_cleanup.py",
    ]


@pytest.fixture(scope="module")
def compiler():
    compiler = os.environ.get("ISCC") or shutil.which("ISCC.exe")
    if not compiler:
        compiler = str(Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
                       / "Inno Setup 6/ISCC.exe")
    if not Path(compiler).is_file():
        pytest.skip("Inno Setup compiler not installed; set ISCC to run installer regression")
    return compiler


def test_production_installer_compiles(tmp_path, compiler):
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "sample.txt").write_text("sample")
    build_release.build_path_check(tmp_path / "FaceHelloPathCheck.exe")
    subprocess.run([compiler, "/Q", f"/DBuildDir={payload}", f"/O{tmp_path}", str(INSTALLER)],
                   check=True, timeout=90)


@pytest.mark.skipif(os.name != "nt", reason="Windows install path permissions")
def test_install_path_preflight(tmp_path):
    checker = tmp_path / "FaceHelloPathCheck.exe"
    build_release.build_path_check(checker)
    target = tmp_path / "existing"
    target.mkdir()
    note = target / "note.txt"
    note.write_text("keep")
    report = tmp_path / "detail"
    run = subprocess.run([checker, target, "new", tmp_path / "backup", report], timeout=30)
    assert run.returncode != 0 and report.read_text(encoding="utf-16")
    assert note.read_text() == "keep" and not (tmp_path / "backup").exists()

    # Exercise actual default Windows ancestors read-only and isolate the ACL policy
    # from the current user's privileges using synthetic security descriptors.
    probe = tmp_path / "AclTests.cs"
    probe.write_text(r"""
using System;
using System.IO;
using System.Security.AccessControl;
class AclTests {
    static void Check(string sddl, bool ancestor, bool commonData, bool expected) {
        if (CheckInstallPath.SafeAcl(new RawSecurityDescriptor(sddl), ancestor, commonData) != expected)
            throw new Exception(sddl);
    }
    static void Main() {
        Check("O:BAD:P(A;OICI;FA;;;BA)(A;OICI;GRGX;;;BU)", false, false, true);
        Check("O:BUD:P(A;;GR;;;BU)", false, false, false);
        Check("O:BAD:P(A;;GW;;;AU)", false, false, false);
        Check("O:BAD:P(A;OICIIO;GW;;;BU)", false, false, false);
        Check("O:BAD:P(A;;0x00000004;;;AU)", true, false, true);
        Check("O:BAD:P(A;;0x00000040;;;AU)", true, true, false);
        Check("O:BAD:P(A;;WD;;;AU)", true, true, false);
        foreach (var folder in new[] { Environment.SpecialFolder.ProgramFiles,
                                       Environment.SpecialFolder.CommonApplicationData }) {
            var dir = new DirectoryInfo(Environment.GetFolderPath(folder));
            bool commonData = folder == Environment.SpecialFolder.CommonApplicationData;
            while (dir != null) {
                var sd = dir.GetAccessControl(AccessControlSections.Owner | AccessControlSections.Access);
                if (!CheckInstallPath.SafeAcl(new RawSecurityDescriptor(sd.GetSecurityDescriptorBinaryForm(), 0),
                                              true, commonData)) throw new Exception(dir.FullName);
                dir = dir.Parent;
                commonData = false;
            }
        }
    }
}""", encoding="ascii")
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe = tmp_path / "AclTests.exe"
    subprocess.run([csc, "/nologo", "/main:AclTests", f"/out:{exe}",
                    INSTALLER.parent / "CheckInstallPath.cs", probe], check=True, timeout=30)
    subprocess.run([exe], check=True, timeout=30)


def test_uninstall_preserves_untracked_files_after_upgrade(tmp_path, compiler):
    source = INSTALLER.read_text(encoding="utf-8")
    rules = source.split("\n[UninstallDelete]\n", 1)[1].split("\n[Code]\n", 1)[0]
    rules = "[UninstallDelete]\n" + rules
    rules = rules.replace("{commonappdata}", "{app}\\test-data")
    mode = re.search(r"^UninstallLogMode=.*$", source, re.MULTILINE).group()
    target = tmp_path / "app"
    script = tmp_path / "probe.iss"
    (tmp_path / "payload.txt").write_text("payload")
    for version in (1, 2):
        script.write_text(f"""[Setup]
AppName=FaceHello uninstall test
AppVersion={version}
DefaultDirName={{tmp}}\\FaceHello-uninstall-test
PrivilegesRequired=lowest
CreateUninstallRegKey=no
DisableProgramGroupPage=yes
OutputBaseFilename=probe
{mode if version == 2 else ""}
[Files]
Source: "payload.txt"; DestDir: "{{app}}"
""" + (rules if version == 2 else '[UninstallDelete]\nType: files; Name: "{app}\\legacy-note"'),
                          encoding="utf-8-sig")
        subprocess.run([compiler, "/Q", f"/O{tmp_path}", str(script)], check=True, timeout=60)
        subprocess.run([str(tmp_path / "probe.exe"), "/VERYSILENT", "/NORESTART", f"/DIR={target}"],
                       check=True, timeout=30)
    for name in (".installed", "legacy-note", "personal.txt"):
        (target / name).write_text(name)
    subprocess.run([str(target / "unins000.exe"), "/VERYSILENT", "/NORESTART"],
                   check=True, timeout=30)
    assert not (target / "payload.txt").exists()
    assert not (target / ".installed").exists()
    assert (target / "legacy-note").is_file() and (target / "personal.txt").is_file()


@pytest.fixture(scope="module")
def installer_probe(tmp_path_factory, compiler):
    work = tmp_path_factory.mktemp("inno")
    source = INSTALLER.read_text(encoding="utf-8")
    declarations = source[source.index("var\n  ServiceExisted:"):
                          source.index("function BackupExistingInstall()")]
    backup = source[source.index("function BackupExistingInstall()"):source.index("function RestoreExistingInstall()")]
    backup = backup.replace("{commonappdata}", "{app}\\..\\runtime")
    code = source[source.index("function RunPostInstall():"):]
    # Preserve the real state/rollback/exit/UI logic, replacing OS process calls only.
    code = re.sub(r"\bExec\(", "FakeExec(", code)
    run_entry = re.search(r"^Filename:.*postinstall.*$", source, re.MULTILINE).group()
    check = re.search(r"; Check: [^;\r\n]+", run_entry)
    languages = source[source.index("[Languages]"):source.index("[Tasks]")]
    shutil.copyfile(INSTALLER.parent / "ChineseSimplified.isl", work / "ChineseSimplified.isl")
    script = work / "probe.iss"
    script.write_text(
        r'''#define PyExe "{app}\python.exe"
[Setup]
AppName=FaceHello installer regression
AppVersion=1
DefaultDirName={tmp}\FaceHello-test
PrivilegesRequired=lowest
Uninstallable=no
CreateUninstallRegKey=no
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputBaseFilename=probe
[Run]
Filename: "{cmd}"; Parameters: "/c echo launched>""{app}\launched.txt"""; Flags: postinstall runhidden'''
        + (check.group() if check else "") + "\n" + languages + "\n[Code]\n"
        + declarations + backup + r'''
var Scenario: String;
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Scenario := ExpandConstant('{param:case|success}');
  ForceDirectories(ExpandConstant('{app}'));
  if Scenario = 'backup-retry' then begin
    SaveStringToFile(ExpandConstant('{app}\sample'), 'old', False);
    if not BackupExistingInstall() then RaiseException('first backup failed');
    SaveStringToFile(ExpandConstant('{app}\sample'), 'new', False);
    if not BackupExistingInstall() then RaiseException('second backup failed');
  end;
  ServiceExisted := (Scenario = 'success') or (Pos('rollback-', Scenario) = 1);
  if ServiceExisted then begin
    BackupDir := ExpandConstant('{app}\backup');
    ForceDirectories(BackupDir);
    SaveStringToFile(BackupDir + '\sentinel', 'old version', False);
  end;
  if Scenario = 'marker-failed' then
    ForceDirectories(ExpandConstant('{app}\.installed'));
  Result := '';
end;
procedure PrepareAcceptanceBaseline();
begin
  BaselinePath := ExpandConstant('{app}\baseline.json');
end;
function ShouldStartService(): Boolean;
begin Result := False; end;
function ServiceInstallCommand(Param: String): String;
begin Result := 'install'; end;
function StopServiceAndWait(): Boolean;
begin Result := True; end;
function RestoreExistingInstall(): Boolean;
begin Result := (Scenario = 'rollback-ok') or (Scenario = 'rollback-cp-failed'); end;
function RestorePreviousCP(): Boolean;
begin Result := Scenario <> 'rollback-cp-failed'; end;
function WaitForServiceRunning(): Boolean;
begin Result := True; end;
function FakeExec(Filename, Params, WorkingDir: String; ShowCmd: Integer;
  Wait: TExecWait; var ResultCode: Integer): Boolean;
begin
  if Pos('-E -s install_maintenance.py configure ', Params) <> 1 then
    RaiseException('unexpected Python command: ' + Params);
  if Scenario = 'exception' then RaiseException('injected process exception');
  ResultCode := 1;
  if (Scenario = 'success') or (Scenario = 'backup-retry') then ResultCode := 0;
  Result := Scenario <> 'exec-failed';
end;
procedure DeinitializeSetup();
begin
  SaveStringToFile(ExpandConstant('{app}\finished.txt'),
    WizardForm.FinishedHeadingLabel.Caption, False);
end;
''' + code, encoding="utf-8-sig")
    result = subprocess.run([compiler, "/Q", f"/O{work}", str(script)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return work / "probe.exe"


@pytest.mark.parametrize("scenario,exit_code,keep_backup", [
    ("success", 0, False),
    ("backup-retry", 0, False),
    ("configure-failed", 1001, False),
    ("exec-failed", 1001, False),
    ("exception", 1001, False),
    ("marker-failed", 1001, False),
    ("rollback-ok", 1001, False),
    ("rollback-failed", 1001, True),
    ("rollback-cp-failed", 1001, True),
])
def test_postinstall_outcome(installer_probe, tmp_path, scenario, exit_code, keep_backup):
    target = tmp_path / "app"
    log = tmp_path / "setup.log"
    result = subprocess.run([
        str(installer_probe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/LANG=english", f"/DIR={target}", f"/LOG={log}", f"/case={scenario}",
    ], timeout=30)
    assert result.returncode == exit_code, log.read_text(encoding="utf-8-sig", errors="replace")
    assert (target / "backup/sentinel").exists() == keep_backup
    assert (target / "launched.txt").exists() == (exit_code == 0)
    if scenario == "backup-retry":
        backups = tmp_path / "runtime" / "FaceHello" / "upgrade-backups"
        assert (backups / "attempt-1" / "sample").read_text() == "old"
        assert not (backups / "attempt-2").exists()
    if exit_code:
        assert (target / "finished.txt").read_text() == "Installation incomplete"
