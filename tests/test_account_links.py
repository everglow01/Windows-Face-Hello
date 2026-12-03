"""Local account binding. Windows credentials and LSA are fakes in these tests."""
import json
import os
from dataclasses import replace
from unittest.mock import Mock

import pytest

import uninstall_cleanup
from conftest import unit_vec
from face_hello import account_links as api, store as storage
from face_hello.store import FaceStore


OWNER = api.LocalAccount("Home", "S-1-5-21-1-2-3-1001")
WORK = api.LocalAccount("Work", "S-1-5-21-1-2-3-1002")


@pytest.fixture
def gallery(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "_protect", lambda data: data)
    monkeypatch.setattr(storage, "_unprotect", lambda data: data)
    store = FaceStore(tmp_path / "faces.dat")
    store.add_profile(OWNER.name, unit_vec(1))
    store.add_profile(OWNER.name, unit_vec(0, 1), replace=False)
    store.save()
    monkeypatch.setattr(api, "session_account", lambda: OWNER)
    monkeypatch.setattr(api, "local_account", lambda name: {a.name: a for a in (OWNER, WORK)}[name])
    def verify(account, password):
        if password != "test-pass-" + account.name:
            raise api.LinkError("link_verify_failed")

    secrets = {}
    def write(key, value):
        if value is None:
            secrets.pop(key, None)
        else:
            secrets[key] = value

    monkeypatch.setattr(api, "verify", verify)
    monkeypatch.setattr(api.cred_vault, "write_link_password", write)
    return store, store.list_profiles()[0].person_id, secrets


def bind(store, person):
    api.link_account(store, person, "test-pass-Home", WORK.name, "test-pass-Work")


def test_old_store_is_read_only_until_save_and_keeps_distinct_people(gallery):
    store, _, _ = gallery
    store.add_profile("Other", unit_vec(1))
    store.save()
    raw = json.loads(store.path.read_bytes().split(b"\n", 1)[1])
    del raw["account_links"]
    for profile in raw["profiles"]:
        del profile["person_id"]
    original = storage._FORMAT_MAGIC + json.dumps(raw).encode()
    store.path.write_bytes(original)
    loaded = FaceStore(store.path).load()
    ids = [p.person_id for p in loaded.list_profiles()]
    assert ids[0] == ids[1] != ids[2]
    assert not loaded.account_links and store.path.read_bytes() == original
    loaded.add_profile(OWNER.name, unit_vec(1))
    loaded.save()
    assert FaceStore(store.path).load().list_profiles()[-1].person_id == ids[0]


def test_bind_unlink_keeps_templates_and_ordinary_credentials(gallery, monkeypatch):
    store, person, secrets = gallery
    monkeypatch.setattr(api.cred_vault, "clear_password", lambda *_: pytest.fail("legacy secret"))
    bind(store, person)
    loaded = FaceStore(store.path).load()
    link, = loaded.account_links
    assert (link.person_id, link.owner_sid, link.target_sid) == (person, OWNER.sid, WORK.sid)
    assert not link.pending and secrets == {link.secret_id: "test-pass-Work"}
    assert b"test-pass-" not in store.path.read_bytes()
    monkeypatch.setattr(storage, "lookup_local_user", lambda name: (name, WORK.sid))
    assert loaded.profile_protected("RenamedWork")
    for change in (lambda: loaded.add_profile("HOME", unit_vec(1)),
                   lambda: loaded.add_profile("work", unit_vec(1)),
                   lambda: loaded.remove_template("Home", 0), lambda: loaded.remove_profile("Home")):
        with pytest.raises(ValueError, match="unlink"):
            change()
    with pytest.raises(api.LinkError, match="link_already_used"):
        bind(loaded, person)
    with pytest.raises(api.LinkError, match="verify"):
        api.unlink_account(loaded, person, "", WORK.sid)
    # An account renamed by Windows retains its SID and can revoke the old link.
    renamed = replace(OWNER, name="NewHome")
    monkeypatch.setattr(api, "session_account", lambda: renamed)
    api.unlink_account(loaded, person, "test-pass-NewHome", WORK.sid)
    assert not secrets and not FaceStore(store.path).load().account_links
    assert [p.person_id for p in loaded.list_profiles()] == [person, person]


@pytest.mark.parametrize("source,target", [("wrong", "test-pass-Work"), ("test-pass-Home", "wrong")])
def test_bad_password_never_writes(gallery, source, target):
    store, person, secrets = gallery
    before = store.path.read_bytes()
    with pytest.raises(api.LinkError, match="verify"):
        api.link_account(store, person, source, WORK.name, target)
    assert not secrets and store.path.read_bytes() == before


