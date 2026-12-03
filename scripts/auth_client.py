"""认证服务测试客户端(模拟 Credential Provider 调用)。

用法:
  uv run python -m scripts.auth_client ping
  uv run python -m scripts.auth_client authenticate
  uv run python -m scripts.auth_client scan <本机账户 SID>
"""
from __future__ import annotations

import sys
import time

from face_hello import probes
from face_hello.store import is_local_sid


def call(req: dict) -> dict:
    # The single-instance service briefly recreates its pipe between requests.
    for attempt in range(5):
        try:
            return probes.call_pipe(req)
        except probes.PipeConnectError as exc:
            if exc.winerror not in (2, 231) or attempt == 4:
                raise
            time.sleep(0.1)


def scan_account(sid: str) -> dict:
    if not is_local_sid(sid):
        raise ValueError("请输入本机 Windows 账户 SID")
    if "account_scans" not in call({"cmd": "ping", "include_users": False}).get("capabilities", []):
        raise ValueError("当前服务不支持按账户扫描")
    start = call({"cmd": "auth_start", "target_sid": sid})
    scan_id = start.get("scan_id")
    if (start.get("ok") is not True or start.get("target_sid") != sid
            or not isinstance(scan_id, str) or len(scan_id) != 32):
        raise ValueError("服务未确认本次扫描及目标账户")
    ids = {"target_sid": sid, "scan_id": scan_id}
    last = ""
    try:
        while True:
            time.sleep(0.4)
            result = call({"cmd": "auth_poll", **ids})
            if (result.get("ok") is not True or result.get("scan_id") != scan_id
                    or result.get("target_sid") != sid):
                raise ValueError("扫描已失效")
            if result.get("done") is True:
                return result
            prompt = result.get("instruction", "")
            if prompt and prompt != last:
                print(prompt, flush=True)
                last = prompt
    except (Exception, KeyboardInterrupt):
        try:
            call({"cmd": "auth_cancel", **ids})
        except Exception:
            pass
        raise


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "ping"
    try:
        if cmd == "scan":
            if len(argv) != 2:
                raise ValueError("用法: scan <本机账户 SID>")
            resp = scan_account(argv[1])
        else:
            if len(argv) > 1:
                raise ValueError("按账户扫描请使用 scan <本机账户 SID>")
            resp = call({"cmd": cmd})
    except KeyboardInterrupt:
        print("扫描已取消")
        return 130
    except Exception as e:  # noqa: BLE001
        print(f"调用失败(服务没起?): {e}")
        return 1
    import json

    print(json.dumps(resp, ensure_ascii=False))
    return 0 if resp.get("ok") and (cmd != "scan" or resp.get("success") is True) else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
