"""管理同一人脸档案与其他本机 Windows 账户的显式关联。"""
from __future__ import annotations

import ctypes
import uuid
from dataclasses import dataclass, replace

import pywintypes
import win32api
import win32security
import win32ts

from . import cred_vault
from .platform_backend import lookup_local_user
from .store import AccountLink, FaceStore


class LinkError(ValueError):
    """Messages are catalog keys. Never propagate credentials into the UI or logs."""


@dataclass(frozen=True)
class LocalAccount:
    name: str
    sid: str


@dataclass(frozen=True)
class LoginTarget:
    account: LocalAccount
    person_id: str
    secret_id: str | None = None


def account_for_sid(sid: str, *, independent: bool = False) -> LocalAccount | None:
    try:
        native = win32security.ConvertStringSidToSid(sid)
        name, domain, kind = win32security.LookupAccountSid(None, native)
        if kind != win32security.SidTypeUser or domain.casefold() != win32api.GetComputerName().casefold():
            return None
        # An existing standalone Microsoft-backed login uses its local SAM alias.
        # Sharing a profile still requires two ordinary local accounts.
        if independent:
            sam = lookup_local_user(name)
            account = LocalAccount(*sam) if sam else None
        else:
            account = local_account(name)
    except (LinkError, OSError, pywintypes.error):
        return None
    return account if account and account.sid == sid else None


def login_target(store: FaceStore, sid: str) -> LoginTarget | None:
    bound = any(sid in (link.owner_sid, link.target_sid) for link in store.account_links)
    account = account_for_sid(sid, independent=not bound)
    if account is None:
        return None
    for link in store.account_links:
        if link.target_sid == sid:
            return None if link.pending else LoginTarget(account, link.person_id, link.secret_id)
        if link.owner_sid == sid:
            return LoginTarget(account, link.person_id)
    # An older, independent profile only has a SAM name. A shared profile or a
    # reserved target name must never be reclaimed by a new account with that name.
    name = account.name.casefold()
    people = {p.person_id for p in store.list_profiles() if p.name.casefold() == name}
    if len(people) != 1 or any(link.person_id in people or link.target_name.casefold() == name
                               for link in store.account_links):
        return None
    return LoginTarget(account, people.pop())


def local_account(name: str) -> LocalAccount:
    if not name or any(ch in name for ch in ("\\", "/", "\0")):
        raise LinkError("link_local_only")
    # pywin32 does not expose USER_INFO_24. Its first field is a Win32 BOOL
    # indicating whether the local SAM identity is backed by an Internet account.
    info = ctypes.c_void_p()
    net = ctypes.windll.netapi32
    if net.NetUserGetInfo(None, name, 24, ctypes.byref(info)) != 0:
        raise LinkError("link_local_only")
    try:
        if ctypes.cast(info, ctypes.POINTER(ctypes.c_int))[0]:
            raise LinkError("link_local_only")
    finally:
        net.NetApiBufferFree(info)
    account = lookup_local_user(name)
    if account is None:
        raise LinkError("link_local_only")
    return LocalAccount(*account)


def session_account() -> LocalAccount:
    # The elevated process token can belong to a different administrator under UAC.
    session = win32ts.WTS_CURRENT_SESSION
    try:
        domain = win32ts.WTSQuerySessionInformation(None, session, win32ts.WTSDomainName)
        name = win32ts.WTSQuerySessionInformation(None, session, win32ts.WTSUserName)
    except pywintypes.error:
        raise LinkError("link_local_only") from None
    if domain.casefold() != win32api.GetComputerName().casefold():
        raise LinkError("link_local_only")
    return local_account(name)


def console_account_name() -> str:
    """Prefill the local desktop user's SAM name even after elevation with another account."""
    try:
        return session_account().name
    except (LinkError, OSError, pywintypes.error):
        # Keep the existing single-account path for Microsoft/domain accounts.
        return cred_vault.current_user()


def verify(account: LocalAccount, password: str) -> None:
    if not password or "\0" in password:
        raise LinkError("link_verify_failed")
    try:
        token = win32security.LogonUser(account.name, ".", password,
                                       win32security.LOGON32_LOGON_INTERACTIVE,
                                       win32security.LOGON32_PROVIDER_DEFAULT)
        try:
            sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
            if win32security.ConvertSidToStringSid(sid) != account.sid:
                raise LinkError("link_verify_failed")
        finally:
            token.Close()
    except win32security.error:
        raise LinkError("link_verify_failed") from None


def _owner(store: FaceStore, person_id: str) -> LocalAccount:
    owner = session_account()
    existing = {link.owner_sid for link in store.account_links if link.person_id == person_id}
    if existing:
        permitted = existing == {owner.sid}
    else:
        matching = {p.person_id for p in store.list_profiles()
                    if p.name.casefold() == owner.name.casefold()}
        permitted = matching == {person_id}
    if not permitted:
        raise LinkError("link_wrong_owner")
    return owner


def link_account(store: FaceStore, person_id: str, owner_password: str,
                 target_name: str, target_password: str) -> None:
    target = local_account(target_name)
    with store.edit_links() as persist:
        owner = _owner(store, person_id)
        links = store.account_links
        if owner.sid == target.sid or any(
            target.sid in (link.owner_sid, link.target_sid) or link.target_sid == owner.sid
            for link in links
        ):
            raise LinkError("link_already_used")
        if any(p.name.casefold() == target.name.casefold() for p in store.list_profiles()):
            raise LinkError("link_existing_profile")
        verify(owner, owner_password)
        verify(target, target_password)
        pending = AccountLink(person_id, owner.sid, target.sid, target.name,
                              uuid.uuid4().hex, pending=True)
        persist((*links, pending))
        try:
            cred_vault.write_link_password(pending.secret_id, target_password)
            persist((*links, replace(pending, pending=False)))
        except Exception:
            # A crash here also leaves a durable, inactive record for the next cleanup.
            cred_vault.write_link_password(pending.secret_id, None)
            persist(links)
            raise


def unlink_account(store: FaceStore, person_id: str, owner_password: str, target_sid: str) -> None:
    with store.edit_links() as persist:
        owner = _owner(store, person_id)
        links = store.account_links
        target = next((link for link in links if link.person_id == person_id
                       and link.target_sid == target_sid), None)
        if target is None:
            raise LinkError("link_wrong_owner")
        verify(owner, owner_password)
        others = tuple(link for link in links if link != target)
        persist((*others, replace(target, pending=True)))
        cred_vault.write_link_password(target.secret_id, None)
        persist(others)


def recover_pending(store: FaceStore) -> None:
    if any(link.pending for link in store.account_links):
        with store.edit_links() as persist:
            for link in store.account_links:
                if link.pending:
                    cred_vault.write_link_password(link.secret_id, None)
                    persist(item for item in store.account_links if item != link)
