"""Windows-safe canonical sandbox path guard (IOIF Invariant I3)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Final

from ioif.errors import SandboxViolationError

_DRIVE_COLON_RE: Final = re.compile(r"^[A-Za-z]:")
_DEVICE_PREFIXES: Final = ("\\\\.\\", "//./", "\\\\?\\GLOBALROOT", "//?/GLOBALROOT")
_PROTECTED_OS_PARTS: Final[tuple[str, ...]] = (
    "\\windows",
    "\\program files",
    "\\program files (x86)",
    "\\system volume information",
    "\\recovery",
    "\\$recycle.bin",
)


def _strip_extended_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\") or raw.startswith("//?/UNC/"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\") or raw.startswith("//?/"):
        return raw[4:]
    return raw


def _is_unc(raw: str) -> bool:
    normalized = raw.replace("/", "\\")
    return normalized.startswith("\\\\") and not normalized.startswith("\\\\?\\")


def _has_ntfs_ads(raw: str) -> bool:
    """Detect NTFS Alternate Data Streams (e.g. file.txt:hidden) beyond drive letter."""
    cleaned = _strip_extended_prefix(raw)
    tail = cleaned[2:] if _DRIVE_COLON_RE.match(cleaned) else cleaned
    return ":" in tail


def _norm_path(path: Path) -> Path:
    return Path(os.path.normcase(os.path.realpath(path)))


class SandboxGuard:
    """Enforces that all filesystem targets resolve canonically inside `root`."""

    def __init__(self, root: Path | str, *, create_root: bool = False) -> None:
        raw_root = str(root)
        if not raw_root or "\x00" in raw_root:
            raise SandboxViolationError("Sandbox root must be a non-empty path without null bytes.")
        if raw_root.startswith(_DEVICE_PREFIXES):
            raise SandboxViolationError(
                f"Device namespace is not allowed as sandbox root: {raw_root}"
            )

        root_path = Path(raw_root).expanduser()
        if create_root:
            root_path.mkdir(parents=True, exist_ok=True)

        self._root: Path = Path(os.path.realpath(root_path))
        self._root_norm: Path = Path(os.path.normcase(str(self._root)))
        self._root_is_unc: bool = _is_unc(str(self._root))

    @property
    def root(self) -> Path:
        return self._root

    def resolve(self, candidate: Path | str, *, allow_root: bool = False) -> Path:
        """Resolve `candidate` canonically and return it if strictly confined to `root`."""
        raw = str(candidate)
        if not raw or not raw.strip():
            raise SandboxViolationError("Empty path is not permitted inside sandbox.")
        if "\x00" in raw:
            raise SandboxViolationError("Null byte in path is not permitted.")
        if raw.startswith(_DEVICE_PREFIXES):
            raise SandboxViolationError(f"Windows device path rejected: {raw!r}")
        if _has_ntfs_ads(raw):
            raise SandboxViolationError(f"NTFS alternate data stream rejected: {raw!r}")

        cleaned = _strip_extended_prefix(raw)
        if _is_unc(cleaned) and not self._root_is_unc:
            raise SandboxViolationError(f"UNC path outside local sandbox rejected: {raw!r}")

        candidate_path = Path(cleaned)
        joined = candidate_path if candidate_path.is_absolute() else (self._root / candidate_path)

        # Resolve existing path (follows symlinks & NTFS junctions on Python 3.11+ Windows).
        resolved = Path(os.path.realpath(joined))
        resolved_norm = Path(os.path.normcase(str(resolved)))

        # Also validate the deepest existing ancestor to catch symlinked parents of new files.
        self._check_existing_ancestors(joined)

        if not resolved_norm.is_relative_to(self._root_norm):
            raise SandboxViolationError(
                f"Path escapes sandbox root ({self._root}): {candidate!r} -> {resolved}"
            )
        if not allow_root and resolved_norm == self._root_norm:
            raise SandboxViolationError(
                f"Operation must target a path inside sandbox root ({self._root}), not root itself."
            )
        return resolved

    def is_within(self, candidate: Path | str, *, allow_root: bool = False) -> bool:
        try:
            self.resolve(candidate, allow_root=allow_root)
            return True
        except SandboxViolationError:
            return False

    def ensure_within(self, candidate: Path | str, *, allow_root: bool = False) -> Path:
        """Alias for `resolve` matching invariant-check call sites."""
        return self.resolve(candidate, allow_root=allow_root)

    def _check_existing_ancestors(self, path: Path) -> None:
        current = path
        while True:
            if os.path.lexists(current):
                anc_norm = _norm_path(current)
                if not anc_norm.is_relative_to(self._root_norm):
                    raise SandboxViolationError(
                        f"Symlink/junction ancestor escapes sandbox ({self._root}): {current}"
                    )
                break
            parent = current.parent
            if parent == current:
                break
            current = parent


_SECRET_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks", ".keystore"}
)
_SECRET_FILENAMES: Final[frozenset[str]] = frozenset(
    {
        ".env",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        ".netrc",
        "_netrc",
        "credentials.json",
    }
)
_ALLOWED_ENV_TEMPLATES: Final[frozenset[str]] = frozenset(
    {".env.example", ".env.sample", ".env.template"}
)
_PROTECTED_CREDENTIAL_DIRS: Final[tuple[str, ...]] = (
    "\\.ssh\\",
    "\\.aws\\",
    "\\.gnupg\\",
    "\\.kube\\",
    "\\.azure\\",
    "\\google\\chrome\\user data\\",
    "\\microsoft\\edge\\user data\\",
    "\\brave-browser\\user data\\",
    "\\mozilla\\firefox\\profiles\\",
    "\\microsoft\\credentials\\",
    "\\microsoft\\protect\\",
    "\\microsoft\\crypto\\",
)


def _is_sensitive_secret_path(resolved: Path, norm_win: str) -> str | None:
    """Return a short reason if `resolved` targets a secret file or credential directory."""
    for frag in _PROTECTED_CREDENTIAL_DIRS:
        if frag in norm_win or norm_win.endswith(frag.rstrip("\\")):
            label = frag.strip("\\")
            return f"Protected credential directory ({label})"

    name = resolved.name.lower()
    if name in _ALLOWED_ENV_TEMPLATES:
        return None
    if name in _SECRET_FILENAMES or name.startswith(".env."):
        return f"Protected secret file ({resolved.name})"
    if name.startswith("service-account") and name.endswith(".json"):
        return f"Protected service-account key ({resolved.name})"
    if resolved.suffix.lower() in _SECRET_EXTENSIONS:
        return f"Protected cryptographic key file ({resolved.suffix.lower()})"
    return None


class HostPathGuard:
    """Allows user-chosen paths across all drives while blocking OS/device/secret hazards."""

    def __init__(self, default_cwd: Path | str) -> None:
        self._root = Path(os.path.realpath(Path(default_cwd).expanduser()))

    @property
    def root(self) -> Path:
        return self._root

    def resolve(self, candidate: Path | str, *, allow_root: bool = False) -> Path:
        raw = os.path.expandvars(str(candidate))
        if not raw or not raw.strip():
            raise SandboxViolationError("Empty path is not permitted.")
        if "\x00" in raw:
            raise SandboxViolationError("Null byte in path is not permitted.")
        if raw.startswith(_DEVICE_PREFIXES):
            raise SandboxViolationError(f"Windows device path rejected: {raw!r}")
        if _has_ntfs_ads(raw):
            raise SandboxViolationError(f"NTFS alternate data stream rejected: {raw!r}")

        cleaned = _strip_extended_prefix(raw)
        path_obj = Path(cleaned).expanduser()
        joined = path_obj if path_obj.is_absolute() else (self._root / path_obj)
        resolved = Path(os.path.realpath(joined))
        norm = os.path.normcase(str(resolved)).replace("/", "\\").lower()

        # Protect critical Windows OS system directories even in Full PC Access mode.
        if _DRIVE_COLON_RE.match(norm):
            tail = norm[2:]
            for protected in _PROTECTED_OS_PARTS:
                if tail == protected or tail.startswith(protected + "\\"):
                    raise SandboxViolationError(
                        f"Protected Windows OS path blocked for safety: {resolved}"
                    )

        # Protect secret files, private keys, and browser/cloud credential stores.
        secret_reason = _is_sensitive_secret_path(resolved, norm)
        if secret_reason is not None:
            raise SandboxViolationError(f"{secret_reason} blocked for safety: {resolved.name}")
        return resolved

    def ensure_within(self, candidate: Path | str, *, allow_root: bool = False) -> Path:
        return self.resolve(candidate, allow_root=allow_root)

    def is_within(self, candidate: Path | str, *, allow_root: bool = False) -> bool:
        try:
            self.resolve(candidate, allow_root=allow_root)
            return True
        except SandboxViolationError:
            return False
