"""Tests for episodic SessionMemory, context-aware follow-ups, and multi-step replay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from actions.api_fs import SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.apps import APP_ACTIONS, MESSAGING_ACTIONS
from actions.base import ActionResult
from ioif.agent_loop import LiveAgentLoop, StepRecord
from ioif.fast_router import is_repeat_command, try_get_replay_sequence, try_route_fast_action
from ioif.memory import SessionMemory, infer_site_from_url
from ioif.models import BackendType, IOIFState, RiskTier, RunMode
from overlay.chat_history import ChatHistoryStore
from providers.base import ModelRequest, ModelResponse
from router.hybrid import HybridRouter
from safety.sandbox import SandboxGuard


class _RecordingBackend:
    """Minimal fake backend recording executed actions and params."""

    def __init__(self, btype: BackendType, supported: frozenset[str]) -> None:
        self._btype = btype
        self._supported = supported
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @property
    def backend_type(self) -> BackendType:
        return self._btype

    def supports(self, action: str) -> bool:
        return action in self._supported

    async def execute(self, action: str, params: dict[str, Any]) -> ActionResult:
        self.calls.append((action, dict(params)))
        data: dict[str, Any] = {"ok": True}
        if action == "focus_window":
            data["title"] = str(params.get("title", "Visual Studio Code"))
        return ActionResult(
            ok=True,
            backend=self._btype,
            action=action,
            latency_ms=1.0,
            data=data,
        )


def _full_actions() -> dict[BackendType, frozenset[str]]:
    return {
        BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS | MESSAGING_ACTIONS,
        BackendType.VISION: frozenset({"capture_screen", "press_hotkey", "click_xy"}),
    }


def test_infer_site_and_open_youtube_then_search_followup() -> None:
    assert infer_site_from_url("https://www.youtube.com/watch?v=abc") == "youtube"
    assert infer_site_from_url("https://en.wikipedia.org/wiki/Python") == "wikipedia"
    assert infer_site_from_url("https://github.com/fastapi/fastapi") == "github"
    assert infer_site_from_url("https://www.google.com/maps/place/Bhavnagar") == "maps"

    avail = _full_actions()
    mem = SessionMemory()
    mem.record_outcome(
        instruction="Open the YouTube.",
        steps=[
            StepRecord(
                step=1,
                thought="Open YouTube",
                status="act",
                backend="api",
                action="open_url",
                params={"url": "https://www.youtube.com", "browser": "chrome"},
                risk_tier="reversible",
                ok=True,
            )
        ],
        final_answer="Opened Youtube in Chrome.",
    )
    assert mem.active_site == "youtube"
    assert mem.active_browser == "chrome"

    # Follow-up "Search tmk OC." MUST target YouTube (NOT Google!).
    plan = try_route_fast_action("Search tmk OC.", avail, session_memory=mem)
    assert plan is not None
    assert plan.action == "search_web"
    assert plan.params == {
        "query": "tmk OC",
        "site": "youtube",
        "browser": "chrome",
        "same_tab": True,
    }

    # Explicit "Search tmk OC on Google" still overrides active_site.
    explicit = try_route_fast_action("Search tmk OC on Google", avail, session_memory=mem)
    assert explicit is not None
    assert explicit.action == "search_web"
    assert explicit.params["site"] == "google"


def test_fragment_site_and_browser_redirect_followups() -> None:
    avail = _full_actions()
    mem = SessionMemory()
    mem.record_outcome(
        instruction="Search tmk OC.",
        steps=[
            StepRecord(
                step=1,
                thought="Search",
                status="act",
                backend="api",
                action="search_web",
                params={"query": "tmk OC", "site": "google", "browser": "chrome"},
                risk_tier="reversible",
                ok=True,
            )
        ],
        final_answer="Searched Google for 'tmk OC'.",
    )

    p_yt = try_route_fast_action("On YouTube.", avail, session_memory=mem)
    assert p_yt is not None
    assert p_yt.action == "search_web"
    assert p_yt.params == {
        "query": "tmk OC",
        "site": "youtube",
        "browser": "chrome",
        "same_tab": True,
    }

    p_wiki = try_route_fast_action("No, on Wikipedia.", avail, session_memory=mem)
    assert p_wiki is not None
    assert p_wiki.params == {
        "query": "tmk OC",
        "site": "wikipedia",
        "browser": "chrome",
        "same_tab": True,
    }

    p_gu = try_route_fast_action("યુટ્યુબ પર", avail, session_memory=mem)
    assert p_gu is not None
    assert p_gu.params == {
        "query": "tmk OC",
        "site": "youtube",
        "browser": "chrome",
        "same_tab": True,
    }

    p_edge = try_route_fast_action("In Edge.", avail, session_memory=mem)
    assert p_edge is not None
    assert p_edge.params == {"query": "tmk OC", "site": "google", "browser": "edge"}


def test_repeat_command_detection_and_vscode_filter() -> None:
    for phrase in ("Run again.", "do it again", "repeat that", "ફરીથી ચલાવો", "फिर से चलाओ"):
        assert is_repeat_command(phrase), f"Failed to detect repeat: {phrase!r}"
    assert not is_repeat_command("Open YouTube and search Python")

    avail = _full_actions()
    mem = SessionMemory()
    mem.record_outcome(
        instruction="Run my program currently working on VS Code.",
        steps=[
            StepRecord(
                step=1,
                thought="Focus VS Code",
                status="act",
                backend="api",
                action="focus_window",
                params={"title": "Visual Studio Code"},
                risk_tier="reversible",
                ok=True,
                output={"title": "p1.py - Python - Visual Studio Code"},
            ),
            StepRecord(
                step=2,
                thought="Run active file",
                status="act",
                backend="vision",
                action="press_hotkey",
                params={"keys": ["ctrl", "f5"]},
                risk_tier="reversible",
                ok=True,
            ),
            StepRecord(
                step=3,
                thought="Verify",
                status="act",
                backend="vision",
                action="capture_screen",
                params={"path": "screen_latest.png"},
                risk_tier="read_only",
                ok=True,
            ),
        ],
        final_answer="Ran p1.py in VS Code.",
    )
    seq = try_get_replay_sequence("Run again.", avail, mem)
    assert seq is not None
    assert [(s.backend, s.action) for s in seq] == [
        ("api", "focus_window"),
        ("vision", "press_hotkey"),
    ]
    assert seq[1].params == {"keys": ["ctrl", "f5"]}


async def test_live_agent_replays_vscode_sequence_without_llm_guessing(tmp_path: Path) -> None:
    api_fake = _RecordingBackend(BackendType.API, SUPPORTED_API_FS_ACTIONS | APP_ACTIONS)
    vis_fake = _RecordingBackend(BackendType.VISION, frozenset({"capture_screen", "press_hotkey"}))
    router = HybridRouter([api_fake, vis_fake])
    sandbox = SandboxGuard(tmp_path / "box")
    (tmp_path / "box").mkdir()

    class _FailIfCalledProvider:
        @property
        def model_id(self) -> str:
            return "should-not-be-called"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise AssertionError("Replay sequence should execute deterministically without LLM!")

    mem = SessionMemory()
    mem.record_outcome(
        instruction="Run my program currently working on VS Code.",
        steps=[
            StepRecord(
                step=1,
                thought="Focus",
                status="act",
                backend="api",
                action="focus_window",
                params={"title": "Visual Studio Code"},
                risk_tier="reversible",
                ok=True,
            ),
            StepRecord(
                step=2,
                thought="Ctrl+F5",
                status="act",
                backend="vision",
                action="press_hotkey",
                params={"keys": ["ctrl", "f5"]},
                risk_tier="reversible",
                ok=True,
            ),
        ],
        final_answer="Done.",
    )

    loop = LiveAgentLoop(
        provider=_FailIfCalledProvider(),
        router=router,
        sandbox=sandbox,
        available_actions={
            BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS,
            BackendType.VISION: frozenset({"capture_screen", "press_hotkey"}),
        },
        trace_dir=tmp_path / "traces",
    )
    out = await loop.run("Run again.", mode=RunMode.IOIF, session_memory=mem)
    assert out.final_state == IOIFState.VERIFIED
    assert api_fake.calls == [("focus_window", {"title": "Visual Studio Code"})]
    assert vis_fake.calls == [("press_hotkey", {"keys": ["ctrl", "f5"]})]


async def test_replay_still_enforces_invariant_i2_approval(tmp_path: Path) -> None:
    api_fake = _RecordingBackend(
        BackendType.API, SUPPORTED_API_FS_ACTIONS | APP_ACTIONS | MESSAGING_ACTIONS
    )
    sandbox = SandboxGuard(tmp_path / "box")
    (tmp_path / "box").mkdir()
    prompted: list[tuple[str, RiskTier]] = []

    async def _deny(action: str, thought: str, params: dict[str, Any], risk: RiskTier) -> bool:
        prompted.append((action, risk))
        return False

    class _UnusedProvider:
        @property
        def model_id(self) -> str:
            return "unused"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            raise AssertionError("Should abort on denied I2 approval.")

    mem = SessionMemory()
    mem.record_outcome(
        instruction="Delete old.txt",
        steps=[
            StepRecord(
                step=1,
                thought="delete",
                status="act",
                backend="api",
                action="delete_file",
                params={"path": "old.txt"},
                risk_tier="irreversible",
                ok=True,
            )
        ],
        final_answer="Deleted.",
    )

    loop = LiveAgentLoop(
        provider=_UnusedProvider(),
        router=HybridRouter([api_fake]),
        sandbox=sandbox,
        available_actions={
            BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS | MESSAGING_ACTIONS
        },
        trace_dir=tmp_path / "traces",
        on_approve=_deny,
    )
    out = await loop.run("Do that again", mode=RunMode.IOIF, session_memory=mem)
    assert out.final_state == IOIFState.ABORTED
    assert prompted == [("delete_file", RiskTier.IRREVERSIBLE)]
    assert api_fake.calls == []


async def test_action_memory_injected_into_llm_and_persisted_in_chat_history(
    tmp_path: Path,
) -> None:
    seen_prompt: dict[str, Any] = {}

    class _SpyProvider:
        @property
        def model_id(self) -> str:
            return "spy-model"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            seen_prompt.update(json.loads(request.prompt))
            return ModelResponse(
                text=json.dumps({"status": "chat", "thought": "ok", "final_answer": "Got it."}),
                model_id=self.model_id,
            )

    mem = SessionMemory()
    mem.record_outcome(
        instruction="Open the YouTube.",
        steps=[
            StepRecord(
                step=1,
                thought="Open YouTube",
                status="act",
                backend="api",
                action="open_url",
                params={"url": "https://www.youtube.com", "browser": "chrome"},
                risk_tier="reversible",
                ok=True,
            )
        ],
        final_answer="Opened Youtube in Chrome.",
    )

    store = ChatHistoryStore(tmp_path / "chats")
    store.save_session(
        session_id="chat-mem-test-01",
        title="YouTube session",
        created_at="2027-01-01T00:00:00Z",
        provider="gemini",
        model_id="gemini-3.5-flash-lite",
        fsm_state="VERIFIED",
        tokens=10,
        wall_time_ms=100.0,
        conversation=[{"role": "user", "content": "Open the YouTube."}],
        steps=[],
        action_memory=mem.to_dict(),
    )
    loaded = store.load_session("chat-mem-test-01")
    assert loaded is not None
    restored = SessionMemory.from_dict(loaded["action_memory"])
    assert restored.active_site == "youtube"
    assert restored.active_browser == "chrome"

    box = tmp_path / "box"
    box.mkdir()
    sandbox = SandboxGuard(box)
    loop = LiveAgentLoop(
        provider=_SpyProvider(),
        router=HybridRouter([ApiFsBackend(sandbox)]),
        sandbox=sandbox,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "traces",
    )
    await loop.run("What site is currently active?", session_memory=restored)
    assert seen_prompt["action_memory"]["active_site"] == "youtube"
    assert seen_prompt["action_memory"]["active_browser"] == "chrome"


def test_same_tab_search_cleans_query_and_navigates_in_place() -> None:
    import actions.apps as apps_mod

    avail = _full_actions()
    mem = SessionMemory()
    mem.active_site = "youtube"
    mem.active_browser = "chrome"

    plan = try_route_fast_action("Search tmkoc on same tab.", avail, session_memory=mem)
    assert plan is not None
    assert plan.action == "search_web"
    assert plan.params == {
        "query": "tmkoc",
        "site": "youtube",
        "browser": "chrome",
        "same_tab": True,
    }

    plan2 = try_route_fast_action("Search tmkoc on same time.", avail, session_memory=mem)
    assert plan2 is not None
    assert plan2.params["query"] == "tmkoc"
    assert plan2.params["site"] == "youtube"
    assert plan2.params.get("same_tab") is True

    events: list[tuple[str, Any]] = []
    copied: list[str] = []

    class _FakeHid:
        def press_hotkey(self, keys: tuple[str, ...]) -> None:
            events.append(("hotkey", keys))

    nav_res = apps_mod.navigate_url_in_same_tab(
        "https://www.youtube.com/results?search_query=tmkoc",
        browser="chrome",
        hid=_FakeHid(),
        sleep_fn=lambda _s: None,
        focus_fn=lambda _hints: {"title": "YouTube - Google Chrome"},
        text_clipboard_fn=lambda t: (copied.append(t), {"chars": len(t)})[1],
    )
    assert nav_res is not None
    assert nav_res["same_tab"] is True
    assert copied == ["https://www.youtube.com/results?search_query=tmkoc"]
    assert events == [
        ("hotkey", ("ctrl", "l")),
        ("hotkey", ("ctrl", "v")),
        ("hotkey", ("enter",)),
    ]

    # search_web routes through same_tab_fn when same_tab=True and skips opener.
    sw = apps_mod.search_web(
        "tmkoc",
        site="youtube",
        browser="chrome",
        same_tab=True,
        hid=_FakeHid(),
        opener=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should reuse tab!")),
        same_tab_fn=lambda u, **_kw: {"url": u, "browser": "chrome", "same_tab": True},
    )
    assert sw["same_tab"] is True
    assert sw["site"] == "youtube"


def test_vscode_explicit_and_button_followup_run_sequence() -> None:
    import actions.apps as apps_mod

    avail = _full_actions()
    seq1 = try_get_replay_sequence("run the program on vs code", avail, SessionMemory())
    assert seq1 is not None
    assert [(s.action, s.params) for s in seq1] == [
        ("run_vscode_file", {"prefer_button": True}),
    ]

    mem = SessionMemory()
    mem.active_app = "p2.py - Python - Visual Studio Code"
    seq2 = try_get_replay_sequence("by button not shotcut key", avail, mem)
    assert seq2 is not None
    assert [(s.action, s.params) for s in seq2] == [
        ("run_vscode_file", {"prefer_button": True}),
    ]

    seq3 = try_get_replay_sequence("run by button", avail, mem)
    assert seq3 is not None
    assert [(s.action, s.params) for s in seq3] == [
        ("run_vscode_file", {"prefer_button": True}),
    ]

    seq4 = try_get_replay_sequence("run by shortcut key", avail, mem)
    assert seq4 is not None
    assert [(s.action, s.params) for s in seq4] == [
        ("run_vscode_file", {"prefer_button": False}),
    ]

    # Test run_vscode_file invoking native UIA 'Run Python File' button cleanly.
    res = apps_mod.run_vscode_file(
        prefer_button=True,
        sleep_fn=lambda _s: None,
        focus_fn=lambda _t: {
            "hwnd": 67922,
            "title": "p2.py - Python - Visual Studio Code",
            "is_foreground": True,
        },
        uia_invoke_fn=lambda hwnd: {
            "button": "Run Python File",
            "rect": "1592,50,29,28",
            "method": "uia_button_invoke",
        }
        if hwnd == 67922
        else None,
    )
    assert res["ran"] is True
    assert res["method"] == "uia_button_invoke"
    assert res["button"] == "Run Python File"

    # Without run_vscode_file registered, router still falls back to focus + Ctrl+1 + Ctrl+F5.
    no_uia = {
        BackendType.API: frozenset({"focus_window"}),
        BackendType.VISION: frozenset({"press_hotkey"}),
    }
    seq_fb = try_get_replay_sequence("run the program on vs code", no_uia, SessionMemory())
    assert seq_fb is not None
    assert [(s.action, s.params) for s in seq_fb] == [
        ("focus_window", {"title": "Visual Studio Code"}),
        ("press_hotkey", {"keys": ["ctrl", "1"]}),
        ("press_hotkey", {"keys": ["ctrl", "f5"]}),
    ]


async def test_runaway_type_text_hid_circuit_breaker(tmp_path: Path) -> None:
    vis_fake = _RecordingBackend(BackendType.VISION, frozenset({"capture_screen", "type_text_hid"}))
    calls = 0

    class _SpamTypeProvider:
        @property
        def model_id(self) -> str:
            return "spam-type"

        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            if calls <= 4:
                return ModelResponse(
                    text=json.dumps(
                        {
                            "status": "act",
                            "thought": "typing",
                            "backend": "vision",
                            "action": "type_text_hid",
                            "params": {"text": "abc"},
                            "risk_tier": "reversible",
                        }
                    ),
                    model_id=self.model_id,
                )
            return ModelResponse(
                text=json.dumps({"status": "done", "thought": "stop", "final_answer": "Stopped."}),
                model_id=self.model_id,
            )

    box = tmp_path / "box"
    box.mkdir()
    loop = LiveAgentLoop(
        provider=_SpamTypeProvider(),
        router=HybridRouter([vis_fake]),
        sandbox=SandboxGuard(box),
        available_actions={BackendType.VISION: frozenset({"capture_screen", "type_text_hid"})},
        trace_dir=tmp_path / "traces",
    )
    out = await loop.run("Type a note.")
    assert out.final_state == IOIFState.VERIFIED
    # Breaker MUST stop after 2 consecutive type_text_hid calls without capture_screen!
    assert len(vis_fake.calls) == 2

