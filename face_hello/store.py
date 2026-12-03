"""人脸库:静态加密落盘。

存特征向量(非照片)+ 元数据(录入日期、renew_days)+ 设置。
加密走 `platform_backend`(Windows = DPAPI 机器范围:同机任意账户含 SYSTEM 服务可解、
换机不可解;存的是特征向量,机器范围暴露面可接受)。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import io
import json
import math
import os
import pickle
import re
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from . import config
from .platform_backend import lookup_local_user, protect as _protect, same_account_name, unprotect as _unprotect

_FORMAT_MAGIC = b"FACEHELLO2\n"
_MAX_STORE_BYTES = 16 * 1024 * 1024
_MAX_PROFILES = 1000
_EMBEDDING_SIZE = 512
_LOCAL_SID = re.compile(r"S-1-5-21-(?:[0-9]{1,10}-){3}[0-9]{1,10}")


def is_local_sid(value) -> bool:
    if not isinstance(value, str) or not _LOCAL_SID.fullmatch(value):
        return False
    return all(str(int(part)) == part and int(part) <= 0xFFFFFFFF for part in value.split("-")[4:])


@dataclass(frozen=True)
class AccountLink:
    person_id: str
    owner_sid: str
    target_sid: str
    target_name: str
    secret_id: str  # Unique to this binding, including across dev and installed stores.
    pending: bool  # A pending secret may need cleanup. It never authorizes login.


def _legacy_person_id(name: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "FaceHello/profile/" + name).hex


def _validate_links(raw, people: dict[str, str]) -> list[AccountLink]:
    if not isinstance(raw, list) or len(raw) > _MAX_PROFILES:
        raise ValueError("invalid account links")
    owners = {}
    targets = set()
    secrets = set()
    links = []
    for item in raw:
        link = AccountLink(**item)
        if (link.person_id not in people or not is_local_sid(link.owner_sid)
                or not is_local_sid(link.target_sid) or type(link.pending) is not bool
                or not isinstance(link.target_name, str) or not link.target_name
                or len(link.target_name) > 256 or "\0" in link.target_name
                or not re.fullmatch(r"[0-9a-f]{32}", link.secret_id) or link.secret_id in secrets
                or link.target_sid in targets
                or owners.setdefault(link.owner_sid, link.person_id) != link.person_id):
            raise ValueError("invalid account link")
        targets.add(link.target_sid)
        secrets.add(link.secret_id)
        links.append(link)
    if targets.intersection(owners) or len(set(owners.values())) != len(owners):
        raise ValueError("conflicting account links")
    return links

_LEGACY_GLOBALS = {
    ("datetime", "date"): _dt.date,
    ("numpy", "dtype"): np.dtype,
    ("numpy", "ndarray"): np.ndarray,
    ("numpy.core.multiarray", "_reconstruct"): np.core.multiarray._reconstruct,
    ("numpy._core.multiarray", "_reconstruct"): np.core.multiarray._reconstruct,
    ("numpy.core.multiarray", "scalar"): np.core.multiarray.scalar,
    ("numpy._core.multiarray", "scalar"): np.core.multiarray.scalar,
}


def _clean_label(label: str) -> str:
    return str(label or "").strip()[:config.TEMPLATE_LABEL_MAX_LENGTH]


class _LegacyUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        allowed = _LEGACY_GLOBALS.get((module, name))
        if allowed is None:
            raise pickle.UnpicklingError(f"unsupported legacy type: {module}.{name}")
        return allowed


def _valid_setting(key: str, value) -> bool:
    if key not in config.DEFAULTS:
        return False
    default = config.DEFAULTS[key]
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    return isinstance(value, type(default))


def _normalize_data(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("invalid face store root")
    settings = data.get("settings", {})
    profiles = data.get("profiles", [])
    if not isinstance(settings, dict) or not isinstance(profiles, list):
        raise ValueError("invalid face store structure")
    if len(profiles) > _MAX_PROFILES:
        raise ValueError("too many face profiles")

    clean_settings = {
        key: value for key, value in settings.items()
        if isinstance(key, str) and _valid_setting(key, value)
    }
    clean_profiles = []
    people = {}
    names = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("invalid face profile")
        name = profile.get("name")
        if not isinstance(name, str) or not name or len(name) > 256 or "\0" in name:
            raise ValueError("invalid profile name")
        person_id = profile.get("person_id") or _legacy_person_id(name)
        if (not isinstance(person_id, str) or not re.fullmatch(r"[0-9a-f]{32}", person_id)
                or people.setdefault(person_id, name) != name
                or names.setdefault(name, person_id) != person_id):
            raise ValueError("invalid profile identity")
        raw_embedding = profile.get("embedding")
        embedding = np.asarray(raw_embedding)
        if embedding.dtype.kind not in "fiu" or embedding.shape != (_EMBEDDING_SIZE,):
            raise ValueError("invalid face embedding")
        embedding = embedding.astype(np.float32, copy=False)
        if not np.isfinite(embedding).all():
            raise ValueError("invalid face embedding values")
        enroll_date = profile.get("enroll_date")
        if isinstance(enroll_date, str):
            enroll_date = _dt.date.fromisoformat(enroll_date)
        if not isinstance(enroll_date, _dt.date):
            raise ValueError("invalid enrollment date")
        renew_days = profile.get("renew_days")
        if (
            not isinstance(renew_days, int)
            or isinstance(renew_days, bool)
            or not 1 <= renew_days <= 36500
        ):
            raise ValueError("invalid renewal period")
        label = profile.get("label", "")
        if not isinstance(label, str):
            raise ValueError("invalid profile label")
        clean_profiles.append(
            {
                "name": name,
                "person_id": person_id,
                "embedding": embedding,
                "enroll_date": enroll_date,
                "renew_days": renew_days,
                "label": _clean_label(label),
            }
        )
    links = _validate_links(data.get("account_links", []), people)
    return {"settings": clean_settings, "profiles": clean_profiles, "account_links": links}


def _encode_data(data: dict) -> bytes:
    normalized = _normalize_data({**data, "account_links": [asdict(link) for link in data["account_links"]]})
    serializable = {
        # An old writer must refuse a store containing bindings it cannot preserve.
        "schema_version": 3 if normalized["account_links"] else 2,
        "account_links": [asdict(link) for link in normalized["account_links"]],
        "settings": normalized["settings"],
        "profiles": [
            {
                **profile,
                "embedding": profile["embedding"].tolist(),
                "enroll_date": profile["enroll_date"].isoformat(),
            }
            for profile in normalized["profiles"]
        ],
    }
    payload = json.dumps(
        serializable, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
    return _FORMAT_MAGIC + payload


def _decode_data(raw: bytes) -> dict:
    if raw.startswith(_FORMAT_MAGIC):
        data = json.loads(raw[len(_FORMAT_MAGIC):].decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("invalid face store root")
        if data.get("schema_version") not in (2, 3):
            raise ValueError("unsupported face store version")
        if data["schema_version"] == 3 and not data.get("account_links"):
            raise ValueError("missing account links")
    else:
        data = _LegacyUnpickler(io.BytesIO(raw)).load()
    return _normalize_data(data)


@dataclass
class Profile:
    name: str
    embedding: np.ndarray
    enroll_date: _dt.date
    renewal_interval_days: int
    label: str = ""
    person_id: str = ""

    @property
    def recommended_renewal_date(self) -> _dt.date:
        return self.enroll_date + _dt.timedelta(days=self.renewal_interval_days)

    @property
    def renewal_due(self) -> bool:
        return _dt.date.today() > self.recommended_renewal_date

    @property
    def days_until_renewal(self) -> int:
        return (self.recommended_renewal_date - _dt.date.today()).days


class FaceStore:
    """加密人脸库的读写。结构:{'settings': {...}, 'profiles': [dict, ...]}。"""

    def __init__(self, path: Path = config.FACE_STORE):
        self.path = path
        self._data: dict = {"settings": {}, "profiles": [], "account_links": []}
        self._revision: bytes | None = None

    # ---- 持久化 ----
    def load(self) -> "FaceStore":
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            if self._revision is not None:
                self._data = {"settings": {}, "profiles": [], "account_links": []}
                self._revision = None
            return self
        if len(blob) > _MAX_STORE_BYTES:
            raise ValueError("face store is too large")
        self._data = _decode_data(_unprotect(blob))
        self._revision = hashlib.sha256(blob).digest()
        return self

    def save(self) -> None:
        with self._writer():
            self._write_data(self._data)

    def is_current(self) -> bool:
        try:
            return hashlib.sha256(self.path.read_bytes()).digest() == self._revision
        except FileNotFoundError:
            return self._revision is None

    @contextmanager
    def _writer(self):
        """Serialize writers across Windows sessions, including the two LSA checkpoints."""
        config.ensure_dirs()
        with self.path.with_suffix(self.path.suffix + ".lock").open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            if not self.is_current():
                raise OSError("Face store changed; reopen the console")
            yield  # Closing the handle releases the lock, including on process exit.

    def _write_data(self, data: dict) -> None:
        blob = _protect(_encode_data(data))
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._revision = hashlib.sha256(blob).digest()
            self._data = data
        finally:
            if tmp.exists():
                tmp.unlink()

    @property
    def account_links(self) -> tuple[AccountLink, ...]:
        return tuple(self._data["account_links"])

    @contextmanager
    def edit_profiles(self):
        with self._writer():
            previous = self._data
            self._data = {**previous, "profiles": [p.copy() for p in previous["profiles"]]}
            try:
                yield
                self._write_data(self._data)
            except Exception:
                self._data = previous
                raise

    @contextmanager
    def edit_links(self):
        """Publish each binding checkpoint only after the atomic file replacement succeeds."""
        def persist(links):
            self._write_data({**self._data, "account_links": list(links)})

        with self._writer():
            yield persist

    def profile_protected(self, name: str) -> bool:
        if not self.account_links:
            return False
        people = {p.person_id for p in self.list_profiles(account_name=name)}
        if any(link.person_id in people or same_account_name(link.target_name, name)
               for link in self.account_links):
            return True
        try:
            account = lookup_local_user(name)
        except OSError:
            return True  # Cannot exclude a renamed linked account.
        return account is not None and any(
            account[1] in (link.owner_sid, link.target_sid) for link in self.account_links
        )

    # ---- 设置 ----
    def get_settings(self) -> dict:
        """DEFAULTS 叠加已持久化的覆盖项。"""
        merged = dict(config.DEFAULTS)
        saved = self._data.get("settings", {})
        merged.update(saved)
        # 旧版用非空串流地址表示选择了网络摄像头。
        if "camera_source_mode" not in saved and str(merged["camera_url"]).strip():
            merged["camera_source_mode"] = "stream"
        return merged

    def update_settings(self, **kw) -> None:
        self._data.setdefault("settings", {}).update(kw)

    # ---- 人脸 ----
    def add_profile(self, name: str, embedding: np.ndarray, renew_days: int | None = None,
                    replace: bool = True, label: str = "") -> None:
        """replace=True(默认):同名覆盖(重新录入 / 定期换脸)。
        replace=False:同名追加一条模板(补录角度),超过 max_templates_per_name 按 FIFO 丢最早。"""
        if self.profile_protected(name):
            raise ValueError("unlink accounts before changing face templates")
        matches = self.list_profiles(account_name=name)
        spellings = {p.name for p in matches}
        if not replace and len(spellings) > 1:
            raise ValueError("re-enroll to replace conflicting profiles")
        if matches:
            name = matches[0].name
            person_id = matches[0].person_id
        else:
            person_id = uuid.uuid4().hex
        if renew_days is None:
            renew_days = self.get_settings()["renew_days"]
        if replace:
            self._data["profiles"] = [p for p in self._data["profiles"] if p["name"] not in spellings]
        self._data["profiles"].append(
            {
                "name": name,
                "person_id": person_id,
                "embedding": np.asarray(embedding, dtype=np.float32),
                "enroll_date": _dt.date.today(),
                "renew_days": int(renew_days),
                "label": _clean_label(label),
            }
        )
        if not replace:
            self._enforce_template_cap(name)

    def _enforce_template_cap(self, name: str) -> None:
        """同名模板数超上限时,按出现顺序丢最早的若干条(profiles 是时间序,先出现=最早)。"""
        cap = self.get_settings()["max_templates_per_name"]
        drop = sum(1 for p in self._data["profiles"] if p["name"] == name) - cap
        if drop <= 0:
            return
        kept: list[dict] = []
        for p in self._data["profiles"]:
            if p["name"] == name and drop > 0:
                drop -= 1  # 丢掉这条(最早的)
                continue
            kept.append(p)
        self._data["profiles"] = kept

    def remove_profile(self, name: str) -> None:
        if self.profile_protected(name):
            raise ValueError("unlink accounts before changing face templates")
        self._data["profiles"] = [p for p in self._data["profiles"] if p["name"] != name]

    def remove_template(self, name: str, index: int) -> None:
        """删除该 name 下第 index 条模板(0-based,按录入顺序)。越界则 no-op。

        删到该名最后一条 → 该用户自然从库中消失(等同未录入)。
        """
        if self.profile_protected(name):
            raise ValueError("unlink accounts before changing face templates")
        positions = [i for i, p in enumerate(self._data["profiles"]) if p["name"] == name]
        if 0 <= index < len(positions):
            del self._data["profiles"][positions[index]]

    def set_template_label(self, name: str, index: int, label: str) -> None:
        """设置该 name 下第 index 条模板的管理标签。越界则 no-op。"""
        positions = [i for i, p in enumerate(self._data["profiles"]) if p["name"] == name]
        if 0 <= index < len(positions):
            self._data["profiles"][positions[index]]["label"] = _clean_label(label)

    def list_profiles(self, *, account_name: str | None = None) -> list[Profile]:
        return [
            Profile(
                name=p["name"],
                embedding=p["embedding"],
                enroll_date=p["enroll_date"],
                renewal_interval_days=p["renew_days"],
                label=_clean_label(p.get("label", "")),
                person_id=p.get("person_id") or _legacy_person_id(p["name"]),
            )
            for p in self._data["profiles"]
            if account_name is None or same_account_name(p["name"], account_name)
        ]

    def embeddings(self) -> list[np.ndarray]:
        return [p["embedding"] for p in self._data["profiles"]]

    def is_empty(self) -> bool:
        return not self._data["profiles"]
