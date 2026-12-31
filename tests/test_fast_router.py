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
