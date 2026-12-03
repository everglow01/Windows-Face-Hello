"""Exercise the pipe dispatcher, recognition and scan lifetime with synthetic identities."""
import threading
from dataclasses import replace

import numpy as np
import pytest

from conftest import FakeDetector, FakeFace, make_store, unit_vec
from face_hello import account_links, camera, service
from face_hello.auth import AuthResult
from face_hello.store import AccountLink
from scripts import auth_client


HOME, WORK, OTHER, UNKNOWN = [f"S-1-5-21-11-22-33-{n}" for n in range(1001, 1005)]
ACCOUNTS = {sid: account_links.LocalAccount(name, sid) for sid, name in
            [(HOME, "Home"), (WORK, "Work"), (OTHER, "Other"), (UNKNOWN, "Unknown")]}


@pytest.fixture
def setup_scan(tmp_path, monkeypatch):
    store = make_store(tmp_path, liveness_enabled=False, antispoof_enabled=False)
    store.add_profile("Home", unit_vec(1))
    store.add_profile("Home", unit_vec(0.9, 0.1), replace=False)
    store.add_profile("Other", unit_vec(0, 1))
    person = store.list_profiles()[0].person_id
    with store.edit_links() as save:
        save([AccountLink(person, HOME, WORK, "Work", "a" * 32, pending=False)])
    detector = FakeDetector(face=FakeFace(unit_vec(1)))
    runner = service._AuthRunner()
    monkeypatch.setattr(service, "_runner", runner)
    monkeypatch.setattr(account_links, "account_for_sid", lambda sid, **kw: ACCOUNTS.get(sid))
    monkeypatch.setattr(camera.Camera, "open", lambda self, timeout_s: None)
    monkeypatch.setattr(camera.Camera, "read", lambda self: np.zeros((16, 16, 3), dtype=np.uint8))
    return store, runner, detector


def request(setup, cmd, **fields):
    store, _, detector = setup
    return service._handle({"cmd": cmd, **fields}, detector, store)


def start(setup, sid):
    result = request(setup, "auth_start", target_sid=sid)
    assert result["ok"] and result["target_sid"] == sid and len(result["scan_id"]) == 32
    return {"target_sid": sid, "scan_id": result["scan_id"]}


def wait(setup):
    thread = setup[1]._thread
    thread.join(timeout=5)
    assert not thread.is_alive()


@pytest.mark.parametrize("sid,user,secret", [(HOME, "Home", None), (WORK, "Work", "a"*32)])
def test_shared_face_returns_only_selected_account_once(setup_scan, sid, user, secret):
    ids = start(setup_scan, sid)
    wait(setup_scan)
    for fields in ({}, {**ids, "target_sid": OTHER}, {**ids, "scan_id": "f"*32}):
        assert not request(setup_scan, "auth_poll", **fields)["ok"]
    result = request(setup_scan, "auth_poll", **ids)
    assert result["done"] and result["success"] and result["user"] == user
    assert result["target_sid"] == sid and result["scan_id"] == ids["scan_id"]
    assert result.get("secret_id") == secret and "password" not in result
    assert not request(setup_scan, "auth_poll", **ids)["ok"]


@pytest.mark.parametrize("other_face", [(0, 1), (0.8, 0.6), (0.98, 0.2), (1, 0)])
def test_selected_account_must_win_against_other_people(setup_scan, other_face):
    store, runner, _ = setup_scan
    store.add_profile("Other", unit_vec(*other_face))
    if other_face == (1, 0):
        store.update_settings(match_margin=0)
    store.save()
    ids = start(setup_scan, OTHER)
    wait(setup_scan)
    result = request(setup_scan, "auth_poll", **ids)
    assert not result["success"] and "user" not in result and runner._fails == 1


def test_target_that_wins_by_too_little_is_ambiguous(setup_scan):
    store, _, _ = setup_scan
    store.add_profile("Other", unit_vec(0.99, 0.1))
    store.save()
    ids = start(setup_scan, WORK)
    wait(setup_scan)
    assert "身份不明确" in request(setup_scan, "auth_poll", **ids)["reason"]


def test_old_dll_only_accepts_independent_profiles(setup_scan):
    _, _, detector = setup_scan
    for face, success in ((unit_vec(1), False), (unit_vec(0, 1), True)):
        detector.face = FakeFace(face)
        assert request(setup_scan, "auth_start") == {"ok": True, "done": False}
        wait(setup_scan)
        resp = request(setup_scan, "auth_poll")
        assert resp["success"] is success and "secret_id" not in resp
        if success:
            assert resp["user"] == "Other"


@pytest.mark.parametrize("replace_templates", [True, False])
def test_case_only_enrollment_keeps_selected_account(setup_scan, replace_templates):
    store, _, detector = setup_scan
    original = account_links.login_target(store, OTHER)
    detector.face = FakeFace(unit_vec(0, 0, 1))
    with store.edit_profiles():
        store.add_profile("oTHER", detector.face.embedding, replace=replace_templates)

    ids = start(setup_scan, OTHER)
    wait(setup_scan)
    result = request(setup_scan, "auth_poll", **ids)
    assert result["success"] and result["user"] == "Other"
    assert account_links.login_target(store, OTHER) == original
    profiles = [p for p in store.list_profiles() if p.person_id == original.person_id]
    assert [p.name for p in profiles] == ["Other"] * (1 if replace_templates else 2)


