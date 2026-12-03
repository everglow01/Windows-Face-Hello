"""FaceHello 认证服务:通过受限命名管道为 C++ Credential Provider 提供刷脸认证。

请求/响应都是单条 JSON(消息模式管道):
  请求  {"cmd": "ping"}            -> {"ok": true, "ready": true, "users": [...]}
  请求  {"cmd": "authenticate"}    -> {"ok": true, "user": "owen", "similarity": 0.6}
                                   或 {"ok": false, "reason": "..."}
        （仅开发态:绕过失败锁定,正式部署(安装态)禁用;锁屏走 auth_start/auth_poll）

握手用 {"cmd": "ping", "include_users": false} 跳过人脸库读取。普通 ping 仍返回用户名。
ping 的 capabilities 包含 account_scans 时，客户端可使用按账户扫描：
  auth_start(target_sid) → {ok, target_sid, scan_id, done: false}
  auth_poll(target_sid, scan_id) → 同一对标识、提示、done 和最终 success
  auth_cancel(target_sid, scan_id) → 撤销该扫描。新的 start 同样会作废旧扫描。
成功时 user 是所选账户的当前本机 SAM 名。只有附加账户返回 secret_id，
对应 L$FaceHelloLink_<secret_id>。原账户使用 L$FaceHello_<user>。密码只由 CP 从 LSA 读取。
客户端必须核对能力和响应标识；取消选中时丢弃本地结果，提交前再次核对磁贴 SID。
按账户的成功结果在完成后 10 秒内仅可领取一次。旧 DLL 的无参数请求只允许独立档案。
本模块既可在开发态前台运行,也由 LocalSystem Windows 服务宿主调用。
管道 ACL 仅允许 SYSTEM 与 Administrators。

运行:  uv run python -m face_hello.service
"""
from __future__ import annotations

import json
import logging
import math
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler

import pywintypes
import win32con
import win32file
import win32pipe
import win32security

from . import account_links, config
from .auth import AuthResult, authenticate_blocking
from .detector import FaceDetector
from .i18n import save_auth_scope_mirror, save_lang_mirror, t
from .store import FaceStore, is_local_sid

_BUF = 65536
_RESULT_TTL_S = 10
# CreateNamedPipe openMode 标志:同名实例已存在则创建失败——用于抢注检测。
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000

_log = logging.getLogger("facehello")


class _StreamToLogger:
    """把 sys.stdout/stderr 的写入按行转进 logger:服务无控制台,用它收原生库 print
    与未捕获 traceback(纯 C 层 stderr 噪声可能仍不落盘,但那只是启动横幅,非审计内容)。"""

    def __init__(self, level: int) -> None:
        self._level = level
        self._buf = ""

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                _log.log(self._level, line.rstrip())
        return len(s)

    def flush(self) -> None:
        if self._buf.strip():
            _log.log(self._level, self._buf.rstrip())
        self._buf = ""


def setup_logging(console: bool = False, capture_streams: bool = False) -> None:
    """配置 facehello 日志:滚动文件(service.log,约 1MB×3)+ 时间戳/级别。

    console=True 额外挂控制台 handler(开发态前台运行);capture_streams=True 时把
    sys.stdout/stderr 转进 logger(服务态无控制台,收原生噪声与 traceback)。
    """
    config.ensure_dirs()
    _log.setLevel(logging.INFO)
    if not _log.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        fh = RotatingFileHandler(
            config.DATA_DIR / "service.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        _log.addHandler(fh)
        if console:  # 在替换流之前绑定真实 stdout,避免 capture 时自指造成递归
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            _log.addHandler(sh)
    if capture_streams:
        sys.stdout = _StreamToLogger(logging.INFO)
        sys.stderr = _StreamToLogger(logging.ERROR)


_PIPE_SA = None


def _pipe_security():
    """管道安全属性:DACL 只放行 SYSTEM 与 Administrators,挡本地非特权进程冒充 CP 调认证。"""
    global _PIPE_SA
    if _PIPE_SA is None:
        sys_sid = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
        adm_sid = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid)
        dacl = win32security.ACL()
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, sys_sid)
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, adm_sid)
        sd = win32security.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorOwner(sys_sid, False)
        sd.SetSecurityDescriptorDacl(True, dacl, False)
        sa = win32security.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = sd
        _PIPE_SA = sa
    return _PIPE_SA


@dataclass(eq=False)
class _Scan:
    store: FaceStore
    target_sid: str | None
    scan_id: str
    cancelled: threading.Event = field(default_factory=threading.Event)
    instruction: str = ""
    result: AuthResult | None = None
    target: account_links.LoginTarget | None = None
    finished_at: float = 0.0

    def identifiers(self) -> dict:
        return {"target_sid": self.target_sid, "scan_id": self.scan_id} if self.target_sid else {}