def test_existing_profiles_self_link_and_wrong_session(gallery, monkeypatch):
    store, person, secrets = gallery
    store.add_profile("work", unit_vec(1))
    store.save()
    before = store.path.read_bytes()
    with pytest.raises(api.LinkError, match="link_existing_profile"):
        bind(store, person)
    with pytest.raises(api.LinkError, match="link_already_used"):
        api.link_account(store, person, "", OWNER.name, "")
    monkeypatch.setattr(api, "session_account", lambda: WORK)
    with pytest.raises(api.LinkError, match="link_wrong_owner"):
        bind(store, person)
    assert not secrets and store.path.read_bytes() == before


def test_another_session_cannot_overwrite_or_resurrect_link(gallery):
    store, person, _ = gallery
    stale = FaceStore(store.path).load()
    bind(store, person)
    with pytest.raises(OSError, match="reopen"):
        stale.save()
    previously_linked = FaceStore(store.path).load()
    api.unlink_account(store, person, "test-pass-Home", WORK.sid)
    with pytest.raises(OSError, match="reopen"):
        previously_linked.save()
    assert not FaceStore(store.path).load().account_links


def test_recreated_owner_name_cannot_revoke_existing_binding(gallery, monkeypatch):
    store, person, secrets = gallery
    bind(store, person)
    new_account = replace(OWNER, sid="S-1-5-21-1-2-3-1007")
    monkeypatch.setattr(api, "session_account", lambda: new_account)
    with pytest.raises(api.LinkError, match="wrong_owner"):
        api.unlink_account(store, person, "test-pass-Home", WORK.sid)
    assert len(secrets) == 1 and not store.account_links[0].pending


def test_failed_activation_rolls_back_new_secret(gallery, monkeypatch):
    store, person, secrets = gallery
    write = store._write_data
    def fail_activation(data):
        if any(not link.pending for link in data["account_links"]):
            raise OSError("disk full")
        write(data)
    monkeypatch.setattr(store, "_write_data", fail_activation)
    with pytest.raises(OSError, match="disk full"):
        bind(store, person)
    assert not secrets and not FaceStore(store.path).load().account_links
    assert not store.account_links


@pytest.mark.parametrize("when", ["link", "unlink"])
def test_reopen_recovers_incomplete_credential_cleanup(gallery, monkeypatch, when):
    store, person, secrets = gallery
    write = api.cred_vault.write_link_password
    if when == "unlink":
        bind(store, person)
    def fail(key, password):
        if when == "link" and password is not None:
            write(key, password)
        raise OSError("LSA unavailable")
    monkeypatch.setattr(api.cred_vault, "write_link_password", fail)
    with pytest.raises(OSError, match="LSA unavailable"):
        if when == "link":
            bind(store, person)
        else:
            api.unlink_account(store, person, "test-pass-Home", WORK.sid)
    reopened = FaceStore(store.path).load()
    assert len(reopened.account_links) == 1 and reopened.account_links[0].pending
    monkeypatch.setattr(api.cred_vault, "write_link_password", write)
    api.recover_pending(reopened)
    api.recover_pending(reopened)
    assert not secrets and not FaceStore(store.path).load().account_links


def test_windows_verification_checks_returned_sid_and_closes_token(monkeypatch):
    token = Mock()
    login = Mock(return_value=token)
    monkeypatch.setattr(api.win32security, "LogonUser", login)
    monkeypatch.setattr(api.win32security, "GetTokenInformation", lambda *a: (WORK.sid, 0))
    monkeypatch.setattr(api.win32security, "ConvertSidToStringSid", str)
    api.verify(WORK, "synthetic")
    with pytest.raises(api.LinkError, match="verify"):
        api.verify(OWNER, "synthetic")
    assert token.Close.call_count == 2 and login.call_args.args[1] == "."


def test_alternate_uac_admin_is_not_the_session_owner(monkeypatch):
    monkeypatch.setattr(api.win32api, "GetComputerName", lambda: "PC")
    monkeypatch.setattr(api.win32api, "GetUserName", lambda: "ElevatedAdmin")
    fields = {api.win32ts.WTSUserName: OWNER.name, api.win32ts.WTSDomainName: "PC"}
    monkeypatch.setattr(api.win32ts, "WTSQuerySessionInformation", lambda a, b, k: fields[k])
    lookup = Mock(return_value=OWNER)
    monkeypatch.setattr(api, "local_account", lookup)
    assert api.session_account() == OWNER
    lookup.assert_called_once_with(OWNER.name)
    assert api.console_account_name() == OWNER.name
    fields[api.win32ts.WTSDomainName] = "DOMAIN"
    with pytest.raises(api.LinkError, match="local_only"):
        api.session_account()


