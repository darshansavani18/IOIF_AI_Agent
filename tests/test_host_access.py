"""Tests for HostPathGuard, directory ops, and gated shell execution."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from actions.api_fs import SHELL_ACTIONS, SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.apps import (
    APP_ACTIONS,
    MESSAGING_ACTIONS,
    resolve_app_executable,
    send_whatsapp_message,
)
from actions.vision_hid import SUPPORTED_VISION_ACTIONS, VisionHidBackend
from ioif.agent_loop import LiveAgentLoop
from ioif.errors import SandboxViolationError
from ioif.models import BackendType, IOIFState, RiskTier
from providers.base import ModelRequest, ModelResponse, TokenUsage
from router.hybrid import HybridRouter
from safety.sandbox import HostPathGuard


def test_host_path_guard_allows_user_dirs_and_blocks_os_dirs(tmp_path: Path) -> None:
    default_dir = tmp_path / "default"
    other_dir = tmp_path / "elsewhere"
    default_dir.mkdir()
    other_dir.mkdir()

    guard = HostPathGuard(default_dir)
    # Allows paths anywhere outside default_dir.
    assert guard.resolve(other_dir / "notes.pdf") == (other_dir / "notes.pdf").resolve()
    assert guard.resolve("rel.txt") == (default_dir / "rel.txt").resolve()

    # Blocks critical Windows OS dirs and device/ADS vectors.
    for blocked in (
        r"C:\Windows\System32\cmd.exe",
        r"C:\Program Files\evil.exe",
        r"C:\Program Files (x86)\evil.exe",
        r"\\.\PhysicalDrive0",
        "file.txt:hidden_stream",
        "bad\x00name.txt",
        "",
    ):
        with pytest.raises(SandboxViolationError):
            guard.resolve(blocked)


async def test_api_fs_writes_outside_default_with_host_guard(tmp_path: Path) -> None:
    default_dir = tmp_path / "base_box"
    outside_dir = tmp_path / "desktop_sim"
    default_dir.mkdir()
    outside_dir.mkdir()

    backend = ApiFsBackend(HostPathGuard(default_dir))
    target = outside_dir / "anywhere.docx"
    res = await backend.execute(
        "write_file",
        {"path": str(target), "title": "Anywhere", "content": "Created outside sandbox!"},
    )
    assert res.ok is True and target.is_file()
    read_res = await backend.execute("read_file", {"path": str(target)})
    assert read_res.ok is True and "Created outside sandbox!" in read_res.data["content"]


async def test_folder_ops_create_copy_and_delete_recursive(tmp_path: Path) -> None:
    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    momo = tmp_path / "momo"
    momo_copy = tmp_path / "momo_copy"

    backend = ApiFsBackend(HostPathGuard(default_dir))

    mk = await backend.execute("make_dir", {"path": str(momo / "sub")})
    assert mk.ok is True and (momo / "sub").is_dir()

    ro_file = momo / "sub" / "locked.txt"
    ro_file.write_text("hi", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)

    cp = await backend.execute("copy_file", {"src": str(momo), "dst": str(momo_copy)})
    assert cp.ok is True and (momo_copy / "sub" / "locked.txt").is_file()

    # Non-recursive delete refuses non-empty folder.
    fail_del = await backend.execute("delete_dir", {"path": str(momo), "recursive": False})
    assert fail_del.ok is False and "not empty" in (fail_del.error or "").lower()

    # Recursive delete removes folder even with read-only file.
    ok_del = await backend.execute("delete_dir", {"path": str(momo), "recursive": True})
    assert ok_del.ok is True and not momo.exists()

    # Clean up copy too.
    ok_del_copy = await backend.execute("delete_dir", {"path": str(momo_copy), "recursive": True})
    assert ok_del_copy.ok is True and not momo_copy.exists()

    # Critical root directories stay protected.
    for blocked in (str(default_dir), str(Path.home()), r"C:\Windows\System32"):
        r = await backend.execute("delete_dir", {"path": blocked, "recursive": True})
        assert r.ok is False


async def test_shell_command_requires_opt_in_and_blocks_catastrophic(tmp_path: Path) -> None:
    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    guard = HostPathGuard(default_dir)

    locked = ApiFsBackend(guard, allow_shell=False)
    assert locked.supports("run_command") is False
    denied = await locked.execute("run_command", {"command": "Write-Output hi"})
    assert denied.ok is False

    enabled = ApiFsBackend(guard, allow_shell=True)
    assert enabled.supports("run_command") is True
    ok = await enabled.execute(
        "run_command", {"command": "echo IOIF_SHELL_OK", "shell": "cmd", "cwd": str(default_dir)}
    )
    assert ok.ok is True and ok.data["returncode"] == 0
    assert "IOIF_SHELL_OK" in ok.data["stdout"]

    bad = await enabled.execute("run_command", {"command": "format C:"})
    assert bad.ok is False and "Blocked" in (bad.error or "")

    bad_cwd = await enabled.execute(
        "run_command", {"command": "echo hi", "cwd": r"C:\Windows\System32"}
    )
    assert bad_cwd.ok is False


class _ScriptedBrain:
    def __init__(self, replies: list[dict[str, object]]) -> None:
        self._replies = list(replies)

    @property
    def model_id(self) -> str:
        return "scripted-test"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        payload = self._replies.pop(0)
        return ModelResponse(
            text=json.dumps(payload),
            model_id="scripted-test",
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1),
        )


async def test_agent_loop_forces_irreversible_approval_for_delete_dir_and_shell(
    tmp_path: Path,
) -> None:
    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    target = tmp_path / "momo"
    target.mkdir()
    guard = HostPathGuard(default_dir)
    backend = ApiFsBackend(guard, allow_shell=True)

    seen_risks: list[tuple[str, RiskTier]] = []

    async def on_approve(
        action: str, thought: str, params: dict[str, object], risk: RiskTier
    ) -> bool:
        del thought, params
        seen_risks.append((action, risk))
        return True

    brain = _ScriptedBrain(
        [
            {
                "status": "act",
                "thought": "Delete momo folder",
                "backend": "api",
                "action": "delete_dir",
                "params": {"path": str(target), "recursive": True},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Run echo",
                "backend": "api",
                "action": "run_command",
                "params": {"command": "echo OK", "shell": "cmd"},
                "risk_tier": "read_only",
            },
            {"status": "done", "thought": "Done", "final_answer": "Deleted momo and ran echo."},
        ]
    )
    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([backend]),
        sandbox=guard,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS | SHELL_ACTIONS},
        trace_dir=tmp_path / "runs",
        on_approve=on_approve,
    )
    out = await loop.run("Delete momo folder and run echo OK")
    assert out.final_state == IOIFState.VERIFIED
    assert not target.exists()
    assert seen_risks == [
        ("delete_dir", RiskTier.IRREVERSIBLE),
        ("run_command", RiskTier.IRREVERSIBLE),
    ]


def test_app_resolution_and_gating(tmp_path: Path) -> None:
    # Real Windows App Paths registry + PATH resolution works without extra deps.
    chrome = resolve_app_executable("chrome")
    notepad = resolve_app_executable("notepad")
    assert notepad is not None and notepad.lower().endswith("notepad.exe")
    if chrome is not None:
        assert "chrome" in chrome.lower()
    assert resolve_app_executable("definitely_not_an_app_xyz_123") is None

    # Windows Start Menu / Microsoft Store (UWP/MSIX) app discovery & shell:AppsFolder launch.
    fake_store = [
        ("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App"),
        ("ChatGPT Classic", "OpenAI.ChatGPT-Desktop_2p2nqsd0c76g0!ChatGPT"),
        ("Canva", "Canva.Canva_xyz!App"),
    ]
    assert (
        resolve_app_executable("ChatGPT Classic", start_apps=fake_store)
        == r"shell:AppsFolder\OpenAI.ChatGPT-Desktop_2p2nqsd0c76g0!ChatGPT"
    )
    assert (
        resolve_app_executable("chatgpt", start_apps=fake_store)
        == r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App"
    )
    assert (
        resolve_app_executable("chatgptclassic", start_apps=fake_store)
        == r"shell:AppsFolder\OpenAI.ChatGPT-Desktop_2p2nqsd0c76g0!ChatGPT"
    )

    from ioif.fast_router import try_route_fast_action

    plan = try_route_fast_action(
        "Open ChatGPT Classic.",
        {BackendType.API: APP_ACTIONS},
    )
    assert plan is not None and plan.action == "open_app"
    assert plan.params == {"app": "ChatGPT Classic"}


async def test_app_actions_require_opt_in_and_enforce_safety(tmp_path: Path) -> None:
    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    guard = HostPathGuard(default_dir)

    locked = ApiFsBackend(guard, allow_apps=False)
    for act in APP_ACTIONS:
        assert locked.supports(act) is False
    denied = await locked.execute("open_app", {"app": "notepad"})
    assert denied.ok is False

    enabled = ApiFsBackend(guard, allow_apps=True)
    for act in APP_ACTIONS:
        assert enabled.supports(act) is True

    bad_url = await enabled.execute("open_url", {"url": "javascript:alert(1)"})
    assert bad_url.ok is False

    protected_close = await enabled.execute("close_app", {"target": "explorer.exe"})
    assert protected_close.ok is False and "protected" in (protected_close.error or "").lower()

    running = await enabled.execute("list_running_apps", {"limit": 10})
    assert running.ok is True and isinstance(running.data["windows"], list)


async def test_agent_loop_app_risk_tiers(tmp_path: Path) -> None:
    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    guard = HostPathGuard(default_dir)
    backend = ApiFsBackend(guard, allow_apps=True)

    seen_risks: list[tuple[str, RiskTier]] = []

    async def on_approve(
        action: str, thought: str, params: dict[str, object], risk: RiskTier
    ) -> bool:
        del thought, params
        seen_risks.append((action, risk))
        return False

    brain = _ScriptedBrain(
        [
            {
                "status": "act",
                "thought": "Close notepad",
                "backend": "api",
                "action": "close_app",
                "params": {"target": "notepad"},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Open cmd",
                "backend": "api",
                "action": "open_app",
                "params": {"app": "cmd"},
                "risk_tier": "reversible",
            },
            {"status": "done", "thought": "Stopped safely", "final_answer": "Done."},
        ]
    )
    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([backend]),
        sandbox=guard,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS},
        trace_dir=tmp_path / "runs",
        on_approve=on_approve,
    )
    out = await loop.run("Close notepad and open cmd")
    assert out.final_state == IOIFState.VERIFIED
    assert seen_risks == [
        ("close_app", RiskTier.IRREVERSIBLE),
        ("open_app", RiskTier.IRREVERSIBLE),
    ]


class _MemCapture:
    def __init__(self) -> None:
        self.calls = 0

    def capture_to_file(self, path: str) -> tuple[int, int]:
        self.calls += 1
        Path(path).write_bytes(b"PNG")
        return (1920, 1080)


async def test_agent_loop_allows_repeated_capture_screen(tmp_path: Path) -> None:
    from safety.sandbox import SandboxGuard

    box = tmp_path / "cap_box"
    box.mkdir()
    guard = SandboxGuard(box)
    cap = _MemCapture()
    vis = VisionHidBackend(sandbox=guard, capture=cap, allow_live_input=False)
    brain = _ScriptedBrain(
        [
            {
                "status": "act",
                "thought": "Capture 1",
                "backend": "vision",
                "action": "capture_screen",
                "params": {"path": "screen.png"},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Capture 2 after focusing window",
                "backend": "vision",
                "action": "capture_screen",
                "params": {"path": "screen.png"},
                "risk_tier": "read_only",
            },
            {"status": "done", "thought": "Verified", "final_answer": "OK"},
        ]
    )
    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([vis]),
        sandbox=guard,
        available_actions={BackendType.VISION: SUPPORTED_VISION_ACTIONS},
        trace_dir=tmp_path / "runs",
    )
    out = await loop.run("Look twice")
    assert out.final_state == IOIFState.VERIFIED
    assert cap.calls == 2


class _FakeHidRec:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def click_xy(self, x: int, y: int, *, button: str = "left") -> None:
        self.events.append(("click", (x, y, button)))

    def double_click_xy(self, x: int, y: int) -> None:
        self.events.append(("double_click", (x, y)))

    def type_text(self, text: str) -> None:
        self.events.append(("type", text))

    def press_hotkey(self, keys: tuple[str, ...]) -> None:
        self.events.append(("hotkey", keys))


async def test_send_whatsapp_message_keyboard_flow_and_gating(tmp_path: Path) -> None:
    import actions.apps as apps_mod

    default_dir = tmp_path / "base_box"
    default_dir.mkdir()
    guard = HostPathGuard(default_dir)

    # Disabled without hid or allow_apps.
    assert ApiFsBackend(guard, allow_apps=True, hid=None).supports("send_whatsapp_message") is False
    assert (
        ApiFsBackend(guard, allow_apps=False, hid=_FakeHidRec()).supports("send_whatsapp_message")
        is False
    )
    enabled = ApiFsBackend(guard, allow_apps=True, hid=_FakeHidRec())
    assert enabled.supports("send_whatsapp_message") is True

    # Verify exact deterministic keyboard sequence without touching real desktop.
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 123, "pid": 456, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        hid = _FakeHidRec()
        res = send_whatsapp_message(
            contact="Dharm",
            message="hi",
            hid=hid,
            send=True,
            sleep_fn=lambda _s: None,
        )
        assert res["sent"] is True and res["method"] == "whatsapp_keyboard_ctrl_n"
        assert hid.events == [
            ("hotkey", ("ctrl", "n")),
            ("hotkey", ("ctrl", "a")),
            ("hotkey", ("backspace",)),
            ("type", "Dharm"),
            ("hotkey", ("down",)),
            ("hotkey", ("enter",)),
            ("type", "hi"),
            ("hotkey", ("enter",)),
        ]

        # Draft mode (send=False) omits final Enter.
        hid2 = _FakeHidRec()
        res2 = send_whatsapp_message(
            contact="Dharm",
            message="draft",
            hid=hid2,
            send=False,
            sleep_fn=lambda _s: None,
        )
        assert res2["sent"] is False and hid2.events[-1] == ("type", "draft")


async def test_agent_loop_whatsapp_irreversible_and_click_breaker_stays_engaged(
    tmp_path: Path,
) -> None:
    import actions.apps as apps_mod

    box = tmp_path / "wa_box"
    box.mkdir()
    guard = HostPathGuard(box)
    hid = _FakeHidRec()
    api = ApiFsBackend(guard, allow_apps=True, hid=hid)
    vis = VisionHidBackend(sandbox=guard, capture=_MemCapture(), hid=hid, allow_live_input=True)

    seen_risks: list[tuple[str, RiskTier]] = []

    async def on_approve(
        action: str, thought: str, params: dict[str, object], risk: RiskTier
    ) -> bool:
        del thought, params
        seen_risks.append((action, risk))
        return action != "send_whatsapp_message"

    brain = _ScriptedBrain(
        [
            {
                "status": "act",
                "thought": "Send WhatsApp hi",
                "backend": "api",
                "action": "send_whatsapp_message",
                "params": {"contact": "Dharm", "message": "hi"},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Click 1",
                "backend": "vision",
                "action": "click_xy",
                "params": {"x": 10, "y": 10},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Click 2",
                "backend": "vision",
                "action": "click_xy",
                "params": {"x": 10, "y": 10},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Click 3 (must be blocked)",
                "backend": "vision",
                "action": "click_xy",
                "params": {"x": 10, "y": 10},
                "risk_tier": "read_only",
            },
            {
                "status": "act",
                "thought": "Click 4 (breaker must STAY engaged!)",
                "backend": "vision",
                "action": "click_xy",
                "params": {"x": 10, "y": 10},
                "risk_tier": "read_only",
            },
            {"status": "done", "thought": "Stopped", "final_answer": "OK"},
        ]
    )
    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([api, vis]),
        sandbox=guard,
        available_actions={
            BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS | MESSAGING_ACTIONS,
            BackendType.VISION: SUPPORTED_VISION_ACTIONS,
        },
        trace_dir=tmp_path / "runs",
        on_approve=on_approve,
    )
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 123, "pid": 456, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        out = await loop.run("Send hi to Dharm")
    assert out.final_state == IOIFState.VERIFIED
    assert seen_risks[0] == ("send_whatsapp_message", RiskTier.IRREVERSIBLE)
    assert len([e for e in hid.events if e[0] == "click"]) == 2
