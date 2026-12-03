from contextlib import nullcontext
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from app import main, workers
from conftest import FakeFace, make_store, unit_vec
from face_hello.store import FaceStore


@pytest.fixture
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(("append", "label", "expected"), [
    (False, None, ["front", "side"]),
    (True, None, ["front", "side"]),
    (False, "", [""]),
    (True, "new angle", ["front", "side", "new angle"]),
])
def test_enroll_buttons_save_only_on_accept(qapp, tmp_path, monkeypatch, append, label, expected):
    store = make_store(tmp_path, enroll_samples=1)
    store.add_profile("DeskUser", unit_vec(1), label="front")
    store.add_profile("DeskUser", unit_vec(1), replace=False, label="side")
    store.save()
    before = store.path.read_bytes()

    frame = np.full((100, 120, 3), 120, dtype=np.uint8)
    face = FakeFace(unit_vec(0, 1), bbox=(40, 30, 80, 70))
    if append:
        face.kps[2, 0] += 6  # Side view for the angle capture.
    detector = Mock()
    detector.largest_face.side_effect = [None, FakeFace(unit_vec(1)), face]
    camera = Mock()
    camera.read.return_value = frame
    monkeypatch.setattr(workers, "Camera", lambda index: nullcontext(camera))
    monkeypatch.setattr(workers.EnrollWorker, "start", workers.EnrollWorker.run)
    monkeypatch.setattr(main, "console_account_name", lambda: "DeskUser")
    monkeypatch.setattr(main.TemplateLabelDialog, "prompt", lambda *args: label)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    tab = main.EnrollTab(detector, store)
    (tab.append_btn if append else tab.start_btn).click()
    assert camera.read.call_count == 3
    assert tab.start_btn.isEnabled() and tab.append_btn.isEnabled()
    saved = FaceStore(store.path).load().list_profiles()
    assert [profile.label for profile in saved] == expected
    if label is None:
        assert store.path.read_bytes() == before
    else:
        np.testing.assert_allclose(saved[-1].embedding, face.embedding)
