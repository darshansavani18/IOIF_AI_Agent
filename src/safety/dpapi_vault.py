"""Zero-dependency Windows DPAPI encrypted secret vault (user + machine bound).

Uses Windows `crypt32.dll` (`CryptProtectData` / `CryptUnprotectData`) via stdlib `ctypes`
so API keys stored in `D:\\IOIF\\secrets.dpapi.json` cannot be decrypted by other Windows
accounts, other PCs, or accidental Git commits / plaintext file leaks.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Final

DEFAULT_DPAPI_VAULT_PATH: Final[Path] = Path(
    os.environ.get("IOIF_VAULT_PATH", r"D:\IOIF\secrets.dpapi.json")
)
_CRYPTPROTECT_UI_FORBIDDEN: Final[int] = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def is_dpapi_available() -> bool:
    """Return True when running on Windows with native DPAPI (`crypt32.dll`)."""
    return sys.platform == "win32"


def dpapi_encrypt(plaintext: str) -> str:
    """Encrypt UTF-8 plaintext with Windows DPAPI and return a Base64 ciphertext string."""
    if not is_dpapi_available():
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "IOIF-Desktop Secret",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData failed with error {ctypes.GetLastError()}.")
    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return base64.b64encode(encrypted).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(ciphertext_b64: str) -> str:
    """Decrypt a Base64 DPAPI ciphertext created under the same Windows user account."""
    if not is_dpapi_available():
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    raw = base64.b64decode(ciphertext_b64.encode("ascii"), validate=True)
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData failed with error {ctypes.GetLastError()}.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(out_blob.pbData)


class DpapiSecretVault:
    """Thread-safe JSON-backed Windows DPAPI secret store (atomic `.tmp -> replace`)."""

    def __init__(self, vault_path: Path | None = None) -> None:
        self._path = Path(vault_path) if vault_path is not None else DEFAULT_DPAPI_VAULT_PATH
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _read_store(self) -> dict[str, str]:
        if not self._path.is_file():
            return {}
        try:
            raw: Any = json.loads(self._path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
        except Exception:
            pass
        return {}

    def _write_store(self, data: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self._path)

    def set_secret(self, name: str, value: str) -> None:
        key = name.strip()
        if not key or not value.strip():
            raise ValueError("Secret name and value must be non-empty.")
        encrypted = dpapi_encrypt(value.strip())
        with self._lock:
            store = self._read_store()
            store[key] = encrypted
            self._write_store(store)

    def get_secret(self, name: str) -> str | None:
        key = name.strip()
        with self._lock:
            store = self._read_store()
        ct = store.get(key)
        if not ct:
            return None
        return dpapi_decrypt(ct)

    def delete_secret(self, name: str) -> bool:
        key = name.strip()
        with self._lock:
            store = self._read_store()
            if key not in store:
                return False
            del store[key]
            self._write_store(store)
            return True

    def list_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._read_store().keys())

    def load_into_env(self, *, override: bool = False) -> int:
        """Decrypt all stored keys into `os.environ` without ever printing raw values."""
        if not is_dpapi_available():
            return 0
        with self._lock:
            store = self._read_store()
        loaded = 0
        for name, ct in store.items():
            if not override and name in os.environ and os.environ[name].strip():
                continue
            try:
                os.environ[name] = dpapi_decrypt(ct)
                loaded += 1
            except Exception:
                continue
        return loaded
