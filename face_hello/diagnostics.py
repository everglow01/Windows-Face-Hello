from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import config, cred_vault, probes
from .camera import CameraSourceError, describe_source, mask_url
from .i18n import t
from .store import FaceStore
from .version import display_version

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"
STATUS_INFO = "info"

_CP_CLSID = "{E071A7CE-5D7F-4063-9A10-AE39AEC64EE8}"
_LOG_TAIL_LINES = 200
_LOG_NAMES = ("service.log", "service.log.1", "service.log.2", "service.log.3")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|access_token|api[_-]?key|token)\b(\s*[:=]\s*)([^\s,;]+)"
)
# 文本里出现的任意 URL(含格式错误的),导出前遮蔽 userinfo / 查询参数值 / fragment
_URL_IN_TEXT = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://\S+")
# The service records the current SAM name, including renamed or since-unlinked accounts.
_AUTH_LOG_USER = re.compile(r"\buser=([^\r\n]+?) similarity=")


@dataclass
class ServiceLogSnapshot:
    path: Path
    modified_at: datetime
    warnings: int
    errors: int
    tail: str


@dataclass
class DiagnosticItem:
    name: str
    status: str
    detail: str
    advice: str = ""


@dataclass
class DiagnosticReport:
    started_at: datetime
    mode: str
    user: str
    is_admin: bool
    items: list[DiagnosticItem] = field(default_factory=list)
    service_log: ServiceLogSnapshot | None = None

    @property
    def overall_status(self) -> str:
        statuses = {item.status for item in self.items}
        if STATUS_FAIL in statuses:
            return STATUS_FAIL
        return STATUS_OK

    def to_text(self, lang: str = "zh") -> str:
        lines = [
            "FaceHello Diagnostics",
            f"Time: {self.started_at.isoformat(timespec='seconds')}",
            f"Mode: {self.mode}",
            f"Current user: {self.user}",
            f"Administrator: {_yes_no(self.is_admin, lang)}",
            f"Overall: {status_label(self.overall_status, lang)}",
            "",
            "Items:",
        ]
        for item in self.items:
            lines.append(f"- [{status_label(item.status, lang)}] {item.name}: {item.detail}")
            if item.advice:
                lines.append(f"  Advice: {item.advice}")
        return "\n".join(lines)


def status_label(status: str, lang: str = "zh") -> str:
    key = {
        STATUS_OK: "diag_status_ok",
        STATUS_WARN: "diag_status_warn",
        STATUS_FAIL: "diag_status_fail",
        STATUS_INFO: "diag_status_info",
    }.get(status, "diag_status_info")
    return t(key, lang)


def run_diagnostics(lang: str = "zh", progress: Callable[[str], None] | None = None) -> DiagnosticReport:
    user = cred_vault.current_user()
    report = DiagnosticReport(
        started_at=datetime.now(),
        mode=t("diag_mode_installed" if config.IS_INSTALLED else "diag_mode_dev", lang),
        user=user,
        is_admin=_is_admin(),
    )

    _run_check(report, lang, progress, "diag_step_environment", _check_environment)
    _run_check(report, lang, progress, "diag_step_store", _check_store, user)
    _run_check(report, lang, progress, "diag_step_password", _check_password, user)
    _run_check(report, lang, progress, "diag_step_service", _check_service)
    _run_check(report, lang, progress, "diag_step_pipe", _check_pipe)
    _run_check(report, lang, progress, "diag_step_cp", _check_cp)
    _run_check(report, lang, progress, "diag_step_models", _check_models)
    _run_check(report, lang, progress, "diag_step_camera", _check_camera)
    _run_check(report, lang, progress, "diag_step_log", _check_log)
    return report


def _run_check(report: DiagnosticReport, lang: str, progress: Callable[[str], None] | None,
               key: str, func, *args) -> None:
    if progress:
        progress(t(key, lang))
    try:
        func(report, lang, *args)
    except Exception as exc:
        report.items.append(DiagnosticItem(t(key, lang), STATUS_FAIL, str(exc)))


def _add(report: DiagnosticReport, lang: str, name_key: str, status: str, detail: str,
         advice_key: str = "") -> None:
    advice = t(advice_key, lang) if advice_key else ""
    report.items.append(DiagnosticItem(t(name_key, lang), status, detail, advice))


def _yes_no(value: bool, lang: str) -> str:
    return t("diag_yes" if value else "diag_no", lang)


def _is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _check_environment(report: DiagnosticReport, lang: str) -> None:
    _add(
        report, lang, "diag_item_environment", STATUS_INFO,
        t(
            "diag_environment_detail", lang,
            mode=report.mode,
            root=config.ROOT,
            data=config.DATA_DIR,
            models=config.MODELS_DIR,
            cp=config.CP_DLL,
        ),
    )
    _add(
        report, lang, "diag_item_admin", STATUS_OK if report.is_admin else STATUS_WARN,
        t("diag_admin_detail", lang, admin=_yes_no(report.is_admin, lang)),
        "" if report.is_admin else "diag_advice_run_admin",
    )


