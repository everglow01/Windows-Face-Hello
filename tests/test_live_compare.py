import time
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QWidget

from app import main, workers
from conftest import FakeDetector, FakeFace, make_store, unit_vec


@pytest.fixture
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def wait_for_ui(qapp, predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        assert time.monotonic() < deadline, "Timed out waiting for the UI"
        qapp.processEvents()
        time.sleep(0.01)


@pytest.mark.parametrize("blocked_step", ["read", "detect"])
def test_stop_keeps_ui_responsive_until_camera_released(qapp, tmp_path, monkeypatch, blocked_step):
    blocked, resume, released = Event(), Event(), Event()
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    face = FakeFace(unit_vec(1))
    detector = FakeDetector(face)

    def pause():
        blocked.set()
        assert resume.wait(2), "UI could not resume the camera"

    def read():
        if blocked_step == "read":
            pause()
        return frame

    if blocked_step == "detect":
        def detect(_frame):
            pause()
            return face
        monkeypatch.setattr(detector, "largest_face", detect)

    @contextmanager
    def camera(_index):
        try:
            yield SimpleNamespace(read=read)
        finally:
            released.set()

    monkeypatch.setattr(workers, "Camera", camera)
    store = make_store(tmp_path)
    store.add_profile("Test", face.embedding)
    tab = main.AuthTab(detector, store)
    tab.monitor_btn.click()
    worker = tab.monitor
    try:
        assert blocked.wait(2)
        tick = []
        QTimer.singleShot(0, lambda: tick.append(released.is_set()))
        tab.monitor_btn.click()
        qapp.processEvents()
        assert tick == [False], "Qt events must run while the camera is still busy"
        assert tab.monitor is worker and worker.isRunning()
        assert tab.monitor_btn.text() == main.tr("stopping_compare")
        assert not tab.monitor_btn.isEnabled() and not tab.start_btn.isEnabled()
        tab.monitor_btn.click()
        assert tab.monitor is worker
    finally:
        resume.set()
        worker.stop()
        assert worker.wait(3000)
        qapp.processEvents()
    assert released.is_set() and tab.monitor is None
    assert tab.monitor_btn.isEnabled() and tab.start_btn.isEnabled()
    assert not tab.histogram._samples and detector.calls == 0

    def unavailable(_index):
        raise RuntimeError("fixture camera unavailable")

    monkeypatch.setattr(workers, "Camera", unavailable)
    tab.monitor_btn.click()
    assert tab.monitor.wait(3000)
    qapp.processEvents()
    assert tab.monitor is None and tab.monitor_btn.isEnabled() and tab.start_btn.isEnabled()
    assert tab.instruction.text() == main.tr("error_fmt", msg="fixture camera unavailable")


def test_close_tracks_monitor_until_camera_cleanup_finishes(qapp, tmp_path, monkeypatch):
    releasing, resume = Event(), Event()
    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    @contextmanager
    def camera(_index):
        try:
            yield SimpleNamespace(read=lambda: frame)
        finally:
            releasing.set()
            assert resume.wait(3)

    monkeypatch.setattr(workers, "Camera", camera)
    face = FakeFace(unit_vec(1))
    store = make_store(tmp_path)
    store.add_profile("Test", face.embedding)
    tab = main.AuthTab(FakeDetector(face), store)
    # Use the normal close handler without starting model warmup or accessing the real store.
    window = main.MainWindow.__new__(main.MainWindow)
    QWidget.__init__(window)
    window._closing = window._close_ready = False
    window.auth_tab = tab
    window.enroll_tab = SimpleNamespace(worker=None)
    window.settings_tab = SimpleNamespace(_save=lambda: True, _cam_test=None, _update_check=None,
                                          _update_download=None)
    window.service_tab = SimpleNamespace(diag_worker=None)
    window._warmup = None

    tab.monitor_btn.click()
    worker = tab.monitor
    try:
        wait_for_ui(qapp, lambda: tab.histogram._current is not None)
        assert tab.histogram._current == pytest.approx(1)
        assert not tab.preview.pixmap().isNull()
        tab.monitor_btn.click()
        assert releasing.wait(2)
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted() and window._closing
        assert window._active_workers() == [worker]
    finally:
        worker.stop()
        resume.set()
        assert worker.wait(3000)
        qapp.processEvents()
    assert tab.monitor is None and not window._active_workers()
    wait_for_ui(qapp, lambda: window._close_ready)
