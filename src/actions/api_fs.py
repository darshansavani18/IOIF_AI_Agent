"""Sandboxed programmatic API/FS backend (fastest hybrid routing tier)."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from actions.apps import (
    APP_ACTIONS,
    MESSAGING_ACTIONS,
    close_app,
    copy_file_to_clipboard,
    download_image,
    focus_window,
    list_running_apps,
    open_app,
    open_url,
    play_youtube_video,
    resolve_app_executable,
    run_vscode_file,
    search_web,
    send_gmail_message,
    send_whatsapp_file,
    send_whatsapp_message,
    set_wallpaper,
)
from actions.base import ActionResult
from actions.universal_files import (
    execute_sqlite_query,
    extract_archive,
    universal_convert,
    universal_read,
    universal_write,
)
from ioif.errors import SandboxViolationError
from ioif.fsm import PathGuard
from ioif.models import BackendType

SUPPORTED_API_FS_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "read_text",
        "write_text",
        "append_text",
        "write_file",
        "read_file",
        "convert_file",
        "extract_archive",
        "sqlite_query",
        "list_dir",
        "make_dir",
        "delete_dir",
        "open_path",
        "copy_file_to_clipboard",
        "stat_file",
        "copy_file",
        "move_file",
        "delete_file",
        "read_json",
        "write_json",
        "read_csv_summary",
    }
)

SHELL_ACTIONS: Final[frozenset[str]] = frozenset({"run_command"})

_MAX_CMD_OUTPUT: Final[int] = 12_000
_DANGEROUS_CMD_RE: Final = re.compile(
    r"(\bformat\s+[a-z]:|\bdiskpart\b|\bbcdedit\b|"
    r"\b(?:del|erase|rd|rmdir|remove-item|rm)\b[^\n]*"
    r"(?:\\windows|\\program files|\\system volume information|\$recycle\.bin))",
    re.IGNORECASE,
)


def _remove_readonly_and_retry(func: Callable[..., Any], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


class ApiFsBackend:
    """Path-guarded file/folder/CSV/JSON backend with optional gated shell execution."""

    def __init__(
        self,
        sandbox: PathGuard | Any,
        *,
        allow_shell: bool = False,
        allow_apps: bool = False,
        hid: Any | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._allow_shell = allow_shell
        self._allow_apps = allow_apps
        self._hid = hid
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "read_text": self._read_text,
            "write_text": self._write_text,
            "append_text": self._append_text,
            "write_file": self._write_file,
            "read_file": self._read_file,
            "convert_file": self._convert_file,
            "extract_archive": self._extract_archive,
            "sqlite_query": self._sqlite_query,
            "list_dir": self._list_dir,
            "make_dir": self._make_dir,
            "delete_dir": self._delete_dir,
            "open_path": self._open_path,
            "open_app": self._open_app,
            "open_url": self._open_url,
            "search_web": self._search_web,
            "play_youtube_video": self._play_youtube_video,
            "download_image": self._download_image,
            "set_wallpaper": self._set_wallpaper,
            "list_running_apps": self._list_running_apps,
            "focus_window": self._focus_window,
            "close_app": self._close_app,
            "run_vscode_file": self._run_vscode_file,
            "copy_file_to_clipboard": self._copy_file_to_clipboard,
            "send_whatsapp_message": self._send_whatsapp_message,
            "send_whatsapp_file": self._send_whatsapp_file,
            "send_gmail_message": self._send_gmail_message,
            "stat_file": self._stat_file,
            "copy_file": self._copy_file,
            "move_file": self._move_file,
            "delete_file": self._delete_file,
            "read_json": self._read_json,
            "write_json": self._write_json,
            "read_csv_summary": self._read_csv_summary,
            "run_command": self._run_command,
        }

    @property
    def backend_type(self) -> BackendType:
        return BackendType.API

    def supports(self, action: str) -> bool:
        if action in SHELL_ACTIONS:
            return self._allow_shell
        if action in MESSAGING_ACTIONS:
            return self._allow_apps and self._hid is not None
        if action in APP_ACTIONS:
            return self._allow_apps
        return action in SUPPORTED_API_FS_ACTIONS

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        handler = self._handlers.get(action)
        if handler is None:
            return ActionResult(
                ok=False,
                backend=BackendType.API,
                action=action,
                latency_ms=0.0,
                error=f"Unsupported action for API/FS backend: {action!r}",
            )

        start = time.perf_counter()
        try:
            data = await asyncio.to_thread(handler, params)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            # Strict Invariant I1: non-zero shell exit codes are REAL failures, NEVER ok=True!
            if action == "run_command" and int(data.get("returncode", 0)) != 0:
                detail = str(data.get("stderr") or data.get("stdout") or "").strip()[:500]
                return ActionResult(
                    ok=False,
                    backend=BackendType.API,
                    action=action,
                    latency_ms=elapsed_ms,
                    data=data,
                    error=(
                        f"Command exited with code {data['returncode']}"
                        + (f": {detail}" if detail else "")
                    ),
                )
            return ActionResult(
                ok=True,
                backend=BackendType.API,
                action=action,
                latency_ms=elapsed_ms,
                data=data,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return ActionResult(
                ok=False,
                backend=BackendType.API,
                action=action,
                latency_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self._sandbox.root).as_posix()
        except ValueError:
            return str(path)

    def _require_path(
        self, params: dict[str, Any], key: str = "path", *, allow_root: bool = False
    ) -> Path:
        raw = params.get(key)
        if not isinstance(raw, (str, Path)):
            raise ValueError(f"Missing or invalid string parameter: {key!r}")
        return self._sandbox.ensure_within(raw, allow_root=allow_root)

    def _read_text(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        encoding = str(params.get("encoding", "utf-8"))
        content = target.read_text(encoding=encoding)
        return {"path": self._rel(target), "content": content, "bytes": target.stat().st_size}

    def _write_text(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        content = str(params.get("content", ""))
        encoding = str(params.get("encoding", "utf-8"))
        overwrite = bool(params.get("overwrite", True))
        if target.exists() and not overwrite:
            raise FileExistsError(f"Refusing to overwrite existing file: {self._rel(target)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding=encoding)
        return {"path": self._rel(target), "bytes": target.stat().st_size}

    def _append_text(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        content = str(params.get("content", ""))
        encoding = str(params.get("encoding", "utf-8"))
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding=encoding) as fh:
            fh.write(content)
        return {"path": self._rel(target), "bytes": target.stat().st_size}

    def _write_file(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        content = params.get("content", "")
        title = str(params["title"]) if params.get("title") else None
        b64 = bool(params.get("base64_encoded", False))
        info = universal_write(
            target, content, sandbox=self._sandbox, title=title, base64_encoded=b64
        )
        return {"path": self._rel(target), **info}

    def _read_file(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        info = universal_read(target)
        return {"path": self._rel(target), **info}

    def _convert_file(self, params: dict[str, Any]) -> dict[str, Any]:
        src = self._require_path(params, "src")
        dst = self._require_path(params, "dst")
        info = universal_convert(src, dst, sandbox=self._sandbox)
        return {"src": self._rel(src), "dst": self._rel(dst), **info}

    def _extract_archive(self, params: dict[str, Any]) -> dict[str, Any]:
        src = self._require_path(params, "src")
        dst = self._require_path(params, "dst", allow_root=True)
        extracted = extract_archive(src, dst, self._sandbox)
        return {"src": self._rel(src), "extracted": extracted, "count": len(extracted)}

    def _sqlite_query(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        sql = str(params.get("sql", "")).strip()
        if not sql:
            raise ValueError("Missing SQL query parameter: 'sql'")
        qparams = params.get("params")
        return execute_sqlite_query(
            target, sql, list(qparams) if isinstance(qparams, list) else None
        )

    def _list_dir(self, params: dict[str, Any]) -> dict[str, Any]:
        raw = params.get("path", ".")
        if not isinstance(raw, (str, Path)):
            raise ValueError("Invalid parameter: 'path'")
        target = self._sandbox.ensure_within(raw, allow_root=True)
        if not target.is_dir():
            raise NotADirectoryError(
                f"Not a directory: {self._rel(target) if target != self._sandbox.root else '.'}"
            )
        entries = sorted(
            (
                {
                    "name": entry.name,
                    "is_dir": entry.is_dir(),
                    "bytes": entry.stat().st_size if entry.is_file() else 0,
                }
                for entry in target.iterdir()
            ),
            key=lambda item: str(item["name"]),
        )
        return {"entries": entries, "count": len(entries)}

    def _stat_file(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        exists = target.exists()
        if not exists:
            return {"path": self._rel(target), "exists": False}
        st = target.stat()
        return {
            "path": self._rel(target),
            "exists": True,
            "is_file": target.is_file(),
            "is_dir": target.is_dir(),
            "bytes": st.st_size,
            "suffix": target.suffix.lower(),
        }

    def _make_dir(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        target.mkdir(parents=True, exist_ok=True)
        return {"path": self._rel(target), "created": True, "is_dir": target.is_dir()}

    def _delete_dir(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        if not target.exists():
            return {"path": self._rel(target), "deleted": False}
        if not target.is_dir():
            raise NotADirectoryError(
                f"Path is not a directory (use delete_file): {self._rel(target)}"
            )
        norm = os.path.normcase(os.path.realpath(target))
        anchor = os.path.normcase(os.path.realpath(Path(target.anchor)))
        home = os.path.normcase(os.path.realpath(Path.home()))
        root_norm = os.path.normcase(os.path.realpath(self._sandbox.root))
        users_root = os.path.normcase(os.path.realpath(Path(target.anchor) / "Users"))
        if norm in {anchor, home, root_norm, users_root}:
            raise SandboxViolationError(f"Refusing to delete critical root directory: {target}")

        recursive = bool(params.get("recursive", False))
        if not recursive:
            try:
                target.rmdir()
            except OSError as exc:
                raise OSError(
                    f"Directory is not empty ({self._rel(target)}); "
                    "pass recursive=true to delete it and all contents."
                ) from exc
            return {"path": self._rel(target), "deleted": True, "recursive": False}

        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_remove_readonly_and_retry)
        else:
            shutil.rmtree(
                target,
                onerror=lambda fn, p, ei: _remove_readonly_and_retry(
                    fn, p, ei[1] if isinstance(ei, tuple) else ei
                ),
            )
        return {"path": self._rel(target), "deleted": True, "recursive": True}

    def _open_path(self, params: dict[str, Any]) -> dict[str, Any]:
        raw = str(params.get("path", "")).strip()
        if not raw:
            raise ValueError("Missing or empty parameter: 'path'")
        low = raw.lower()
        if low.startswith(("http://", "https://")):
            webbrowser.open(raw)
            return {"opened": raw, "kind": "url"}
        try:
            target = self._sandbox.ensure_within(raw, allow_root=True)
        except SandboxViolationError:
            if self._allow_apps and resolve_app_executable(raw) is not None:
                return open_app(raw)
            raise
        if not target.exists():
            if self._allow_apps and resolve_app_executable(raw) is not None:
                return open_app(raw)
            raise FileNotFoundError(f"Path not found: {self._rel(target)}")
        if hasattr(os, "startfile"):
            os.startfile(str(target))  # type: ignore[attr-defined]
            return {"opened": self._rel(target), "kind": "dir" if target.is_dir() else "file"}
        raise RuntimeError("open_path for local files is only supported on Windows.")

    def _require_apps_enabled(self) -> None:
        if not self._allow_apps:
            raise PermissionError(
                "App control is disabled. Enable the 'Shell / Apps' permission checkbox."
            )

    def _open_app(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        app = str(params.get("app") or params.get("name") or params.get("path") or "").strip()
        if not app:
            raise ValueError("Missing or empty parameter: 'app'")
        raw_args = params.get("args")
        if isinstance(raw_args, str):
            args = [raw_args]
        elif isinstance(raw_args, list):
            args = [str(a) for a in raw_args]
        else:
            args = None
        return open_app(app, args=args)

    def _open_url(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        url = str(params.get("url", "")).strip()
        if not url:
            raise ValueError("Missing or empty parameter: 'url'")
        browser = str(params["browser"]).strip() if params.get("browser") else None
        return open_url(url, browser=browser)

    def _search_web(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        query = str(params.get("query") or params.get("q") or "").strip()
        if not query:
            raise ValueError("Missing or empty parameter: 'query'")
        site = str(params.get("site", "google")).strip().lower() or "google"
        browser = str(params["browser"]).strip() if params.get("browser") else None
        same_tab = bool(params.get("same_tab", False))
        return search_web(query, site=site, browser=browser, same_tab=same_tab, hid=self._hid)

    def _play_youtube_video(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        query = str(params.get("query") or params.get("q") or "").strip()
        if not query:
            raise ValueError("Missing or empty parameter: 'query'")
        browser = str(params["browser"]).strip() if params.get("browser") else None
        latest = bool(params.get("latest", False))
        return play_youtube_video(query, browser=browser, latest=latest)

    def _download_image(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        query = str(params.get("query") or params.get("url") or "").strip()
        if not query:
            raise ValueError("Missing or empty parameter: 'query'")
        raw_dir = str(params.get("save_dir") or "").strip()
        save_to = str(params.get("save_to") or "").strip().lower()
        if raw_dir:
            target_dir = self._sandbox.ensure_within(raw_dir, allow_root=True)
        elif save_to == "downloads":
            target_dir = self._sandbox.ensure_within(Path.home() / "Downloads", allow_root=True)
        elif save_to == "desktop":
            target_dir = self._sandbox.ensure_within(Path.home() / "Desktop", allow_root=True)
        else:
            target_dir = self._sandbox.root
        filename = str(params["filename"]).strip() if params.get("filename") else None
        open_after = bool(params.get("open_after", False))
        info = download_image(query, save_dir=target_dir, filename=filename, open_after=open_after)
        info["rel_path"] = self._rel(Path(info["path"]))
        return info

    def _set_wallpaper(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        raw_path = str(params.get("path") or params.get("file_path") or "").strip()
        if not raw_path:
            raise ValueError("Missing or empty parameter: 'path'")
        target = self._sandbox.ensure_within(raw_path)
        style = str(params.get("style") or "fill").strip().lower()
        info = set_wallpaper(target, style=style)
        info["rel_path"] = self._rel(Path(info["path"]))
        return info

    def _list_running_apps(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        limit = max(1, min(150, int(params.get("limit", 60))))
        return list_running_apps(limit=limit)

    def _focus_window(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        title = str(params.get("title", "")).strip()
        return focus_window(title)

    def _close_app(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        target = (
            params.get("target") or params.get("app") or params.get("name") or params.get("pid")
        )
        if target is None or not str(target).strip():
            raise ValueError("Missing or empty parameter: 'target'")
        return close_app(str(target).strip(), force=bool(params.get("force", False)))

    def _run_vscode_file(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        prefer_button = bool(params.get("prefer_button", True))
        return run_vscode_file(prefer_button=prefer_button, hid=self._hid)

    def _copy_file_to_clipboard(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        return copy_file_to_clipboard(target)

    def _send_whatsapp_file(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        if self._hid is None:
            raise PermissionError(
                "Keyboard control is disabled. Enable the 'Live Mouse/KB' checkbox."
            )
        raw_fp = str(params.get("file_path") or params.get("path") or "").strip()
        if not raw_fp:
            raise ValueError("Missing or empty parameter: 'file_path'")
        target = self._sandbox.ensure_within(raw_fp)
        contact = str(params["contact"]).strip() if params.get("contact") else None
        phone = str(params["phone"]).strip() if params.get("phone") else None
        caption = str(params.get("caption") or params.get("message") or "")
        send = bool(params.get("send", True))
        shortcut = str(params.get("shortcut", "ctrl+n"))
        return send_whatsapp_file(
            file_path=target,
            contact=contact,
            phone=phone,
            caption=caption,
            hid=self._hid,
            send=send,
            shortcut=shortcut,
        )

    def _send_whatsapp_message(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        if self._hid is None:
            raise PermissionError(
                "Keyboard control is disabled. Enable the 'Live Mouse/KB' checkbox."
            )
        raw_fp = str(params.get("file_path") or params.get("attachment") or "").strip()
        if raw_fp:
            target = self._sandbox.ensure_within(raw_fp)
            return send_whatsapp_file(
                file_path=target,
                contact=str(params["contact"]).strip() if params.get("contact") else None,
                phone=str(params["phone"]).strip() if params.get("phone") else None,
                caption=str(params.get("caption") or params.get("message") or ""),
                hid=self._hid,
                send=bool(params.get("send", True)),
                shortcut=str(params.get("shortcut", "ctrl+n")),
            )
        contact = str(params["contact"]).strip() if params.get("contact") else None
        phone = str(params["phone"]).strip() if params.get("phone") else None
        message = str(params.get("message", ""))
        send = bool(params.get("send", True))
        reuse_chat = bool(params.get("reuse_chat", False))
        shortcut = str(params.get("shortcut", "ctrl+n"))
        return send_whatsapp_message(
            contact=contact,
            phone=phone,
            message=message,
            hid=self._hid,
            send=send,
            reuse_chat=reuse_chat,
            shortcut=shortcut,
        )

    def _send_gmail_message(self, params: dict[str, Any]) -> dict[str, Any]:
        self._require_apps_enabled()
        click_only = bool(params.get("click_only", False))
        to = str(params.get("to") or params.get("recipient") or params.get("email") or "").strip()
        if not click_only and not to:
            raise ValueError("Missing or empty parameter: 'to'")
        subject = str(params.get("subject") or "").strip()
        body = str(params.get("body") or params.get("message") or "")
        browser = str(params["browser"]).strip() if params.get("browser") else "chrome"
        send = bool(params.get("send", True))
        if send and self._hid is None:
            raise PermissionError(
                "Keyboard/mouse control is disabled. Enable the 'Live Mouse/KB' checkbox to send "
                "emails automatically (or set send=false to open a pre-filled draft)."
            )
        return send_gmail_message(
            to=to,
            subject=subject,
            body=body,
            browser=browser,
            hid=self._hid,
            send=send,
            click_only=click_only,
        )

    def _run_command(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self._allow_shell:
            raise PermissionError(
                "Shell execution is disabled. Enable the 'Shell / Apps' permission checkbox."
            )
        command = str(params.get("command", "")).strip()
        if not command:
            raise ValueError("Missing or empty parameter: 'command'")
        if _DANGEROUS_CMD_RE.search(command):
            raise SandboxViolationError(
                f"Blocked potentially catastrophic OS-destroying command: {command!r}"
            )
        shell_kind = str(params.get("shell", "powershell")).strip().lower()
        raw_cwd = params.get("cwd", ".")
        cwd_path = self._sandbox.ensure_within(
            str(raw_cwd) if raw_cwd is not None else ".", allow_root=True
        )
        if not cwd_path.is_dir():
            raise NotADirectoryError(f"Working directory does not exist: {cwd_path}")

        timeout_s = max(1.0, min(120.0, float(params.get("timeout_s", 30.0))))
        if shell_kind == "cmd":
            cmd_args = ["cmd.exe", "/c", command]
        elif shell_kind in {"powershell", "ps", "pwsh"}:
            cmd_args = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ]
        else:
            raise ValueError(f"Unsupported shell: {shell_kind!r}. Use 'powershell' or 'cmd'.")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run(
            cmd_args,
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=creationflags,
            check=False,
        )
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        truncated = len(stdout) > _MAX_CMD_OUTPUT or len(stderr) > _MAX_CMD_OUTPUT
        return {
            "command": command,
            "shell": shell_kind,
            "cwd": self._rel(cwd_path),
            "returncode": proc.returncode,
            "stdout": stdout[:_MAX_CMD_OUTPUT],
            "stderr": stderr[:_MAX_CMD_OUTPUT],
            "truncated": truncated,
        }

    def _copy_file(self, params: dict[str, Any]) -> dict[str, Any]:
        src = self._require_path(params, "src")
        dst = self._require_path(params, "dst")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
            return {"src": self._rel(src), "dst": self._rel(dst), "is_dir": True}
        shutil.copy2(src, dst)
        return {"src": self._rel(src), "dst": self._rel(dst), "bytes": dst.stat().st_size}

    def _move_file(self, params: dict[str, Any]) -> dict[str, Any]:
        src = self._require_path(params, "src")
        dst = self._require_path(params, "dst")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"src": self._rel(src), "dst": self._rel(dst), "bytes": dst.stat().st_size}

    def _delete_file(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        if not target.exists():
            return {"path": self._rel(target), "deleted": False}
        if target.is_dir():
            raise IsADirectoryError("delete_file refuses to remove directories.")
        target.unlink()
        return {"path": self._rel(target), "deleted": True}

    def _read_json(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        data = json.loads(target.read_text(encoding="utf-8"))
        return {"path": self._rel(target), "json": data}

    def _write_json(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        data = params.get("data")
        indent = int(params.get("indent", 2))
        target.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=indent, ensure_ascii=False)
        target.write_text(text + "\n", encoding="utf-8")
        return {"path": self._rel(target), "bytes": target.stat().st_size}

    def _read_csv_summary(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._require_path(params)
        preview_rows = max(0, int(params.get("preview_rows", 5)))
        with target.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            columns = list(reader.fieldnames or [])
            rows: list[dict[str, str]] = []
            row_count = 0
            for row in reader:
                row_count += 1
                if len(rows) < preview_rows:
                    rows.append({k: str(v) for k, v in row.items()})
        return {
            "path": self._rel(target),
            "columns": columns,
            "row_count": row_count,
            "preview": rows,
        }
