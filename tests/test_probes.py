from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
import win32file
import win32pipe

from face_hello import probes


def test_service_health_accepts_matching_ready_response() -> None:
    health = probes.service_health(
        {"ok": True, "ready": True, "version": "1.0.4", "protocol": 1},
        "1.0.4",
    )

    assert health.healthy
    assert health.code == probes.ServiceHealthCode.HEALTHY
    assert health.version == "1.0.4"
    assert health.protocol == 1


def test_service_health_distinguishes_failure_states() -> None:
    cases = [
        (
            {"ok": True, "ready": False, "version": "1.0.4", "protocol": 1},
            probes.ServiceHealthCode.NOT_READY,
        ),
        (
            {"ok": True, "ready": True, "version": "1.0.3", "protocol": 1},
            probes.ServiceHealthCode.VERSION_MISMATCH,
        ),
        (
            {"ok": True, "ready": True, "version": "1.0.4", "protocol": 2},
            probes.ServiceHealthCode.PROTOCOL_MISMATCH,
        ),
    ]

    for response, expected in cases:
        assert probes.service_health(response, "1.0.4").code == expected


def test_service_health_rejects_malformed_responses() -> None:
    responses = [
        None,
        [],
        {},
        {"ok": False},
        {"ok": True, "ready": True, "version": "1.0.4"},
        {"ok": True, "ready": True, "version": 104, "protocol": 1},
        {"ok": True, "ready": True, "version": "1.0.4", "protocol": "1"},
        {"ok": True, "ready": True, "version": "1.0.4", "protocol": True},
        {"ok": True, "ready": "yes", "version": "1.0.4", "protocol": 1},
    ]

    for response in responses:
        health = probes.service_health(response, "1.0.4")
        assert health.code == probes.ServiceHealthCode.BAD_RESPONSE
        assert not health.healthy


@pytest.mark.parametrize("respond", [True, False])
def test_pipe_transaction_has_a_deadline(monkeypatch, respond):
    name = rf"\\.\pipe\FaceHelloTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(probes.config, "PIPE_NAME", name)
    server = win32pipe.CreateNamedPipe(name, win32pipe.PIPE_ACCESS_DUPLEX,
        win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE, 1, 4096, 4096, 0, None)
    release = threading.Event()

    def serve():
        try:
            win32pipe.ConnectNamedPipe(server, None)
            assert json.loads(win32file.ReadFile(server, 4096)[1]) == {"cmd": "ping"}
            if respond:
                win32file.WriteFile(server, '{"ok":true,"text":"正常"}'.encode())
                win32file.FlushFileBuffers(server)
            else:
                release.wait(2)
        finally:
            server.Close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        peer = pool.submit(serve)
        try:
            if respond:
                assert probes.call_pipe({"cmd": "ping"}) == {"ok": True, "text": "正常"}
            else:
                start = time.monotonic()
                with pytest.raises(TimeoutError):
                    probes.call_pipe({"cmd": "ping"}, timeout_s=0.15)
                assert 0.13 <= time.monotonic() - start < 1.5
        finally:
            release.set()
        peer.result(timeout=3)
