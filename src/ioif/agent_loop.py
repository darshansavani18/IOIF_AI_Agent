"""Closed-loop multimodal autonomous agent (Observe -> Think -> Gate -> Act -> Verify)."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from actions.apps import focus_window as win_focus_window
from actions.apps import get_foreground_window_info
from actions.base import ActionResult
from ioif.fast_router import try_get_replay_sequence, try_route_fast_action
from ioif.memory import SessionMemory
from ioif.models import BackendType, IOIFState, RiskTier, RunMode
from providers.base import ModelProvider, ModelRequest, TokenUsage
from replay.logger import ReplayLogger
from router.hybrid import HybridRouter
from router.profiler import LatencyProfiler
from safety.capabilities import CapabilityBroker, CapabilityToken
from safety.injection_guard import (
    InjectionSeverity,
    extract_scannable_strings,
    guard_action_against_injection,
    scan_untrusted_text,
    wrap_untrusted_data,
)
from safety.sandbox import SandboxGuard

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
_FILENAME_RE = re.compile(r"\b([A-Za-z0-9_\-]+\.[A-Za-z0-9]{1,10})\b")
_IGNORE_PSEUDO_FILES = frozenset({"e.g", "i.e", "etc.txt"})
_CREATE_VERBS_RE = re.compile(r"\b(create|write|make|generate|save|build|output|convert)\b", re.I)
_IRREVERSIBLE_ACTIONS = frozenset(
    {
        "delete_file",
        "delete_dir",
        "run_command",
        "close_app",
        "send_whatsapp_message",
        "send_whatsapp_file",
        "send_gmail_message",
    }
)
_DEDUP_ACTIONS = frozenset(
    {
        "write_text",
        "write_file",
        "write_json",
        "append_text",
        "copy_file",
        "move_file",
        "delete_file",
        "delete_dir",
        "make_dir",
        "send_whatsapp_message",
        "send_whatsapp_file",
        "send_gmail_message",
    }
)


def _model_supports_vision(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in ("gemini", "-vl", "vision", "gpt-4o", "llava", "claude"))


_EXECUTABLE_SUFFIXES = frozenset({".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".scr", ".reg"})
_SHELL_APP_NAMES = frozenset({"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh"})


def _expected_created_files(instruction: str) -> list[str]:
    if not _CREATE_VERBS_RE.search(instruction):
        return []
    seen: list[str] = []
    for match in _FILENAME_RE.findall(instruction):
        if match.lower() in _IGNORE_PSEUDO_FILES or match.lower().startswith("v0."):
            continue
        if match not in seen:
            seen.append(match)
    return seen


def _missing_expected_files(sandbox: Any, expected: list[str]) -> list[str]:
    if not expected:
        return []
    current = {p.name.lower() for p in sandbox.root.rglob("*") if p.is_file()}
    missing: list[str] = []
    for name in expected:
        candidate = Path(name)
        if candidate.is_absolute() and candidate.is_file():
            continue
        if name.lower() not in current:
            missing.append(name)
    return missing


_AGENT_SYSTEM = (
    "You are IOIF-Desktop, a Skydive-class AI assistant AND autonomous Windows desktop/file agent "
    "running inside an explicit IOIF safety kernel.\n"
    "You can BOTH:\n"
    "- Answer ANY general question directly like a frontier LLM (coding, writing, math, research, "
    "explanations, translation, brainstorming, conversation).\n"
    "- Act autonomously using tools when the user wants files created/read/edited, data analyzed, "
    "or their screen captured/controlled.\n"
    "On each turn respond with ONLY one JSON object using one of these shapes:\n"
    '1) Chat:    {"status":"chat","thought":"direct answer","final_answer":"full helpful reply"}\n'
    '2) Act:     {"status":"act","thought":"short reasoning","backend":"api|cdp|uia|vision",'
    '"action":"<tool_name>","params":{...},"risk_tier":"read_only|reversible|irreversible"}\n'
    '3) Clarify: {"status":"clarify","thought":"why ambiguous","question":"concise question",'
    '"options":["opt1","opt2"]}\n'
    '4) Done:    {"status":"done","thought":"why verified","final_answer":"clear summary"}\n'
    '5) Fail:    {"status":"fail","thought":"why blocked","final_answer":"clear reason"}\n'
    "Rules:\n"
    "- For pure questions/chat/writing/code help that do NOT need file or OS tools, reply "
    "immediately with status='chat' and a thorough, well-structured final_answer.\n"
    "- Use ONLY tools listed in available_actions when performing real actions.\n"
    "- Universal file support: write_file creates ANY format by extension "
    "(.pdf, .docx, .xlsx, .pptx, .png, .jpg, .webp, .bmp, .gif, .zip, .csv, .json, .html, .md, "
    ".txt, .py, or any binary via base64_encoded=true). read_file reads ANY format. "
    "convert_file converts between formats. extract_archive extracts .zip/.tar.gz safely. "
    "sqlite_query runs SQL on .db/.sqlite files.\n"
    '- Common param shapes: write_file -> {"path":"rel.ext","content":"..."}; '
    'read_file/delete_file/stat_file/read_csv_summary -> {"path":"rel"}; '
    'make_dir -> {"path":"folder"}; '
    'delete_dir -> {"path":"folder","recursive":true}; '
    'open_path -> {"path":"file_or_folder_or_url"}; '
    'open_app -> {"app":"chrome","args":[]}; '
    'open_url -> {"url":"https://...","browser":"chrome"}; '
    'search_web -> {"query":"Odoo","site":"google","browser":"chrome","same_tab":false}; '
    'play_youtube_video -> {"query":"Total Gaming","browser":"chrome","latest":true}; '
    'download_image -> {"query":"Spider-Man","save_to":"","open_after":false}; '
    'set_wallpaper -> {"path":"spider_man.jpg","style":"fill"}; '
    "list_running_apps -> {}; "
    'focus_window -> {"title":"Chrome"}; '
    'run_vscode_file -> {"prefer_button":true}; '
    'close_app -> {"target":"notepad","force":false}; '
    'send_whatsapp_message -> {"contact":"Dharm","message":"hi","send":true,"reuse_chat":false}; '
    'send_whatsapp_file -> {"contact":"Dharm","file_path":"D:\\\\a.pdf","caption":"","send":true}; '
    'send_gmail_message -> {"to":"user@example.com","subject":"","body":"Hello","send":true}; '
    'copy_file_to_clipboard -> {"path":"D:\\\\file.pdf"}; '
    'run_command -> {"command":"...","cwd":".","shell":"powershell"}; '
    'convert_file/extract_archive/copy_file/move_file -> {"src":"a","dst":"b"}; '
    'sqlite_query -> {"path":"app.db","sql":"..."}; '
    'list_dir -> {"path":"."}; capture_screen -> {"path":"screen.png"}; '
    'sleep_ms -> {"ms":1500}; '
    'click_xy -> {"x":500,"y":300,"space":"normalized_1000","button":"left"}; '
    'double_click_xy -> {"x":500,"y":300,"space":"normalized_1000"}; '
    'type_text_hid -> {"text":"hii","press_enter":true}; '
    'press_hotkey -> {"keys":["ctrl","f"]}.\n'
    "- Always read/inspect files or capture_screen BEFORE claiming an action is done.\n"
    "- For GUI automation (clicking/typing/sending messages in WhatsApp, Notepad, etc.):\n"
    "  * If permissions.live_mouse_kb_enabled is false, return status='fail' (NEVER 'done') "
    "telling the user to check 'Live Mouse/KB' in the top bar and retry.\n"
    "  * Always check `foreground_window` in obs BEFORE clicking! If `foreground_window` contains "
    "'IOIF-Desktop', call focus_window on the target app first — NEVER click on IOIF-Desktop.\n"
    "  * Never click_xy more than twice in a row without capture_screen or type_text_hid.\n"
    "  * Never type_text_hid more than twice in a row without capture_screen to verify.\n"
    "  * If true: open/focus the app -> sleep_ms -> capture_screen -> click_xy using "
    "space='normalized_1000' (0..1000 relative to the screenshot!) -> sleep_ms(400) -> "
    "capture_screen to confirm the right chat/field is open -> type_text_hid "
    "(with press_enter=true to send) -> capture_screen again to visually verify BEFORE "
    "status='done'. You may call capture_screen/click_xy/type_text_hid as many times as needed.\n"
    "- Trust CURRENT `permissions` and `available_actions` over older `conversation_history`!\n"
    "- When the user asks to OPEN/PLAY a video (especially a 'new'/'latest' video on YouTube), "
    "ALWAYS call `api:play_youtube_video` (resolves real `/watch?v=...` and plays immediately!) — "
    "NEVER open `youtube.com/results?search_query=...` and claim the video is open!\n"
    "- WEB SEARCH RULE (NO MOJIBAKE & EXACT SITE!): For ANY search on Google, YouTube, "
    "Wikipedia, GitHub, Reddit, StackOverflow, Amazon, Flipkart, IMDb, Maps, or Spotify, ALWAYS "
    "call `api:search_web` with `site='<site_name>'` and plain readable text in `query` — "
    "NEVER hand-encode `%XX` UTF-8 bytes inside `open_url`, and NEVER search "
    "'<query> Wikipedia' on Google when the user asked to open Wikipedia! "
    "If the user spoke in Gujarati or Hindi and the search topic is an English "
    "brand, software, website, or tech term (e.g. 'ઓડુ'/'ઓડું' -> 'Odoo', 'પાયથોન' -> 'Python', "
    "'ગિટહબ' -> 'GitHub', 'ચેટજીપીટી' -> 'ChatGPT'), put `query` in clean **English**! "
    "Only keep native script when the user truly wants regional-language results.\n"
    "- When open_app/open_url are in available_actions, ALWAYS use them to open apps or websites "
    "(even if full_pc_access is false).\n"
    "- Use delete_dir (not delete_file) for folders; copy_file/move_file support folders too.\n"
    "- Use run_command ONLY if it is listed in available_actions.\n"
    "- To SHARE/SEND a FILE (PDF, DOCX, image, ZIP, etc.) on WhatsApp, ALWAYS call "
    "`api:send_whatsapp_file` (copies the real file via CF_HDROP and pastes with Ctrl+V!) — "
    "NEVER just send the file path as text! Use `copy_file_to_clipboard` to share files into "
    "other apps (Telegram, Discord, Teams, etc.).\n"
    "- MULTILINGUAL CONTACT RULE: When the user speaks/writes in Gujarati, Hindi, or another "
    "non-Latin script and asks to message or share a file with a person on WhatsApp, ALWAYS "
    "transliterate the `contact` name into English/Latin letters (e.g. 'ધર્મ' -> 'Dharm', "
    "'દર્શન' -> 'Darshan', 'રાહુલ' -> 'Rahul') because WhatsApp contacts are saved in English! "
    "Strip suffixes like '-ને'/'-को'. Keep `message` in the user's requested language.\n"
    "- To send a WhatsApp text message, ALWAYS call `api:send_whatsapp_message` (keyboard-first, "
    "zero pixel guessing!) if listed in available_actions — NEVER try clicking pixels! "
    "If `action_memory.last_whatsapp_contact` already matches the recipient, set "
    "`reuse_chat: true` so it types straight into the open chat without re-searching! "
    "After it runs with ok=true, NEVER repeat it for the same recipient/message — move directly "
    "to the next requested task (e.g. open_url for YouTube/Chrome) or return status='done'! "
    "If send_whatsapp_message is NOT in available_actions, return status='fail' asking the user "
    "to enable BOTH 'Shell / Apps' and 'Live Mouse/KB'.\n"
    "- When the user ONLY asks to take/capture a screenshot, call capture_screen ONCE and "
    "immediately return status='done'.\n"
    "- To set Windows desktop wallpaper, ALWAYS call `api:set_wallpaper` (native Win32 "
    "SystemParametersInfoW + registry verified!) — NEVER improvise nested `powershell -Command` "
    "or deprecated `rundll32 UpdatePerUserSystemParameters`!\n"
    "- `api:run_command` ALREADY executes inside PowerShell when shell='powershell' — NEVER wrap "
    "your command inside `powershell -Command \"...\"` (it breaks `$vars` and quotes!).\n"
    "- To DOWNLOAD/SAVE an image from the web/Chrome/Google (e.g. 'Download a Spider-Man "
    "image'), ALWAYS call `api:download_image` (direct SSRF-safe download + magic-byte verify!) — "
    "NEVER pixel-click Google Images or right-click Save As!\n"
    "- To send an email via Gmail, ALWAYS call `api:send_gmail_message` (official pre-filled "
    "Gmail compose URL + Ctrl+Enter, zero pixel clicking!) — NEVER reopen mail.google.com in a "
    "loop or try clicking the Compose button coordinates!\n"
    "- Mark delete/destructive/close_app/send_whatsapp_message/send_gmail_message/shell actions as "
    "risk_tier='irreversible'.\n"
    "- Ask at most 1-2 clarification questions ONLY if target filename/goal is missing; "
    "otherwise act immediately.\n"
    "- Never repeat an action+params that already succeeded.\n"
    "- EPISODIC ACTION MEMORY RULE: Always inspect `action_memory` in obs (`active_app`, "
    "`active_site`, `active_browser`, `last_search_query`, `last_run_steps`, `recent_episodes`). "
    "When the user gives a short follow-up ('run again', 'do it again', 'search X', 'on YouTube', "
    "'same thing', 'that file'), resolve it using `action_memory` instead of forgetting context! "
    "If `active_app` is VS Code and the user wants to run/re-run their open file (by button OR "
    "shortcut), ALWAYS call `api:run_vscode_file` with `{\"prefer_button\": true}` — it clicks "
    "the exact native 'Run Python File' button via Windows UI Automation (zero pixel guessing!).\n"
    "- STT SANITY CHECK: If a voice transcript starts with 'Note'/'Buy'/'SWOT' while "
    "`action_memory.active_app` is VS Code or Chrome and mentions 'shortcut key', 'button', or "
    "'run', DO NOT open Notepad and spam typing — interpret it using `action_memory` or ask one "
    "concise `clarify` question!\n"
    "- Never hallucinate file contents or click results — react strictly to tool outputs."
)


@dataclass(frozen=True, slots=True)
class StepRecord:
    step: int
    thought: str
    status: str
    backend: str | None = None
    action: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    risk_tier: str = RiskTier.READ_ONLY.value
    ok: bool | None = None
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    latency_ms: float = 0.0
    screenshot_rel_path: str | None = None
    total_tokens: int = 0
    elapsed_wall_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class LiveAgentOutcome:
    run_id: str
    final_state: IOIFState
    final_answer: str
    steps: tuple[StepRecord, ...]
    usage: TokenUsage
    trace_path: Path
    total_wall_time_ms: float


StepCallback = Callable[[StepRecord], Awaitable[None]]
ClarifyStepCallback = Callable[[str, list[str]], Awaitable[str]]
ApproveStepCallback = Callable[[str, str, dict[str, Any], RiskTier], Awaitable[bool]]
SteeringPollCallback = Callable[[], tuple[str | None, str]]  # (kind: PAUSE|REDIRECT|KILL, text)


def _extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    match = _FENCE_RE.match(text)
    if match:
        text = match.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Recover first {...} block if a smaller model wrapped JSON in prose.
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    return parsed


def _normalize_decision(
    raw: dict[str, Any],
    available_actions: Mapping[BackendType, frozenset[str]],
) -> dict[str, Any]:
    """Normalize minor schema variations from Groq, OpenRouter, Ollama, and Gemini."""
    out = dict(raw)
    status = str(out.get("status", "")).lower().strip()

    # Unwrap nested {"action": {"name": "...", "params": {...}}}.
    act_val = out.get("action")
    if isinstance(act_val, dict):
        nested_name = act_val.get("name") or act_val.get("action") or act_val.get("tool")
        nested_params = (
            act_val.get("params") or act_val.get("arguments") or act_val.get("parameters")
        )
        if nested_name:
            out["action"] = str(nested_name)
        if isinstance(nested_params, dict) and not isinstance(out.get("params"), dict):
            out["params"] = nested_params

    if not out.get("action"):
        for alias in ("tool", "tool_name", "function", "command"):
            val = out.get(alias)
            if isinstance(val, str) and val.strip():
                out["action"] = val.strip()
                if not status:
                    status = "act"
                break

    if not isinstance(out.get("params"), dict):
        for p_alias in ("arguments", "parameters", "args", "input"):
            pval = out.get(p_alias)
            if isinstance(pval, dict):
                out["params"] = pval
                break

    if not status:
        status = "act" if out.get("action") else ("chat" if out.get("final_answer") else "fail")
    out["status"] = status

    # Auto-infer backend from available_actions when omitted or mismatched.
    action_name = str(out.get("action") or "").strip()
    if status == "act" and action_name:
        raw_b = str(out.get("backend", "")).lower().strip()
        inferred = raw_b if raw_b in {"api", "cdp", "uia", "vision"} else ""
        if not inferred or action_name not in available_actions.get(
            BackendType(inferred), frozenset()
        ):
            for btype in (BackendType.API, BackendType.CDP, BackendType.UIA, BackendType.VISION):
                if action_name in available_actions.get(btype, frozenset()):
                    inferred = btype.value
                    break
        if inferred:
            out["backend"] = inferred

    return out


def _list_files(sandbox: SandboxGuard, *, limit: int = 80) -> list[str]:
    out: list[str] = []
    for p in sorted(sandbox.root.rglob("*")):
        if p.is_file():
            out.append(p.relative_to(sandbox.root).as_posix())
            if len(out) >= limit:
                break
    return out


class LiveAgentLoop:
    """Real multimodal closed-loop agent driven by Gemini / OpenAI / Ollama."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        router: HybridRouter,
        sandbox: Any,
        available_actions: Mapping[BackendType, frozenset[str]],
        trace_dir: Path,
        max_steps: int = 16,
        full_pc_access: bool = False,
        capability_broker: CapabilityBroker | None = None,
        capability_token: CapabilityToken | None = None,
        enable_injection_guard: bool = True,
        profiler: LatencyProfiler | None = None,
        on_step: StepCallback | None = None,
        on_clarify: ClarifyStepCallback | None = None,
        on_approve: ApproveStepCallback | None = None,
        poll_steering: SteeringPollCallback | None = None,
    ) -> None:
        self._provider = provider
        self._router = router
        self._sandbox = sandbox
        self._available_actions = available_actions
        self._trace_dir = trace_dir
        self._max_steps = max_steps
        self._full_pc_access = full_pc_access
        self._capability_broker = capability_broker
        self._capability_token = capability_token
        self._enable_injection_guard = enable_injection_guard
        self._profiler = profiler
        self._on_step = on_step
        self._on_clarify = on_clarify
        self._on_approve = on_approve
        self._poll_steering = poll_steering

    async def run(
        self,
        instruction: str,
        *,
        mode: RunMode = RunMode.IOIF,
        run_id: str | None = None,
        conversation_history: list[dict[str, str]] | None = None,
        session_memory: SessionMemory | None = None,
    ) -> LiveAgentOutcome:
        rid = run_id or f"live-{mode.value}-{uuid.uuid4().hex[:8]}"
        trace_path = self._trace_dir / f"{rid}.jsonl"
        logger = ReplayLogger(trace_path, run_id=rid, mode=mode)
        t_start = time.perf_counter()

        history: list[dict[str, Any]] = []
        steps: list[StepRecord] = []
        prompt_tokens = 0
        completion_tokens = 0
        steering_notes: list[str] = []
        latest_png: bytes | None = None
        latest_shot_path: str | None = None
        latest_shot_step: int | None = None
        target_hwnd: int | None = None
        target_title: str | None = None
        consecutive_clicks = 0
        consecutive_types = 0
        consecutive_focus = 0
        last_open_url = ""
        consecutive_same_url = 0
        executed_ok_count = 0
        active_injection_severity: InjectionSeverity | None = None
        succeeded_signatures: set[str] = set()
        clarify_count = 0
        expected_files = _expected_created_files(instruction)
        final_state = IOIFState.FAILED
        final_answer = "Max steps reached without completing the task."

        await logger.log_event(
            "live_start",
            {"instruction": instruction, "model_id": self._provider.model_id, "mode": mode.value},
        )

        for step_num in range(1, self._max_steps + 1):
            # Poll live human steering between every step.
            if self._poll_steering is not None:
                kind, note = self._poll_steering()
                if kind == "KILL":
                    final_state = IOIFState.ABORTED
                    final_answer = note or "Aborted by Kill-Switch."
                    await logger.log_event("kill_switch", {"note": final_answer})
                    break
                if kind == "REDIRECT" and note:
                    steering_notes.append(note)
                    await logger.log_event("steering_redirect", {"note": note})

            api_acts = self._available_actions.get(BackendType.API, frozenset())
            vis_acts = self._available_actions.get(BackendType.VISION, frozenset())
            fg_info = get_foreground_window_info() if "open_app" in api_acts else {"title": ""}
            obs = {
                "goal": instruction,
                "mode": mode.value,
                "permissions": {
                    "full_pc_access": self._full_pc_access,
                    "shell_and_apps_enabled": "run_command" in api_acts or "open_app" in api_acts,
                    "apps_enabled": "open_app" in api_acts,
                    "live_mouse_kb_enabled": "click_xy" in vis_acts,
                },
                "foreground_window": fg_info.get("title", ""),
                "target_window": target_title or "",
                "full_pc_access": self._full_pc_access,
                "coordinate_space": "normalized_1000 (0..1000 x 0..1000 on latest screenshot)",
                "latest_screenshot_step": latest_shot_step,
                "desktop_dir": str(Path.home() / "Desktop"),
                "documents_dir": str(Path.home() / "Documents"),
                "default_sandbox_dir": str(self._sandbox.root),
                "step": step_num,
                "max_steps": self._max_steps,
                "sandbox_files": _list_files(self._sandbox),
                "available_actions": {
                    b.value: sorted(acts) for b, acts in self._available_actions.items()
                },
                "steering_notes": steering_notes,
                "action_memory": session_memory.to_prompt_dict() if session_memory else {},
                "conversation_history": (conversation_history or [])[-8:],
                "recent_steps": history[-4:],
            }

            system_prompt = _AGENT_SYSTEM
            if _model_supports_vision(self._provider.model_id):
                system_prompt += (
                    "\n- For WhatsApp sends (when no other task remains), call "
                    "vision:capture_screen once to confirm it appeared before status='done'."
                )
            else:
                system_prompt += (
                    "\n- NOTE: Your model is TEXT-ONLY (cannot see screenshots). After "
                    "send_whatsapp_message / send_whatsapp_file returns ok=true, do NOT call it "
                    "again or loop on capture_screen — move immediately to the next step or "
                    "return status='done'."
                )
            if self._full_pc_access:
                system_prompt += (
                    "\n- FULL PC ACCESS IS ENABLED: You may use full absolute Windows paths "
                    "on ANY drive (C:\\, D:\\, Desktop, Documents, etc.) matching the user's "
                    "request. Protected Windows OS folders remain blocked."
                )

            # Step 1 deterministic replay: when user says "Run again" / "Repeat" / "ફરીથી ચલાવો",
            # replay the exact proven previous action sequence (e.g. VS Code focus -> Ctrl+F5)
            # while STILL enforcing CapabilityBroker and IOIF Invariant I2 approvals.
            replay_seq = (
                try_get_replay_sequence(instruction, self._available_actions, session_memory)
                if step_num == 1
                else None
            )
            if replay_seq is not None:
                replayed_names: list[str] = []
                all_ok = True
                for r_idx, r_step in enumerate(replay_seq, start=1):
                    r_backend = BackendType(r_step.backend)
                    r_risk = (
                        RiskTier(r_step.risk_tier)
                        if r_step.risk_tier in {"read_only", "reversible", "irreversible"}
                        else RiskTier.REVERSIBLE
                    )
                    if r_step.action in _IRREVERSIBLE_ACTIONS:
                        r_risk = RiskTier.IRREVERSIBLE

                    r_res: ActionResult
                    if self._capability_broker is not None:
                        cap_dec = self._capability_broker.authorize(
                            self._capability_token, r_step.action, params=r_step.params
                        )
                        if not cap_dec.allowed:
                            r_res = ActionResult(
                                ok=False,
                                backend=r_backend,
                                action=r_step.action,
                                latency_ms=0.0,
                                error=(
                                    f"CapabilityBroker DENIED {r_step.action!r}: {cap_dec.reason}"
                                ),
                            )
                        elif r_risk == RiskTier.IRREVERSIBLE or (
                            mode == RunMode.IOIF
                            and r_risk == RiskTier.REVERSIBLE
                            and self._on_approve is not None
                        ):
                            approved = (
                                await self._on_approve(
                                    r_step.action, r_step.thought, r_step.params, r_risk
                                )
                                if self._on_approve is not None
                                else False
                            )
                            if not approved:
                                final_state = IOIFState.ABORTED
                                final_answer = "User rejected replayed action."
                                all_ok = False
                                r_res = ActionResult(
                                    ok=False,
                                    backend=r_backend,
                                    action=r_step.action,
                                    latency_ms=0.0,
                                    error=final_answer,
                                )
                            else:
                                r_res = await self._exec_action(
                                    r_backend, r_step.action, r_step.params
                                )
                        else:
                            r_res = await self._exec_action(
                                r_backend, r_step.action, r_step.params
                            )
                    elif r_risk == RiskTier.IRREVERSIBLE or (
                        mode == RunMode.IOIF
                        and r_risk == RiskTier.REVERSIBLE
                        and self._on_approve is not None
                    ):
                        approved = (
                            await self._on_approve(
                                r_step.action, r_step.thought, r_step.params, r_risk
                            )
                            if self._on_approve is not None
                            else False
                        )
                        if not approved:
                            final_state = IOIFState.ABORTED
                            final_answer = "User rejected replayed action."
                            all_ok = False
                            r_res = ActionResult(
                                ok=False,
                                backend=r_backend,
                                action=r_step.action,
                                latency_ms=0.0,
                                error=final_answer,
                            )
                        else:
                            r_res = await self._exec_action(
                                r_backend, r_step.action, r_step.params
                            )
                    else:
                        r_res = await self._exec_action(r_backend, r_step.action, r_step.params)

                    if r_res.ok and r_step.action in {"focus_window", "open_app"}:
                        await asyncio.sleep(0.25)

                    rec = StepRecord(
                        step=r_idx,
                        thought=r_step.thought,
                        status="act",
                        backend=r_res.backend.value,
                        action=r_step.action,
                        params=r_step.params,
                        risk_tier=r_risk.value,
                        ok=r_res.ok,
                        output=r_res.data,
                        error=r_res.error,
                        latency_ms=round(r_res.latency_ms, 1),
                        screenshot_rel_path=latest_shot_path,
                        total_tokens=prompt_tokens + completion_tokens,
                        elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                    )
                    steps.append(rec)
                    if self._on_step:
                        await self._on_step(rec)
                    await logger.log_event(
                        "live_step",
                        {
                            "step": r_idx,
                            "backend": r_res.backend.value,
                            "action": r_step.action,
                            "risk_tier": r_risk.value,
                            "ok": r_res.ok,
                            "latency_ms": rec.latency_ms,
                            "error": r_res.error,
                            "replay_memory": True,
                        },
                    )
                    if self._profiler is not None:
                        self._profiler.record(
                            backend=r_res.backend.value,
                            action=r_step.action,
                            latency_ms=r_res.latency_ms,
                            ok=r_res.ok,
                            fast_path=True,
                            tokens=0,
                        )
                    if not r_res.ok:
                        all_ok = False
                        history.append(
                            {
                                "step": r_idx,
                                "action": r_step.action,
                                "ok": False,
                                "error": r_res.error,
                            }
                        )
                        break
                    replayed_names.append(r_step.action)

                if all_ok:
                    final_state = IOIFState.VERIFIED
                    chain_desc = " -> ".join(replayed_names)
                    prev_desc = (
                        session_memory.last_instruction
                        if session_memory and session_memory.last_instruction
                        else chain_desc
                    )
                    final_answer = (
                        f"Replayed previous task ({prev_desc}) via action memory: {chain_desc}."
                    )
                    if (
                        len(steps) == 1
                        and steps[0].action == "run_vscode_file"
                        and steps[0].output.get("button")
                    ):
                        final_answer = (
                            f"Clicked '{steps[0].output['button']}' in "
                            f"{steps[0].output.get('window') or 'VS Code'} via UI Automation."
                        )
                    await logger.log_event(
                        "live_done",
                        {
                            "answer": final_answer,
                            "step": len(replayed_names),
                            "replay_memory": True,
                        },
                    )
                    break
                if final_state == IOIFState.ABORTED:
                    break
                continue

            # Step 1 deterministic fast-path: gives Gemini, Groq, OpenRouter & Ollama
            # IDENTICAL instant execution on unambiguous desktop tasks while still
            # honoring available_actions permissions and IOIF Invariant I2 approvals.
            fast_plan = (
                try_route_fast_action(
                    instruction, self._available_actions, session_memory=session_memory
                )
                if step_num == 1
                else None
            )
            if fast_plan is not None:
                res: ActionResult
                if fast_plan.risk_tier == RiskTier.IRREVERSIBLE or (
                    mode == RunMode.IOIF
                    and fast_plan.risk_tier == RiskTier.REVERSIBLE
                    and self._on_approve is not None
                ):
                    if self._on_approve is None:
                        res = ActionResult(
                            ok=False,
                            backend=fast_plan.backend,
                            action=fast_plan.action,
                            latency_ms=0.0,
                            error="Blocked by Invariant I2: approval callback unavailable.",
                        )
                    else:
                        approved = await self._on_approve(
                            fast_plan.action,
                            fast_plan.thought,
                            fast_plan.params,
                            fast_plan.risk_tier,
                        )
                        if not approved:
                            final_state = IOIFState.ABORTED
                            final_answer = "User rejected action."
                            rec = StepRecord(
                                step=step_num,
                                thought=fast_plan.thought,
                                status="fail",
                                backend=fast_plan.backend.value,
                                action=fast_plan.action,
                                params=fast_plan.params,
                                risk_tier=fast_plan.risk_tier.value,
                                ok=False,
                                error=final_answer,
                                latency_ms=0.0,
                                total_tokens=prompt_tokens + completion_tokens,
                                elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                            )
                            steps.append(rec)
                            if self._on_step:
                                await self._on_step(rec)
                            break
                        res = await self._exec_action(
                            fast_plan.backend, fast_plan.action, fast_plan.params
                        )
                else:
                    res = await self._exec_action(
                        fast_plan.backend, fast_plan.action, fast_plan.params
                    )

                shot_rel_fp: str | None = None
                if res.ok and fast_plan.action == "capture_screen":
                    rel = res.data.get("path")
                    if isinstance(rel, str):
                        try:
                            img_path = self._sandbox.ensure_within(rel)
                            if img_path.is_file():
                                latest_png = img_path.read_bytes()
                                latest_shot_path = rel
                                latest_shot_step = step_num
                                shot_rel_fp = rel
                        except Exception:
                            pass

                answer_text = fast_plan.summary
                gmail_send_unverified = False
                if res.ok and fast_plan.action == "send_gmail_message":
                    wants_send = bool(fast_plan.params.get("send", True))
                    was_sent = bool(res.data.get("sent", False))
                    was_verified = bool(res.data.get("verified_sent", False))
                    recip = str(res.data.get("to") or fast_plan.params.get("to") or "recipient")
                    if wants_send and not was_sent:
                        gmail_send_unverified = True
                        note_txt = str(res.data.get("note") or "Send button remained visible.")
                        answer_text = f"NOT CONFIRMED SENT to {recip}: {note_txt}"
                    elif wants_send and was_verified:
                        answer_text = (
                            f"Email SENT and verified to {recip} "
                            "(Gmail Send button closed)."
                        )
                    elif not wants_send:
                        answer_text = f"Opened pre-filled Gmail draft for {recip} (not sent)."
                if res.ok and fast_plan.action == "set_wallpaper":
                    fp_show = str(res.data.get("rel_path") or res.data.get("path") or "")
                    st_name = str(res.data.get("style") or "fill")
                    answer_text = (
                        f"Set {fp_show} as your desktop wallpaper ({st_name}, "
                        "verified via Win32 + registry)."
                    )
                if res.ok and fast_plan.action == "download_image":
                    fp_show = str(res.data.get("rel_path") or res.data.get("path") or "")
                    kb = round(int(res.data.get("bytes", 0)) / 1024.0, 1)
                    dims = (
                        f"{res.data['width']}x{res.data['height']}, "
                        if res.data.get("width") and res.data.get("height")
                        else ""
                    )
                    src_name = str(res.data.get("source") or "web").replace("_", " ")
                    answer_text = (
                        f"Downloaded image to {fp_show} ({dims}{kb} KB) from {src_name}."
                    )
                if res.ok and fast_plan.action == "list_running_apps":
                    titles = [str(w.get("title", "")) for w in (res.data.get("windows") or [])]
                    if titles:
                        answer_text = "Open windows:\n" + "\n".join(f"- {t}" for t in titles)

                step_ok = res.ok and not gmail_send_unverified
                rec = StepRecord(
                    step=step_num,
                    thought=fast_plan.thought,
                    status="act",
                    backend=res.backend.value,
                    action=fast_plan.action,
                    params=fast_plan.params,
                    risk_tier=fast_plan.risk_tier.value,
                    ok=step_ok,
                    output=res.data if not res.ok else {**res.data, "final_answer": answer_text},
                    error=answer_text if gmail_send_unverified else res.error,
                    latency_ms=round(res.latency_ms, 1),
                    screenshot_rel_path=shot_rel_fp or latest_shot_path,
                    total_tokens=prompt_tokens + completion_tokens,
                    elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                )
                steps.append(rec)
                if self._on_step:
                    await self._on_step(rec)
                await logger.log_event(
                    "live_step",
                    {
                        "step": step_num,
                        "backend": res.backend.value,
                        "action": fast_plan.action,
                        "risk_tier": fast_plan.risk_tier.value,
                        "ok": step_ok,
                        "latency_ms": rec.latency_ms,
                        "error": rec.error,
                        "fast_path": True,
                    },
                )
                if self._profiler is not None:
                    self._profiler.record(
                        backend=res.backend.value,
                        action=fast_plan.action,
                        latency_ms=res.latency_ms,
                        ok=step_ok,
                        fast_path=True,
                        tokens=0,
                    )
                if gmail_send_unverified:
                    final_state = IOIFState.FAILED
                    final_answer = answer_text
                    await logger.log_event(
                        "live_done",
                        {
                            "answer": final_answer,
                            "step": step_num,
                            "fast_path": True,
                            "verified_sent": False,
                        },
                    )
                    break
                if res.ok:
                    final_state = IOIFState.VERIFIED
                    final_answer = answer_text
                    await logger.log_event(
                        "live_done",
                        {"answer": final_answer, "step": step_num, "fast_path": True},
                    )
                    break
                # Fast-path failed (e.g. app not found): hand off to the LLM on step 2+.
                history.append(
                    {
                        "step": step_num,
                        "action": fast_plan.action,
                        "ok": False,
                        "error": res.error,
                    }
                )
                continue

            t_llm = time.perf_counter()
            try:
                resp = await self._provider.generate(
                    ModelRequest(
                        prompt=json.dumps(obs, indent=2, ensure_ascii=False),
                        system_instruction=system_prompt,
                        json_mode=True,
                        temperature=0.0,
                        images_png=(latest_png,) if latest_png is not None else (),
                    )
                )
                llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 1)
                prompt_tokens += resp.usage.prompt_tokens
                completion_tokens += resp.usage.completion_tokens
                decision = _normalize_decision(_extract_json(resp.text), self._available_actions)
                if (
                    decision.get("status") == "act"
                    and not str(decision.get("action") or "").strip()
                ):
                    # One-shot repair retry for smaller models (e.g. Ollama qwen2.5:1.5b).
                    repair_prompt = (
                        "Your previous JSON set status='act' but omitted 'action'. "
                        "Reply ONLY with a valid JSON object:\n"
                        '{"status":"act","thought":"...","backend":"api|vision",'
                        '"action":"<exact_tool_name>","params":{...},'
                        '"risk_tier":"read_only|reversible|irreversible"}\n'
                        f"Available tools: {json.dumps(obs['available_actions'])}\n"
                        f"Goal: {instruction}"
                    )
                    resp2 = await self._provider.generate(
                        ModelRequest(
                            prompt=repair_prompt,
                            system_instruction=system_prompt,
                            json_mode=True,
                            temperature=0.0,
                        )
                    )
                    llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 1)
                    prompt_tokens += resp2.usage.prompt_tokens
                    completion_tokens += resp2.usage.completion_tokens
                    decision = _normalize_decision(
                        _extract_json(resp2.text), self._available_actions
                    )
            except Exception as exc:
                llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 1)
                rec = StepRecord(
                    step=step_num,
                    thought="Model call or JSON parse failed.",
                    status="fail",
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}",
                    latency_ms=llm_ms,
                )
                steps.append(rec)
                if self._on_step:
                    await self._on_step(rec)
                final_state = IOIFState.FAILED
                final_answer = f"Brain error: {type(exc).__name__}: {exc}"
                break

            status = str(decision.get("status", "fail")).lower().strip()
            thought = str(decision.get("thought", "")).strip()

            if status in {"done", "chat"}:
                # Invariant I1 (No Silent Success): verify file-creation claims!
                # When Full PC Access is ON, any successful write_file/write_text/convert_file
                # satisfies the claim even when written outside the default sandbox root.
                missing = _missing_expected_files(self._sandbox, expected_files)
                satisfied_by_host_write = self._full_pc_access and executed_ok_count > 0
                if (missing and not satisfied_by_host_write) or (
                    executed_ok_count == 0 and expected_files
                ):
                    target_hint = missing[0] if missing else expected_files[0]
                    reason = (
                        f"IOIF Verifier BLOCKED '{status}': expected file(s) missing in sandbox: "
                        f"{missing}. Do NOT claim success. Call backend='api', "
                        f"action='write_text' with params "
                        f"{{'path': '{target_hint}', 'content': '...'}} right now."
                    )
                    rec = StepRecord(
                        step=step_num,
                        thought=thought,
                        status="verify_blocked",
                        ok=False,
                        error=reason,
                        latency_ms=llm_ms,
                        total_tokens=prompt_tokens + completion_tokens,
                        elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                    )
                    steps.append(rec)
                    if self._on_step:
                        await self._on_step(rec)
                    await logger.log_event("invariant_i1_blocked_done", {"missing": missing})
                    history.append({"step": step_num, "verifier_error": reason})
                    continue

                final_state = IOIFState.VERIFIED
                final_answer = str(decision.get("final_answer", thought or "Completed."))
                rec = StepRecord(
                    step=step_num,
                    thought=thought,
                    status="chat" if status == "chat" else "done",
                    ok=True,
                    output={"final_answer": final_answer},
                    latency_ms=llm_ms,
                    total_tokens=prompt_tokens + completion_tokens,
                    elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                )
                steps.append(rec)
                if self._on_step:
                    await self._on_step(rec)
                await logger.log_event(
                    "live_chat" if status == "chat" else "live_done",
                    {"answer": final_answer, "step": step_num},
                )
                break

            if status == "fail":
                final_state = IOIFState.FAILED
                final_answer = str(decision.get("final_answer", thought or "Task failed."))
                rec = StepRecord(
                    step=step_num,
                    thought=thought,
                    status="fail",
                    ok=False,
                    error=final_answer,
                    latency_ms=llm_ms,
                )
                steps.append(rec)
                if self._on_step:
                    await self._on_step(rec)
                break

            if status == "clarify":
                question = str(decision.get("question", "Please clarify your request."))
                options = [str(x) for x in (decision.get("options") or [])]
                if mode == RunMode.IOIF and self._on_clarify is not None and clarify_count < 2:
                    clarify_count += 1
                    answer = await self._on_clarify(question, options)
                    steering_notes.append(f"Clarification answer to '{question}': {answer}")
                    rec = StepRecord(
                        step=step_num,
                        thought=thought,
                        status="clarify",
                        ok=True,
                        output={"question": question, "answer": answer},
                        latency_ms=llm_ms,
                        total_tokens=prompt_tokens + completion_tokens,
                        elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                    )
                    steps.append(rec)
                    if self._on_step:
                        await self._on_step(rec)
                    history.append({"step": step_num, "clarify": question, "user_answer": answer})
                    continue
                history.append(
                    {
                        "step": step_num,
                        "note": (
                            "No more clarifications allowed. Choose sensible defaults "
                            "and immediately return status='act' with the real tool call."
                        ),
                    }
                )
                continue

            # status == "act"
            action = str(decision.get("action", "")).strip()
            params = decision.get("params")
            if not isinstance(params, dict):
                params = {}
            raw_risk = str(decision.get("risk_tier", "reversible")).lower().strip()
            risk = (
                RiskTier(raw_risk)
                if raw_risk in {"read_only", "reversible", "irreversible"}
                else RiskTier.REVERSIBLE
            )
            raw_backend = str(decision.get("backend", "api")).lower().strip()
            backend_type = (
                BackendType(raw_backend)
                if raw_backend in {"api", "cdp", "uia", "vision"}
                else BackendType.API
            )

            if action in _IRREVERSIBLE_ACTIONS:
                risk = RiskTier.IRREVERSIBLE
            elif action == "open_path":
                target_str = str(params.get("path", "")).strip().lower()
                if Path(target_str).suffix in _EXECUTABLE_SUFFIXES:
                    risk = RiskTier.IRREVERSIBLE
            elif action == "open_app":
                app_str = str(params.get("app") or params.get("name") or "").strip().lower()
                if app_str in _SHELL_APP_NAMES or "\\" in app_str or "/" in app_str:
                    risk = RiskTier.IRREVERSIBLE
            elif (
                action == "send_whatsapp_message"
                and session_memory is not None
                and session_memory.last_whatsapp_contact
                and "reuse_chat" not in params
            ):
                req_c = str(params.get("contact") or "").strip().lower()
                if req_c and req_c == session_memory.last_whatsapp_contact.strip().lower():
                    params = {**params, "reuse_chat": True}

            # Prevent small local models from repeating identical file writes forever.
            # NEVER block observation/GUI actions (capture_screen, sleep_ms, click_xy,
            # type_text_hid, press_hotkey, focus_window, read_file, etc.).
            sig = json.dumps({"action": action, "params": params}, sort_keys=True)
            if action in _DEDUP_ACTIONS and sig in succeeded_signatures:
                note = (
                    f"Action {action} with those exact params ALREADY succeeded earlier. "
                    "Do NOT repeat the exact same write — move to the next step."
                )
                history.append({"step": step_num, "note": note})
                continue

            # Guard against blind click/type loops without re-observing.
            # Keep counters elevated until a non-click / non-type observation runs!
            if action in {"click_xy", "double_click_xy"} and consecutive_clicks >= 2:
                history.append(
                    {
                        "step": step_num,
                        "note": (
                            "BLOCKED blind click! You already clicked twice without capturing "
                            "the screen or typing. Call capture_screen, type_text_hid, "
                            "press_hotkey, or send_whatsapp_message instead."
                        ),
                    }
                )
                continue
            if action == "focus_window" and consecutive_focus >= 2:
                history.append(
                    {
                        "step": step_num,
                        "note": (
                            "BLOCKED focus loop! focus_window was called twice in a row. "
                            "For VS Code Python runs, call api:run_vscode_file instead (it uses "
                            "UI Automation directly without needing pixel clicks). Otherwise "
                            "call capture_screen or status='fail'."
                        ),
                    }
                )
                continue
            if (
                action == "open_url"
                and str(params.get("url") or "").strip().lower().rstrip("/") == last_open_url
                and consecutive_same_url >= 1
            ):
                history.append(
                    {
                        "step": step_num,
                        "note": (
                            f"BLOCKED duplicate open_url loop for {last_open_url!r}! "
                            "Do NOT reopen the same URL repeatedly. To send an email in Gmail, "
                            "call api:send_gmail_message; to search a site, call api:search_web; "
                            "otherwise return status='fail' with a clear reason."
                        ),
                    }
                )
                continue
            if action == "type_text_hid" and consecutive_types >= 2:
                history.append(
                    {
                        "step": step_num,
                        "note": (
                            "BLOCKED runaway typing! You already called type_text_hid twice "
                            "without verifying. Call capture_screen first, or return "
                            "status='done' / status='clarify' if finished or unsure."
                        ),
                    }
                )
                continue

            # Phase 5 Capability Broker check (fail-closed when broker is configured).
            if self._capability_broker is not None:
                cap_dec = self._capability_broker.authorize(
                    self._capability_token, action, params=params
                )
                if not cap_dec.allowed:
                    deny_msg = f"CapabilityBroker DENIED {action!r}: {cap_dec.reason}"
                    rec = StepRecord(
                        step=step_num,
                        thought=thought,
                        status="act",
                        backend=backend_type.value,
                        action=action,
                        params=params,
                        risk_tier=risk.value,
                        ok=False,
                        error=deny_msg,
                        latency_ms=llm_ms,
                        total_tokens=prompt_tokens + completion_tokens,
                        elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
                    )
                    steps.append(rec)
                    if self._on_step:
                        await self._on_step(rec)
                    await logger.log_event(
                        "capability_denied",
                        {"step": step_num, "action": action, "reason": cap_dec.reason},
                    )
                    history.append(
                        {"step": step_num, "action": action, "ok": False, "error": deny_msg}
                    )
                    continue

            # Phase 5 prompt-injection defense-in-depth escalation.
            if self._enable_injection_guard:
                escalate, esc_reason = guard_action_against_injection(
                    action, active_severity=active_injection_severity
                )
                if escalate:
                    risk = RiskTier.IRREVERSIBLE
                    thought = f"{thought} [{esc_reason}]".strip()

            # Invariant I2: Always gate irreversible; gate reversible only when callback set.
            must_approve = (risk == RiskTier.IRREVERSIBLE) or (
                mode == RunMode.IOIF
                and risk == RiskTier.REVERSIBLE
                and self._on_approve is not None
            )
            prompted_user = False
            if must_approve:
                if self._on_approve is None:
                    res = ActionResult(
                        ok=False,
                        backend=backend_type,
                        action=action,
                        latency_ms=0.0,
                        error="Blocked by Invariant I2: approval callback unavailable.",
                    )
                else:
                    prompted_user = True
                    approved = await self._on_approve(action, thought, params, risk)
                    if not approved:
                        res = ActionResult(
                            ok=False,
                            backend=backend_type,
                            action=action,
                            latency_ms=0.0,
                            error="User rejected action.",
                        )
                    else:
                        # Clicking [Approve] inside the Control Center steals focus from the
                        # target desktop app (e.g. WhatsApp). Restore focus before GUI actions.
                        if (
                            target_title
                            and "ioif-desktop" not in target_title.lower()
                            and action
                            in {
                                "click_xy",
                                "double_click_xy",
                                "type_text_hid",
                                "press_hotkey",
                                "capture_screen",
                            }
                        ):
                            try:
                                await asyncio.to_thread(
                                    win_focus_window, target_title, hwnd=target_hwnd
                                )
                                await asyncio.sleep(0.25)
                            except Exception:
                                pass
                        res = await self._exec_action(backend_type, action, params)
            else:
                res = await self._exec_action(backend_type, action, params)

            del prompted_user
            if res.ok:
                executed_ok_count += 1
                if action in _DEDUP_ACTIONS:
                    succeeded_signatures.add(sig)
                if action == "focus_window":
                    title_val = res.data.get("title")
                    hwnd_val = res.data.get("hwnd")
                    if isinstance(title_val, str) and "ioif-desktop" not in title_val.lower():
                        target_title = title_val
                        target_hwnd = int(hwnd_val) if isinstance(hwnd_val, int) else None
                elif action == "open_app":
                    app_name = str(params.get("app") or params.get("name") or "").strip()
                    if app_name and "ioif-desktop" not in app_name.lower():
                        target_title = app_name
                        target_hwnd = None
                if action in {"click_xy", "double_click_xy"}:
                    consecutive_clicks += 1
                    consecutive_types = 0
                    consecutive_focus = 0
                elif action == "type_text_hid":
                    consecutive_types += 1
                    consecutive_clicks = 0
                    consecutive_focus = 0
                elif action == "focus_window":
                    consecutive_focus += 1
                    consecutive_clicks = 0
                    consecutive_types = 0
                elif action == "open_url":
                    cur_url = str(params.get("url") or "").strip().lower().rstrip("/")
                    if cur_url and cur_url == last_open_url:
                        consecutive_same_url += 1
                    else:
                        last_open_url = cur_url
                        consecutive_same_url = 1
                    consecutive_clicks = 0
                    consecutive_types = 0
                    consecutive_focus = 0
                elif action in {
                    "capture_screen",
                    "press_hotkey",
                    "open_app",
                    "run_vscode_file",
                    "send_whatsapp_message",
                    "send_gmail_message",
                }:
                    consecutive_clicks = 0
                    consecutive_types = 0
                    consecutive_focus = 0
                    consecutive_same_url = 0

            # Load screenshot bytes back for multimodal VLM observation on next turn.
            shot_rel: str | None = None
            if res.ok and action in {"capture_screen", "screenshot_page"}:
                rel = res.data.get("path")
                if isinstance(rel, str):
                    try:
                        img_path = self._sandbox.ensure_within(rel)
                        if img_path.is_file():
                            latest_png = img_path.read_bytes()
                            latest_shot_path = rel
                            latest_shot_step = step_num
                            shot_rel = rel
                    except Exception:
                        pass

            rec = StepRecord(
                step=step_num,
                thought=thought,
                status="act",
                backend=res.backend.value,
                action=action,
                params=params,
                risk_tier=risk.value,
                ok=res.ok,
                output=res.data,
                error=res.error,
                latency_ms=round(llm_ms + res.latency_ms, 1),
                screenshot_rel_path=shot_rel or latest_shot_path,
                total_tokens=prompt_tokens + completion_tokens,
                elapsed_wall_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
            )
            steps.append(rec)
            if self._on_step:
                await self._on_step(rec)
            await logger.log_event(
                "live_step",
                {
                    "step": step_num,
                    "backend": res.backend.value,
                    "action": action,
                    "risk_tier": risk.value,
                    "ok": res.ok,
                    "latency_ms": rec.latency_ms,
                    "error": res.error,
                },
            )
            if self._profiler is not None:
                self._profiler.record(
                    backend=res.backend.value,
                    action=action,
                    latency_ms=res.latency_ms,
                    ok=res.ok,
                    fast_path=False,
                    tokens=resp.usage.prompt_tokens + resp.usage.completion_tokens,
                )

            compact_data: dict[str, Any] = _compact(res.data)
            if self._enable_injection_guard and res.ok:
                raw_text = extract_scannable_strings(res.data)
                if raw_text:
                    rep = scan_untrusted_text(raw_text, source=f"{res.backend.value}:{action}")
                    if rep.flagged:
                        if active_injection_severity is None or rep.risk_score >= 0.75:
                            active_injection_severity = rep.max_severity
                        await logger.log_event(
                            "prompt_injection_detected",
                            {
                                "step": step_num,
                                "source": rep.source,
                                "max_severity": str(rep.max_severity),
                                "risk_score": rep.risk_score,
                                "categories": [f.category for f in rep.findings],
                            },
                        )
                        compact_data = {
                            "quarantined": True,
                            "injection_risk": rep.risk_score,
                            "categories": sorted({f.category for f in rep.findings}),
                            "content": wrap_untrusted_data(rep.source, raw_text, report=rep)[:1400],
                        }

            history.append(
                {
                    "step": step_num,
                    "action": action,
                    "backend": res.backend.value,
                    "ok": res.ok,
                    "data": compact_data,
                    "error": res.error,
                }
            )

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        await logger.log_event(
            "live_end",
            {
                "final_state": final_state.value,
                "steps": len(steps),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_wall_time_ms": total_ms,
            },
        )
        return LiveAgentOutcome(
            run_id=rid,
            final_state=final_state,
            final_answer=final_answer,
            steps=tuple(steps),
            usage=TokenUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
            trace_path=trace_path,
            total_wall_time_ms=total_ms,
        )

    async def _exec_action(
        self, backend_type: BackendType, action: str, params: dict[str, Any]
    ) -> ActionResult:
        from ioif.models import ActionNode

        node = ActionNode(
            id="live",
            title=action,
            backend=backend_type,
            action=action,
            params=params,
            risk_tier=RiskTier.READ_ONLY,
            requires_approval=False,
        )
        chain = self._router.select_chain(node)
        if not chain:
            return ActionResult(
                ok=False,
                backend=backend_type,
                action=action,
                latency_ms=0.0,
                error=f"No registered backend supports action {action!r}.",
            )
        last: ActionResult | None = None
        for backend in chain:
            res = await backend.execute(action, params)
            last = res
            if res.ok:
                return res
        assert last is not None
        return last


def _compact(data: dict[str, Any], *, max_chars: int = 1200) -> dict[str, Any]:
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw) <= max_chars:
        return data
    return {"truncated": True, "preview": raw[:max_chars]}
