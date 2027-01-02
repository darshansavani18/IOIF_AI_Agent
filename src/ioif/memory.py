"""Structured episodic action memory for multi-turn follow-ups and context awareness.

Tracks exact past tool calls (backend, action, params, status) alongside derived active
context (`active_site`, `active_app`, `active_browser`, `last_search_query`,
`last_whatsapp_contact`, `last_file_path`, and `last_run_steps`) so follow-up commands
like "Run again", "Search TMKOC", or "On YouTube" behave intelligently across ALL brains.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Final

_HOST_TO_SITE: Final[dict[str, str]] = {
    "mail.google.com": "gmail",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "wikipedia.org": "wikipedia",
    "github.com": "github",
    "reddit.com": "reddit",
    "stackoverflow.com": "stackoverflow",
    "amazon.in": "amazon",
    "amazon.com": "amazon",
    "flipkart.com": "flipkart",
    "imdb.com": "imdb",
    "bing.com": "bing",
    "duckduckgo.com": "duckduckgo",
    "open.spotify.com": "spotify",
    "spotify.com": "spotify",
    "developer.mozilla.org": "mdn",
    "google.com": "google",
    "google.co.in": "google",
}

_PASSIVE_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "capture_screen",
        "screenshot_page",
        "sleep_ms",
        "stat_file",
        "list_dir",
        "list_running_apps",
    }
)

_MAX_EPISODES: Final[int] = 10
_MAX_REPLAY_STEPS: Final[int] = 6


def infer_site_from_url(url: str) -> str:
    """Extract canonical search site name from a URL (e.g. youtube.com -> 'youtube')."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
        host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        path = (parsed.path or "").lower()
        if "google." in host and path.startswith("/maps"):
            return "maps"
        for suffix, name in _HOST_TO_SITE.items():
            if host == suffix or host.endswith("." + suffix):
                # Subdomain wikipedia (en.wikipedia.org, gu.wikipedia.org, etc.)
                return name
    except Exception:
        pass
    return ""


@dataclass(frozen=True, slots=True)
class ActionStepMemory:
    """One successful executable tool call stored for replay & LLM grounding."""

    backend: str
    action: str
    params: dict[str, Any]
    risk_tier: str = "reversible"
    thought: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ActionStepMemory | None:
        action = str(raw.get("action") or "").strip()
        backend = str(raw.get("backend") or "api").strip().lower()
        params = raw.get("params")
        if not action or not isinstance(params, dict):
            return None
        return cls(
            backend=backend if backend in {"api", "cdp", "uia", "vision"} else "api",
            action=action,
            params=dict(params),
            risk_tier=str(raw.get("risk_tier") or "reversible"),
            thought=str(raw.get("thought") or ""),
        )