def _check_store(report: DiagnosticReport, lang: str, user: str) -> None:
    try:
        store = FaceStore().load()
        profiles = store.list_profiles()
    except Exception as exc:
        _add(report, lang, "diag_item_store", STATUS_FAIL, t("diag_store_read_fail", lang, e=exc))
        return

    names = list(dict.fromkeys(p.name for p in profiles))
    if not profiles:
        _add(report, lang, "diag_item_store", STATUS_FAIL, t("diag_store_empty", lang),
             "diag_advice_enroll_current_user")
        return
    people = {p.person_id for p in store.list_profiles(account_name=user)}
    if not people:
        _add(
            report, lang, "diag_item_store", STATUS_FAIL,
            t("diag_store_missing_user", lang, user=user, users=", ".join(names)),
            "diag_advice_enroll_current_user",
        )
        return
    if len(people) > 1:
        _add(report, lang, "diag_item_store", STATUS_FAIL, t("diag_store_conflict", lang, user=user))
        return
    _add(
        report, lang, "diag_item_store", STATUS_OK,
        t("diag_store_ok", lang, count=len(profiles), users=", ".join(names)),
    )


def _check_password(report: DiagnosticReport, lang: str, user: str) -> None:
    try:
        readable = bool(cred_vault.retrieve_password(user))
    except Exception:
        readable = False
    _add(
        report, lang, "diag_item_password",
        STATUS_OK if readable else STATUS_FAIL,
        t("diag_password_detail", lang, readable=_yes_no(readable, lang)),
        "" if readable else "diag_advice_password_admin",
    )


def _check_service(report: DiagnosticReport, lang: str) -> None:
    try:
        info = probes.query_service()
    except Exception as exc:
        _add(report, lang, "diag_item_service", STATUS_FAIL,
             t("diag_service_missing", lang, e=exc), "diag_advice_install_service")
        return

    running = info.status == 4
    auto = info.start_type == 2
    path_ok = str(config.ROOT) in info.image_path or str(config.INSTALL_ROOT) in info.image_path
    status_key = probes.service_state_key(info.status)
    status_text = t(status_key, lang) if status_key else t("svc_code", lang, st=info.status)
    item_status = STATUS_OK if running and auto and path_ok else STATUS_FAIL
    advice = "" if item_status == STATUS_OK else "diag_advice_service"
    _add(
        report, lang, "diag_item_service", item_status,
        t("diag_service_detail", lang, status=status_text,
          start=t("diag_start_auto" if auto else "diag_start_other", lang),
          account=info.account, path=info.image_path),
        advice,
    )


def _check_pipe(report: DiagnosticReport, lang: str) -> None:
    try:
        resp = probes.call_pipe({"cmd": "ping"})
    except probes.PipeConnectError as exc:
        winerror = getattr(exc, "winerror", None)
        if winerror == 5:
            _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_denied", lang),
                 "diag_advice_run_admin")
        elif winerror == 2:
            _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_missing", lang),
                 "diag_advice_start_service")
        else:
            _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_connect_fail", lang, e=exc),
                  "diag_advice_start_service")
        return
    except Exception as exc:
        _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_ping_fail", lang, e=exc))
        return

    health = probes.service_health(resp, display_version())
    if health.healthy:
        users = resp.get("users", [])
        _add(report, lang, "diag_item_pipe", STATUS_OK,
             t("diag_pipe_ok", lang, users=", ".join(users) if users else t("diag_none", lang)))
    elif health.code == probes.ServiceHealthCode.NOT_READY:
        _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_not_ready", lang),
             "diag_advice_wait_service")
    elif health.code == probes.ServiceHealthCode.VERSION_MISMATCH:
        _add(
            report, lang, "diag_item_pipe", STATUS_FAIL,
            t("diag_pipe_version_mismatch", lang, expected=display_version(), actual=health.version),
            "diag_advice_repair_install",
        )
    elif health.code == probes.ServiceHealthCode.PROTOCOL_MISMATCH:
        _add(
            report, lang, "diag_item_pipe", STATUS_FAIL,
            t("diag_pipe_protocol_mismatch", lang, expected=1, actual=health.protocol),
            "diag_advice_repair_install",
        )
    else:
        _add(report, lang, "diag_item_pipe", STATUS_FAIL, t("diag_pipe_bad_response", lang))


def _check_cp(report: DiagnosticReport, lang: str) -> None:
    dll_exists = config.CP_DLL.exists()
    try:
        import winreg

        cp_key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\{_CP_CLSID}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cp_key):
            cp_registered = True
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{_CP_CLSID}\InprocServer32") as key:
            inproc, _ = winreg.QueryValueEx(key, None)
    except Exception as exc:
        detail = t("diag_cp_detail", lang, dll=config.CP_DLL, exists=_yes_no(dll_exists, lang),
                   registered=_yes_no(False, lang), inproc=t("diag_unavailable", lang, e=exc))
        _add(report, lang, "diag_item_cp", STATUS_FAIL, detail, "diag_advice_register_cp")
        return

    inproc_exists = Path(inproc).exists()
    ok = dll_exists and cp_registered and inproc_exists
    detail = t("diag_cp_detail", lang, dll=config.CP_DLL, exists=_yes_no(dll_exists, lang),
               registered=_yes_no(cp_registered, lang), inproc=inproc)
    _add(report, lang, "diag_item_cp", STATUS_OK if ok else STATUS_FAIL, detail,
         "" if ok else "diag_advice_register_cp")