def test_uninstall_clears_active_and_pending_credentials(gallery, monkeypatch):
    store, person, secrets = gallery
    bind(store, person)
    link, = store.account_links
    pending = replace(link, target_sid="S-1-5-21-1-2-3-1003", target_name="Spare",
                      secret_id="f"*32, pending=True)
    with store.edit_links() as persist:
        persist((link, pending))
    secrets[pending.secret_id] = "test-pass-Spare"
    monkeypatch.setattr(uninstall_cleanup, "FaceStore", lambda: FaceStore(store.path))
    monkeypatch.setattr(uninstall_cleanup.config, "FACE_STORE", store.path)
    monkeypatch.setattr(api.cred_vault, "current_user", lambda: OWNER.name)
    cleared = []
    monkeypatch.setattr(api.cred_vault, "clear_password", cleared.append)
    assert uninstall_cleanup.main() == 0
    assert not secrets and set(cleared) == {"Home", "Work", "Spare"}
    assert not store.path.exists()


def test_enrollment_page_links_and_unlinks_through_dialog(gallery, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox
    from app import main

    app = QApplication.instance() or QApplication([])
    store, _, secrets = gallery
    tab = main.EnrollTab(object(), store)
    tab.table.selectRow(0)
    monkeypatch.setattr(main, "_is_admin", lambda: True)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    seen = []
    def exercise(dialog):
        dialog.show()
        app.processEvents()
        seen.append(dialog)
        assert dialog.owner_pwd.echoMode() == dialog.target_pwd.echoMode() == QLineEdit.Password
        dialog.owner_pwd.setText("test-pass-Home")
        dialog.target_name.setText(WORK.name)
        dialog.target_pwd.setText("test-pass-Work")
        dialog.add_btn.click()
        assert dialog.linked.currentData() == WORK.sid and len(secrets) == 1
        assert not dialog.owner_pwd.text() and not dialog.target_pwd.text()
        dialog.owner_pwd.setText("test-pass-Home")
        dialog.remove_btn.click()
        assert dialog.linked.count() == 0 and not secrets
        dialog.close()
    # Calling the Qt slot directly lets assertions propagate back to pytest.
    monkeypatch.setattr(main.AccountDialog, "exec", exercise)
    assert tab.links_btn.isEnabled()
    tab._manage_links()
    assert len(seen) == 1 and not warnings
    tab.close()


@pytest.mark.parametrize("unreadable", [False, True])
def test_export_hides_linked_and_historical_accounts(gallery, monkeypatch, tmp_path, unreadable):
    import zipfile
    from datetime import datetime
    from types import SimpleNamespace

    from app import main
    from face_hello import diagnostics

    store, person, _ = gallery
    console_store = FaceStore(store.path).load()
    bind(store, person)
    link, = store.account_links
    with store.edit_links() as save:
        save([link, replace(link, target_sid="S-1-5-21-1-2-3-1003", target_name="Spare Desk",
                            secret_id="b" * 32, pending=True)])
    report = diagnostics.DiagnosticReport(datetime(2026, 1, 1), "development", "Admin", False)
    report.items.append(diagnostics.DiagnosticItem("Accounts", "ok", "Home WORK Spare Desk Old Alias"))
    for i, name in enumerate(("service.log", "service.log.1", "service.log.2", "service.log.3")):
        (tmp_path / name).write_text(f"{i}: work Spare Desk Old Alias\n", encoding="utf-8")
    with (tmp_path / "service.log.3").open("a", encoding="utf-8") as log:
        log.write("认证通过 user=Old Alias similarity=0.9876\n")
        log.write("认证通过 user=Pass similarity=0.7890\npassword=fixture-value\n")
    output = tmp_path / "report.zip"
    monkeypatch.setattr(diagnostics.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main.QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    monkeypatch.setattr(main.QMessageBox, "information", lambda *_: None)
    warnings = []
    monkeypatch.setattr(main.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    if unreadable:
        store.path.write_bytes(b"invalid gallery")
    main.ServiceTab._export_diagnostics(SimpleNamespace(store=console_store, diag_report=report))
    if unreadable:
        assert warnings and not output.exists()
        return
    with zipfile.ZipFile(output) as bundle:
        assert len(bundle.namelist()) == 5
        for name in bundle.namelist():
            content = bundle.read(name).decode().casefold()
            assert not any(user in content for user in ("home", "work", "spare desk", "old alias", "fixture-value"))
        assert "similarity=0.9876" in bundle.read("logs/service.log.3").decode()