@dataclass
class SessionMemory:
    """Per-chat structured episodic action memory (JSON-serializable)."""

    active_app: str = ""
    active_site: str = ""
    active_browser: str = ""
    last_search_query: str = ""
    last_search_site: str = ""
    last_whatsapp_contact: str = ""
    last_email_recipient: str = ""
    last_file_path: str = ""
    last_instruction: str = ""
    last_answer: str = ""
    last_run_steps: list[ActionStepMemory] = field(default_factory=list)
    episodes: list[dict[str, Any]] = field(default_factory=list)

    def clear(self) -> None:
        self.active_app = ""
        self.active_site = ""
        self.active_browser = ""
        self.last_search_query = ""
        self.last_search_site = ""
        self.last_whatsapp_contact = ""
        self.last_email_recipient = ""
        self.last_file_path = ""
        self.last_instruction = ""
        self.last_answer = ""
        self.last_run_steps.clear()
        self.episodes.clear()

    def copy(self) -> SessionMemory:
        return SessionMemory.from_dict(self.to_dict())

    def record_outcome(
        self,
        *,
        instruction: str,
        steps: Sequence[Any],
        final_answer: str,
    ) -> None:
        """Update active context and replayable action recipe from a completed agent turn."""
        clean_inst = instruction.strip()
        if clean_inst:
            self.last_instruction = clean_inst
        if final_answer:
            self.last_answer = final_answer[:400]

        replayable: list[ActionStepMemory] = []
        episode_actions: list[dict[str, Any]] = []

        for step in steps:
            if isinstance(step, dict):
                status = str(step.get("status") or "")
                action = str(step.get("action") or "").strip()
                backend = str(step.get("backend") or "api").strip().lower()
                params = step.get("params") if isinstance(step.get("params"), dict) else {}
                ok = bool(step.get("ok"))
                risk = str(step.get("risk_tier") or "reversible")
                thought = str(step.get("thought") or "")
                output = step.get("output") if isinstance(step.get("output"), dict) else {}
            else:
                status = str(getattr(step, "status", "") or "")
                action = str(getattr(step, "action", "") or "").strip()
                backend = str(getattr(step, "backend", "") or "api").strip().lower()
                raw_params = getattr(step, "params", None)
                params = dict(raw_params) if isinstance(raw_params, dict) else {}
                ok = bool(getattr(step, "ok", False))
                risk = str(getattr(step, "risk_tier", "reversible") or "reversible")
                thought = str(getattr(step, "thought", "") or "")
                raw_out = getattr(step, "output", None)
                output = dict(raw_out) if isinstance(raw_out, dict) else {}

            if status != "act" or not action:
                continue

            episode_actions.append(
                {"backend": backend, "action": action, "params": params, "ok": ok}
            )
            if not ok:
                continue

            # Update derived active context from every successful action.
            if action == "open_app":
                app_name = str(params.get("app") or params.get("name") or "").strip()
                if app_name:
                    self.active_app = app_name
                    if app_name.lower() in {"chrome", "edge", "firefox", "brave"}:
                        self.active_browser = app_name.lower()
            elif action == "focus_window":
                title = str(output.get("title") or params.get("title") or "").strip()
                if title and "ioif-desktop" not in title.lower():
                    self.active_app = title
            elif action == "run_vscode_file":
                win = str(output.get("window") or "Visual Studio Code").strip()
                self.active_app = win or "Visual Studio Code"
            elif action == "open_url":
                url = str(params.get("url") or "").strip()
                site = infer_site_from_url(url)
                if site:
                    self.active_site = site
                browser = str(params.get("browser") or "").strip().lower()
                if browser:
                    self.active_browser = browser
                elif not self.active_browser:
                    self.active_browser = "chrome"
                # Track YouTube/Google query if encoded inside URL.
                if site in {"youtube", "google"} and "?" in url:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                    qval = (qs.get("search_query") or qs.get("q") or [""])[0].strip()
                    if qval:
                        self.last_search_query = qval
                        self.last_search_site = site
            elif action == "search_web":
                site = str(params.get("site") or "google").strip().lower()
                query = str(params.get("query") or params.get("q") or "").strip()
                browser = str(params.get("browser") or "").strip().lower()
                if site:
                    self.active_site = site
                    self.last_search_site = site
                if query:
                    self.last_search_query = query
                if browser:
                    self.active_browser = browser
            elif action == "play_youtube_video":
                query = str(params.get("query") or params.get("q") or "").strip()
                browser = str(params.get("browser") or "").strip().lower()
                self.active_site = "youtube"
                self.last_search_site = "youtube"
                if query:
                    self.last_search_query = query
                if browser:
                    self.active_browser = browser
            elif action == "send_gmail_message":
                recipient = str(params.get("to") or params.get("email") or "").strip()
                if recipient:
                    self.last_email_recipient = recipient
                self.active_site = "gmail"
                browser = str(params.get("browser") or "").strip().lower()
                if browser:
                    self.active_browser = browser
            elif action in {"send_whatsapp_message", "send_whatsapp_file"}:
                contact = str(params.get("contact") or params.get("phone") or "").strip()
                if contact:
                    self.last_whatsapp_contact = contact
                self.active_app = "whatsapp"
                fp = str(params.get("file_path") or "").strip()
                if fp:
                    self.last_file_path = fp
            elif action == "download_image":
                fp = str(output.get("rel_path") or output.get("path") or "").strip()
                if fp:
                    self.last_file_path = fp
                self.active_site = str(output.get("source") or "bing_images")
            elif action in {"write_text", "write_file", "write_json", "read_file", "read_text"}:
                fp = str(params.get("path") or "").strip()
                if fp:
                    self.last_file_path = fp

            if action not in _PASSIVE_ACTIONS:
                replayable.append(
                    ActionStepMemory(
                        backend=backend if backend in {"api", "cdp", "uia", "vision"} else "api",
                        action=action,
                        params=dict(params),
                        risk_tier=risk,
                        thought=thought,
                    )
                )

        # Preserve prior replayable recipe if the latest turn had zero executable actions
        # (e.g. a pure chat question like "what did you just do?").
        if replayable:
            self.last_run_steps = replayable[-_MAX_REPLAY_STEPS:]

        if episode_actions or clean_inst:
            self.episodes.append(
                {
                    "instruction": clean_inst[:180],
                    "actions": episode_actions[-5:],
                    "answer": (final_answer or "")[:200],
                }
            )
            if len(self.episodes) > _MAX_EPISODES:
                self.episodes = self.episodes[-_MAX_EPISODES:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_app": self.active_app,
            "active_site": self.active_site,
            "active_browser": self.active_browser,
            "last_search_query": self.last_search_query,
            "last_search_site": self.last_search_site,
            "last_whatsapp_contact": self.last_whatsapp_contact,
            "last_email_recipient": self.last_email_recipient,
            "last_file_path": self.last_file_path,
            "last_instruction": self.last_instruction,
            "last_answer": self.last_answer,
            "last_run_steps": [s.to_dict() for s in self.last_run_steps],
            "episodes": list(self.episodes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> SessionMemory:
        if not isinstance(raw, dict):
            return cls()
        parsed_steps: list[ActionStepMemory] = []
        for item in raw.get("last_run_steps") or []:
            if isinstance(item, dict):
                step = ActionStepMemory.from_dict(item)
                if step is not None:
                    parsed_steps.append(step)
        episodes = [e for e in (raw.get("episodes") or []) if isinstance(e, dict)]
        return cls(
            active_app=str(raw.get("active_app") or ""),
            active_site=str(raw.get("active_site") or ""),
            active_browser=str(raw.get("active_browser") or ""),
            last_search_query=str(raw.get("last_search_query") or ""),
            last_search_site=str(raw.get("last_search_site") or ""),
            last_whatsapp_contact=str(raw.get("last_whatsapp_contact") or ""),
            last_email_recipient=str(raw.get("last_email_recipient") or ""),
            last_file_path=str(raw.get("last_file_path") or ""),
            last_instruction=str(raw.get("last_instruction") or ""),
            last_answer=str(raw.get("last_answer") or ""),
            last_run_steps=parsed_steps[-_MAX_REPLAY_STEPS:],
            episodes=episodes[-_MAX_EPISODES:],
        )

    def to_prompt_dict(self) -> dict[str, Any]:
        """Compact view injected into LiveAgentLoop observations for ALL LLM brains."""
        return {
            "active_app": self.active_app,
            "active_site": self.active_site,
            "active_browser": self.active_browser,
            "last_search_query": self.last_search_query,
            "last_search_site": self.last_search_site,
            "last_whatsapp_contact": self.last_whatsapp_contact,
            "last_email_recipient": self.last_email_recipient,
            "last_file_path": self.last_file_path,
            "last_instruction": self.last_instruction,
            "last_run_steps": [s.to_dict() for s in self.last_run_steps],
            "recent_episodes": self.episodes[-5:],
        }

    def summary_dict(self) -> dict[str, Any]:
        return {
            "active_app": self.active_app,
            "active_site": self.active_site,
            "active_browser": self.active_browser,
            "last_search_query": self.last_search_query,
            "last_search_site": self.last_search_site,
            "replay_step_count": len(self.last_run_steps),
            "episode_count": len(self.episodes),
        }
