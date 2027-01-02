"""Tests for provider-agnostic fast-path routing, JSON normalization, and repair retry."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from actions.api_fs import SHELL_ACTIONS, SUPPORTED_API_FS_ACTIONS, ApiFsBackend
from actions.apps import (
    APP_ACTIONS,
    MESSAGING_ACTIONS,
    copy_file_to_clipboard,
    send_whatsapp_file,
)
from actions.vision_hid import SUPPORTED_VISION_ACTIONS, VisionHidBackend
from ioif.agent_loop import LiveAgentLoop, _extract_json, _normalize_decision
from ioif.fast_router import try_route_fast_action
from ioif.models import BackendType, IOIFState, RiskTier
from providers.base import ModelRequest, ModelResponse, TokenUsage
from router.hybrid import HybridRouter
from safety.sandbox import HostPathGuard


def _all_actions() -> dict[BackendType, frozenset[str]]:
    return {
        BackendType.API: SUPPORTED_API_FS_ACTIONS | SHELL_ACTIONS | APP_ACTIONS | MESSAGING_ACTIONS,
        BackendType.VISION: SUPPORTED_VISION_ACTIONS,
    }


def test_fast_router_matches_common_desktop_tasks_identically() -> None:
    acts = _all_actions()

    wa1 = try_route_fast_action("send hi message to Dharm on whatsapp", acts)
    assert wa1 is not None and wa1.action == "send_whatsapp_message"
    assert wa1.params == {"contact": "Dharm", "message": "hi", "send": True}
    assert wa1.risk_tier == RiskTier.IRREVERSIBLE

    wa2 = try_route_fast_action("open whatsapp app and send hi message to Dharm", acts)
    assert wa2 is not None and wa2.params == {"contact": "Dharm", "message": "hi", "send": True}

    wa_phone = try_route_fast_action("send hello to +91 98765 43210 on whatsapp", acts)
    assert wa_phone is not None and wa_phone.params["phone"] == "+91 98765 43210"

    app = try_route_fast_action("open chrome", acts)
    assert app is not None and app.action == "open_app" and app.params == {"app": "chrome"}

    yt = try_route_fast_action(
        "open new tab in chrome and open youtube.com and then search virat kohli", acts
    )
    assert yt is not None and yt.action == "open_url"
    assert yt.params["browser"] == "chrome"
    assert "youtube.com/results?search_query=virat+kohli" in yt.params["url"]

    url = try_route_fast_action("open github.com in edge", acts)
    assert url is not None and url.params == {"url": "https://github.com", "browser": "edge"}

    shot = try_route_fast_action("take screentshot again", acts)
    assert shot is not None and shot.action == "capture_screen"

    lst = try_route_fast_action("list running apps", acts)
    assert lst is not None and lst.action == "list_running_apps"

    foc = try_route_fast_action("focus whatsapp", acts)
    assert foc is not None and foc.action == "focus_window" and foc.params == {"title": "whatsapp"}

    # Respects disabled permissions & ignores pure LLM questions / file creation tasks.
    no_wa = {
        BackendType.API: SUPPORTED_API_FS_ACTIONS,
        BackendType.VISION: SUPPORTED_VISION_ACTIONS,
    }
    assert try_route_fast_action("send hi message to Dharm on whatsapp", no_wa) is None
    assert try_route_fast_action("what is whatsapp", acts) is None
    assert try_route_fast_action("create notes.pdf on Desktop", acts) is None


def test_normalize_decision_and_extract_json_handles_small_model_drift() -> None:
    acts = _all_actions()
    parsed = _extract_json('Sure! {"tool":"open_app","args":{"app":"chrome"}} hope that helps')
    norm = _normalize_decision(parsed, acts)
    assert norm["status"] == "act"
    assert norm["backend"] == "api"
    assert norm["action"] == "open_app"
    assert norm["params"] == {"app": "chrome"}

    nested = _normalize_decision(
        {"status": "act", "action": {"name": "capture_screen", "params": {"path": "a.png"}}},
        acts,
    )
    assert nested["backend"] == "vision"
    assert nested["action"] == "capture_screen"
    assert nested["params"] == {"path": "a.png"}


class _RecordingHid:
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


class _FailingBrain:
    """Proves fast-path works identically even when the underlying LLM returns bad JSON."""

    def __init__(self, replies: list[str] | None = None) -> None:
        self.calls = 0
        self._replies = list(replies or [])

    @property
    def model_id(self) -> str:
        return "tiny-local-model"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        self.calls += 1
        text = self._replies.pop(0) if self._replies else '{"status":"act"}'
        return ModelResponse(
            text=text,
            model_id="tiny-local-model",
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1),
        )


async def test_fast_path_executes_whatsapp_with_i2_approval_without_calling_llm(
    tmp_path: Path,
) -> None:
    import actions.apps as apps_mod

    box = tmp_path / "fp_box"
    box.mkdir()
    guard = HostPathGuard(box)
    hid = _RecordingHid()
    api = ApiFsBackend(guard, allow_shell=True, allow_apps=True, hid=hid)
    vis = VisionHidBackend(sandbox=guard, hid=hid, allow_live_input=True)
    brain = _FailingBrain()
    approvals: list[tuple[str, RiskTier]] = []

    async def on_approve(
        action: str, thought: str, params: dict[str, object], risk: RiskTier
    ) -> bool:
        del thought, params
        approvals.append((action, risk))
        return True

    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([api, vis]),
        sandbox=guard,
        available_actions=_all_actions(),
        trace_dir=tmp_path / "runs",
        on_approve=on_approve,
    )
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 10, "pid": 20, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        out = await loop.run("send hi message to Dharm on whatsapp")

    assert out.final_state == IOIFState.VERIFIED
    assert brain.calls == 0  # Same exact behavior on Ollama / OpenRouter / Groq / Gemini!
    assert approvals == [("send_whatsapp_message", RiskTier.IRREVERSIBLE)]
    assert ("type", "Dharm") in hid.events and ("type", "hi") in hid.events


async def test_agent_loop_one_shot_repair_recovers_missing_action(tmp_path: Path) -> None:
    box = tmp_path / "rep_box"
    box.mkdir()
    guard = HostPathGuard(box)
    api = ApiFsBackend(guard)
    brain = _FailingBrain(
        replies=[
            json.dumps({"status": "act", "thought": "forgot action"}),
            json.dumps(
                {
                    "status": "act",
                    "thought": "write file",
                    "backend": "api",
                    "action": "write_text",
                    "params": {"path": "fixed.txt", "content": "ok"},
                    "risk_tier": "reversible",
                }
            ),
            json.dumps({"status": "done", "thought": "done", "final_answer": "Created fixed.txt"}),
        ]
    )
    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([api]),
        sandbox=guard,
        available_actions={BackendType.API: SUPPORTED_API_FS_ACTIONS},
        trace_dir=tmp_path / "runs",
    )
    out = await loop.run("write fixed.txt with ok")
    assert out.final_state == IOIFState.VERIFIED
    assert (box / "fixed.txt").read_text(encoding="utf-8") == "ok"
    assert brain.calls == 3


def test_whatsapp_file_share_fast_router_clipboard_and_secret_block(tmp_path: Path) -> None:
    import pytest

    import actions.apps as apps_mod
    from safety.capabilities import CapabilityBroker, CapabilityProfile
    from safety.injection_guard import InjectionSeverity, guard_action_against_injection

    acts = _all_actions()

    # Exact user phrasing from screenshot!
    plan = try_route_fast_action(
        "now share the Coursera F1.pdf file to the Dharm in whatsapp from D:\\", acts
    )
    assert plan is not None and plan.action == "send_whatsapp_file"
    assert plan.params["file_path"] == r"D:\Coursera F1.pdf"
    assert plan.params["contact"] == "Dharm"
    assert plan.params["send"] is True
    assert plan.risk_tier == RiskTier.IRREVERSIBLE

    plan2 = try_route_fast_action(
        r"share D:\report.pdf with Dharm on whatsapp saying check this", acts
    )
    assert plan2 is not None and plan2.action == "send_whatsapp_file"
    assert plan2.params == {
        "file_path": r"D:\report.pdf",
        "contact": "Dharm",
        "caption": "check this",
        "send": True,
    }

    # Verify CF_HDROP clipboard + Ctrl+V paste flow (no real clipboard/desktop touched).
    pdf = tmp_path / "Coursera F1.pdf"
    pdf.write_bytes(b"%PDF-1.4 dummy")
    copied: list[str] = []
    hid = _RecordingHid()
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 1, "pid": 2, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        res = send_whatsapp_file(
            file_path=pdf,
            contact="Dharm",
            caption="Here is the PDF",
            hid=hid,
            send=True,
            sleep_fn=lambda _s: None,
            clipboard_fn=lambda p: (copied.append(str(p)), {"bytes": 14})[1],
            send_button_finder=None,
        )
    assert res["sent"] is True and res["file_name"] == "Coursera F1.pdf"
    assert copied == [str(pdf)]
    assert hid.events == [
        ("hotkey", ("ctrl", "n")),
        ("hotkey", ("ctrl", "a")),
        ("hotkey", ("backspace",)),
        ("type", "Dharm"),
        ("hotkey", ("down",)),
        ("hotkey", ("enter",)),
        ("hotkey", ("ctrl", "v")),
        ("type", "Here is the PDF"),
        ("hotkey", ("enter",)),
        ("hotkey", ("enter",)),
    ]

    # When the green Send button is detected, click it directly & report preview_closed!
    hid_btn = _RecordingHid()
    calls = iter([(1480, 810), None])
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 1, "pid": 2, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        res_btn = send_whatsapp_file(
            file_path=pdf,
            contact="Dharm",
            hid=hid_btn,
            send=True,
            sleep_fn=lambda _s: None,
            clipboard_fn=lambda p: {"bytes": 14},
            send_button_finder=lambda **_kw: next(calls),
        )
    assert res_btn["send_button_clicked"] is True and res_btn["preview_closed"] is True
    assert ("click", (1480, 810, "left")) in hid_btn.events

    # Secret files (.env / .pem) MUST be refused.
    secret_env = tmp_path / ".env"
    secret_env.write_text("GEMINI_API_KEY=secret", encoding="utf-8")
    with pytest.raises(PermissionError):
        copy_file_to_clipboard(secret_env)
    with pytest.raises(PermissionError):
        send_whatsapp_file(file_path=secret_env, contact="Dharm", hid=_RecordingHid())

    # Phase 5 capability & injection guard enforcement.
    broker = CapabilityBroker()
    ro = broker.issue_profile_token(run_id="t", profile=CapabilityProfile.READ_ONLY)
    assert broker.authorize(ro, "send_whatsapp_file").allowed is False
    esc, _ = guard_action_against_injection(
        "send_whatsapp_file", active_severity=InjectionSeverity.CRITICAL
    )
    assert esc is True


def test_multilingual_contact_transliteration_and_aliases(tmp_path: Path) -> None:
    import json

    from actions.translit import resolve_contact_name, transliterate_indic_to_latin

    # Gujarati & Hindi names (including accidentally attached dative suffixes!)
    assert resolve_contact_name("ધર્મ") == "Dharm"
    assert resolve_contact_name("ધર્મને") == "Dharm"
    assert resolve_contact_name("દર્શન") == "Darshan"
    assert resolve_contact_name("રાહુલને") == "Rahul"
    assert resolve_contact_name("धर्मको") == "Dharm"
    assert resolve_contact_name("विराट") == "Virat"
    # Rule-based unseen Gujarati/Hindi names work too!
    assert transliterate_indic_to_latin("રોનક") == "Ronak"
    assert transliterate_indic_to_latin("અનિલ") == "Anil"
    assert resolve_contact_name("Dharm") == "Dharm"

    # Persistent alias book overrides transliteration (`contacts.json`).
    alias_file = tmp_path / "contacts.json"
    alias_file.write_text(json.dumps({"મમ્મી": "Mom", "d": "Dharm Savani"}), encoding="utf-8")
    assert resolve_contact_name("મમ્મી", aliases_path=alias_file) == "Mom"
    assert resolve_contact_name("મમ્મીને", aliases_path=alias_file) == "Mom"
    assert resolve_contact_name("d", aliases_path=alias_file) == "Dharm Savani"


def test_contacts_csv_phone_lookup_and_two_pass_candidates(tmp_path: Path) -> None:
    from actions.translit import contact_search_candidates, resolve_contact_match

    # Two-pass candidate list: English transliteration first, original script fallback.
    cands = contact_search_candidates("ધર્મને")
    assert cands[0] == "Dharm" and "ધર્મ" in cands

    # Google Contacts CSV format (`Name`, `Phone 1 - Value` with `:::` separator).
    csv_file = tmp_path / "contacts.csv"
    csv_file.write_text(
        "Name,Phone 1 - Value\n"
        "Dharm Savani,+91 98765 43210 ::: +91 11111 22222\n"
        "Rahul Patel,+91 99999 88888\n",
        encoding="utf-8",
    )
    hit = resolve_contact_match("ધર્મને", aliases_path=tmp_path / "none.json", csv_path=csv_file)
    assert hit.source == "csv"
    assert hit.display_name == "Dharm Savani"
    assert hit.phone == "919876543210"
    assert hit.candidates[0] == "Dharm Savani" and "ધર્મ" in hit.candidates


def test_whatsapp_gujarati_message_uses_clipboard_paste() -> None:
    import actions.apps as apps_mod

    pasted: list[str] = []
    hid = _RecordingHid()
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 1, "pid": 2, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title},
        ),
    ):
        res = apps_mod.send_whatsapp_message(
            contact="ધર્મને",
            message="હેલ્લો",
            hid=hid,
            send=True,
            sleep_fn=lambda _s: None,
            text_clipboard_fn=lambda t: (pasted.append(t), {"chars": len(t)})[1],
        )
    assert res["contact"] == "Dharm"
    assert res["input_method"] == "clipboard_paste"
    assert pasted == ["હેલ્લો"]
    assert ("hotkey", ("ctrl", "v")) in hid.events
    assert hid.events[-1] == ("hotkey", ("enter",))


def test_fast_router_gujarati_and_hindi_voice_commands() -> None:
    acts = _all_actions()

    # Exact spoken phrases from user's real traces!
    gu_wa = try_route_fast_action("ધર્મને વોટ્સએપમાં હેલ્લો મોકલ.", acts)
    assert gu_wa is not None and gu_wa.action == "send_whatsapp_message"
    assert gu_wa.params == {"contact": "Dharm", "message": "હેલ્લો", "send": True}
    assert gu_wa.risk_tier == RiskTier.IRREVERSIBLE

    gu_wa_short = try_route_fast_action("ધર્મને વોટ્સએપમાં હેલો.", acts)
    assert gu_wa_short is not None and gu_wa_short.params["contact"] == "Dharm"

    hi_wa = try_route_fast_action("राहुल को व्हाट्सएप पर हाय भेजो", acts)
    assert hi_wa is not None and hi_wa.action == "send_whatsapp_message"
    assert hi_wa.params == {"contact": "Rahul", "message": "हाय", "send": True}

    gu_shot = try_route_fast_action("સ્ક્રીનશોટ લો", acts)
    assert gu_shot is not None and gu_shot.action == "capture_screen"

    hi_app = try_route_fast_action("क्रोम खोलो", acts)
    assert hi_app is not None and hi_app.action == "open_app" and hi_app.params == {"app": "chrome"}

    gu_app = try_route_fast_action("વોટ્સએપ ખોલો", acts)
    assert gu_app is not None and gu_app.params == {"app": "whatsapp"}

    gu_yt = try_route_fast_action("યુટ્યુબમાં ટેક્નો ગેમ સર્ચ કરો", acts)
    assert gu_yt is not None and gu_yt.action == "search_web"
    assert gu_yt.params == {"query": "ટેક્નો ગેમ", "site": "youtube", "browser": "chrome"}

    # Compound commands ("અને") MUST fall through to LLM so step 2 isn't dropped!
    compound = try_route_fast_action(
        "ધર્મને વોટ્સએપમાં હેલ્લો મોકલ અને યુટ્યુબમાં ટેક્નો ગેમનો નવો વીડિયો ઓપન કરો.", acts
    )
    assert compound is None


def test_play_youtube_video_lookup_and_multilingual_routing() -> None:
    from actions.apps import find_youtube_video, play_youtube_video

    seen_urls: list[str] = []
    opened: list[tuple[str, str | None]] = []

    def fake_http_get(url: str) -> str:
        seen_urls.append(url)
        return (
            '<html>"videoRenderer":{"videoId":"abc12345678","thumbnail":{},'
            '"title":{"runs":[{"text":"Test \\"Latest\\" Video"}]}}</html>'
        )

    def fake_opener(url: str, *, browser: str | None = None) -> dict[str, object]:
        opened.append((url, browser))
        return {"url": url, "browser": browser or "default", "opened": True}

    found = find_youtube_video("Total Gaming", latest=True, http_get=fake_http_get)
    assert found == {
        "video_id": "abc12345678",
        "title": 'Test "Latest" Video',
        "url": "https://www.youtube.com/watch?v=abc12345678",
        "query": "Total Gaming",
        "latest": True,
    }
    assert seen_urls[-1].endswith("&sp=CAI%253D")
    assert "search_query=Total+Gaming" in seen_urls[-1]

    played = play_youtube_video(
        "Total Gaming",
        browser="chrome",
        latest=True,
        http_get=fake_http_get,
        opener=fake_opener,
    )
    assert played["opened"] is True
    assert played["browser"] == "chrome"
    assert opened == [("https://www.youtube.com/watch?v=abc12345678", "chrome")]

    # Multilingual voice routing (provider-agnostic parity).
    acts = _all_actions()

    gu_vid = try_route_fast_action("કોલ અને તેમાં ટોટલ ગેમિંગનો નવો વીડિયો ઓપન કરો.", acts)
    assert gu_vid is not None and gu_vid.action == "play_youtube_video"
    assert gu_vid.params["query"] == "ટોટલ ગેમિંગ"
    assert gu_vid.params["latest"] is True

    en_latest = try_route_fast_action("open the new video of total gaming on youtube", acts)
    assert en_latest is not None and en_latest.action == "play_youtube_video"
    assert en_latest.params["query"] == "total gaming"
    assert en_latest.params["latest"] is True

    en_play = try_route_fast_action("play virat kohli highlights on youtube", acts)
    assert en_play is not None and en_play.action == "play_youtube_video"
    assert en_play.params["query"] == "virat kohli highlights"
    assert en_play.params["latest"] is False

    hi_latest = try_route_fast_action("टोटल गेमिंग का नया वीडियो चलाओ", acts)
    assert hi_latest is not None and hi_latest.action == "play_youtube_video"
    assert hi_latest.params["query"] == "टोटल गेमिंग"
    assert hi_latest.params["latest"] is True

    # Compound WhatsApp + YouTube MUST remain routed to the LLM.
    wa_plus_yt = try_route_fast_action(
        "ધર્મને વોટ્સએપમાં હેલ્લો મોકલ અને યુટ્યુબમાં ટેક્નો ગેમનો નવો વીડિયો ઓપન કરો.", acts
    )
    assert wa_plus_yt is None


def test_search_web_mojibake_guard_and_multilingual_search() -> None:
    import pytest

    from actions.apps import _sanitize_url_encoding, open_url, search_web
    from actions.translit import resolve_indic_search_term

    # Exact broken URL Gemini produced in the user's screenshot MUST be rejected!
    mojibake_url = "https://www.google.com/search?q=%E0%AA%%20neg%C3%B3cios%E0%AA%A1%E0%AB%81"
    with pytest.raises(ValueError, match="search_web"):
        _sanitize_url_encoding(mojibake_url)
    with pytest.raises(ValueError, match="search_web"):
        open_url(mojibake_url)

    # Truncated invalid UTF-8 percent bytes MUST also be rejected!
    with pytest.raises(ValueError, match="UTF-8"):
        _sanitize_url_encoding("https://www.google.com/search?q=%E0%AA")

    # Raw Unicode query gets cleanly UTF-8 percent-encoded (zero mojibake!).
    encoded = _sanitize_url_encoding("https://www.google.com/search?q=ઓડું")
    assert encoded == "https://www.google.com/search?q=%E0%AA%93%E0%AA%A1%E0%AB%81%E0%AA%82"

    # search_web uses exact Python UTF-8 encoding.
    opened: list[tuple[str, str | None]] = []

    def fake_opener(url: str, *, browser: str | None = None) -> dict[str, object]:
        opened.append((url, browser))
        return {"url": url, "browser": browser or "default", "opened": True}

    res = search_web("Odoo", site="google", browser="chrome", opener=fake_opener)
    assert res["url"] == "https://www.google.com/search?q=Odoo"
    assert opened == [("https://www.google.com/search?q=Odoo", "chrome")]

    # Tech/brand term normalization (Gujarati & Hindi -> clean English).
    assert resolve_indic_search_term("ઓડું") == "Odoo"
    assert resolve_indic_search_term("ઓડુ") == "Odoo"
    assert resolve_indic_search_term("ओडू") == "Odoo"
    assert resolve_indic_search_term("પાયથોન") == "Python"
    assert resolve_indic_search_term("ભારતના વડાપ્રધાન") is None

    # Exact user voice command from screenshot now routes straight to clean English Odoo!
    acts = _all_actions()
    gu_odoo = try_route_fast_action("ઓડું સર્ચ કરો.", acts)
    assert gu_odoo is not None and gu_odoo.action == "search_web"
    assert gu_odoo.params == {"query": "Odoo", "site": "google", "browser": "chrome"}

    hi_odoo = try_route_fast_action("ओडू सर्च करो", acts)
    assert hi_odoo is not None and hi_odoo.params["query"] == "Odoo"

    gu_py = try_route_fast_action("પાયથોન ગૂગલ પર સર્ચ કરો", acts)
    assert gu_py is not None and gu_py.params["query"] == "Python"

    en_odoo = try_route_fast_action("search odoo", acts)
    assert en_odoo is not None and en_odoo.action == "search_web"
    assert en_odoo.params["query"] == "odoo"

    en_the_odoo = try_route_fast_action("Search the odoo.com.", acts)
    assert en_the_odoo is not None and en_the_odoo.action == "search_web"
    assert en_the_odoo.params["query"] == "odoo.com"

    # Direct well-known website fast-path ("Open the YouTube.").
    yt_site = try_route_fast_action("Open the YouTube.", acts)
    assert yt_site is not None and yt_site.action == "open_url"
    assert yt_site.params == {"url": "https://www.youtube.com", "browser": "chrome"}

    # Trailing punctuation from voice STT MUST NEVER leak "on YouTube." into the query!
    tmkoc = try_route_fast_action("Search TMKOC on YouTube.", acts)
    assert tmkoc is not None and tmkoc.action == "open_url"
    assert tmkoc.params["url"] == "https://www.youtube.com/results?search_query=TMKOC"
    assert "on+youtube" not in tmkoc.params["url"].lower()

    tmkoc_chrome = try_route_fast_action("Search for TMKOC on YouTube in Chrome.", acts)
    assert tmkoc_chrome is not None
    assert tmkoc_chrome.params["url"] == "https://www.youtube.com/results?search_query=TMKOC"
    assert tmkoc_chrome.params["browser"] == "chrome"

    wa_dot = try_route_fast_action("Send hi to Dharm on WhatsApp.", acts)
    assert wa_dot is not None and wa_dot.action == "send_whatsapp_message"
    assert wa_dot.params == {"contact": "Dharm", "message": "hi", "send": True}

    # Universal multi-site search: Wikipedia, GitHub, Reddit, unknown domain site: fallback.
    wiki = try_route_fast_action("Open Wikipedia on Chrome and search Doctor Doom.", acts)
    assert wiki is not None and wiki.action == "search_web"
    assert wiki.params == {"query": "Doctor Doom", "site": "wikipedia", "browser": "chrome"}

    wiki2 = try_route_fast_action("Search Doctor Doom on Wikipedia.", acts)
    assert wiki2 is not None and wiki2.action == "search_web"
    assert wiki2.params == {"query": "Doctor Doom", "site": "wikipedia", "browser": "chrome"}

    gh = try_route_fast_action("Go to GitHub in Edge and search fastapi", acts)
    assert gh is not None and gh.action == "search_web"
    assert gh.params == {"query": "fastapi", "site": "github", "browser": "edge"}

    wiki_res = search_web("Doctor Doom", site="wikipedia", browser="chrome", opener=fake_opener)
    assert wiki_res["url"] == "https://en.wikipedia.org/w/index.php?search=Doctor+Doom"
    assert wiki_res["site"] == "wikipedia"

    dom_res = search_web("pricing", site="odoo.com", browser="chrome", opener=fake_opener)
    assert dom_res["url"] == "https://www.google.com/search?q=site%3Aodoo.com+pricing"

    # Auto-focus helper prefers the target site/browser window over IOIF-Desktop.
    import actions.apps as apps_mod

    hints = apps_mod._url_focus_hints("https://www.youtube.com", "chrome")
    assert hints[0] == "youtube" and "google chrome" in hints
    focused_calls: list[tuple[str, int | None]] = []
    with (
        patch.object(
            apps_mod,
            "list_running_apps",
            return_value={
                "windows": [
                    {"hwnd": 1, "pid": 10, "title": "IOIF-Desktop - Google Chrome"},
                    {"hwnd": 2, "pid": 20, "title": "YouTube - Google Chrome"},
                ],
                "count": 2,
            },
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: (
                focused_calls.append((title, hwnd)),
                {"focused": True, "title": title, "hwnd": hwnd},
            )[1],
        ),
    ):
        hit = apps_mod._focus_opened_window(hints, timeout_s=0.0, sleep_fn=lambda _s: None)
    assert hit is not None and hit["hwnd"] == 2
    assert focused_calls == [("YouTube - Google Chrome", 2)]

    # Unseen Gujarati phrase falls through to LLM (which uses safe api:search_web).
    assert try_route_fast_action("ભારતના વડાપ્રધાન સર્ચ કરો", acts) is None


async def test_send_gmail_message_routing_safety_and_i2_execution(tmp_path: Path) -> None:
    import pytest

    from actions.apps import send_gmail_message
    from ioif.memory import SessionMemory
    from safety.capabilities import CapabilityBroker, CapabilityProfile
    from safety.injection_guard import InjectionSeverity, guard_action_against_injection

    acts = _all_actions()

    # Exact phrasing from the user's failing screenshot!
    plan = try_route_fast_action(
        "open gmail and send the mail to dharamsavani40@gmail.com and send him Hello",
        acts,
    )
    assert plan is not None
    assert plan.action == "send_gmail_message"
    assert plan.params == {
        "to": "dharamsavani40@gmail.com",
        "subject": "",
        "body": "Hello",
        "browser": "chrome",
        "send": True,
    }
    assert plan.risk_tier == RiskTier.IRREVERSIBLE

    # Subject + body + browser + draft variants.
    subj_plan = try_route_fast_action(
        "send email to alice@example.com subject Project Update saying Here is the PDF in edge",
        acts,
    )
    assert subj_plan is not None and subj_plan.action == "send_gmail_message"
    assert subj_plan.params == {
        "to": "alice@example.com",
        "subject": "Project Update",
        "body": "Here is the PDF",
        "browser": "edge",
        "send": True,
    }

    draft_plan = try_route_fast_action(
        "draft email to bob@example.com saying See you tomorrow",
        acts,
    )
    assert draft_plan is not None and draft_plan.action == "send_gmail_message"
    assert draft_plan.params["send"] is False
    assert draft_plan.params["body"] == "See you tomorrow"

    # Missing body/subject or disabled permissions must NOT hijack.
    assert try_route_fast_action("open gmail and send email to a@b.com", acts) is None
    assert try_route_fast_action("how to send email to a@b.com saying hi", acts) is None
    no_msg = {
        BackendType.API: SUPPORTED_API_FS_ACTIONS | APP_ACTIONS,
        BackendType.VISION: SUPPORTED_VISION_ACTIONS,
    }
    assert (
        try_route_fast_action("send email to a@b.com saying hi", no_msg) is None
    )

    # Exact UTF-8 compose URL + fallback Ctrl+Enter when send_button_finder is None.
    opened: list[tuple[str, str | None]] = []
    hid = _RecordingHid()
    res = send_gmail_message(
        to="dharamsavani40@gmail.com",
        subject="Hello Subject",
        body="Hello World",
        browser="chrome",
        hid=hid,
        send=True,
        sleep_fn=lambda _s: None,
        opener=lambda url, browser=None: (opened.append((url, browser)), {"browser": browser})[1],
        focus_fn=lambda _h: {"focused": True, "is_foreground": True, "title": "Gmail - Chrome"},
        send_button_finder=None,
    )
    assert res["sent"] is True
    assert res["drafted"] is True
    assert res["method"] == "gmail_compose_url_ctrl_enter"
    assert opened[0][1] == "chrome"
    assert opened[0][0] == (
        "https://mail.google.com/mail/?view=cm&fs=1"
        "&to=dharamsavani40%40gmail.com&su=Hello%20Subject&body=Hello%20World"
    )
    assert hid.events == [("hotkey", ("ctrl", "enter"))]

    # Primary flow: locate blue Send button -> click -> verify button disappeared!
    hid_btn = _RecordingHid()
    btn_seq = iter([(216, 880), None])
    res_btn = send_gmail_message(
        to="dharamsavani40@gmail.com",
        body="Hello",
        browser="chrome",
        hid=hid_btn,
        send=True,
        sleep_fn=lambda _s: None,
        opener=lambda url, browser=None: {"browser": browser, "url": url},
        focus_fn=lambda _h: {
            "focused": True,
            "is_foreground": True,
            "hwnd": 42,
            "title": "Compose Mail - Gmail - Google Chrome",
        },
        send_button_finder=lambda **_kw: next(btn_seq),
    )
    assert res_btn["sent"] is True and res_btn["verified_sent"] is True
    assert res_btn["method"] == "gmail_blue_send_button_click"
    assert hid_btn.events == [("click", (216, 880, "left"))]

    # Invariant I1: if blue Send button stays visible after click+retry, MUST report sent=False!
    hid_stuck = _RecordingHid()
    res_stuck = send_gmail_message(
        to="dharamsavani40@gmail.com",
        body="Hello",
        browser="chrome",
        hid=hid_stuck,
        send=True,
        sleep_fn=lambda _s: None,
        opener=lambda url, browser=None: {"browser": browser, "url": url},
        focus_fn=lambda _h: {"focused": True, "is_foreground": True, "title": "Compose Mail"},
        send_button_finder=lambda **_kw: (216, 880),
    )
    assert res_stuck["sent"] is False and res_stuck["verified_sent"] is False
    assert hid_stuck.events == [("click", (216, 880, "left")), ("click", (216, 880, "left"))]

    # Real color detector unit test (synthetic Gmail blue Send pill + pastel Restore button).
    from PIL import Image, ImageDraw

    from actions.apps import _find_gmail_send_button_logical

    mock_img = Image.new("RGB", (1280, 720), (255, 255, 255))
    draw = ImageDraw.Draw(mock_img)
    # Pastel blue "Restore pages?" popup at top-right (MUST be ignored!)
    draw.rectangle([1140, 60, 1250, 100], fill=(168, 199, 250))
    # Gmail saturated blue "Send | ▾" pill at bottom-left.
    draw.rectangle([120, 660, 220, 695], fill=(40, 107, 214))
    xy = _find_gmail_send_button_logical(image=mock_img, screen_size=(1280, 720))
    assert xy is not None
    # Lands on "Send" left side (~155), NOT on the dropdown arrow (~210) or Restore popup!
    assert 130 <= xy[0] <= 175
    assert 668 <= xy[1] <= 688

    # Draft mode (send=False) opens compose URL and does NOT press Ctrl+Enter.
    hid_draft = _RecordingHid()
    res_draft = send_gmail_message(
        to="dharamsavani40@gmail.com",
        body="હેલ્લો",
        hid=hid_draft,
        send=False,
        sleep_fn=lambda _s: None,
        opener=lambda url, browser=None: {"browser": browser, "url": url},
        focus_fn=lambda _h: {"focused": True, "is_foreground": True, "title": "Gmail"},
    )
    assert res_draft["sent"] is False and res_draft["drafted"] is True
    assert hid_draft.events == []
    assert "%E0%AA%B9%E0%AB%87%E0%AA%B2%E0%AB%8D%E0%AA%B2%E0%AB%8B" in res_draft["url"]

    # Truthful Invariant I1: if browser focus fails, refuse to click or press keys blindly!
    hid_nofocus = _RecordingHid()
    res_nf = send_gmail_message(
        to="dharamsavani40@gmail.com",
        body="Hello",
        hid=hid_nofocus,
        send=True,
        sleep_fn=lambda _s: None,
        opener=lambda url, browser=None: {"browser": browser, "url": url},
        focus_fn=lambda _h: {"focused": False, "is_foreground": False, "title": "IOIF-Desktop"},
    )
    assert res_nf["sent"] is False and res_nf["drafted"] is True
    assert hid_nofocus.events == []

    # Invalid email and empty send rejected.
    with pytest.raises(ValueError, match="Invalid recipient"):
        send_gmail_message(to="not-an-email", body="hi", hid=_RecordingHid())
    with pytest.raises(ValueError, match="empty email"):
        send_gmail_message(to="a@b.com", body="   ", subject="", hid=_RecordingHid(), send=True)

    # CapabilityBroker, injection guard, and SessionMemory integration.
    broker = CapabilityBroker()
    ro = broker.issue_profile_token(run_id="t", profile=CapabilityProfile.READ_ONLY)
    assert broker.authorize(ro, "send_gmail_message").allowed is False
    full = broker.issue_profile_token(run_id="t2", profile=CapabilityProfile.FULL_DESKTOP)
    assert broker.authorize(full, "send_gmail_message").allowed is True
    esc, _ = guard_action_against_injection(
        "send_gmail_message", active_severity=InjectionSeverity.CRITICAL
    )
    assert esc is True

    mem = SessionMemory()
    mem.record_outcome(
        instruction="open gmail and send the mail to dharamsavani40@gmail.com and send him Hello",
        steps=[
            {
                "status": "act",
                "backend": "api",
                "action": "send_gmail_message",
                "params": {"to": "dharamsavani40@gmail.com", "body": "Hello", "browser": "chrome"},
                "ok": True,
                "output": {"sent": True},
            }
        ],
        final_answer="Sent email.",
    )
    assert mem.active_site == "gmail"
    assert mem.last_email_recipient == "dharamsavani40@gmail.com"

    # Follow-up "click send button" routes directly to click_only (no hallucinated "done"!).
    followup = try_route_fast_action("click send button", acts, session_memory=mem)
    assert followup is not None and followup.action == "send_gmail_message"
    assert followup.params["click_only"] is True
    assert followup.params["to"] == "dharamsavani40@gmail.com"

    # End-to-end LiveAgentLoop fast-path enforces mandatory Invariant I2 approval (0 LLM calls)
    # AND reports FAILED when Send button stays visible (Invariant I1: No Silent Success!).
    import actions.apps as apps_mod

    box = tmp_path / "gmail_box"
    box.mkdir()
    guard = HostPathGuard(box)
    hid_loop = _RecordingHid()
    api = ApiFsBackend(guard, allow_shell=True, allow_apps=True, hid=hid_loop)
    vis = VisionHidBackend(sandbox=guard, hid=hid_loop, allow_live_input=True)
    brain = _FailingBrain()
    approvals: list[tuple[str, RiskTier]] = []

    async def on_approve(
        action: str, thought: str, params: dict[str, object], risk: RiskTier
    ) -> bool:
        del thought, params
        approvals.append((action, risk))
        return True

    loop = LiveAgentLoop(
        provider=brain,
        router=HybridRouter([api, vis]),
        sandbox=guard,
        available_actions=acts,
        trace_dir=tmp_path / "runs",
        on_approve=on_approve,
    )
    loop_seq = iter([(216, 880), None])
    with (
        patch.object(
            apps_mod,
            "open_url",
            return_value={"url": "https://mail.google.com", "browser": "chrome", "opened": True},
        ),
        patch.object(
            apps_mod,
            "_focus_opened_window",
            return_value={"focused": True, "is_foreground": True, "title": "Compose Mail"},
        ),
        patch.object(
            apps_mod,
            "_find_gmail_send_button_logical",
            side_effect=lambda **_kw: next(loop_seq),
        ),
        patch.object(apps_mod.time, "sleep", return_value=None),
    ):
        out = await loop.run(
            "open gmail and send the mail to dharamsavani40@gmail.com and send him Hello"
        )
    assert out.final_state == IOIFState.VERIFIED
    assert brain.calls == 0
    assert approvals == [("send_gmail_message", RiskTier.IRREVERSIBLE)]
    assert hid_loop.events == [("click", (216, 880, "left"))]
    assert "verified" in out.final_answer.lower()

    # When Send button remains visible, LiveAgentLoop MUST report FAILED (not VERIFIED!).
    with (
        patch.object(
            apps_mod,
            "open_url",
            return_value={"url": "https://mail.google.com", "browser": "chrome", "opened": True},
        ),
        patch.object(
            apps_mod,
            "_focus_opened_window",
            return_value={"focused": True, "is_foreground": True, "title": "Compose Mail"},
        ),
        patch.object(apps_mod, "_find_gmail_send_button_logical", return_value=(216, 880)),
        patch.object(apps_mod.time, "sleep", return_value=None),
    ):
        out_fail = await loop.run(
            "open gmail and send the mail to dharamsavani40@gmail.com and send him Hello"
        )
    assert out_fail.final_state == IOIFState.FAILED
    assert "NOT CONFIRMED SENT" in out_fail.final_answer


def test_download_image_routing_ssrf_magic_bytes_and_save(tmp_path: Path) -> None:
    import pytest

    from actions.apps import (
        _detect_image_format,
        _is_safe_public_url,
        download_image,
    )
    from safety.capabilities import CapabilityBroker, CapabilityProfile

    acts = _all_actions()

    # Exact user phrasing from screenshot!
    plan = try_route_fast_action("Download any Spider-Man image from Chrome.", acts)
    assert plan is not None and plan.action == "download_image"
    assert plan.params == {"query": "Spider-Man"}
    assert plan.risk_tier == RiskTier.REVERSIBLE

    plan_dl = try_route_fast_action("save iron man wallpaper to Downloads and open it", acts)
    assert plan_dl is not None and plan_dl.action == "download_image"
    assert plan_dl.params == {"query": "iron man", "save_to": "downloads", "open_after": True}

    # Must not hijack pure questions or unrelated downloads.
    assert try_route_fast_action("how to download any image from chrome", acts) is None
    assert try_route_fast_action("download python installer", acts) is None

    # SSRF guard blocks localhost, private, link-local, metadata & file:// URLs.
    assert _is_safe_public_url("file:///C:/Windows/win.ini") is False
    assert _is_safe_public_url("http://127.0.0.1:8765/api/state") is False
    assert _is_safe_public_url("http://169.254.169.254/latest/meta-data/") is False
    assert _is_safe_public_url("http://192.168.1.1/admin.png") is False
    assert _is_safe_public_url("http://localhost/x.jpg") is False
    assert _is_safe_public_url("https://8.8.8.8/img.jpg") is True

    # Magic-byte verification rejects HTML disguised as JPEG.
    assert _detect_image_format(b"<html><body>404 Not Found</body></html>") is None
    assert _detect_image_format(b"\xff\xd8\xff\xe0" + b"\x00" * 16) == (".jpg", "image/jpeg")
    assert _detect_image_format(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16) == (".png", "image/png")

    # End-to-end download skips broken HTML candidate and saves real PNG from Bing candidate.
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (240, 180), (200, 30, 30)).save(buf, format="PNG")
    # Pad PNG metadata chunk? Better: larger gradient so PNG exceeds 5 KB minimum!
    real_img = Image.effect_noise((220, 220), 64).convert("RGB")
    buf = BytesIO()
    real_img.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    assert len(png_bytes) > 5120

    fake_bing_html = (
        "&quot;murl&quot;:&quot;https://bad.example/not_an_image.jpg&quot; "
        "&quot;murl&quot;:&quot;https://ok.example/spiderman.png&quot;"
    )

    def fake_bytes(u: str) -> bytes:
        if "bad.example" in u:
            return b"<html>403 Forbidden</html>" * 400
        return png_bytes

    res = download_image(
        "Spider-Man",
        save_dir=tmp_path,
        http_get=lambda _u: fake_bing_html,
        http_get_bytes=fake_bytes,
        ssrf_check=lambda _u: True,
    )
    assert res["downloaded"] is True
    assert res["source"] == "bing_images"
    assert res["file_name"] == "spider_man.png"
    assert res["width"] == 220 and res["height"] == 220
    assert (tmp_path / "spider_man.png").read_bytes() == png_bytes

    # Unique naming prevents silent overwrite on second download.
    res2 = download_image(
        "Spider-Man",
        save_dir=tmp_path,
        http_get=lambda _u: fake_bing_html,
        http_get_bytes=fake_bytes,
        ssrf_check=lambda _u: True,
    )
    assert res2["file_name"] == "spider_man_2.png"

    # CapabilityBroker denies READ_ONLY token.
    broker = CapabilityBroker()
    ro = broker.issue_profile_token(run_id="r", profile=CapabilityProfile.READ_ONLY)
    assert broker.authorize(ro, "download_image").allowed is False
    sb = broker.issue_profile_token(run_id="s", profile=CapabilityProfile.SANDBOX_AGENT)
    assert broker.authorize(sb, "download_image").allowed is True

    # Invalid/missing candidates raise clearly.
    with pytest.raises(LookupError):
        download_image("xyzzy", save_dir=tmp_path, http_get=lambda _u: "{}")


async def test_set_wallpaper_and_run_command_nonzero_exit_invariant_i1(tmp_path: Path) -> None:
    import pytest

    from actions.apps import set_wallpaper
    from ioif.memory import SessionMemory
    from safety.capabilities import CapabilityBroker, CapabilityProfile

    # 1) Systemic fix: run_command non-zero exit code MUST return ok=False (never ok=True!).
    guard = HostPathGuard(tmp_path)
    api = ApiFsBackend(guard, allow_shell=True, allow_apps=True)
    fail_res = await api.execute(
        "run_command", {"command": "exit 7", "shell": "cmd", "cwd": str(tmp_path)}
    )
    assert fail_res.ok is False
    assert fail_res.data["returncode"] == 7
    assert "code 7" in (fail_res.error or "")

    # 2) Fast-router resolves "now make this image as desktop wallpaper" even after open youtube!
    mem = SessionMemory()
    mem.last_file_path = "spider_man.jpg"
    mem.active_site = "youtube"
    acts = _all_actions()
    plan = try_route_fast_action(
        "now make this image as desktop wallpaper", acts, session_memory=mem
    )
    assert plan is not None and plan.action == "set_wallpaper"
    assert plan.params == {"path": "spider_man.jpg", "style": "fill"}
    assert plan.risk_tier == RiskTier.REVERSIBLE

    # 3) Native Win32 set_wallpaper verifies registry readback (Invariant I1) & converts .webp.
    jpg = tmp_path / "spider_man.jpg"
    jpg.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 32)
    applied: list[str] = []
    reg_calls: list[tuple[str, str, str]] = []
    res = set_wallpaper(
        jpg,
        style="fill",
        reg_write_fn=lambda p, s, t: reg_calls.append((p, s, t)),
        spi_fn=lambda p: (applied.append(p), True)[1],
        reg_read_fn=lambda: str(jpg.resolve()),
    )
    assert res["applied"] is True and res["verified"] is True
    assert res["method"] == "win32_system_parameters_info_w"
    assert applied == [str(jpg.resolve())]
    assert reg_calls == [(str(jpg.resolve()), "10", "0")]

    # Mismatched registry readback MUST raise (never silently claim verified!).
    with pytest.raises(RuntimeError, match="mismatch"):
        set_wallpaper(
            jpg,
            reg_write_fn=lambda *_a: None,
            spi_fn=lambda _p: True,
            reg_read_fn=lambda: r"C:\Windows\Web\Wallpaper\Windows\img0.jpg",
        )

    # .webp gets converted cleanly to .wallpaper.jpg.
    from PIL import Image

    webp = tmp_path / "hero.webp"
    Image.new("RGB", (64, 64), (10, 40, 200)).save(webp, format="WEBP")
    res_w = set_wallpaper(
        webp,
        reg_write_fn=lambda *_a: None,
        spi_fn=lambda _p: True,
        reg_read_fn=lambda: str(webp.resolve().with_suffix(".wallpaper.jpg")),
    )
    assert res_w["converted"] is True and res_w["path"].endswith(".wallpaper.jpg")

    # CapabilityBroker denies READ_ONLY token.
    broker = CapabilityBroker()
    ro = broker.issue_profile_token(run_id="r", profile=CapabilityProfile.READ_ONLY)
    assert broker.authorize(ro, "set_wallpaper").allowed is False


def test_active_chat_reuse_whatsapp_youtube_and_gmail_followups() -> None:
    import actions.apps as apps_mod
    from ioif.memory import SessionMemory

    acts = _all_actions()

    # 1) WhatsApp active-chat reuse skips Ctrl+N and contact search completely!
    hid = _RecordingHid()
    with (
        patch.object(
            apps_mod,
            "_find_whatsapp_window",
            return_value={"hwnd": 99, "pid": 88, "title": "WhatsApp"},
        ),
        patch.object(
            apps_mod,
            "focus_window",
            side_effect=lambda title, hwnd=None: {"focused": True, "title": title, "hwnd": hwnd},
        ),
    ):
        res = apps_mod.send_whatsapp_message(
            contact="Yash Rathod",
            message="ha aem j to kav chu",
            hid=hid,
            send=True,
            reuse_chat=True,
            sleep_fn=lambda _s: None,
        )
    assert res["reused_chat"] is True
    assert res["method"] == "whatsapp_active_chat_direct"
    # Zero Ctrl+N, zero contact typing, zero Down arrow!
    assert hid.events == [("type", "ha aem j to kav chu"), ("hotkey", ("enter",))]

    # 2) Fast-router maps "say ha aem j to kav chu" -> direct active-chat send (I2 still enforced!).
    mem = SessionMemory()
    mem.active_app = "whatsapp"
    mem.last_whatsapp_contact = "Yash Rathod"
    p1 = try_route_fast_action("say ha aem j to kav chu", acts, session_memory=mem)
    assert p1 is not None and p1.action == "send_whatsapp_message"
    assert p1.params == {
        "contact": "Yash Rathod",
        "message": "ha aem j to kav chu",
        "send": True,
        "reuse_chat": True,
    }
    assert p1.risk_tier == RiskTier.IRREVERSIBLE

    # Explicit same contact also sets reuse_chat=True.
    p2 = try_route_fast_action("send ha to Yash Rathod on whatsapp", acts, session_memory=mem)
    assert p2 is not None and p2.params.get("reuse_chat") is True

    # Different contact MUST NOT set reuse_chat=True (must search the new contact!).
    p3 = try_route_fast_action("send hi to Dharm on whatsapp", acts, session_memory=mem)
    assert p3 is not None and not p3.params.get("reuse_chat")

    # Exact regression cases from user's screenshots!
    p_dharma = try_route_fast_action("Say hello to Dharma.", acts, session_memory=mem)
    assert p_dharma is not None and p_dharma.action == "send_whatsapp_message"
    assert p_dharma.params == {"contact": "Dharma", "message": "hello", "send": True}
    assert not p_dharma.params.get("reuse_chat")

    p_dharm_wa = try_route_fast_action(
        "say hii to dharm on whatsapp", acts, session_memory=mem
    )
    assert p_dharm_wa is not None and p_dharm_wa.action == "send_whatsapp_message"
    assert p_dharm_wa.params == {"contact": "dharm", "message": "hii", "send": True}
    assert not p_dharm_wa.params.get("reuse_chat")

    p_same_yash = try_route_fast_action("say ha hal byy", acts, session_memory=mem)
    assert p_same_yash is not None and p_same_yash.params == {
        "contact": "Yash Rathod",
        "message": "ha hal byy",
        "send": True,
        "reuse_chat": True,
    }

    # 3) YouTube follow-up search automatically sets same_tab=True (no duplicate tabs!).
    mem_yt = SessionMemory()
    mem_yt.active_site = "youtube"
    mem_yt.active_browser = "chrome"
    yt_f = try_route_fast_action("search tmkoc", acts, session_memory=mem_yt)
    assert yt_f is not None and yt_f.action == "search_web"
    assert yt_f.params["site"] == "youtube"
    assert yt_f.params["same_tab"] is True

    # 4) Gmail follow-up reuses last_email_recipient without re-typing!
    mem_gm = SessionMemory()
    mem_gm.active_site = "gmail"
    mem_gm.active_browser = "chrome"
    mem_gm.last_email_recipient = "dharamsavani40@gmail.com"
    gm_f = try_route_fast_action("send another email saying Thanks!", acts, session_memory=mem_gm)
    assert gm_f is not None and gm_f.action == "send_gmail_message"
    assert gm_f.params["to"] == "dharamsavani40@gmail.com"
    assert gm_f.params["body"] == "Thanks"
    assert gm_f.risk_tier == RiskTier.IRREVERSIBLE