def _check_models(report: DiagnosticReport, lang: str) -> None:
    names = {
        "detector": t("diag_model_det", lang),
        "recognition": t("diag_model_rec", lang),
        "liveness": t("diag_model_liveness", lang),
    }
    items = [(names[key], path) for key, path in probes.required_model_paths()]
    missing = [name for name, path in items if not path.exists()]
    if missing:
        _add(report, lang, "diag_item_models", STATUS_FAIL,
             t("diag_models_missing", lang, names=", ".join(missing)), "diag_advice_offline_check")
        return

    try:
        elapsed, antispoof_ready = probes.load_models()
    except Exception as exc:
        _add(report, lang, "diag_item_models", STATUS_FAIL, t("diag_models_load_fail", lang, e=exc))
        return

    _add(
        report, lang, "diag_item_models", STATUS_OK,
        t("diag_models_ok", lang, seconds=f"{elapsed:.1f}",
          antispoof=_yes_no(antispoof_ready, lang)),
    )


def _check_log(report: DiagnosticReport, lang: str) -> None:
    path = config.DATA_DIR / "service.log"
    try:
        snapshot = read_service_log(path)
    except FileNotFoundError:
        _add(report, lang, "diag_item_log", STATUS_FAIL, t("diag_log_missing", lang, path=path))
        return
    except OSError as exc:
        _add(report, lang, "diag_item_log", STATUS_FAIL, t("diag_log_read_fail", lang, e=exc))
        return

    report.service_log = snapshot
    _add(
        report, lang, "diag_item_log", STATUS_OK,
        t(
            "diag_log_summary", lang,
            path=snapshot.path,
            mtime=snapshot.modified_at.isoformat(sep=" ", timespec="seconds"),
            warnings=snapshot.warnings,
            errors=snapshot.errors,
        ),
    )


def read_service_log(path: Path | None = None) -> ServiceLogSnapshot:
    path = path or config.DATA_DIR / "service.log"
    content = path.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines()
    return ServiceLogSnapshot(
        path=path,
        modified_at=datetime.fromtimestamp(path.stat().st_mtime),
        warnings=sum(" WARNING " in f" {line} " for line in lines),
        errors=sum(" ERROR " in f" {line} " for line in lines),
        tail="\n".join(lines[-_LOG_TAIL_LINES:]),
    )


def redact_diagnostics_text(text: str, users: list[str]) -> str:
    """对外导出前遮蔽 URL 内凭据、用户名和意外出现的凭据赋值。"""
    redacted = _URL_IN_TEXT.sub(lambda m: mask_url(m.group(0)), text)
    redacted = _SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", redacted)
    unique_users = sorted(
        {str(user).strip() for user in users if str(user).strip()},
        key=lambda value: (-len(value), value.casefold()),
    )
    for index, user in enumerate(unique_users, start=1):
        redacted = re.sub(re.escape(user), f"<user-{index}>", redacted, flags=re.IGNORECASE)
    return redacted


def export_diagnostic_bundle(
    target: Path,
    report: DiagnosticReport,
    lang: str = "zh",
    data_dir: Path | None = None,
    profile_names: list[str] | None = None,
) -> Path:
    """导出固定白名单诊断 ZIP；不扫描 data 目录，不包含人脸库或图片。"""
    data_dir = data_dir or config.DATA_DIR
    users = [report.user, *(profile_names or [])]
    entries = [("diagnostics.txt", report.to_text(lang))]
    for name in _LOG_NAMES:
        path = data_dir / name
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            if name == "service.log":
                raise
            continue
        users.extend(_AUTH_LOG_USER.findall(content))
        entries.append((f"logs/{name}", content))

    target = target.with_suffix(".zip") if target.suffix.lower() != ".zip" else target
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries:
                archive.writestr(name, redact_diagnostics_text(content, users))
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def _check_camera(report: DiagnosticReport, lang: str) -> None:
    try:
        source = probes.configured_camera_index()
    except CameraSourceError:
        _add(report, lang, "diag_item_camera", STATUS_FAIL,
             t("diag_camera_url_invalid", lang), "diag_advice_camera_url")
        return
    try:
        frame = probes.capture_camera_frame(source)
    except Exception as exc:
        _add(report, lang, "diag_item_camera", STATUS_FAIL,
             t("diag_camera_fail", lang, idx=describe_source(source), e=exc),
             "diag_advice_camera_index")
        return
    h, w = frame.shape[:2]
    _add(report, lang, "diag_item_camera", STATUS_OK,
         t("diag_camera_ok", lang, idx=describe_source(source), w=w, h=h))
