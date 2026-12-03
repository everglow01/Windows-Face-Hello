from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from . import config
from .store import FaceStore


@dataclass(frozen=True)
class ServiceInfo:
    status: int
    start_type: int
    account: str
    image_path: str
    recovery_actions: dict | None = None
    non_crash_failures: bool | None = None


class PipeConnectError(RuntimeError):
    def __init__(self, cause: Exception):
        super().__init__(str(cause))
        self.winerror = getattr(cause, "winerror", None)


class ServiceHealthCode(str, Enum):
    HEALTHY = "healthy"
    NOT_READY = "not_ready"
    VERSION_MISMATCH = "version_mismatch"
    PROTOCOL_MISMATCH = "protocol_mismatch"
    BAD_RESPONSE = "bad_response"


@dataclass(frozen=True)
class ServiceHealth:
    code: ServiceHealthCode
    version: str = ""
    protocol: int | None = None

    @property
    def healthy(self) -> bool:
        return self.code == ServiceHealthCode.HEALTHY


_SERVICE_STATE_KEYS = {
    1: "svc_stopped",
    2: "svc_starting",
    3: "svc_stopping",
    4: "svc_running",
    7: "svc_paused",
}


def service_state_key(status: int) -> str | None:
    return _SERVICE_STATE_KEYS.get(status)


def service_health(
    response: object,
    expected_version: str,
    expected_protocol: int = 1,
) -> ServiceHealth:
    if not isinstance(response, dict) or response.get("ok") is not True:
        return ServiceHealth(ServiceHealthCode.BAD_RESPONSE)
    version = response.get("version")
    protocol = response.get("protocol")
    ready = response.get("ready")
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(protocol, int)
        or isinstance(protocol, bool)
        or not isinstance(ready, bool)
    ):
        return ServiceHealth(ServiceHealthCode.BAD_RESPONSE)
    if not ready:
        return ServiceHealth(ServiceHealthCode.NOT_READY, version, protocol)
    if version != expected_version:
        return ServiceHealth(ServiceHealthCode.VERSION_MISMATCH, version, protocol)
    if protocol != expected_protocol:
        return ServiceHealth(ServiceHealthCode.PROTOCOL_MISMATCH, version, protocol)
    return ServiceHealth(ServiceHealthCode.HEALTHY, version, protocol)


def required_model_paths() -> list[tuple[str, Path]]:
    return [
        ("detector", config.INSIGHTFACE_DETECTION_MODEL),
        ("recognition", config.INSIGHTFACE_RECOGNITION_MODEL),
        ("liveness", config.FACE_LANDMARKER),
    ]


def load_models() -> tuple[float, bool]:
    import numpy as np

    from .antispoof import get_antispoof
    from .detector import FaceDetector
    from .liveness import FaceMeshTracker

    started = time.perf_counter()
    FaceDetector().load()
    tracker = FaceMeshTracker()
    tracker.process(np.zeros((480, 640, 3), dtype=np.uint8))
    threading.Thread(target=tracker.close, daemon=True).start()
    return time.perf_counter() - started, get_antispoof() is not None


def configured_camera_index() -> int | str:
    """设置里实际使用的摄像头来源:`camera_url` 非空时为 URL,否则为 `camera_index`。

    人脸库读不到时沿用默认 index 0(认证同样读不到,库检查会单独报错);但填了 `camera_url`
    却无法解析时**直接抛** `CameraSourceError`,不能静默改测 USB 摄像头 0——否则诊断显示
    摄像头正常,真正认证却一直用坏的网络地址失败。
    """
    from .camera import camera_source

    try:
        settings = FaceStore().load().get_settings()
    except Exception:
        return 0
    return camera_source(settings)


def capture_camera_frame(index: int | str, timeout_s: float = 8.0):
    from .camera import Camera

    cam = Camera(index)
    try:
        cam.open(timeout_s=timeout_s)
        return cam.read()
    finally:
        cam.release()


PIPE_TIMEOUT_S = 3.0


def call_pipe(request: dict, *, timeout_s: float | None = None) -> dict:
    import pywintypes
    import win32event
    import win32file
    import win32pipe
    import winerror

    if timeout_s is None:
        # Only the development-only synchronous command waits for camera/user input.
        timeout_s = 120.0 if request.get("cmd") == "authenticate" else PIPE_TIMEOUT_S
    deadline = time.monotonic() + timeout_s

    try:
        handle = win32file.CreateFile(
            config.PIPE_NAME,
            win32file.GENERIC_READ | win32file.GENERIC_WRITE,
            0, None, win32file.OPEN_EXISTING, win32file.FILE_FLAG_OVERLAPPED, None,
        )
    except Exception as exc:
        raise PipeConnectError(exc) from exc
    try:
        win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_READMODE_MESSAGE, None, None)
        operation = pywintypes.OVERLAPPED()
        operation.hEvent = win32event.CreateEvent(None, True, False, None)
        payload = json.dumps(request).encode("utf-8")
        if time.monotonic() >= deadline:
            raise TimeoutError("FaceHello pipe request timed out")
        status, buffer = win32pipe.TransactNamedPipe(handle, payload, 65536, operation)
        if status == winerror.ERROR_IO_PENDING:
            try:
                remaining_ms = max(0, math.ceil((deadline - time.monotonic()) * 1000))
                if win32event.WaitForSingleObject(operation.hEvent, remaining_ms) != win32event.WAIT_OBJECT_0:
                    raise TimeoutError("FaceHello pipe request timed out")
            except BaseException:
                # This thread owns the only operation on this handle. Retire it before
                # releasing its buffer, even if a response raced the cancellation.
                win32file.CancelIo(handle)
                win32event.WaitForSingleObject(operation.hEvent, win32event.INFINITE)
                raise
        elif status:
            raise OSError(f"FaceHello pipe transaction failed: {status}")
        size = win32file.GetOverlappedResult(handle, operation, False)
        if time.monotonic() >= deadline:
            raise TimeoutError("FaceHello pipe request timed out")
        return json.loads(bytes(buffer[:size]).decode("utf-8"))
    finally:
        win32file.CloseHandle(handle)


def query_service() -> ServiceInfo:
    import win32con
    import win32service
    import win32serviceutil

    status = win32serviceutil.QueryServiceStatus(config.SERVICE_NAME)[1]
    scm = None
    svc = None
    try:
        scm = win32service.OpenSCManager(None, None, win32con.GENERIC_READ)
        svc = win32service.OpenService(
            scm,
            config.SERVICE_NAME,
            win32service.SERVICE_QUERY_CONFIG,
        )
        cfg = win32service.QueryServiceConfig(svc)
        recovery_actions = win32service.QueryServiceConfig2(
            svc, win32service.SERVICE_CONFIG_FAILURE_ACTIONS
        )
        non_crash_failures = win32service.QueryServiceConfig2(
            svc, win32service.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG
        )
    finally:
        if svc is not None:
            win32service.CloseServiceHandle(svc)
        if scm is not None:
            win32service.CloseServiceHandle(scm)
    return ServiceInfo(
        status,
        cfg[1],
        cfg[7],
        cfg[3],
        recovery_actions,
        non_crash_failures,
    )
