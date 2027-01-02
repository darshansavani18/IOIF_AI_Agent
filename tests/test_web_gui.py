"""Integration tests for the Live Agent localhost Browser Control Center HTTP API."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

from overlay.web_gui import GuiController, make_server
from providers.base import ModelRequest, ModelResponse

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _req(
    url: str,
    *,
    method: str = "GET",
    data: dict[str, object] | None = None,
    token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers: dict[str, str] = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-IOIF-Token"] = token
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _OPENER.open(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class _StubLiveBrain:
    def __init__(self) -> None:
        self._turn = 0

    @property
    def model_id(self) -> str:
        return "stub-live-brain"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self._turn += 1
        if self._turn == 1:
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "clarify",
                        "thought": "Need output name",
                        "question": "Which filename?",
                        "options": ["report.md"],
                    }
                ),
                model_id=self.model_id,
            )
        if self._turn == 2:
            return ModelResponse(
                text=json.dumps(
                    {
                        "status": "act",
                        "thought": "Write report.md",
                        "backend": "api",
                        "action": "write_text",
                        "params": {"path": "report.md", "content": "# Live"},
                        "risk_tier": "reversible",
                    }
                ),
                model_id=self.model_id,
            )
        return ModelResponse(
            text=json.dumps(
                {"status": "done", "thought": "Finished", "final_answer": "Wrote report.md"}
            ),
            model_id=self.model_id,
        )


def test_live_web_gui_flow_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    controller = GuiController(
        tmp_path / "gui_box",
        trace_dir=tmp_path / "traces",
        env_path=tmp_path / "missing.env",
    )
    server = make_server(controller, host="127.0.0.1", port=0)
    token = str(server.auth_token)  # type: ignore[attr-defined]
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with _OPENER.open(f"{base}/", timeout=5) as resp:
            assert resp.status == 200
            cookie_hdr = resp.headers.get("Set-Cookie", "")
            assert "ioif_session=" in cookie_hdr
            assert "HttpOnly" in cookie_hdr and "SameSite=Strict" in cookie_hdr
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("X-Frame-Options") == "DENY"
            assert b"IOIF-Desktop Live Agent" in resp.read()

        # Security hardening checks: unauthenticated, spoofed Host, spoofed Origin, oversized body.
        assert _req(f"{base}/api/state")[0] == 401
        assert _req(f"{base}/api/run", method="POST", data={"instruction": "hi"})[0] == 401
        assert (
            _req(
                f"{base}/api/state",
                token=token,
                extra_headers={"Host": "evil.example"},
            )[0]
            == 403
        )
        assert (
            _req(
                f"{base}/api/run",
                method="POST",
                data={"instruction": "hi"},
                token=token,
                extra_headers={"Origin": "https://evil.example"},
            )[0]
            == 403
        )
        assert (
            _req(
                f"{base}/api/run",
                method="POST",
                data={"instruction": "hi"},
                token=token,
                extra_headers={"Content-Length": str(20 * 1024 * 1024)},
            )[0]
            == 413
        )

        # HostPathGuard blocks secret files & credential directories directly.
        from ioif.errors import SandboxViolationError
        from safety.sandbox import HostPathGuard

        hp = HostPathGuard(tmp_path / "gui_box")
        for bad in (
            tmp_path / ".env",
            tmp_path / "server.key",
            tmp_path / "cert.pfx",
            tmp_path / ".ssh" / "id_rsa",
            tmp_path / "Google" / "Chrome" / "User Data" / "Default" / "Cookies",
        ):
            with pytest.raises(SandboxViolationError):
                hp.resolve(bad)
        # Non-secret template remains allowed.
        assert hp.resolve(tmp_path / ".env.example").name == ".env.example"

        assert _req(f"{base}/api/sandbox/file?path=../secret.txt", token=token)[0] == 403
        assert _req(f"{base}/api/sandbox/raw?path=../secret.png", token=token)[0] == 403

        # Missing API key returns clean 400.
        code, err = _req(
            f"{base}/api/test-brain",
            method="POST",
            data={"provider": "gemini", "api_key": ""},
            token=token,
        )
        assert code == 400 and "GEMINI_API_KEY" in str(err["error"])

        with patch("overlay.web_gui.build_provider", return_value=_StubLiveBrain()):
            code, _ = _req(
                f"{base}/api/run",
                method="POST",
                data={
                    "instruction": "Write a report",
                    "mode": "ioif",
                    "provider": "gemini",
                    "auto_approve_safe": False,
                },
                token=token,
            )
            assert code == 202

            def wait_kind(kind: str) -> dict[str, object]:
                for _ in range(50):
                    _, st = _req(f"{base}/api/state", token=token)
                    prompt = st.get("pending_prompt")
                    if isinstance(prompt, dict) and prompt.get("kind") == kind:
                        return prompt
                    time.sleep(0.05)
                pytest.fail(f"Timed out waiting for prompt kind={kind}")

            wait_kind("clarify")
            assert (
                _req(
                    f"{base}/api/clarify",
                    method="POST",
                    data={"answer": "report.md"},
                    token=token,
                )[0]
                == 200
            )
            wait_kind("approve")
            assert (
                _req(f"{base}/api/approve", method="POST", data={"approved": True}, token=token)[0]
                == 200
            )

            final_state: dict[str, object] = {}
            for _ in range(50):
                _, final_state = _req(f"{base}/api/state", token=token)
                if not final_state["running"]:
                    break
                time.sleep(0.05)

            assert final_state["fsm_state"] == "VERIFIED"
            assert (tmp_path / "gui_box" / "report.md").read_text(encoding="utf-8") == "# Live"

            # Persistent chat history: auto-saved, searchable, renameable, reloadable, deletable.
            cid = str(final_state["chat_id"])
            assert int(str(final_state["chat_count"])) == 1
            code, listed = _req(f"{base}/api/chats?q=report", token=token)
            assert code == 200 and len(listed["chats"]) == 1  # type: ignore[arg-type]
            assert listed["chats"][0]["id"] == cid  # type: ignore[index]

            assert len(_req(f"{base}/api/chats?q=zzzz_none", token=token)[1]["chats"]) == 0  # type: ignore[arg-type]
            assert _req(f"{base}/api/chats/get?id=../evil", token=token)[0] == 400

            # New Chat archives the completed chat and starts a clean session.
            assert _req(f"{base}/api/clear", method="POST", data={}, token=token)[0] == 200
            _, after_clear = _req(f"{base}/api/state", token=token)
            assert after_clear["chat_id"] != cid and after_clear["steps"] == []

            # Rename and reload the old chat.
            code, ren = _req(
                f"{base}/api/chats/rename",
                method="POST",
                data={"id": cid, "title": "My Report Chat"},
                token=token,
            )
            assert code == 200 and ren["chat"]["title"] == "My Report Chat"  # type: ignore[index]

            code, loaded = _req(
                f"{base}/api/chats/load", method="POST", data={"id": cid}, token=token
            )
            assert code == 200 and loaded["chat"]["title"] == "My Report Chat"  # type: ignore[index]
            _, restored = _req(f"{base}/api/state", token=token)
            assert restored["chat_id"] == cid and restored["fsm_state"] == "VERIFIED"
            assert any(s.get("status") == "user" for s in restored["steps"])  # type: ignore[union-attr]

            # Delete removes it permanently and resets active empty view.
            assert (
                _req(f"{base}/api/chats/delete", method="POST", data={"id": cid}, token=token)[0]
                == 200
            )
            assert len(_req(f"{base}/api/chats", token=token)[1]["chats"]) == 0  # type: ignore[arg-type]
    finally:
        server.shutdown()
        server.server_close()