def test_explicit_reenrollment_repairs_old_case_collision(setup_scan):
    store, _, detector = setup_scan
    original = account_links.login_target(store, OTHER)
    old = next(p for p in store._data["profiles"] if p["name"] == "Other")
    # An older writer created a second, independent identity with this spelling.
    store._data["profiles"].append({**old, "name": "OTHER", "person_id": "b" * 32})
    store.save()
    assert account_links.login_target(store.load(), OTHER) is None
    before = store.path.read_bytes()
    with pytest.raises(ValueError), store.edit_profiles():
        store.add_profile("other", unit_vec(0, 0, 1), replace=False)
    assert store.path.read_bytes() == before

    detector.face = FakeFace(unit_vec(0, 0, 1))
    with store.edit_profiles():
        store.add_profile("other", detector.face.embedding)
    ids = start(setup_scan, OTHER)
    wait(setup_scan)
    assert request(setup_scan, "auth_poll", **ids)["success"]
    assert account_links.login_target(store, OTHER) == original
    assert [p.name for p in store.list_profiles()] == ["Home", "Home", "Other"]


def test_different_windows_names_keep_separate_profiles(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.add_profile("Straße", unit_vec(1))
    store.add_profile("STRASSE", unit_vec(0, 1))
    first, second = store.list_profiles()
    assert first.person_id != second.person_id
    accounts = {HOME: account_links.LocalAccount("straße", HOME),
                OTHER: account_links.LocalAccount("Strasse", OTHER)}
    monkeypatch.setattr(account_links, "account_for_sid", lambda sid, **kw: accounts[sid])
    assert account_links.login_target(store, HOME).person_id == first.person_id
    assert account_links.login_target(store, OTHER).person_id == second.person_id


def test_unknown_pending_and_recreated_accounts_never_open_camera(setup_scan, monkeypatch):
    store, runner, detector = setup_scan
    monkeypatch.setattr(camera.Camera, "open", lambda *a, **kw: pytest.fail("unexpected camera access"))
    link, = store.account_links
    with store.edit_links() as save:
        save([replace(link, pending=True)])
    for sid, name in ((WORK, "Work"), (UNKNOWN, "Home"), (UNKNOWN, "Work"), (UNKNOWN, "Missing")):
        account = account_links.LocalAccount(name, sid)
        monkeypatch.setattr(account_links, "account_for_sid", lambda _sid, **kw: account)
        ids = start(setup_scan, sid)
        wait(setup_scan)
        assert not request(setup_scan, "auth_poll", **ids)["success"]
    assert runner._fails == detector.calls == 0


def test_new_selection_invalidates_an_unclaimed_success(setup_scan):
    _, _, detector = setup_scan
    first = start(setup_scan, WORK)
    wait(setup_scan)
    detector.face = FakeFace(unit_vec(0, 1))
    current = start(setup_scan, OTHER)
    assert not request(setup_scan, "auth_poll", **first)["ok"]
    wait(setup_scan)
    result = request(setup_scan, "auth_poll", **current)
    assert result["success"] and result["user"] == "Other" and "secret_id" not in result


def test_switch_during_capture_releases_camera_without_using_late_frame(setup_scan, monkeypatch):
    _, runner, detector = setup_scan
    reading, resume, released = threading.Event(), threading.Event(), threading.Event()
    def read(_camera):
        reading.set()
        assert resume.wait(3)
        return np.zeros((16, 16, 3), dtype=np.uint8)

    monkeypatch.setattr(camera.Camera, "read", read)
    monkeypatch.setattr(camera.Camera, "release", lambda self: released.set())
    ids = start(setup_scan, WORK)
    try:
        assert reading.wait(3)
        assert request(setup_scan, "auth_cancel", **ids)["ok"]
    finally:
        resume.set()
    wait(setup_scan)
    assert released.is_set() and detector.calls == runner._fails == 0
    assert not request(setup_scan, "auth_poll", **ids)["ok"]


@pytest.mark.parametrize("change", ["unlink", "remove_store", "rename", "expiry"])
def test_completed_result_rechecks_binding_and_freshness(setup_scan, monkeypatch, change):
    store, runner, _ = setup_scan
    ids = start(setup_scan, WORK)
    wait(setup_scan)
    if change == "unlink":
        with store.edit_links() as save:
            save([])
    elif change == "remove_store":
        store.path.unlink()
    elif change == "rename":
        monkeypatch.setattr(account_links, "account_for_sid", lambda sid, **kw: account_links.LocalAccount("New", sid))
    else:
        runner._active.finished_at -= service._RESULT_TTL_S + 1
    resp = request(setup_scan, "auth_poll", **ids)
    assert resp["done"] and not resp["success"] and "user" not in resp and "secret_id" not in resp
    assert resp["instruction"] == resp["reason"]


@pytest.mark.parametrize("cancel_first", [True, False])
def test_switch_during_inference_discards_old_scan_and_serializes_camera(setup_scan, monkeypatch, cancel_first):
    store, _, _ = setup_scan
    entered, release = threading.Event(), threading.Event()
    calls = []
    def recognize(detector, scan_store, *, target_person_id, cancelled, **kwargs):
        calls.append(target_person_id)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
            assert cancelled.is_set()
        return AuthResult(True, "ok", "Home", 1.0, biometric=True, person_id=target_person_id)
    monkeypatch.setattr(service, "authenticate_blocking", recognize)
    old = start(setup_scan, WORK)
    try:
        assert entered.wait(3)
        if cancel_first:
            assert request(setup_scan, "auth_cancel", **old)["ok"]
        skipped = start(setup_scan, OTHER)
        new = start(setup_scan, WORK)
        assert old != new and len(calls) == 1
        for invalid in (old, skipped):
            assert not request(setup_scan, "auth_poll", **invalid)["ok"]
            assert not request(setup_scan, "auth_cancel", **invalid)["ok"]
        assert not request(setup_scan, "auth_poll", **new)["done"]
    finally:
        release.set()
    wait(setup_scan)
    assert request(setup_scan, "auth_poll", **new)["user"] == "Work"
    assert calls == [store.list_profiles()[0].person_id] * 2


def test_switch_cannot_skip_lockout(setup_scan):
    store, runner, detector = setup_scan
    store.update_settings(lockout_max_fails=1)
    store.save()
    ids = start(setup_scan, OTHER)
    wait(setup_scan)
    assert not request(setup_scan, "auth_poll", **ids)["success"]
    ids = start(setup_scan, WORK)
    wait(setup_scan)
    assert "锁定" in request(setup_scan, "auth_poll", **ids)["reason"]
    assert runner._locked_until > 0 and detector.calls == 1


@pytest.mark.parametrize("cmd,fields", [
    ("auth_start", {"target_sid": None}), ("auth_start", {"target_sid": ""}),
    ("auth_start", {"target_sid": "Home"}), ("auth_start", {"sid": HOME}),
    ("auth_start", {"target_sid": "S-1-5-21-11-22-33-4294967296"}),
    ("auth_poll", {"target_sid": HOME}), ("auth_poll", {"scan_id": "f"*32}),
    ("auth_cancel", {}), ("auth_cancel", {"target_sid": HOME, "scan_id": None}),
])
def test_partial_requests_never_fall_back_to_global_scan(setup_scan, cmd, fields):
    assert not request(setup_scan, cmd, **fields)["ok"]
    assert setup_scan[1]._thread is None


def test_handshake_skips_store_and_diagnostic_ping_keeps_users(setup_scan, monkeypatch):
    store, _, detector = setup_scan
    full = service._handle({"cmd": "ping"}, detector, store)
    assert full.pop("users") == ["Home", "Other"]
    assert "account_scans" in full["capabilities"]
    monkeypatch.setattr(store, "load", lambda: pytest.fail("handshake read the face store"))
    assert service._handle({"cmd": "ping", "include_users": False}, detector, store) == full


def test_cli_verifies_selected_account(setup_scan, monkeypatch):
    store, _, detector = setup_scan
    monkeypatch.setattr(auth_client, "call", lambda req: service._handle(req, detector, store))
    assert auth_client.main(["scan", WORK]) == 0
    assert auth_client.main(["scan", OTHER]) == 2


def test_cli_does_not_start_unscoped_scan_on_old_service(monkeypatch):
    calls = []
    def old_service(req):
        calls.append(req)
        return {"ok": True, "protocol": 1}
    monkeypatch.setattr(auth_client, "call", old_service)
    assert auth_client.main(["scan", WORK]) == 1
    assert calls == [{"cmd": "ping", "include_users": False}]


def test_connected_sam_account_is_only_supported_for_independent_profile(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.add_profile("Home", unit_vec(1))
    w = account_links.win32security
    monkeypatch.setattr(w, "ConvertStringSidToSid", lambda sid: sid)
    monkeypatch.setattr(w, "LookupAccountSid", lambda server, sid: ("Home", "PC", w.SidTypeUser))
    monkeypatch.setattr(account_links.win32api, "GetComputerName", lambda: "PC")
    monkeypatch.setattr(account_links, "lookup_local_user", lambda name: (name, HOME))
    def connected_account(_name):
        raise account_links.LinkError("link_local_only")
    monkeypatch.setattr(account_links, "local_account", connected_account)
    assert account_links.login_target(store, HOME).account.name == "Home"
    assert account_links.login_target(store, OTHER) is None
    with store.edit_links() as save:
        save([AccountLink(store.list_profiles()[0].person_id, HOME, WORK, "Work", "a"*32, pending=False)])
    assert account_links.login_target(store, HOME) is None
