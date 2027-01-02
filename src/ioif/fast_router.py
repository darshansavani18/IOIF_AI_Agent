"""Deterministic provider-agnostic fast-path intent router for common desktop actions.

Ensures EVERY configured brain (Gemini, Groq, OpenRouter, Local Ollama) performs
common desktop tasks identically, instantaneously, and without LLM JSON drift,
while still respecting `available_actions` permissions and IOIF Invariant I2 gates.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from actions.translit import resolve_contact_name, resolve_indic_search_term
from ioif.memory import ActionStepMemory, SessionMemory
from ioif.models import BackendType, RiskTier

_QUESTION_PREFIX_RE = re.compile(
    r"^\s*(what|why|how|when|where|who|which|explain|define|describe|tell me about|"
    r"write\s+(?:a\s+)?(?:code|python|java|js|essay|story|poem)|compare|difference)\b",
    re.IGNORECASE,
)

# WhatsApp FILE sharing patterns:
#  - "now share the Coursera F1.pdf file to the Dharm in whatsapp from D:\"
#  - "send D:\report.pdf to Dharm on whatsapp"
#  - "share notes.docx with Dharm on whatsapp"
#  - "send C:\Users\me\photo.png to +919876543210 on whatsapp saying check this"
_WA_FILE_RE = re.compile(
    r"^\s*(?:now\s+)?(?:please\s+)?(?:share|send|attach|forward)\s+(?:the\s+)?"
    r"[\"']?(?P<file>(?:[A-Za-z]:\\)?[^\"']+?\.[A-Za-z0-9]{1,8})[\"']?"
    r"(?:\s+file)?\s+(?:to|with)\s+(?:the\s+)?"
    r"(?P<target>[A-Za-z0-9 +\-_]{1,40}?)"
    r"(?:\s+(?:on|in|via)\s+whatsapp)?"
    r"(?:\s+from\s+[\"']?(?P<dir>[A-Za-z]:\\[^\"']*)[\"']?)?"
    r"(?:\s+(?:on|in|via)\s+whatsapp)?"
    r"(?:\s+(?:with\s+caption|saying)\s+[\"']?(?P<caption>.+?)[\"']?)?[.\s!।]*$",
    re.IGNORECASE,
)

# WhatsApp patterns:
#  - "send hi message to Dharm on whatsapp"
#  - "open whatsapp and send hii to Dharm"
#  - "message Dharm hello on whatsapp"
#  - "whatsapp Dharm saying hi"
_WA_SEND_RE = re.compile(
    r"^\s*(?:(?:open|launch|focus)\s+(?:the\s+)?whatsapp(?:\s+app(?:lication)?)?\s+(?:and|then)\s+)?"
    r"(?:send|say|tell|write|type|drop)\s+(?:a\s+)?(?:(?:message|msg|text)\s+)?"
    r"[\"']?(?P<msg>.+?)[\"']?"
    r"(?:\s+(?:message|msg|text))?\s+to\s+(?P<target>[A-Za-z0-9 +\-_]{1,40}?)"
    r"(?:\s+(?:on|in|via)\s+whatsapp)?[.\s!।]*$",
    re.IGNORECASE,
)
_WA_MSG_TO_RE = re.compile(
    r"^\s*(?:(?:open|launch|focus)\s+(?:the\s+)?whatsapp(?:\s+app(?:lication)?)?\s+(?:and|then)\s+)?"
    r"(?:message|msg|text|whatsapp)\s+(?P<target>[A-Za-z0-9 +\-_]{1,40}?)\s+"
    r"(?:saying|that|:)?\s*[\"']?(?P<msg>.+?)[\"']?"
    r"(?:\s+(?:on|in|via)\s+whatsapp)?[.\s!।]*$",
    re.IGNORECASE,
)

_SUPPORTED_SITE_NAMES = (
    r"wikipedia|wiki|youtube|google|github|reddit|stackoverflow|amazon|flipkart|"
    r"imdb|bing|duckduckgo|spotify|maps|mdn"
)
# "Open Wikipedia on Chrome and search Doctor Doom."
# "Go to GitHub in Chrome and search fastapi"
_OPEN_SITE_AND_SEARCH_RE = re.compile(
    r"^\s*(?:open|go\s+to|visit|launch)\s+(?:the\s+)?"
    rf"(?P<site>{_SUPPORTED_SITE_NAMES})(?:\.(?:com|org|in))?"
    r"(?:\s+(?:on|in|using)\s+(?P<browser1>chrome|edge|firefox|brave))?"
    r"\s+(?:and\s+(?:then\s+)?(?:search|find|look\s+up)(?:\s+for)?\s+)"
    r"[\"']?(?P<query>.+?)[\"']?"
    r"(?:\s+(?:on|in|using)\s+(?P<browser2>chrome|edge|firefox|brave))?[.\s!।]*$",
    re.IGNORECASE,
)
# "Search Doctor Doom on Wikipedia (in Chrome)."
_SEARCH_ON_SITE_RE = re.compile(
    r"^\s*(?:search|find|look\s+up)\s+(?:for\s+)?(?:the\s+)?"
    r"[\"']?(?P<query>.+?)[\"']?"
    rf"\s+(?:on|in)\s+(?:the\s+)?(?P<site>{_SUPPORTED_SITE_NAMES})(?:\.(?:com|org|in))?"
    r"(?:\s+(?:in|on|using)\s+(?P<browser>chrome|edge|firefox|brave))?[.\s!।]*$",
    re.IGNORECASE,
)
# YouTube / Google search in browser:
#  - "open new tab in chrome and open youtube.com and then search virat kohli"
#  - "search virat kohli on youtube"
#  - "search TMKOC on YouTube."
#  - "search python tutorial on google in chrome"
_YT_SEARCH_RE = re.compile(
    r"(?:open\s+(?:a\s+)?new\s+tab\s+in\s+(?P<browser1>chrome|edge|firefox|brave)\s+and\s+)?"
    r"(?:(?:open|go\s+to)\s+(?:the\s+)?youtube(?:\.com)?\s+(?:and\s+(?:then\s+)?)?)?"
    r"search\s+(?:for\s+)?(?:the\s+)?[\"']?(?P<query>.+?)[\"']?"
    r"(?:\s+(?:on|in)\s+(?:the\s+)?(?P<site>youtube|google))?"
    r"(?:\s+(?:in|on|using)\s+(?P<browser2>chrome|edge|firefox|brave))?[.\s!।]*$",
    re.IGNORECASE,
)

# Direct URL open: "open youtube.com", "open https://github.com in chrome"
_OPEN_URL_RE = re.compile(
    r"^\s*(?:open|go\s+to|visit|launch)\s+"
    r"(?:(?:a\s+)?new\s+tab\s+(?:in\s+(?P<browser1>chrome|edge|firefox|brave)\s+)?(?:and\s+)?(?:open\s+)?)?"
    r"(?P<url>(?:https?://)?[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z]{2,})+(?:/\S*)?)"
    r"(?:\s+(?:in|on|using)\s+(?P<browser2>chrome|edge|firefox|brave))?[.\s!]*$",
    re.IGNORECASE,
)
_SITE_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "wikipedia": "https://en.wikipedia.org",
    "wiki": "https://en.wikipedia.org",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "stackoverflow": "https://stackoverflow.com",
    "flipkart": "https://www.flipkart.com",
    "spotify": "https://open.spotify.com",
    "maps": "https://www.google.com/maps",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.in",
}

# Simple screenshot: "take screenshot", "capture screen", "take screentshot again"
_SCREENSHOT_RE = re.compile(
    r"^\s*(?:take|capture|grab)\s+(?:a\s+)?(?:screen\s*shot|screentshot|screen)"
    r"(?:\s+(?:again|now|please))?[.\s!।]*$",
    re.IGNORECASE,
)

# Running apps list: "list running apps", "show open windows"
_LIST_APPS_RE = re.compile(
    r"^\s*(?:list|show|get)\s+(?:all\s+)?(?:my\s+)?(?:running|open)\s+(?:apps|applications|windows)[.\s!।]*$",
    re.IGNORECASE,
)

# Focus window: "focus whatsapp", "switch to chrome"
_FOCUS_RE = re.compile(
    r"^\s*(?:focus|switch\s+to|bring\s+up)\s+(?:the\s+)?(?P<title>[A-Za-z0-9 _\-]{2,40}?)"
    r"(?:\s+(?:app|window))?[.\s!।]*$",
    re.IGNORECASE,
)

_SAME_TAB_PHRASE_RE = re.compile(
    r"\b(?:on|in|into|using)\s+(?:the\s+)?"
    r"(?:same|this|current|active|that|existing)\s+(?:tab|window|page|site|time)\b"
    r"|\b(?:here|there)\s*$",
    re.IGNORECASE,
)

_TRAILING_SEARCH_SITE_RE = re.compile(
    r"\s+(?:on|in|into|using)\s+(?:the\s+)?"
    rf"(?:{_SUPPORTED_SITE_NAMES}|chrome|edge|firefox|brave|"
    r"(?:same|this|current|active|that|existing)\s+(?:tab|window|page|site|time))\s*$"
    r"|\s+(?:here|there)\s*$",
    re.IGNORECASE,
)


def _wants_same_tab(raw: str) -> bool:
    return bool(_SAME_TAB_PHRASE_RE.search(raw))


def _clean_search_query(raw: str) -> str:
    """Strip sentence punctuation & leftover 'on YouTube/Google/same tab' tails."""
    cleaned = raw.strip().strip("\"'").rstrip(".!?।").strip()
    while True:
        trimmed = _TRAILING_SEARCH_SITE_RE.sub("", cleaned).strip().rstrip(".!?।").strip()
        if trimmed == cleaned:
            break
        cleaned = trimmed
    return cleaned


# Play/open actual YouTube video (resolves /watch?v=... directly, zero pixel clicking!).
_EN_PLAY_YT_RE = re.compile(
    r"^\s*(?:open|play|watch|start)\s+(?:the\s+)?"
    r"(?:(?P<latest>new|newest|latest|recent)\s+)?video\s+(?:of|by|for|about)\s+"
    r"(?P<query>.+?)(?:\s+(?:on|in)\s+youtube)?(?:\s+(?:in|on)\s+(?P<browser>chrome|edge|firefox|brave))?[.\s!]*$",
    re.IGNORECASE,
)
_EN_PLAY_YT_ALT_RE = re.compile(
    r"^\s*(?:play|watch)\s+(?P<query>.+?)\s+(?:on|in)\s+youtube"
    r"(?:\s+(?:in|on)\s+(?P<browser>chrome|edge|firefox|brave))?[.\s!]*$",
    re.IGNORECASE,
)
_INDIC_PLAY_VIDEO_RE = re.compile(
    r"(?P<query>[\u0A80-\u0AFF\u0900-\u097FA-Za-z0-9 ]{2,80}?)"
    r"\s*(?:નો|નું|ની|ના|का|की|के)?\s*"
    r"(?:(?P<latest>નવો|નવું|નવી|તાજો|લેટેસ્ટ|नया|नवीन|लेटेस्ट)\s+)?"
    r"(?:વીડિયો|વિડિયો|વિડીયો|वीडियो|विडीयो)\s*"
    r"(?:ઓપન\s*કરો|ચલાવો|ખોલો|પ્લે\s*કરો|બતાવો|खोलो|चलाओ|प्ले\s*करो|दिखाओ)",
    re.IGNORECASE,
)

# Gujarati & Hindi single-step voice command patterns (provider-agnostic parity!).
_GU_COMPOUND_RE = re.compile(r"\s+(?:અને|પછી|तथा|और|फिर)\s+")
_GU_WA_RE = re.compile(
    r"^\s*(?P<target>[\u0A80-\u0AFFA-Za-z0-9 ]{1,25}?)\s*ને\s+"
    r"(?:વોટ્સએપ|વૉટ્સએપ|whatsapp)(?:\s*(?:માં|પર|ઉપર))?\s+"
    r"(?P<msg>.+?)"
    r"(?:\s+(?:મેસેજ|સંદેશ))?(?:\s+(?:મોકલો|મોકલ|મોકલ્યો|મોકલજો|લખો|કરો))?[.\s!]*$",
    re.IGNORECASE,
)
_HI_WA_RE = re.compile(
    r"^\s*(?P<target>[\u0900-\u097FA-Za-z0-9 ]{1,25}?)\s*को\s+"
    r"(?:व्हाट्सएप|वाट्सएप|whatsapp)(?:\s*(?:पर|में))?\s+"
    r"(?P<msg>.+?)"
    r"(?:\s+(?:मैसेज|संदेश))?(?:\s+(?:भेजो|भेज|भेजिए|लिखो|करो))?[.\s!।]*$",
    re.IGNORECASE,
)
_INDIC_SCREENSHOT_RE = re.compile(
    r"^\s*(?:સ્ક્રીન\s*શ[ોૉ]ટ|સ્ક્રીન|स्क्रीन\s*शॉट|स्क्रीन)\s*"
    r"(?:લો|લેજો|કેપ્ચર\s*કરો|લ્યો|लो|लेना|कैप्चर\s*करो)?[.\s!।]*$",
    re.IGNORECASE,
)
_INDIC_APP_MAP: dict[str, str] = {
    "ક્રોમ": "chrome",
    "ગૂગલ ક્રોમ": "chrome",
    "વોટ્સએપ": "whatsapp",
    "વૉટ્સએપ": "whatsapp",
    "નોટપેડ": "notepad",
    "કેલ્ક્યુલેટર": "calc",
    "એજ": "edge",
    "એક્સેલ": "excel",
    "વર્ડ": "word",
    "સેટિંગ્સ": "settings",
    "क्रोम": "chrome",
    "व्हाट्सएप": "whatsapp",
    "वाट्सएप": "whatsapp",
    "नोटपैड": "notepad",
    "कैलकुलेटर": "calc",
    "एज": "edge",
    "सेटिंग्स": "settings",
}
_INDIC_OPEN_APP_RE = re.compile(
    r"^\s*(?P<app>[\u0A80-\u0AFF\u0900-\u097F ]{2,20}?)\s+"
    r"(?:ખોલો|ઓપન\s*કરો|ચાલુ\s*કરો|શરૂ\s*કરો|खोलो|ओपन\s*करो|चालू\s*करो)[.\s!।]*$",
    re.IGNORECASE,
)
_INDIC_YT_SEARCH_RE = re.compile(
    r"^\s*(?:(?:યુટ્યુબ|યૂટ્યૂબ|यूट्यूब)(?:\s*(?:માં|પર|માટે|में|पर))?)\s+"
    r"(?P<query>.+?)\s+"
    r"(?:સર્ચ\s*કરો|શોધો|ઓપન\s*કરો|ખોલો|सर्च\s*करो|ढूंढो|खोलो)[.\s!।]*$",
    re.IGNORECASE,
)
_INDIC_WEB_SEARCH_RE = re.compile(
    r"^\s*(?:(?:ગૂગલ|ક્રોમ|गूगल|क्रोम)(?:\s*(?:માં|પર|में|पर))?\s+)?"
    r"(?P<query>.+?)\s+"
    r"(?:(?:ગૂગલ|ક્રોમ|गूगल|क्रोम)(?:\s*(?:માં|પર|में|पर))?\s+)?"
    r"(?:સર્ચ\s*કરો|શોધો|सर्च\s*करो|खोजो|ढूंढो)[.\s!।]*$",
    re.IGNORECASE,
)
_EN_GOOGLE_SEARCH_RE = re.compile(
    r"^\s*(?:search\s+(?:for\s+)?(?:the\s+)?|google\s+(?:the\s+)?)[\"']?(?P<query>.+?)[\"']?"
    r"(?:\s+(?:on|in)\s+(?:google|chrome|edge|firefox|brave))?[.\s!]*$",
    re.IGNORECASE,
)

# Follow-up repeat commands: "run again", "do that again", "repeat", "ફરીથી ચલાવો"
_REPEAT_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:"
    r"(?:run|do|execute|try|play|send|open)\s+(?:it|that|this)?\s*(?:again|one\s+more\s+time)"
    r"|repeat(?:\s+(?:it|that|this|last\s+(?:action|command|step)))?"
    r"|same\s+(?:thing|command)(?:\s+again)?"
    r"|again"
    r"|ફરી(?:થી)?\s*(?:ચલાવો|કરો|ઓપન\s*કરો|ખોલો|મોકલો)"
    r"|फिर\s*से\s*(?:चलाओ|करो|खोलो)"
    r"|दोबारा\s*(?:चलाओ|करो)"
    r")[.\s!।]*$",
    re.IGNORECASE,
)

# Follow-up site redirect fragment: "On YouTube.", "No, on Wikipedia.", "In Chrome."
_SITE_ONLY_FOLLOWUP_RE = re.compile(
    r"^\s*(?:no[,\s]+|actually[,\s]+|not\s+google[,\s]+|i\s+mean[,\s]+|make\s+it\s+)?"
    rf"(?:on|in|at|using)\s+(?:the\s+)?(?P<site>{_SUPPORTED_SITE_NAMES})(?:\.(?:com|org|in))?"
    r"(?:\s+(?:in|on|using)\s+(?P<browser>chrome|edge|firefox|brave))?[.\s!।]*$",
    re.IGNORECASE,
)
_INDIC_SITE_FOLLOWUP_MAP: dict[str, str] = {
    "યુટ્યુબ": "youtube",
    "યૂટ્યૂબ": "youtube",
    "ગૂગલ": "google",
    "વિકિપીડિયા": "wikipedia",
    "ગિટહબ": "github",
    "यूट्यूब": "youtube",
    "गूगल": "google",
    "विकिपीडिया": "wikipedia",
    "गिटहब": "github",
}
_INDIC_SITE_FOLLOWUP_RE = re.compile(
    r"^\s*(?:ના[,\s]+|નહીં[,\s]+|नहीं[,\s]+)?(?P<site>"
    + "|".join(re.escape(k) for k in _INDIC_SITE_FOLLOWUP_MAP)
    + r")\s*(?:પર|માં|ઉપર|पर|में)[.\s!।]*$",
    re.IGNORECASE,
)
_BROWSER_ONLY_FOLLOWUP_RE = re.compile(
    r"^\s*(?:in|on|using)\s+(?:the\s+)?(?P<browser>chrome|edge|firefox|brave)[.\s!।]*$",
    re.IGNORECASE,
)

# VS Code active-program run commands (direct or follow-up when VS Code is active_app).
_VSCODE_EXPLICIT_RUN_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:run|execute|start)\s+"
    r"(?:the\s+|my\s+)?(?:current\s+|active\s+|open\s+)?"
    r"(?:python\s+)?(?:program|code|file|script|app)?\s*"
    r"(?:currently\s+(?:working|open)\s+)?"
    r"(?:on|in|inside|with)\s+(?:the\s+)?(?:vs\s*code|visual\s+studio\s+code)[.\s!।]*$",
    re.IGNORECASE,
)
_VSCODE_FOLLOWUP_RUN_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:"
    r"(?:run|execute|start)\s+(?:it|that|this|the\s+program|my\s+program|the\s+code|my\s+code|"
    r"the\s+file|this\s+file|python|code|program|script)"
    r"|(?:(?:run|execute|press|click)\s+)?(?:by|with|using)\s+(?:the\s+)?"
    r"(?:button|run\s+button|play\s+button|shortcut|shortcut\s+key|shotcut\s+key|hotkey|"
    r"ctrl\s*\+?\s*f5|f5)(?:\s+not\s+[A-Za-z0-9 +\-]+)*"
    r"|(?:click|press)\s+(?:the\s+)?(?:above\s+)?(?:run|play)\s+(?:button|icon)"
    r"|(?:press|hit|use)\s+(?:ctrl\s*\+?\s*f5|f5)"
    r")[.\s!।]*$",
    re.IGNORECASE,
)

_IRREVERSIBLE_FAST_ACTIONS = frozenset(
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

_EMAIL_ADDR_RE = re.compile(r"\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")
_GMAIL_INTENT_RE = re.compile(
    r"\b(?:gmail|e-?mail|mail|draft\s+(?:an?\s+)?(?:e-?mail|mail))\b", re.IGNORECASE
)
_TRAILING_BROWSER_RE = re.compile(
    r"\s+(?:in|on|using)\s+(?P<browser>chrome|edge|firefox|brave)\s*$", re.IGNORECASE
)
_SUBJ_BODY_SPLIT_RE = re.compile(
    r"^\s*(?:with\s+)?subject\s+[\"']?(?P<subject>.+?)[\"']?"
    r"\s+(?:and\s+(?:send|write|tell)\s+(?:him|her|them)\s+|with\s+(?:message|body|text)\s+|"
    r"saying\s+|body\s*[:\s]\s*|message\s*[:\s]\s*|text\s*[:\s]\s*)"
    r"[\"']?(?P<body>.+?)[\"']?\s*$",
    re.IGNORECASE,
)
_BODY_CONNECTOR_RE = re.compile(
    r"^\s*(?:and\s+(?:send|write|tell)\s+(?:him|her|them)(?:\s+that)?\s+|"
    r"and\s+say\s+|with\s+(?:the\s+)?(?:message|body|text)\s+|"
    r"saying(?:\s+that)?\s+|body\s*[:\s]\s*|message\s*[:\s]\s*|text\s*[:\s]\s*|:\s*|that\s+)",
    re.IGNORECASE,
)


_CLICK_SEND_FOLLOWUP_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:"
    r"(?:click|press|hit|tap)\s+(?:the\s+)?(?:blue\s+)?send(?:\s+(?:button|icon|it))?"
    r"|send\s+(?:it|now|that|this|the\s+(?:e-?mail|mail)|draft)"
    r")[.\s!।]*$",
    re.IGNORECASE,
)


_WA_FOLLOWUP_SAY_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:"
    r"(?:say|tell|reply|text|send|write)\s+(?:him|her|them)(?:\s+that)?\s+"
    r"|say\s+|send\s+|reply\s+"
    r")[\"']?(?P<msg>.+?)[\"']?[.\s!।]*$",
    re.IGNORECASE,
)

_GMAIL_FOLLOWUP_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:send\s+(?:another|one\s+more)\s+(?:e-?mail|mail)|"
    r"(?:e-?mail|mail)\s+(?:him|her|them)(?:\s+again)?)"
    r"(?:\s+(?:with\s+)?subject\s+[\"']?(?P<subject>.+?)[\"']?)?"
    r"\s+(?:saying|with\s+(?:message|body|text)|and\s+(?:say|send|write)|body|message|:)\s*"
    r"[\"']?(?P<body>.+?)[\"']?[.\s!।]*$",
    re.IGNORECASE,
)

_DOWNLOAD_IMAGE_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:download|save|fetch|get|grab)\s+"
    r"(?:me\s+)?(?:(?:any|some|one|the|an?)\s+)?"
    r"(?P<query>.+?)\s+"
    r"(?:image|photo|picture|pic|wallpaper|poster)"
    r"(?:\s+(?:from|in|on|using)\s+(?:the\s+)?(?:google(?:\s+images)?|chrome|edge|firefox|brave|bing|web|internet))?"
    r"(?:\s+(?:to|in|into|on)\s+(?:my\s+)?(?P<dest>downloads|desktop))?"
    r"(?:\s+(?:from|in|on|using)\s+(?:the\s+)?(?:google(?:\s+images)?|chrome|edge|firefox|brave|bing|web|internet))?"
    r"(?:\s+and\s+(?P<open>open|show|view)(?:\s+it)?)?[.\s!।]*$",
    re.IGNORECASE,
)


_WALLPAPER_SET_RE = re.compile(
    r"^\s*(?:please\s+|now\s+)?(?:set|make|use|apply|change|put)\s+"
    r"(?:(?:this|that|the|it|last|downloaded)\s+)*"
    r"(?:image|photo|picture|pic|wallpaper|file|it|this|that)?\s*"
    r"(?:as|to|for|on)?\s*(?:my\s+|the\s+)?"
    r"(?:desktop\s+|pc\s+|windows\s+|screen\s+)?(?:wallpaper|background)"
    r"(?:\s+(?:style\s+)?(?P<style>fill|fit|stretch|tile|center|span))?[.\s!।]*$",
    re.IGNORECASE,
)


def _parse_gmail_command(text: str) -> dict[str, Any] | None:
    """Parse natural email commands into `{to, subject, body, browser, send}`."""
    if not _GMAIL_INTENT_RE.search(text):
        return None
    m_email = _EMAIL_ADDR_RE.search(text)
    if not m_email:
        return None
    to_addr = m_email.group(1).strip().rstrip(".,;!")
    # Ignore pure file-sharing requests mentioning email inside a filename/path.
    if re.search(r"\bwhatsapp\b", text, re.IGNORECASE):
        return None

    low = text.lower()
    is_draft = bool(re.search(r"\b(?:draft|compose\s+only|don'?t\s+send)\b", low))
    after = text[m_email.end() :].strip().rstrip(".!?।").strip()

    browser = "chrome"
    m_br = _TRAILING_BROWSER_RE.search(after)
    if m_br:
        browser = m_br.group("browser").lower()
        after = after[: m_br.start()].strip().rstrip(".!?।").strip()
    else:
        m_br_pre = re.search(r"\b(?:in|on|using)\s+(chrome|edge|firefox|brave)\b", low)
        if m_br_pre:
            browser = m_br_pre.group(1).lower()

    subject = ""
    body = ""
    m_sb = _SUBJ_BODY_SPLIT_RE.match(after)
    if m_sb:
        subject = m_sb.group("subject").strip().strip("\"'")
        body = m_sb.group("body").strip().strip("\"'")
    else:
        # Handle "subject Foo" only (no body).
        m_subj_only = re.match(r"^\s*(?:with\s+)?subject\s+[\"']?(.+?)[\"']?\s*$", after, re.I)
        if m_subj_only:
            subject = m_subj_only.group(1).strip()
        else:
            cleaned_after = _BODY_CONNECTOR_RE.sub("", after).strip().strip("\"'")
            body = cleaned_after

    if not body and not subject:
        return None
    return {
        "to": to_addr,
        "subject": subject,
        "body": body,
        "browser": browser,
        "send": not is_draft,
    }

# Simple app launch: "open chrome", "launch notepad", "open calculator"
_KNOWN_APP_NAMES: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "msedge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "brave": "brave",
    "notepad": "notepad",
    "calc": "calc",
    "calculator": "calc",
    "explorer": "explorer",
    "file explorer": "explorer",
    "paint": "mspaint",
    "mspaint": "mspaint",
    "vscode": "vscode",
    "vs code": "vscode",
    "code": "vscode",
    "word": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
    "ppt": "powerpoint",
    "whatsapp": "whatsapp",
    "whatsapp app": "whatsapp",
    "whatsapp application": "whatsapp",
    "settings": "settings",
    "camera": "camera",
    "spotify": "spotify",
    "discord": "discord",
    "telegram": "telegram",
    "vlc": "vlc",
    "zoom": "zoom",
    "teams": "teams",
    "chatgpt": "ChatGPT",
    "chatgpt classic": "ChatGPT Classic",
    "canva": "Canva",
    "notion": "Notion",
    "slack": "Slack",
    "photos": "Photos",
    "snipping tool": "Snipping Tool",
    "clock": "Clock",
    "store": "Microsoft Store",
    "microsoft store": "Microsoft Store",
    "task manager": "taskmgr",
    "taskmgr": "taskmgr",
    "terminal": "terminal",
    "cmd": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
}
_OPEN_APP_RE = re.compile(
    r"^\s*(?:open|launch|start)\s+(?:the\s+)?(?P<app>[A-Za-z ]{2,28}?)[.\s!]*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class FastActionPlan:
    backend: BackendType
    action: str
    params: dict[str, Any]
    risk_tier: RiskTier
    thought: str
    summary: str


def _has(
    available_actions: Mapping[BackendType, frozenset[str]],
    backend: BackendType,
    action: str,
) -> bool:
    return action in available_actions.get(backend, frozenset())


_INDIC_SENTENCE_TAIL_WORDS = frozenset(
    {
        "chu", "che", "chhu", "chhe", "kahu", "kav", "kevu", "ke", "nathi", "nay", "nai",
        "karis", "karu", "kare", "kari", "hata", "hato", "hatu", "hati", "hai", "hain",
        "ho", "hu", "hoon", "tha", "thi", "the", "raha", "rahi", "rahe", "yaar", "bro",
    }
)


def _looks_like_contact_target(raw_target: str, *, active_contact: str = "") -> bool:
    """Distinguish real recipient names ('Dharm', 'Dharma', 'Yash Rathod') from Gujarati/Hindi
    slang clauses containing 'to' (e.g. 'say ha aem j to kav chu')."""
    t = raw_target.strip()
    if not t:
        return False
    low = t.lower()
    if active_contact and low == active_contact.strip().lower():
        return True
    if _is_phone(t):
        return True
    words = low.split()
    if len(words) > 3:
        return False
    if any(w in _INDIC_SENTENCE_TAIL_WORDS for w in words):
        return False
    return low not in {
        "whatsapp",
        "app",
        "chrome",
        "edge",
        "gmail",
        "him",
        "her",
        "them",
    } and not bool(re.search(r"\b(wallpaper|image|photo|downloads|desktop|pdf|file)\b", low))


def _is_phone(target: str) -> bool:
    digits = re.sub(r"[^\d]", "", target)
    return len(digits) >= 8 and not re.search(r"[A-Za-z]", target)


def _is_image_path(raw_path: str) -> bool:
    low = raw_path.strip().lower()
    return low.endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"))


def is_repeat_command(instruction: str) -> bool:
    """Return True when the user asks to repeat/re-run the previous action."""
    return bool(_REPEAT_RE.match(instruction.strip()))


def try_get_replay_sequence(
    instruction: str,
    available_actions: Mapping[BackendType, frozenset[str]],
    session_memory: SessionMemory | None,
) -> list[ActionStepMemory] | None:
    """Return deterministic replay sequence for 'Run again' or VS Code run follow-ups."""
    text = instruction.strip()
    mem = session_memory

    # 1) VS Code explicit or context-aware run ("run the program on vs code", "run by button").
    vscode_active = bool(
        mem is not None
        and any(tok in mem.active_app.lower() for tok in ("visual studio code", "vscode", ".py"))
    )
    wants_vscode_run = bool(_VSCODE_EXPLICIT_RUN_RE.match(text)) or (
        vscode_active and bool(_VSCODE_FOLLOWUP_RUN_RE.match(text))
    )
    if wants_vscode_run and _has(available_actions, BackendType.API, "run_vscode_file"):
        low_t = text.lower()
        prefer_btn = not bool(
            re.search(
                r"^\s*(?:run\s+)?(?:by|with|using|press)\s+(?:shortcut|shotcut|hotkey|ctrl|f5)",
                low_t,
            )
        )
        return [
            ActionStepMemory(
                backend=BackendType.API.value,
                action="run_vscode_file",
                params={"prefer_button": prefer_btn},
                risk_tier=RiskTier.REVERSIBLE.value,
                thought=(
                    "Invoke VS Code's native 'Run Python File' button via Windows UI Automation "
                    "(zero pixel guessing, zero DPI drift)."
                ),
            )
        ]
    if (
        wants_vscode_run
        and _has(available_actions, BackendType.API, "focus_window")
        and _has(available_actions, BackendType.VISION, "press_hotkey")
    ):
        return [
            ActionStepMemory(
                backend=BackendType.API.value,
                action="focus_window",
                params={"title": "Visual Studio Code"},
                risk_tier=RiskTier.REVERSIBLE.value,
                thought="Focus Visual Studio Code before running the active file.",
            ),
            ActionStepMemory(
                backend=BackendType.VISION.value,
                action="press_hotkey",
                params={"keys": ["ctrl", "1"]},
                risk_tier=RiskTier.REVERSIBLE.value,
                thought="Ensure the active editor tab (not terminal/sidebar) has focus.",
            ),
            ActionStepMemory(
                backend=BackendType.VISION.value,
                action="press_hotkey",
                params={"keys": ["ctrl", "f5"]},
                risk_tier=RiskTier.REVERSIBLE.value,
                thought="Run the active file in VS Code without debugging (Ctrl+F5).",
            ),
        ]

    # 2) Generic repeat of last executable recipe ("Run again.", "Do that again", "ફરીથી ચલાવો").
    if mem is None or not mem.last_run_steps:
        return None
    if not is_repeat_command(text):
        return None
    steps: list[ActionStepMemory] = []
    for step in mem.last_run_steps:
        btype = (
            BackendType(step.backend) if step.backend in {"api", "cdp", "uia", "vision"} else None
        )
        if btype is None or not _has(available_actions, btype, step.action):
            return None
        risk = (
            RiskTier.IRREVERSIBLE.value
            if step.action in _IRREVERSIBLE_FAST_ACTIONS
            else step.risk_tier
        )
        steps.append(
            ActionStepMemory(
                backend=step.backend,
                action=step.action,
                params=dict(step.params),
                risk_tier=risk,
                thought=f"Replaying previous step ({step.action}) from action memory.",
            )
        )
    return steps or None


def try_route_fast_action(
    instruction: str,
    available_actions: Mapping[BackendType, frozenset[str]],
    *,
    session_memory: SessionMemory | None = None,
) -> FastActionPlan | None:
    """Return a deterministic single-step plan for unambiguous desktop tasks, else None."""
    text = instruction.strip()
    if not text or _QUESTION_PREFIX_RE.match(text):
        return None

    low = text.lower()
    mem = session_memory

    # -1) Context-aware site/browser follow-up redirect ("On YouTube.", "No, on Wikipedia.")
    if mem is not None and mem.last_search_query and _has(
        available_actions, BackendType.API, "search_web"
    ):
        m_sf = _SITE_ONLY_FOLLOWUP_RE.match(text)
        if m_sf:
            site_name = m_sf.group("site").lower()
            browser = (m_sf.group("browser") or mem.active_browser or "chrome").lower()
            return FastActionPlan(
                backend=BackendType.API,
                action="search_web",
                params={
                    "query": mem.last_search_query,
                    "site": site_name,
                    "browser": browser,
                    "same_tab": "new tab" not in low,
                },
                risk_tier=RiskTier.REVERSIBLE,
                thought=(
                    f"Follow-up site redirect using action memory: searching "
                    f"{mem.last_search_query!r} on {site_name.title()}."
                ),
                summary=(
                    f"Searched {site_name.title()} for {mem.last_search_query!r} "
                    f"in {browser.title()}."
                ),
            )
        m_isf = _INDIC_SITE_FOLLOWUP_RE.match(text)
        if m_isf:
            site_name = _INDIC_SITE_FOLLOWUP_MAP[m_isf.group("site")]
            browser = (mem.active_browser or "chrome").lower()
            return FastActionPlan(
                backend=BackendType.API,
                action="search_web",
                params={
                    "query": mem.last_search_query,
                    "site": site_name,
                    "browser": browser,
                    "same_tab": "new tab" not in low,
                },
                risk_tier=RiskTier.REVERSIBLE,
                thought=(
                    f"Follow-up Indic site redirect using action memory: "
                    f"{mem.last_search_query!r} on {site_name.title()}."
                ),
                summary=(
                    f"Searched {site_name.title()} for {mem.last_search_query!r} "
                    f"in {browser.title()}."
                ),
            )
        m_bf = _BROWSER_ONLY_FOLLOWUP_RE.match(text)
        if m_bf and mem.last_search_site:
            browser = m_bf.group("browser").lower()
            return FastActionPlan(
                backend=BackendType.API,
                action="search_web",
                params={
                    "query": mem.last_search_query,
                    "site": mem.last_search_site,
                    "browser": browser,
                },
                risk_tier=RiskTier.REVERSIBLE,
                thought=(
                    f"Follow-up browser redirect using action memory: "
                    f"{mem.last_search_query!r} on {mem.last_search_site.title()} in {browser}."
                ),
                summary=(
                    f"Searched {mem.last_search_site.title()} for {mem.last_search_query!r} "
                    f"in {browser.title()}."
                ),
            )

    # 0a) Gujarati / Hindi direct YouTube video play (skip only if WhatsApp is also requested).
    if (
        _has(available_actions, BackendType.API, "play_youtube_video")
        and "whatsapp" not in low
        and "વોટ્સએપ" not in text
        and "व्हाट्सएप" not in text
    ):
        m_ind_vid = _INDIC_PLAY_VIDEO_RE.search(text)
        if m_ind_vid:
            raw_q = m_ind_vid.group("query").strip()
            raw_q = re.sub(r"^.*?(?:તેમાં|એમાં|પર|માં|में|पर)\s+", "", raw_q).strip()
            raw_q = re.sub(r"^(?:યુટ્યુબ|યૂટ્યૂબ|यूट्यूब|ક્રોમ|क्रोम)\s*", "", raw_q).strip()
            is_latest = bool(m_ind_vid.group("latest"))
            if raw_q:
                return FastActionPlan(
                    backend=BackendType.API,
                    action="play_youtube_video",
                    params={"query": raw_q, "browser": "chrome", "latest": is_latest},
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=(
                        f"Direct YouTube /watch?v=... lookup for {raw_q!r} (latest={is_latest})."
                    ),
                    summary=(
                        f"Opened {'latest ' if is_latest else ''}YouTube video for {raw_q!r}."
                    ),
                )

    # 0) Gujarati / Hindi single-step voice commands (skip if compound 'અને'/'और').
    if not _GU_COMPOUND_RE.search(text):
        if _has(available_actions, BackendType.API, "send_whatsapp_message"):
            m_ind_wa = _GU_WA_RE.match(text) or _HI_WA_RE.match(text)
            if m_ind_wa:
                raw_target = m_ind_wa.group("target").strip()
                msg = m_ind_wa.group("msg").strip().rstrip(".।!")
                resolved_target = resolve_contact_name(raw_target)
                if resolved_target and msg:
                    params_ind: dict[str, Any] = {
                        "contact": resolved_target,
                        "message": msg,
                        "send": True,
                    }
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="send_whatsapp_message",
                        params=params_ind,
                        risk_tier=RiskTier.IRREVERSIBLE,
                        thought=(
                            f"Gujarati/Hindi voice WhatsApp send: {raw_target!r} -> "
                            f"{resolved_target!r} (provider-agnostic)."
                        ),
                        summary=f"Sent WhatsApp message {msg!r} to {resolved_target}.",
                    )

        if _INDIC_SCREENSHOT_RE.match(text) and _has(
            available_actions, BackendType.VISION, "capture_screen"
        ):
            return FastActionPlan(
                backend=BackendType.VISION,
                action="capture_screen",
                params={"path": "screen_latest.png"},
                risk_tier=RiskTier.READ_ONLY,
                thought="Direct screen capture requested (Gujarati/Hindi voice).",
                summary="Captured the live screen to screen_latest.png.",
            )

        if _has(available_actions, BackendType.API, "search_web") or _has(
            available_actions, BackendType.API, "open_url"
        ):
            m_ind_yt = _INDIC_YT_SEARCH_RE.match(text)
            if m_ind_yt:
                q_raw = m_ind_yt.group("query").strip()
                q_ind = resolve_indic_search_term(q_raw) or q_raw
                if q_ind:
                    if _has(available_actions, BackendType.API, "search_web"):
                        return FastActionPlan(
                            backend=BackendType.API,
                            action="search_web",
                            params={"query": q_ind, "site": "youtube", "browser": "chrome"},
                            risk_tier=RiskTier.REVERSIBLE,
                            thought="Direct YouTube search (Gujarati/Hindi voice, UTF-8 safe).",
                            summary=f"Opened YouTube search for {q_ind!r}.",
                        )
                    enc = urllib.parse.quote_plus(q_ind)
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="open_url",
                        params={"url": f"https://www.youtube.com/results?search_query={enc}"},
                        risk_tier=RiskTier.REVERSIBLE,
                        thought="Direct YouTube search (Gujarati/Hindi voice).",
                        summary=f"Opened YouTube search for {q_ind!r}.",
                    )

            m_ind_web = _INDIC_WEB_SEARCH_RE.match(text)
            if m_ind_web:
                q_raw = m_ind_web.group("query").strip()
                q_resolved = resolve_indic_search_term(q_raw)
                # Known tech/brand names (e.g. 'ઓડું' -> 'Odoo') & ASCII fire instantaneously;
                # unseen Indic queries fall through to the LLM (using safe api:search_web).
                if q_resolved:
                    if _has(available_actions, BackendType.API, "search_web"):
                        return FastActionPlan(
                            backend=BackendType.API,
                            action="search_web",
                            params={"query": q_resolved, "site": "google", "browser": "chrome"},
                            risk_tier=RiskTier.REVERSIBLE,
                            thought=(
                                f"Direct Google search (Gujarati/Hindi voice): "
                                f"{q_raw!r} -> {q_resolved!r} (exact UTF-8 encoding)."
                            ),
                            summary=f"Searched Google for {q_resolved!r} in Chrome.",
                        )
                    enc = urllib.parse.quote_plus(q_resolved)
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="open_url",
                        params={
                            "url": f"https://www.google.com/search?q={enc}",
                            "browser": "chrome",
                        },
                        risk_tier=RiskTier.REVERSIBLE,
                        thought=f"Direct Google search: {q_raw!r} -> {q_resolved!r}.",
                        summary=f"Searched Google for {q_resolved!r} in Chrome.",
                    )

        if _has(available_actions, BackendType.API, "open_app"):
            m_ind_app = _INDIC_OPEN_APP_RE.match(text)
            if m_ind_app:
                raw_app = m_ind_app.group("app").strip()
                mapped_app = _INDIC_APP_MAP.get(raw_app)
                if mapped_app:
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="open_app",
                        params={"app": mapped_app},
                        risk_tier=RiskTier.REVERSIBLE,
                        thought=f"Launching {mapped_app!r} (Gujarati/Hindi voice).",
                        summary=f"Opened {mapped_app}.",
                    )

    # 1) Gmail compose & send (URL-first + blue Send button click, zero pixel guessing!).
    if _has(available_actions, BackendType.API, "send_gmail_message"):
        if (
            mem is not None
            and (mem.active_site == "gmail" or mem.last_email_recipient)
            and _CLICK_SEND_FOLLOWUP_RE.match(text)
        ):
            rec = mem.last_email_recipient or "current Gmail draft"
            return FastActionPlan(
                backend=BackendType.API,
                action="send_gmail_message",
                params={
                    "to": mem.last_email_recipient,
                    "browser": mem.active_browser or "chrome",
                    "send": True,
                    "click_only": True,
                },
                risk_tier=RiskTier.IRREVERSIBLE,
                thought=(
                    f"Follow-up Gmail Send button click for {rec!r} "
                    "(locates blue Send pill and verifies it closes)."
                ),
                summary=f"Clicked Gmail Send button for {rec}.",
            )
        gmail_params = _parse_gmail_command(text)
        if gmail_params is None and mem is not None and mem.last_email_recipient:
            m_gf = _GMAIL_FOLLOWUP_RE.match(text)
            if m_gf:
                gmail_params = {
                    "to": mem.last_email_recipient,
                    "subject": (m_gf.group("subject") or "").strip(),
                    "body": m_gf.group("body").strip(),
                    "browser": mem.active_browser or "chrome",
                    "send": True,
                }
        if gmail_params is not None:
            verb_word = "Send" if gmail_params["send"] else "Draft"
            subj_note = (
                f" (subject: {gmail_params['subject']!r})" if gmail_params["subject"] else ""
            )
            return FastActionPlan(
                backend=BackendType.API,
                action="send_gmail_message",
                params=gmail_params,
                risk_tier=RiskTier.IRREVERSIBLE,
                thought=(
                    f"Official Gmail compose URL + blue Send button click to "
                    f"{gmail_params['to']!r} (zero pixel guessing, post-click verified)."
                ),
                summary=(
                    f"{verb_word} email to {gmail_params['to']}{subj_note}: "
                    f"{gmail_params['body']!r}."
                ),
            )

    # 1b) WhatsApp file sharing & text messaging (only when whatsapp is explicitly mentioned).
    if "whatsapp" in low:
        if _has(available_actions, BackendType.API, "send_whatsapp_file"):
            m_file = _WA_FILE_RE.match(text)
            if m_file:
                raw_file = m_file.group("file").strip()
                raw_dir = (m_file.group("dir") or "").strip()
                target = m_file.group("target").strip()
                caption = (m_file.group("caption") or "").strip()
                if raw_file and target and target.lower() not in {"whatsapp", "app"}:
                    if raw_dir and not re.match(r"^[A-Za-z]:[\\/]", raw_file):
                        sep = "" if raw_dir.endswith(("\\", "/")) else "\\"
                        full_path = f"{raw_dir}{sep}{raw_file}"
                    else:
                        full_path = raw_file
                    draft = bool(re.search(r"\bdraft\b", low))
                    params = {"file_path": full_path, "send": not draft}
                    if caption:
                        params["caption"] = caption
                    if _is_phone(target):
                        params["phone"] = target
                    else:
                        params["contact"] = target
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="send_whatsapp_file",
                        params=params,
                        risk_tier=RiskTier.IRREVERSIBLE,
                        thought=(
                            f"Native clipboard (CF_HDROP) file share of {full_path!r} "
                            f"to {target!r} on WhatsApp."
                        ),
                        summary=(
                            f"{'Drafted' if draft else 'Shared'} file {full_path!r} "
                            f"with {target} on WhatsApp."
                        ),
                    )

        if _has(available_actions, BackendType.API, "send_whatsapp_message"):
            match = _WA_SEND_RE.match(text) or _WA_MSG_TO_RE.match(text)
            if match:
                msg = match.group("msg").strip()
                target = match.group("target").strip()
                if msg and target and target.lower() not in {"whatsapp", "app"}:
                    draft = bool(re.search(r"\bdraft\b", low))
                    params = {"message": msg, "send": not draft}
                    if _is_phone(target):
                        params["phone"] = target
                    else:
                        params["contact"] = target
                        if (
                            mem is not None
                            and mem.last_whatsapp_contact
                            and mem.last_whatsapp_contact.strip().lower() == target.lower()
                        ):
                            params["reuse_chat"] = True
                    reused = bool(params.get("reuse_chat"))
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="send_whatsapp_message",
                        params=params,
                        risk_tier=RiskTier.IRREVERSIBLE,
                        thought=(
                            f"Direct active-chat WhatsApp send to {target!r} "
                            "(skipping redundant search)."
                            if reused
                            else f"Keyboard-first WhatsApp send to {target!r} (provider-agnostic)."
                        ),
                        summary=(
                            f"{'Drafted' if draft else 'Sent'} WhatsApp message "
                            f"{msg!r} to {target}."
                        ),
                    )

    # 1c) WhatsApp active-chat contact switch OR follow-up (when WhatsApp is active_app).
    if (
        mem is not None
        and mem.last_whatsapp_contact
        and mem.active_app.lower() == "whatsapp"
        and "gmail" not in low
        and "email" not in low
        and "mail" not in low
        and "youtube" not in low
        and "@" not in text
        and _has(available_actions, BackendType.API, "send_whatsapp_message")
    ):
        # First check explicit recipient switch WITHOUT requiring the word 'whatsapp'!
        # e.g. "Say hello to Dharma." -> MUST switch to Dharma (NEVER reuse Yash Rathod!).
        # Distinguishes real names from Gujarati slang like "say ha aem j to kav chu".
        m_switch = _WA_SEND_RE.match(text)
        switched_to_contact = False
        if m_switch:
            msg_sw = m_switch.group("msg").strip()
            target_sw = m_switch.group("target").strip()
            if msg_sw and _looks_like_contact_target(
                target_sw, active_contact=mem.last_whatsapp_contact
            ):
                switched_to_contact = True
                same_contact = target_sw.lower() == mem.last_whatsapp_contact.strip().lower()
                params_sw: dict[str, Any] = {"message": msg_sw, "send": True}
                if _is_phone(target_sw):
                    params_sw["phone"] = target_sw
                else:
                    params_sw["contact"] = target_sw
                    if same_contact:
                        params_sw["reuse_chat"] = True
                return FastActionPlan(
                    backend=BackendType.API,
                    action="send_whatsapp_message",
                    params=params_sw,
                    risk_tier=RiskTier.IRREVERSIBLE,
                    thought=(
                        f"Active WhatsApp chat reuse to {target_sw!r} (same contact)."
                        if same_contact
                        else f"Switching WhatsApp chat to new recipient {target_sw!r} "
                        "(Ctrl+N search — never leaking into previous chat!)."
                    ),
                    summary=f"Sent WhatsApp message {msg_sw!r} to {target_sw}.",
                )

        # Pure recipient-less follow-up ONLY ("say ha hal byy", "say ha aem j to kav chu").
        # NEVER swallow commands explicitly ending with "on whatsapp" or matched as a contact!
        if not switched_to_contact and not re.search(r"\b(?:on|in|via)\s+whatsapp\b", low):
            m_waf = _WA_FOLLOWUP_SAY_RE.match(text)
            if m_waf:
                msg_f = m_waf.group("msg").strip()
                if (
                    msg_f
                    and msg_f.lower()
                    not in {"button", "send button", "it", "this", "that", "again"}
                    and not re.search(r"\b(wallpaper|image|photo|file|pdf)\b", msg_f, re.I)
                ):
                    contact_f = mem.last_whatsapp_contact
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="send_whatsapp_message",
                        params={
                            "contact": contact_f,
                            "message": msg_f,
                            "send": True,
                            "reuse_chat": True,
                        },
                        risk_tier=RiskTier.IRREVERSIBLE,
                        thought=(
                            f"Active WhatsApp chat reuse: typing directly to {contact_f!r} "
                            "(no Ctrl+N or contact re-search)."
                        ),
                        summary=f"Sent WhatsApp message {msg_f!r} to {contact_f}.",
                    )

    # 2) Simple screenshot request.
    if _SCREENSHOT_RE.match(text) and _has(available_actions, BackendType.VISION, "capture_screen"):
        return FastActionPlan(
            backend=BackendType.VISION,
            action="capture_screen",
            params={"path": "screen_latest.png"},
            risk_tier=RiskTier.READ_ONLY,
            thought="Direct screen capture requested.",
            summary="Captured the live screen to screen_latest.png.",
        )

    # 3) List running apps / open windows.
    if _LIST_APPS_RE.match(text) and _has(available_actions, BackendType.API, "list_running_apps"):
        return FastActionPlan(
            backend=BackendType.API,
            action="list_running_apps",
            params={},
            risk_tier=RiskTier.READ_ONLY,
            thought="Listing visible running Windows apps.",
            summary="Listed currently open desktop windows.",
        )

    # 4) Set desktop wallpaper (uses explicit path or last_file_path from SessionMemory!).
    if _has(available_actions, BackendType.API, "set_wallpaper"):
        m_wp = _WALLPAPER_SET_RE.match(text)
        if m_wp and mem is not None and mem.last_file_path:
            style = (m_wp.group("style") or "fill").lower()
            if _is_image_path(mem.last_file_path):
                return FastActionPlan(
                    backend=BackendType.API,
                    action="set_wallpaper",
                    params={"path": mem.last_file_path, "style": style},
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=(
                        f"Native Win32 SystemParametersInfoW wallpaper apply for "
                        f"{mem.last_file_path!r} (registry-verified, zero PowerShell quoting)."
                    ),
                    summary=f"Set {mem.last_file_path} as your desktop wallpaper ({style}).",
                )

    # 4b) Play/open actual YouTube video directly (/watch?v=...) OR download image directly.
    if _has(available_actions, BackendType.API, "download_image"):
        m_img = _DOWNLOAD_IMAGE_RE.match(text)
        if m_img:
            q_img = m_img.group("query").strip().strip("\"'").strip()
            # Clean leading articles/adjectives like "hd" / "cool" only if empty check passes.
            if q_img and len(q_img) >= 2 and q_img.lower() not in {"this", "that", "it"}:
                p_img: dict[str, Any] = {"query": q_img}
                dest = (m_img.group("dest") or "").strip().lower()
                if dest in {"downloads", "desktop"}:
                    p_img["save_to"] = dest
                if m_img.group("open"):
                    p_img["open_after"] = True
                dest_label = dest.title() if dest else "sandbox"
                return FastActionPlan(
                    backend=BackendType.API,
                    action="download_image",
                    params=p_img,
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=(
                        f"Direct SSRF-safe image search & download for {q_img!r} "
                        "(Bing Images + Wikimedia Commons, magic-byte verified, zero pixel clicks)."
                    ),
                    summary=f"Downloaded {q_img} image to {dest_label}.",
                )

    if _has(available_actions, BackendType.API, "play_youtube_video"):
        m_play = _EN_PLAY_YT_RE.match(text) or _EN_PLAY_YT_ALT_RE.match(text)
        if m_play:
            query = m_play.group("query").strip()
            latest = bool(m_play.groupdict().get("latest"))
            browser = (m_play.group("browser") or "").strip().lower()
            if query:
                p_vid: dict[str, Any] = {"query": query, "latest": latest}
                if browser:
                    p_vid["browser"] = browser
                return FastActionPlan(
                    backend=BackendType.API,
                    action="play_youtube_video",
                    params=p_vid,
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=f"Resolving real YouTube video URL for {query!r} (latest={latest}).",
                    summary=f"Opened {'latest ' if latest else ''}YouTube video for {query!r}.",
                )

    if ("search" in low or "find" in low or "look up" in low or low.startswith("google ")) and (
        _has(available_actions, BackendType.API, "search_web")
        or _has(available_actions, BackendType.API, "open_url")
    ):
        # 4a) Explicit "Open <site> (on Chrome) and search <query>" or "Search <query> on <site>".
        if _has(available_actions, BackendType.API, "search_web"):
            m_os = _OPEN_SITE_AND_SEARCH_RE.match(text)
            if m_os:
                site_name = m_os.group("site").lower()
                query = _clean_search_query(m_os.group("query"))
                browser = (m_os.group("browser1") or m_os.group("browser2") or "chrome").lower()
                if query:
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="search_web",
                        params={"query": query, "site": site_name, "browser": browser},
                        risk_tier=RiskTier.REVERSIBLE,
                        thought=(
                            f"Direct {site_name.title()} search for {query!r} in "
                            f"{browser.title()} (never searching '{query} {site_name}' on Google)."
                        ),
                        summary=f"Opened {site_name.title()} and searched for {query!r}.",
                    )
            m_sos = _SEARCH_ON_SITE_RE.match(text)
            if m_sos and m_sos.group("site").lower() != "youtube":
                site_name = m_sos.group("site").lower()
                query = _clean_search_query(m_sos.group("query"))
                browser = (m_sos.group("browser") or "chrome").lower()
                if query:
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="search_web",
                        params={"query": query, "site": site_name, "browser": browser},
                        risk_tier=RiskTier.REVERSIBLE,
                        thought=f"Direct {site_name.title()} search for {query!r} in {browser}.",
                        summary=f"Searched {site_name.title()} for {query!r}.",
                    )

        m_yt = _YT_SEARCH_RE.match(text)
        if m_yt and (m_yt.group("site") or "youtube" in low or "google" in low):
            query = _clean_search_query(m_yt.group("query"))
            site = (m_yt.group("site") or ("youtube" if "youtube" in low else "google")).lower()
            browser = (m_yt.group("browser1") or m_yt.group("browser2") or "").strip().lower()
            if query:
                if _has(available_actions, BackendType.API, "search_web") and site == "google":
                    params_sw: dict[str, Any] = {"query": query, "site": site}
                    if browser:
                        params_sw["browser"] = browser
                    elif mem is not None and mem.active_browser:
                        params_sw["browser"] = mem.active_browser
                    return FastActionPlan(
                        backend=BackendType.API,
                        action="search_web",
                        params=params_sw,
                        risk_tier=RiskTier.REVERSIBLE,
                        thought=f"Direct {site} search in {browser or 'default browser'}.",
                        summary=f"Opened {site.title()} search for {query!r}.",
                    )
                encoded = urllib.parse.quote_plus(query)
                url = (
                    f"https://www.youtube.com/results?search_query={encoded}"
                    if site == "youtube"
                    else f"https://www.google.com/search?q={encoded}"
                )
                params = {"url": url}
                if browser:
                    params["browser"] = browser
                return FastActionPlan(
                    backend=BackendType.API,
                    action="open_url",
                    params=params,
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=f"Direct {site} search URL in {browser or 'default browser'}.",
                    summary=f"Opened {site.title()} search for {query!r}.",
                )
        m_en_g = _EN_GOOGLE_SEARCH_RE.match(text)
        if m_en_g and _has(available_actions, BackendType.API, "search_web"):
            raw_q = m_en_g.group("query")
            wants_new_tab = "new tab" in low
            query = _clean_search_query(raw_q)
            if query and not re.search(r"\b(file|folder|dir|disk|pc|computer|whatsapp)\b", low):
                explicit_google = bool(re.search(r"^\s*google\b|\bon\s+google\b", low))
                target_site = (
                    "google"
                    if explicit_google
                    else (mem.active_site if (mem is not None and mem.active_site) else "google")
                )
                browser = (
                    mem.active_browser if (mem is not None and mem.active_browser) else "chrome"
                )
                # Automatically reuse the active Chrome tab when searching on the same open site!
                same_tab = _wants_same_tab(text) or (
                    not wants_new_tab
                    and mem is not None
                    and bool(mem.active_site)
                    and mem.active_site == target_site
                    and target_site in {"youtube", "wikipedia", "github", "google"}
                )
                sw_params: dict[str, Any] = {
                    "query": query,
                    "site": target_site,
                    "browser": browser,
                }
                if same_tab:
                    sw_params["same_tab"] = True
                tab_note = " in same tab" if same_tab else ""
                if target_site != "google":
                    thought_msg = (
                        f"Context-aware search using active_site={target_site!r}: "
                        f"{query!r} in {browser.title()}{tab_note}."
                    )
                    summary_msg = (
                        f"Searched {target_site.title()} for {query!r} "
                        f"in {browser.title()}{tab_note}."
                    )
                else:
                    thought_msg = (
                        f"Direct Google search for {query!r}{tab_note} (exact UTF-8 encoding)."
                    )
                    summary_msg = f"Searched Google for {query!r} in {browser.title()}{tab_note}."
                return FastActionPlan(
                    backend=BackendType.API,
                    action="search_web",
                    params=sw_params,
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=thought_msg,
                    summary=summary_msg,
                )

    # 5) Direct URL open.
    if _has(available_actions, BackendType.API, "open_url"):
        m_url = _OPEN_URL_RE.match(text)
        if m_url:
            raw_url = m_url.group("url").strip()
            browser = (m_url.group("browser1") or m_url.group("browser2") or "").strip().lower()
            if "." in raw_url and not raw_url.lower().endswith(
                (".txt", ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".json", ".py", ".md", ".png")
            ):
                full_url = (
                    raw_url
                    if raw_url.lower().startswith(("http://", "https://"))
                    else f"https://{raw_url}"
                )
                params = {"url": full_url}
                if browser:
                    params["browser"] = browser
                return FastActionPlan(
                    backend=BackendType.API,
                    action="open_url",
                    params=params,
                    risk_tier=RiskTier.REVERSIBLE,
                    thought=f"Opening URL {full_url} directly.",
                    summary=f"Opened {full_url} in {browser or 'default browser'}.",
                )

    # 6) Focus window.
    if _has(available_actions, BackendType.API, "focus_window"):
        m_foc = _FOCUS_RE.match(text)
        if m_foc:
            title = m_foc.group("title").strip()
            return FastActionPlan(
                backend=BackendType.API,
                action="focus_window",
                params={"title": title},
                risk_tier=RiskTier.REVERSIBLE,
                thought=f"Focusing open window matching {title!r}.",
                summary=f"Focused window matching {title!r}.",
            )

    # 7) Simple installed app launch or well-known website ("open youtube").
    m_app = _OPEN_APP_RE.match(text)
    if m_app:
        key = m_app.group("app").strip().lower()
        canonical = _KNOWN_APP_NAMES.get(key)
        if canonical and _has(available_actions, BackendType.API, "open_app"):
            risk = (
                RiskTier.IRREVERSIBLE if canonical in {"cmd", "powershell"} else RiskTier.REVERSIBLE
            )
            return FastActionPlan(
                backend=BackendType.API,
                action="open_app",
                params={"app": canonical},
                risk_tier=risk,
                thought=f"Launching installed app {canonical!r} and bringing it to front.",
                summary=f"Opened {canonical}.",
            )
        site_url = _SITE_ALIASES.get(key)
        if site_url and _has(available_actions, BackendType.API, "open_url"):
            return FastActionPlan(
                backend=BackendType.API,
                action="open_url",
                params={"url": site_url, "browser": "chrome"},
                risk_tier=RiskTier.REVERSIBLE,
                thought=f"Opening {site_url} in Chrome and bringing it to the front.",
                summary=f"Opened {key.title()} in Chrome.",
            )

    return None