class _AuthRunner:
    """One worker owns the camera and tracker. Only the newest selection can publish a result."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._busy = False
        self._active: _Scan | None = None
        self._fails = 0
        self._locked_until = 0.0
        self.tracker = None

    def start(self, detector: FaceDetector, store: FaceStore, target_sid: str | None = None) -> dict:
        with self._lock:
            old = self._active
            if old and target_sid is None and old.target_sid is None and old.result is None:
                return {"ok": True, "done": False}  # Existing DLL retries start without an ID.
            if old:
                old.cancelled.set()
            scan = _Scan(FaceStore(store.path), target_sid, uuid.uuid4().hex)
            scan.instruction = t("starting", store.get_settings()["language"])
            self._active = scan
            if not self._busy:
                self._busy = True
                self._thread = threading.Thread(target=self._run, args=(detector,), daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._busy = False
                    self._active = None
                    raise
            return {"ok": True, "done": False, **scan.identifiers()}

    def _run(self, detector: FaceDetector) -> None:
        while True:
            with self._lock:
                scan = self._active
                if scan is None or scan.result is not None:
                    self._busy = False
                    return
            try:
                result = self._recognize(detector, scan)
            except Exception as e:  # Camera, account lookup, or unreadable store.
                _log.exception("认证线程异常")
                result = AuthResult(False, f"认证异常: {e}")
            settings = scan.store.get_settings()
            with self._lock:
                if self._active is scan:
                    scan.result = result
                    scan.finished_at = time.monotonic()
                    if result.success:
                        self._fails = 0
                # A real rejection still counts if a switch races its completion.
                if not result.success and result.biometric and settings["lockout_max_fails"] > 0:
                    self._fails += 1
                    if self._fails >= settings["lockout_max_fails"]:
                        self._locked_until = time.monotonic() + settings["lockout_seconds"]
                        self._fails = 0
                        _log.warning("连续生物识别失败，锁定 %ds", settings["lockout_seconds"])
            if not scan.cancelled.is_set():
                if result.success:
                    _log.info("认证通过 user=%s similarity=%.4f", result.name, result.similarity)
                else:
                    _log.info("认证拒绝: %s", result.reason)

    def _recognize(self, detector, scan: _Scan) -> AuthResult:
        store = scan.store.load()
        settings = store.get_settings()
        lang = settings["language"]
        remaining = math.ceil(self._locked_until - time.monotonic())
        if settings["lockout_max_fails"] > 0 and remaining > 0:
            return AuthResult(False, t("locked", lang, secs=remaining))
        if store.is_empty():
            return AuthResult(False, t("no_enrolled", lang))
        if scan.target_sid:
            scan.target = account_links.login_target(store, scan.target_sid)
            if scan.target is None:
                return AuthResult(False, t("account_unavailable", lang))

        def on_instruction(message: str):
            with self._lock:
                scan.instruction = message

        result = authenticate_blocking(
            detector, store, on_instruction=on_instruction, tracker=self.tracker,
            target_person_id=scan.target.person_id if scan.target else None, cancelled=scan.cancelled,
        )
        if result.success:
            if scan.target:
                if result.person_id != scan.target.person_id:
                    return AuthResult(False, t("target_mismatch", lang), biometric=True)
                result.name = scan.target.account.name
            elif store.account_links and (not result.person_id or any(
                    link.person_id == result.person_id for link in store.account_links)):
                return AuthResult(False, t("select_account", lang))
        return result

    def snapshot(self, target_sid=None, scan_id=None, *, cancel=False) -> dict:
        with self._lock:
            scan = self._active
            if scan is None and target_sid is None:
                return {"ok": True, "done": False, "instruction": ""}
            if (scan is None or scan.target_sid != target_sid
                    or (target_sid is not None and scan.scan_id != scan_id)):
                return _invalid_scan()
            identifiers = scan.identifiers()
            if cancel:
                scan.cancelled.set()
                self._active = None
                return {"ok": True, **identifiers}
            result = scan.result
            resp = {"ok": True, "done": result is not None, "instruction": scan.instruction, **identifiers}
            if result is None:
                return resp
            resp["instruction"] = result.reason
            if target_sid is not None:
                self._active = None  # A scoped completion can be collected exactly once.
            if not result.success:
                return {**resp, "success": False, "reason": result.reason}
            try:
                current = scan.store.is_current()
                if scan.target:
                    current = (current and time.monotonic() - scan.finished_at <= _RESULT_TTL_S
                               and account_links.login_target(scan.store, target_sid) == scan.target)
            except OSError:
                current = False
            if not current:
                expired = t("scan_expired", scan.store.get_settings()["language"])
                return {**resp, "success": False, "instruction": expired, "reason": expired}
            resp.update(success=True, similarity=round(result.similarity, 4), user=result.name)
            if scan.target and scan.target.secret_id:
                resp["secret_id"] = scan.target.secret_id
            return resp


def _invalid_scan() -> dict:
    return {"ok": False, "done": True, "success": False, "reason": "Invalid or inactive scan"}

_runner = _AuthRunner()


def _warm_liveness():
    """预热 MediaPipe 并返回长寿命 tracker:首次 authenticate 不卡,且后续解锁复用同一实例。

    返回的 tracker 由 _AuthRunner 持有、跨多次异步解锁复用(服务路径严格串行,安全),
    不再每会话建/弃(避免 close() 的 40s 退出在重试时堆积)。预热失败返回 None,
    _run 退回各会话自建。
    """
    try:
        import numpy as np

        from .liveness import FaceMeshTracker

        tr = FaceMeshTracker()
        tr.process(np.zeros((480, 640, 3), dtype=np.uint8))
        return tr  # 保活复用;进程退出由 OS 回收,不显式 close
    except Exception:  # noqa: BLE001
        return None


def _warm_antispoof() -> None:
    """预热反欺骗模型,首次认证不卡。模型缺失走 fail-open,静默忽略。"""
    try:
        from .antispoof import get_antispoof

        m = get_antispoof()
        if m is not None:
            m.load()
    except Exception:  # noqa: BLE001
        pass


def _handle(req: dict, detector: FaceDetector, store: FaceStore) -> dict:
    cmd = req.get("cmd")
    if cmd == "ping":
        from .version import display_version

        response = {
            "ok": True,
            "ready": True,
            "version": display_version(),
            "protocol": 1,
            "capabilities": ["account_scans"],
        }
        if req.get("include_users") is not False:
            response["users"] = list(dict.fromkeys(p.name for p in store.load().list_profiles()))
        return response
    if cmd == "authenticate":  # 同步认证:开发/自测路径,绕过失败锁定计数,故仅开发态可用
        if config.IS_INSTALLED:  # 生产态只暴露 ping + auth_start/auth_poll(后者强制锁定),收掉这个无限认证口
            _log.warning("生产态拒绝 authenticate 命令(绕过锁定的开发口已禁用)")
            return {"ok": False, "reason": "authenticate disabled in production"}
        if req.keys() != {"cmd"}:
            return _invalid_scan()
        store.load()  # 取最新人脸库
        if store.is_empty():
            _log.info("认证拒绝:尚未录入任何人脸")
            return {"ok": False, "reason": t("no_enrolled", store.get_settings().get("language", "zh"))}
        result = authenticate_blocking(
            detector, store, on_instruction=lambda s: _log.info("活体提示: %s", s)
        )
        if result.success:
            _log.info("认证通过 user=%s similarity=%.4f", result.name, result.similarity)
            return {"ok": True, "user": result.name, "similarity": round(result.similarity, 4)}
        _log.info("认证拒绝: %s", result.reason)
        return {"ok": False, "reason": result.reason}
    if cmd == "auth_start":
        if req.keys() == {"cmd"}:
            return _runner.start(detector, store)
        if req.keys() == {"cmd", "target_sid"} and is_local_sid(req["target_sid"]):
            return _runner.start(detector, store, req["target_sid"])
        return _invalid_scan()
    if cmd in ("auth_poll", "auth_cancel"):
        if cmd == "auth_poll" and req.keys() == {"cmd"}:
            return _runner.snapshot()
        if (req.keys() != {"cmd", "target_sid", "scan_id"} or not is_local_sid(req["target_sid"])
                or not isinstance(req["scan_id"], str) or len(req["scan_id"]) != 32):
            return _invalid_scan()
        return _runner.snapshot(req["target_sid"], req["scan_id"], cancel=cmd == "auth_cancel")
    return {"ok": False, "reason": f"未知命令: {cmd}"}


def _serve_one(detector: FaceDetector, store: FaceStore) -> None:
    try:
        pipe = win32pipe.CreateNamedPipe(
            config.PIPE_NAME,
            win32pipe.PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT,
            1, _BUF, _BUF, 0, _pipe_security(),
        )
    except pywintypes.error as e:
        # FIRST_PIPE_INSTANCE 下创建失败多半是管道名被占用/抢注:告警 + 退避,绝不静默。
        _log.error("CreateNamedPipe 失败(管道名可能被占用/抢注): %s", e)
        time.sleep(1.0)
        return
    try:
        win32pipe.ConnectNamedPipe(pipe, None)
        try:
            raw = win32file.ReadFile(pipe, _BUF)[1]
            resp = _handle(json.loads(raw.decode("utf-8")), detector, store)
        except Exception as e:  # noqa: BLE001
            resp = {"ok": False, "reason": f"请求处理失败: {e}"}
        try:
            # ensure_ascii=False:中文 reason 直接发 UTF-8,CP 端按 UTF-8 解就不乱码
            win32file.WriteFile(pipe, json.dumps(resp, ensure_ascii=False).encode("utf-8"))
            win32file.FlushFileBuffers(pipe)
        except Exception:  # noqa: BLE001 客户端可能已断开
            pass
        win32pipe.DisconnectNamedPipe(pipe)
    finally:
        win32file.CloseHandle(pipe)


def _boost_cpu_scheduling() -> None:
    """让后台 / session-0 服务进程拿到正常 CPU,避免识别推理被降频拖慢数倍。

    实测:同一推理在前台控制台 ~700ms,在服务进程里 ~2450ms(3.5×)。后台进程会被
    Windows 的 EcoQoS「执行速度节流」压低主频,且拿不到前台优先级提升。这里:
      ① 退出 EcoQoS 执行速度节流(ControlMask=EXEC_SPEED, StateMask=0);
      ② 进程优先级提到 ABOVE_NORMAL。
    纯 CPU 调度提示,失败不致命(老系统无此 API)。
    """
    import ctypes
    from ctypes import wintypes

    try:
        k = ctypes.windll.kernel32

        class _PPTS(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                        ("StateMask", wintypes.ULONG)]

        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        _EXEC_SPEED = 0x1
        _ProcessPowerThrottling = 4
        st = _PPTS(1, _EXEC_SPEED, 0)  # StateMask=0 → 关闭节流
        ok1 = k.SetProcessInformation(k.GetCurrentProcess(), _ProcessPowerThrottling,
                                      ctypes.byref(st), ctypes.sizeof(st))
        ok2 = k.SetPriorityClass(k.GetCurrentProcess(), 0x8000)  # ABOVE_NORMAL_PRIORITY_CLASS
        _log.info("[CPU] 退出 EcoQoS 节流 ok=%s,优先级 ABOVE_NORMAL ok=%s", bool(ok1), bool(ok2))
    except Exception:  # noqa: BLE001
        _log.exception("[CPU] 调度提升失败(不致命)")


def serve(should_continue=None) -> None:
    """常驻服务主循环。

    should_continue:返回 False 时退出循环(供 Windows 服务的 SvcStop 用);
    默认 None = 永远运行(控制台模式靠 Ctrl+C)。
    """
    if not _log.handlers:  # 直接调 serve() 时兜底配置(前台)
        setup_logging(console=True)
    _boost_cpu_scheduling()
    if should_continue is None:
        should_continue = lambda: True  # noqa: E731
    _log.info("FaceHello 服务:加载模型中…")
    _t = time.perf_counter()
    detector = FaceDetector()
    detector.load()
    _t_det = time.perf_counter()
    _runner.tracker = _warm_liveness()  # 长寿命共享 tracker,注入异步解锁路径复用
    _t_liv = time.perf_counter()
    _warm_antispoof()
    _t_anti = time.perf_counter()
    _log.info(
        "[计时] 预热合计 %.2fs(detector %.2fs / 活体 %.2fs / 反欺骗 %.2fs)",
        _t_anti - _t, _t_det - _t, _t_liv - _t_det, _t_anti - _t_liv,
    )
    store = FaceStore().load()
    # 以 SYSTEM 身份把 CP 明文镜像同步成 settings 的值,保证重启后锁屏磁贴与控制台一致
    # (控制台非管理员时可能写不进 ProgramData,这里兜底)。
    settings = store.get_settings()
    save_lang_mirror(settings.get("language", "zh"))
    save_auth_scope_mirror(
        settings.get("face_unlock_enabled", True),
        settings.get("face_unlock_logon_enabled", True),
        settings.get("face_unlock_workstation_enabled", True),
    )
    _log.info("FaceHello 服务:就绪,监听 %s", config.PIPE_NAME)
    try:
        while should_continue():
            _serve_one(detector, store)
    except KeyboardInterrupt:
        _log.info("FaceHello 服务:已停止")


if __name__ == "__main__":
    setup_logging(console=True)
    serve()
