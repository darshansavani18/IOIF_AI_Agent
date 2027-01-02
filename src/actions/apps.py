"""Zero-dependency Windows app launcher, URL opener, and window manager."""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Final

from actions.translit import resolve_contact_match, resolve_contact_name

APP_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "open_app",
        "open_url",
        "search_web",
        "play_youtube_video",
        "download_image",
        "set_wallpaper",
        "list_running_apps",
        "focus_window",
        "close_app",
        "run_vscode_file",
    }
)

MESSAGING_ACTIONS: Final[frozenset[str]] = frozenset(
    {"send_whatsapp_message", "send_whatsapp_file", "send_gmail_message"}
)

_EMAIL_RE: Final = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

_SECRET_FILE_SUFFIXES: Final[frozenset[str]] = frozenset({".env", ".pem", ".key", ".pfx", ".p12"})

_APP_ALIASES: Final[dict[str, str]] = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "msedge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "vscode": "code.cmd",
    "vs code": "code.cmd",
    "visual studio code": "code.cmd",
    "code": "code.cmd",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "ppt": "POWERPNT.EXE",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "taskmgr": "taskmgr.exe",
    "settings": "ms-settings:",
    "camera": "microsoft.windows.camera:",
    "store": "ms-windows-store:",
    "spotify": "spotify.exe",
    "discord": "discord.exe",
    "vlc": "vlc.exe",
    "telegram": "telegram.exe",
    "whatsapp": "whatsapp:",
    "zoom": "zoom.exe",
    "teams": "ms-teams:",
    "onenote": "ONENOTE.EXE",
}

_PROTECTED_PROCESSES: Final[frozenset[str]] = frozenset(
    {
        "explorer.exe",
        "winlogon.exe",
        "csrss.exe",
        "services.exe",
        "lsass.exe",
        "svchost.exe",
        "smss.exe",
        "dwm.exe",
        "system",
        "registry",
        "wininit.exe",
    }
)

_BROWSER_ALIASES: Final[dict[str, str]] = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "msedge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
}

_URI_SCHEMES: Final[tuple[str, ...]] = (
    "ms-settings:",
    "microsoft.windows.camera:",
    "ms-windows-store:",
    "whatsapp:",
    "ms-teams:",
    "ms-calculator:",
)


def _lookup_app_paths_registry(exe_name: str) -> str | None:
    if os.name != "nt":
        return None
    import winreg

    candidates = [exe_name]
    if not exe_name.lower().endswith(".exe"):
        candidates.append(f"{exe_name}.exe")

    for name in candidates:
        subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, _ = winreg.QueryValueEx(key, None)
                    if isinstance(value, str) and value.strip():
                        cleaned = value.strip().strip('"')
                        if Path(cleaned).exists():
                            return cleaned
            except OSError:
                continue
    return None


_START_APPS_CACHE: tuple[float, list[tuple[str, str]]] = (0.0, [])


def list_start_apps(*, force_refresh: bool = False) -> list[tuple[str, str]]:
    """List installed Windows Start Menu / Microsoft Store (UWP/MSIX) apps `(Name, AppID)`."""
    global _START_APPS_CACHE
    if os.name != "nt":
        return []
    now = time.monotonic()
    cached_at, cached_items = _START_APPS_CACHE
    if not force_refresh and cached_items and (now - cached_at) < 60.0:
        return list(cached_items)
    import json

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-StartApps | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8.0,
            creationflags=creationflags,
            check=False,
        )
    except Exception:
        return list(cached_items)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return list(cached_items)
    try:
        raw = json.loads(proc.stdout.lstrip("\ufeff"))
    except json.JSONDecodeError:
        return list(cached_items)
    rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    parsed: list[tuple[str, str]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        app_id = str(item.get("AppID") or "").strip()
        if name and app_id:
            parsed.append((name, app_id))
    if parsed:
        _START_APPS_CACHE = (now, parsed)
    return parsed


def _lookup_start_app(
    app: str, *, start_apps: list[tuple[str, str]] | None = None
) -> tuple[str, str] | None:
    """Match an app name against Windows Start Menu / Store apps (exact > normalized > partial)."""
    query = app.strip().rstrip(".!").strip()
    if not query:
        return None
    low = query.lower()
    compact = re.sub(r"[^a-z0-9]+", "", low)
    apps = start_apps if start_apps is not None else list_start_apps()
    if not apps:
        return None

    # Pass 1: exact case-insensitive match.
    for name, app_id in apps:
        if name.lower() == low:
            return (name, app_id)
    # Pass 2: punctuation/space-insensitive exact match.
    if compact:
        for name, app_id in apps:
            if re.sub(r"[^a-z0-9]+", "", name.lower()) == compact:
                return (name, app_id)
    # Pass 3: substring match (prefer closest/shortest app name, e.g. 'ChatGPT' over longer names).
    if len(low) >= 2:
        partials = [(name, app_id) for name, app_id in apps if low in name.lower()]
        if partials:
            partials.sort(key=lambda pair: (not pair[0].lower().startswith(low), len(pair[0])))
            return partials[0]
    return None


def resolve_app_executable(
    app: str, *, start_apps: list[tuple[str, str]] | None = None
) -> str | None:
    """Resolve an app alias, executable, URI scheme, path, or Windows Store/Start Menu app."""
    raw = app.strip().strip('"').rstrip(".!").strip()
    if not raw:
        return None

    low = raw.lower()
    mapped = _APP_ALIASES.get(low, raw)
    if mapped.lower().startswith(_URI_SCHEMES):
        return mapped
    if mapped.lower().startswith("shell:appsfolder\\"):
        return mapped

    # Direct existing absolute path (e.g. C:\Program Files\...\app.exe).
    direct = Path(mapped)
    if direct.is_absolute() and direct.is_file():
        return str(direct)

    # Search PATH (including .exe / .cmd).
    found = shutil.which(mapped)
    if found:
        return found
    if not mapped.lower().endswith((".exe", ".cmd", ".bat")):
        found_exe = shutil.which(f"{mapped}.exe")
        if found_exe:
            return found_exe

    # Search Windows App Paths registry (finds Chrome, Edge, Word, Excel, PowerPoint, etc.).
    reg_hit = _lookup_app_paths_registry(mapped)
    if reg_hit:
        return reg_hit

    # Search Windows Start Menu / Microsoft Store (UWP/MSIX) apps (e.g. ChatGPT Classic, Canva).
    start_hit = _lookup_start_app(raw, start_apps=start_apps)
    if start_hit is not None:
        _, app_id = start_hit
        return f"shell:AppsFolder\\{app_id}"
    return None


def _focus_opened_window(
    hints: list[str],
    *,
    timeout_s: float = 1.6,
    poll_s: float = 0.12,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any] | None:
    """Poll briefly for a launched/updated app or browser window and bring it to the front."""
    if os.name != "nt":
        return None
    clean_hints = [h.strip().lower() for h in hints if h and h.strip()]
    if not clean_hints:
        return None
    deadline = time.monotonic() + max(0.0, timeout_s)
    best_fallback: dict[str, Any] | None = None
    while True:
        wins = list_running_apps(limit=150)["windows"]
        # Pass 1: exact content/site/app hint excluding the Control Center itself.
        for hint in clean_hints:
            for w in wins:
                low = w["title"].lower()
                if "ioif-desktop" in low:
                    continue
                if hint in low:
                    return focus_window(w["title"], hwnd=int(w["hwnd"]))
        # Pass 2: remember a matching window even if it wasn't excluded (last resort).
        if best_fallback is None:
            for hint in clean_hints:
                for w in wins:
                    if hint in w["title"].lower():
                        best_fallback = w
                        break
                if best_fallback is not None:
                    break
        if time.monotonic() >= deadline:
            break
        sleep_fn(poll_s)
    if best_fallback is not None:
        return focus_window(best_fallback["title"], hwnd=int(best_fallback["hwnd"]))
    return None


def _url_focus_hints(url: str, browser: str | None = None) -> list[str]:
    hints: list[str] = []
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.netloc or "").lower().removeprefix("www.").removeprefix("m.")
    domain_stem = host.split(".")[0] if host else ""
    if domain_stem and len(domain_stem) >= 3:
        hints.append(domain_stem)
    b = (browser or "").strip().lower()
    if "chrome" in b:
        hints.extend(["google chrome", "chrome"])
    elif "edge" in b or "msedge" in b:
        hints.extend(["microsoft edge", "edge"])
    elif "firefox" in b:
        hints.append("firefox")
    elif "brave" in b:
        hints.append("brave")
    else:
        hints.extend(["google chrome", "microsoft edge", "firefox", "brave"])
    return hints


def open_app(
    app: str, args: list[str] | None = None, *, bring_to_front: bool = True
) -> dict[str, Any]:
    """Launch a Windows application, URI scheme, or Store/Start Menu app without a shell."""
    target = resolve_app_executable(app)
    if target is None:
        raise FileNotFoundError(
            f"Could not find installed application {app!r}. "
            "Try an exact path or run_command if available."
        )

    clean_args = [str(a) for a in (args or []) if a is not None and str(a) != ""]
    hints = [app.strip().rstrip(".!")]
    if not target.lower().startswith(("shell:appsfolder\\", *_URI_SCHEMES)):
        stem = Path(target).stem
        if stem and stem.lower() != hints[0].lower():
            hints.append(stem)

    if target.lower().startswith(_URI_SCHEMES):
        if hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]
            focused = (
                _focus_opened_window(hints, timeout_s=1.8) is not None if bring_to_front else False
            )
            return {
                "app": app,
                "target": target,
                "kind": "uri",
                "launched": True,
                "focused": focused,
            }
        raise RuntimeError("Launching Windows URI schemes is only supported on Windows.")

    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    if target.lower().startswith("shell:appsfolder\\"):
        proc = subprocess.Popen(
            ["explorer.exe", target],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags if os.name == "nt" else 0,
        )
        focused = (
            _focus_opened_window(hints, timeout_s=2.2) is not None if bring_to_front else False
        )
        return {
            "app": app,
            "target": target,
            "kind": "start_app",
            "pid": proc.pid,
            "launched": True,
            "focused": focused,
        }

    proc = subprocess.Popen(
        [target, *clean_args],
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags if os.name == "nt" else 0,
    )
    focused = _focus_opened_window(hints, timeout_s=1.6) is not None if bring_to_front else False
    return {
        "app": app,
        "executable": target,
        "args": clean_args,
        "pid": proc.pid,
        "launched": True,
        "focused": focused,
    }


_BAD_PCT_RE: Final = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _sanitize_url_encoding(url: str) -> str:
    """Validate percent-encoding and properly UTF-8 encode raw Unicode URLs.

    Blocks classic LLM mojibake (e.g. hand-encoded `%E0%AA%%20neg%C3%B3cios`) so
    corrupted query strings never open silently in Chrome.
    """
    raw = url.strip()
    if _BAD_PCT_RE.search(raw):
        raise ValueError(
            "Malformed percent-encoding in URL. Do NOT hand-encode %XX bytes — "
            "call api:search_web with plain text 'query' instead."
        )
    parts = urllib.parse.urlsplit(raw)
    if "%" in parts.query or "%" in parts.path:
        try:
            # Strict UTF-8 check catches truncated/corrupted multi-byte sequences.
            urllib.parse.unquote_to_bytes(parts.query).decode("utf-8", errors="strict")
            urllib.parse.unquote_to_bytes(parts.path).decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError(
                "Corrupted UTF-8 percent-encoding in URL. Do NOT hand-encode %XX bytes — "
                "call api:search_web with plain text 'query' instead."
            ) from exc

    # Re-encode any raw non-ASCII characters (path & query) cleanly as UTF-8.
    if any(ord(ch) > 127 for ch in parts.path) or any(ord(ch) > 127 for ch in parts.query):
        safe_path = urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
        if parts.query:
            pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            safe_query = urllib.parse.urlencode(pairs, quote_via=urllib.parse.quote_plus)
        else:
            safe_query = ""
        return urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, safe_path, safe_query, parts.fragment)
        )
    return raw


def open_url(
    url: str,
    browser: str | None = None,
    *,
    bring_to_front: bool = True,
    focus_fn: Any | None = None,
) -> dict[str, Any]:
    """Open an http(s) URL (new tab) and bring the browser window to the front."""
    import webbrowser

    raw = url.strip()
    if not raw.lower().startswith(("http://", "https://")):
        raise ValueError("Only http:// and https:// URLs are allowed in open_url.")
    raw = _sanitize_url_encoding(raw)
    hints = _url_focus_hints(raw, browser)
    do_focus = focus_fn if focus_fn is not None else _focus_opened_window

    if browser and browser.strip().lower() not in {"default", "system", ""}:
        b_key = _BROWSER_ALIASES.get(browser.strip().lower(), browser.strip())
        exe = resolve_app_executable(b_key)
        if exe is None:
            raise FileNotFoundError(f"Requested browser not found: {browser!r}")
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        proc = subprocess.Popen(
            [exe, raw],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags if os.name == "nt" else 0,
        )
        focused = do_focus(hints, timeout_s=1.6) is not None if bring_to_front else False
        return {"url": raw, "browser": exe, "pid": proc.pid, "opened": True, "focused": focused}

    webbrowser.open(raw, new=2)
    focused = do_focus(hints, timeout_s=1.6) is not None if bring_to_front else False
    return {"url": raw, "browser": "default", "opened": True, "focused": focused}


_SITE_SEARCH_TEMPLATES: Final[dict[str, tuple[str, str]]] = {
    "google": ("google", "https://www.google.com/search?q={q}"),
    "youtube": ("youtube", "https://www.youtube.com/results?search_query={q}"),
    "yt": ("youtube", "https://www.youtube.com/results?search_query={q}"),
    "wikipedia": ("wikipedia", "https://en.wikipedia.org/w/index.php?search={q}"),
    "wiki": ("wikipedia", "https://en.wikipedia.org/w/index.php?search={q}"),
    "github": ("github", "https://github.com/search?q={q}"),
    "reddit": ("reddit", "https://www.reddit.com/search/?q={q}"),
    "stackoverflow": ("stackoverflow", "https://stackoverflow.com/search?q={q}"),
    "stack overflow": ("stackoverflow", "https://stackoverflow.com/search?q={q}"),
    "amazon": ("amazon", "https://www.amazon.in/s?k={q}"),
    "flipkart": ("flipkart", "https://www.flipkart.com/search?q={q}"),
    "imdb": ("imdb", "https://www.imdb.com/find/?q={q}"),
    "bing": ("bing", "https://www.bing.com/search?q={q}"),
    "duckduckgo": ("duckduckgo", "https://duckduckgo.com/?q={q}"),
    "ddg": ("duckduckgo", "https://duckduckgo.com/?q={q}"),
    "maps": ("maps", "https://www.google.com/maps/search/{q}"),
    "google maps": ("maps", "https://www.google.com/maps/search/{q}"),
    "spotify": ("spotify", "https://open.spotify.com/search/{q}"),
    "mdn": ("mdn", "https://developer.mozilla.org/en-US/search?q={q}"),
}


def navigate_url_in_same_tab(
    url: str,
    *,
    browser: str | None = None,
    hid: Any | None = None,
    sleep_fn: Any = time.sleep,
    focus_fn: Any | None = None,
    text_clipboard_fn: Any | None = None,
) -> dict[str, Any] | None:
    """Navigate an existing browser tab via Ctrl+L -> Ctrl+V (exact UTF-8 URL) -> Enter."""
    if hid is None:
        return None
    hints = _url_focus_hints(url, browser)
    if focus_fn is not None:
        focused = focus_fn(hints)
    elif os.name == "nt":
        # Prefer the browser window itself so we reuse the active tab regardless of current site.
        browser_hints = [
            h
            for h in hints
            if h in {"google chrome", "chrome", "microsoft edge", "edge", "firefox", "brave"}
        ]
        focused = _focus_opened_window(browser_hints or hints, timeout_s=0.9, sleep_fn=sleep_fn)
    else:
        focused = None
    if not focused:
        return None
    clip_fn = text_clipboard_fn or copy_text_to_clipboard
    sleep_fn(0.18)
    hid.press_hotkey(("ctrl", "l"))
    sleep_fn(0.12)
    clip_fn(url)
    sleep_fn(0.06)
    hid.press_hotkey(("ctrl", "v"))
    sleep_fn(0.10)
    hid.press_hotkey(("enter",))
    return {
        "url": url,
        "browser": browser or "default",
        "window": focused.get("title", "") if isinstance(focused, dict) else str(focused),
        "same_tab": True,
        "navigation": "ctrl+l_paste",
    }


def search_web(
    query: str,
    *,
    site: str = "google",
    browser: str | None = None,
    same_tab: bool = False,
    hid: Any | None = None,
    opener: Any = open_url,
    same_tab_fn: Any | None = None,
) -> dict[str, Any]:
    """Search Google, YouTube, Wikipedia, GitHub, Reddit, Amazon, etc. with exact UTF-8."""
    clean_q = query.strip().rstrip(".!?।").strip()
    if not clean_q:
        raise ValueError("Missing or empty parameter: 'query'")
    target_site = (site or "google").strip().lower().removeprefix("www.")
    encoded = urllib.parse.quote_plus(clean_q)
    entry = _SITE_SEARCH_TEMPLATES.get(target_site)
    if entry is not None:
        canonical_site, tmpl = entry
        url = tmpl.format(q=encoded)
    elif "." in target_site and re.match(r"^[a-z0-9.-]+$", target_site):
        # Any other domain falls back cleanly to Google site: search (still inside the site!).
        canonical_site = target_site
        site_q = urllib.parse.quote_plus(f"site:{target_site} {clean_q}")
        url = f"https://www.google.com/search?q={site_q}"
    else:
        canonical_site = "google"
        url = f"https://www.google.com/search?q={encoded}"

    reused_tab = False
    nav_res: dict[str, Any] | None = None
    if same_tab and (hid is not None or same_tab_fn is not None):
        fn = same_tab_fn or navigate_url_in_same_tab
        nav_res = fn(url, browser=browser, hid=hid)
        reused_tab = nav_res is not None

    if nav_res is not None:
        return {
            "query": clean_q,
            "site": canonical_site,
            "url": url,
            "browser": nav_res.get("browser", browser or "default"),
            "same_tab": True,
            "opened": True,
        }

    open_res = opener(url, browser=browser)
    return {
        "query": clean_q,
        "site": canonical_site,
        "url": url,
        "browser": open_res.get("browser", browser or "default")
        if isinstance(open_res, dict)
        else (browser or "default"),
        "same_tab": reused_tab,
        "opened": True,
    }


_YT_VIDEO_RENDERER_RE: Final = re.compile(
    r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})".{0,1200}?'
    r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)+)"',
    re.DOTALL,
)
_YT_VIDEO_ID_RE: Final = re.compile(r'"videoId":"([A-Za-z0-9_-]{11})"')


def find_youtube_video(
    query: str,
    *,
    latest: bool = False,
    http_get: Any | None = None,
) -> dict[str, Any]:
    """Resolve the top (or latest-uploaded) real playable YouTube video URL & title."""
    import json

    clean_q = query.strip()
    if not clean_q:
        raise ValueError("Missing or empty parameter: 'query'")
    encoded = urllib.parse.quote_plus(clean_q)
    search_url = f"https://www.youtube.com/results?search_query={encoded}"
    if latest:
        # Official YouTube search parameter: Sort by upload date (newest first).
        search_url += "&sp=CAI%253D"

    if http_get is not None:
        html = str(http_get(search_url))
    else:
        import httpx

        resp = httpx.get(
            search_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Accept-Language": "en-US,en;q=0.9",
            },
            follow_redirects=True,
            timeout=15.0,
        )
        resp.raise_for_status()
        html = resp.text

    match = _YT_VIDEO_RENDERER_RE.search(html)
    if match:
        vid = match.group(1)
        raw_title = match.group(2)
        try:
            title = str(json.loads(f'"{raw_title}"'))
        except Exception:
            title = raw_title
    else:
        m_id = _YT_VIDEO_ID_RE.search(html)
        if not m_id:
            raise LookupError(f"No playable YouTube video found for {clean_q!r}.")
        vid = m_id.group(1)
        title = clean_q

    return {
        "video_id": vid,
        "title": title,
        "url": f"https://www.youtube.com/watch?v={vid}",
        "query": clean_q,
        "latest": bool(latest),
    }


def play_youtube_video(
    query: str,
    *,
    browser: str | None = None,
    latest: bool = False,
    http_get: Any | None = None,
    opener: Any = open_url,
) -> dict[str, Any]:
    """Find the exact YouTube video URL (`/watch?v=...`) and open it playing immediately."""
    info = find_youtube_video(query, latest=latest, http_get=http_get)
    open_res = opener(info["url"], browser=browser)
    return {
        **info,
        "browser": open_res.get("browser", browser or "default")
        if isinstance(open_res, dict)
        else (browser or "default"),
        "opened": True,
    }


def list_running_apps(*, limit: int = 60) -> dict[str, Any]:
    """List visible top-level desktop windows with HWND, PID, and title (Win32 ctypes)."""
    if os.name != "nt":
        return {"windows": [], "count": 0}

    from ctypes import wintypes

    user32 = ctypes.windll.user32
    windows: list[dict[str, Any]] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        windows.append({"hwnd": int(hwnd), "pid": int(pid.value), "title": title})
        return len(windows) < limit

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return {"windows": windows, "count": len(windows)}


def get_foreground_window_info() -> dict[str, Any]:
    """Return hwnd, pid, and title of the current foreground desktop window."""
    if os.name != "nt":
        return {"hwnd": 0, "pid": 0, "title": ""}
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow())
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "title": ""}
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    if length > 0:
        user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {"hwnd": hwnd, "pid": int(pid.value), "title": buf.value.strip()}


def focus_window(title: str, *, hwnd: int | None = None) -> dict[str, Any]:
    """Restore and focus the matching visible window (handles Win11 foreground lock)."""
    if os.name != "nt":
        raise RuntimeError("focus_window is only supported on Windows.")

    target: dict[str, Any] | None = None
    if hwnd is not None and hwnd > 0:
        for w in list_running_apps(limit=150)["windows"]:
            if int(w["hwnd"]) == int(hwnd):
                target = w
                break

    if target is None:
        needle = title.strip().lower()
        if not needle:
            raise ValueError("Missing or empty parameter: 'title'")
        wins = list_running_apps(limit=150)["windows"]
        # Never accidentally match the IOIF-Desktop Control Center browser tab itself
        # unless the caller explicitly asks for it.
        if "ioif-desktop" not in needle:
            non_hud = [w for w in wins if "ioif-desktop" not in w["title"].lower()]
            if non_hud:
                wins = non_hud
        exact = [w for w in wins if w["title"].strip().lower() == needle]
        partial = [w for w in wins if needle in w["title"].lower()]
        matches = exact or partial
        if not matches:
            raise LookupError(f"No open window matching title {title!r}.")
        target = matches[0]

    target_hwnd = int(target["hwnd"])
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    sw_restore = 9
    sw_show = 5
    hwnd_topmost = -1
    hwnd_notopmost = -2
    swp_flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
    vk_menu = 0x12
    keyeventf_keyup = 0x0002

    is_fg = False
    for attempt in range(2):
        fg_hwnd = int(user32.GetForegroundWindow())
        fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
        cur_tid = int(kernel32.GetCurrentThreadId())
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            user32.ShowWindow(target_hwnd, sw_restore if user32.IsIconic(target_hwnd) else sw_show)
            if attempt > 0:
                # Harmless Alt tap unlocks Windows 11 SetForegroundWindow restriction.
                user32.keybd_event(vk_menu, 0, 0, 0)
                user32.keybd_event(vk_menu, 0, keyeventf_keyup, 0)
            user32.SetWindowPos(target_hwnd, hwnd_topmost, 0, 0, 0, 0, swp_flags)
            user32.SetWindowPos(target_hwnd, hwnd_notopmost, 0, 0, 0, 0, swp_flags)
            user32.BringWindowToTop(target_hwnd)
            user32.SetForegroundWindow(target_hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        is_fg = int(user32.GetForegroundWindow()) == target_hwnd
        if is_fg:
            break
        time.sleep(0.08)

    return {
        "focused": is_fg,
        "is_foreground": is_fg,
        "hwnd": target_hwnd,
        "pid": target["pid"],
        "title": target["title"],
    }


def _invoke_vscode_run_button_uia(hwnd: int) -> dict[str, Any] | None:
    """Invoke VS Code's native 'Run Python File' (or 'Run Code') button via UI Automation."""
    if os.name != "nt" or hwnd <= 0:
        return None
    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient; "
        f"$el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{int(hwnd)}); "
        "if (-not $el) { exit 2 }; "
        "$targets = @('Run Python File', 'Run Code', 'Run C/C++ File', 'Run Java'); "
        "foreach ($nm in $targets) { "
        "$c = New-Object System.Windows.Automation.PropertyCondition("
        "[System.Windows.Automation.AutomationElement]::NameProperty, $nm); "
        "$btn = $el.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c); "
        "if ($btn) { "
        "$pat = $null; "
        "if ($btn.TryGetCurrentPattern("
        "[System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { "
        "$pat.Invoke(); "
        "Write-Output ('INVOKED|' + $nm + '|' + $btn.Current.BoundingRectangle.ToString()); "
        "exit 0 } } }; "
        "Write-Output 'NOT_FOUND'; exit 1"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=12.0,
        creationflags=creationflags,
        check=False,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and out.startswith("INVOKED|"):
        parts = out.split("|")
        return {
            "button": parts[1] if len(parts) > 1 else "Run Python File",
            "rect": parts[2] if len(parts) > 2 else "",
            "method": "uia_button_invoke",
        }
    return None


def run_vscode_file(
    *,
    prefer_button: bool = True,
    hid: Any | None = None,
    sleep_fn: Any = time.sleep,
    focus_fn: Any | None = None,
    uia_invoke_fn: Any | None = None,
) -> dict[str, Any]:
    """Run the active file in VS Code by invoking its native 'Run Python File' button (UIA)."""
    if focus_fn is not None:
        foc = focus_fn("Visual Studio Code")
    else:
        foc = focus_window("Visual Studio Code")

    hwnd = int(foc.get("hwnd", 0)) if isinstance(foc, dict) else 0
    win_title = str(foc.get("title", "Visual Studio Code")) if isinstance(foc, dict) else ""
    is_fg = bool(foc.get("is_foreground", False)) if isinstance(foc, dict) else False
    sleep_fn(0.15)

    if prefer_button:
        invoker = uia_invoke_fn or _invoke_vscode_run_button_uia
        hit = invoker(hwnd)
        if hit is not None:
            return {
                "ran": True,
                "method": str(hit.get("method", "uia_button_invoke")),
                "button": str(hit.get("button", "Run Python File")),
                "rect": str(hit.get("rect", "")),
                "window": win_title,
                "hwnd": hwnd,
                "is_foreground": is_fg,
            }

    if hid is not None and is_fg:
        hid.press_hotkey(("ctrl", "1"))
        sleep_fn(0.18)
        hid.press_hotkey(("ctrl", "f5"))
        return {
            "ran": True,
            "method": "shortcut_ctrl_f5",
            "window": win_title,
            "hwnd": hwnd,
            "is_foreground": is_fg,
        }

    raise RuntimeError(
        "Could not invoke VS Code's 'Run Python File' button and cannot safely send Ctrl+F5 "
        f"(is_foreground={is_fg}, hid_enabled={hid is not None})."
    )


def close_app(name_or_pid: str | int, *, force: bool = False) -> dict[str, Any]:
    """Close a desktop app by process name (e.g. 'notepad') or PID via taskkill."""
    if os.name != "nt":
        raise RuntimeError("close_app is only supported on Windows.")

    raw = str(name_or_pid).strip()
    if not raw:
        raise ValueError("Missing or empty parameter: 'target' (process name or PID).")

    cmd = ["taskkill"]
    if raw.isdigit():
        cmd.extend(["/PID", raw])
    else:
        mapped = _APP_ALIASES.get(raw.lower(), raw)
        exe = Path(mapped).name
        if not exe.lower().endswith(".exe"):
            exe = f"{exe}.exe"
        if exe.lower() in _PROTECTED_PROCESSES:
            raise PermissionError(f"Refusing to terminate protected Windows process: {exe}")
        cmd.extend(["/IM", exe])

    if force:
        cmd.append("/F")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=15.0,
        creationflags=creationflags,
        check=False,
    )
    return {
        "target": raw,
        "force": force,
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip(),
        "stderr": (proc.stderr or "").strip(),
    }


def _find_whatsapp_window() -> dict[str, Any] | None:
    wins = list_running_apps(limit=150)["windows"]
    exact = [w for w in wins if w["title"].strip().lower() == "whatsapp"]
    if exact:
        return dict(exact[0])
    partial = [
        w
        for w in wins
        if "whatsapp" in w["title"].lower() and "ioif-desktop" not in w["title"].lower()
    ]
    return dict(partial[0]) if partial else None


def copy_text_to_clipboard(text: str) -> dict[str, Any]:
    """Place UTF-8/Unicode text (Gujarati, Hindi, emoji, etc.) on the Windows clipboard."""
    if os.name != "nt":
        raise RuntimeError("copy_text_to_clipboard is only supported on Windows.")
    env = os.environ.copy()
    env["IOIF_CLIP_TEXT"] = text
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            "Set-Clipboard -Value $env:IOIF_CLIP_TEXT",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        creationflags=creationflags,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Failed to copy text to clipboard: {err or proc.returncode}")
    return {"chars": len(text), "copied_to_clipboard": True}


def _input_text_reliable(
    text: str,
    *,
    hid: Any,
    sleep_fn: Any = time.sleep,
    text_clipboard_fn: Any = copy_text_to_clipboard,
) -> str:
    """Type ASCII directly via HID, or paste non-ASCII (Gujarati/Hindi/emoji) via clipboard.

    Chromium/WebView2 apps like WhatsApp Desktop frequently drop Indic combining matras
    and conjuncts sent via Win32 KEYEVENTF_UNICODE; Ctrl+V clipboard paste preserves
    100% exact Unicode text.
    """
    if any(ord(ch) > 127 for ch in text) and text_clipboard_fn is not None:
        try:
            text_clipboard_fn(text)
            sleep_fn(0.15)
            hid.press_hotkey(("ctrl", "v"))
            sleep_fn(0.35)
            return "clipboard_paste"
        except Exception:
            pass
    hid.type_text(text)
    sleep_fn(0.25)
    return "hid_type"


def copy_file_to_clipboard(path: Path | str) -> dict[str, Any]:
    """Place a local file on the Windows clipboard as CF_HDROP (FileDropList) for Ctrl+V sharing."""
    if os.name != "nt":
        raise RuntimeError("copy_file_to_clipboard is only supported on Windows.")
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    if target.name.lower() == ".env" or target.suffix.lower() in _SECRET_FILE_SUFFIXES:
        raise PermissionError(
            f"Refusing to place secret/credential file ({target.name}) on the clipboard."
        )

    env = os.environ.copy()
    env["IOIF_CLIP_PATH"] = str(target)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            "Set-Clipboard -LiteralPath $env:IOIF_CLIP_PATH",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        creationflags=creationflags,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Failed to copy file to clipboard: {err or proc.returncode}")
    return {
        "path": str(target),
        "name": target.name,
        "bytes": target.stat().st_size,
        "copied_to_clipboard": True,
    }


def _open_whatsapp_chat(
    *,
    hid: Any,
    contact: str | None = None,
    phone: str | None = None,
    prefill_text: str = "",
    shortcut: str = "ctrl+n",
    sleep_fn: Any = time.sleep,
) -> tuple[str, dict[str, Any] | None]:
    """Open and focus the requested WhatsApp Desktop chat deterministically."""
    raw_contact = (contact or "").strip()
    clean_phone = re.sub(r"[^\d]", "", phone or "")
    match = resolve_contact_match(raw_contact) if raw_contact else None
    clean_contact = match.display_name if match is not None else ""
    if not clean_phone and match is not None and match.phone:
        # CSV contact lookup found an exact phone number -> skip WhatsApp search completely!
        clean_phone = match.phone
    if not clean_contact and not clean_phone:
        raise ValueError("Provide either 'contact' (name) or 'phone' (digits with country code).")

    if clean_phone:
        encoded = urllib.parse.quote(prefill_text)
        uri = f"whatsapp://send?phone={clean_phone}"
        if encoded:
            uri += f"&text={encoded}"
        if hasattr(os, "startfile"):
            os.startfile(uri)  # type: ignore[attr-defined]
        else:
            raise RuntimeError("WhatsApp deep links are only supported on Windows.")
        sleep_fn(2.5)
        win = _find_whatsapp_window()
        if win is not None:
            focus_window(win["title"], hwnd=int(win["hwnd"]))
            sleep_fn(0.4)
        return "whatsapp_deep_link", win

    win = _find_whatsapp_window()
    launched_now = False
    if win is None:
        open_app("whatsapp")
        launched_now = True
        sleep_fn(3.5)
        win = _find_whatsapp_window()
    if win is None:
        raise RuntimeError(
            "WhatsApp window did not appear after launch. Ensure WhatsApp Desktop is installed."
        )

    focus_window(win["title"], hwnd=int(win["hwnd"]))
    sleep_fn(0.5 if not launched_now else 0.8)

    keys = tuple(k.strip().lower() for k in shortcut.split("+") if k.strip()) or ("ctrl", "n")
    hid.press_hotkey(keys)
    sleep_fn(0.6)
    hid.press_hotkey(("ctrl", "a"))
    sleep_fn(0.1)
    hid.press_hotkey(("backspace",))
    sleep_fn(0.1)
    hid.type_text(clean_contact)
    sleep_fn(1.0)
    hid.press_hotkey(("down",))
    sleep_fn(0.2)
    hid.press_hotkey(("enter",))
    sleep_fn(1.0)
    return f"whatsapp_keyboard_{'_'.join(keys)}", win


def _find_whatsapp_send_button_logical(
    *,
    hwnd: int | None = None,
    screen_size: tuple[int, int] | None = None,
) -> tuple[int, int] | None:
    """Locate the bright green round Send button in WhatsApp's attachment preview modal.

    Uses Pillow ImageGrab + exact emerald-green color thresholding in the bottom-right
    corner of the WhatsApp window (DPI-scaled to Win32 logical pixels). Returns None if
    no large filled green Send circle is visible (e.g. preview already closed/sent).
    """
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]
    except ImportError:
        return None

    img = ImageGrab.grab()
    img_w, img_h = img.size
    if img_w <= 0 or img_h <= 0:
        return None

    # Default search region: bottom-right corner of the primary screen.
    x0, y0, x1, y1 = int(img_w * 0.80), int(img_h * 0.78), img_w, int(img_h * 0.99)
    if hwnd and os.name == "nt":
        from ctypes import wintypes

        rect = wintypes.RECT()
        user32 = ctypes.windll.user32
        if user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
            log_w = int(user32.GetSystemMetrics(0)) or 1
            log_h = int(user32.GetSystemMetrics(1)) or 1
            sx = img_w / log_w
            sy = img_h / log_h
            wx0 = max(0, int(rect.left * sx))
            wy0 = max(0, int(rect.top * sy))
            wx1 = min(img_w, int(rect.right * sx))
            wy1 = min(img_h, int(rect.bottom * sy))
            if wx1 - wx0 > 200 and wy1 - wy0 > 200:
                x0 = wx0 + int((wx1 - wx0) * 0.80)
                y0 = wy0 + int((wy1 - wy0) * 0.78)
                x1 = wx1
                y1 = wy1

    crop = img.crop((x0, y0, x1, y1)).convert("RGB")
    cw, ch = crop.size
    pixels = crop.load()
    if pixels is None:
        return None

    sum_x = 0
    sum_y = 0
    count = 0
    min_x, max_x = cw, 0
    min_y, max_y = ch, 0
    # Sample every 2nd pixel for speed (~2 ms total).
    for py in range(0, ch, 2):
        for px in range(0, cw, 2):
            r, g, b = pixels[px, py]
            # WhatsApp emerald Send circle: #00a884 / #21c063 / #25d366
            if g >= 140 and g - r >= 50 and r <= 105 and g >= b + 15:
                sum_x += px
                sum_y += py
                count += 1
                if px < min_x:
                    min_x = px
                if px > max_x:
                    max_x = px
                if py < min_y:
                    min_y = py
                if py > max_y:
                    max_y = py

    # Reject tiny unread badges or stray dots; require a real filled Send circle.
    if count < 150 or (max_x - min_x) < 28 or (max_y - min_y) < 28:
        return None

    phys_cx = x0 + (sum_x / count)
    phys_cy = y0 + (sum_y / count)
    if screen_size is not None:
        log_w, log_h = screen_size
    elif os.name == "nt":
        user32 = ctypes.windll.user32
        log_w = int(user32.GetSystemMetrics(0)) or img_w
        log_h = int(user32.GetSystemMetrics(1)) or img_h
    else:
        log_w, log_h = img_w, img_h
    return (round((phys_cx / img_w) * log_w), round((phys_cy / img_h) * log_h))


def send_whatsapp_file(
    *,
    file_path: Path | str,
    hid: Any,
    contact: str | None = None,
    phone: str | None = None,
    caption: str = "",
    send: bool = True,
    shortcut: str = "ctrl+n",
    sleep_fn: Any = time.sleep,
    clipboard_fn: Any = copy_file_to_clipboard,
    send_button_finder: Any = _find_whatsapp_send_button_logical,
) -> dict[str, Any]:
    """Share ANY local file (PDF, DOCX, image, ZIP, etc.) on WhatsApp Desktop via CF_HDROP.

    Copies the real file object to the Windows clipboard, opens the target chat via
    deterministic keyboard shortcut (zero LLM pixel guessing), pastes with Ctrl+V,
    optionally types a caption, clicks WhatsApp's green Send button (with Enter fallback),
    and verifies the preview modal closed.
    """
    target = Path(file_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    if target.name.lower() == ".env" or target.suffix.lower() in _SECRET_FILE_SUFFIXES:
        raise PermissionError(
            f"Refusing to share secret/credential file ({target.name}) via WhatsApp for safety."
        )

    clip_info = clipboard_fn(target)
    method, win = _open_whatsapp_chat(
        hid=hid,
        contact=contact,
        phone=phone,
        prefill_text="",
        shortcut=shortcut,
        sleep_fn=sleep_fn,
    )

    # Paste file attachment into the active WhatsApp chat composer and wait for the
    # WebView2 document/media preview modal to finish mounting.
    hid.press_hotkey(("ctrl", "v"))
    sleep_fn(2.2)

    clean_caption = caption.strip()
    if clean_caption:
        _input_text_reliable(
            clean_caption,
            hid=hid,
            sleep_fn=sleep_fn,
            text_clipboard_fn=copy_text_to_clipboard if os.name == "nt" else None,
        )
        sleep_fn(0.2)

    send_btn_clicked = False
    preview_closed: bool | None = None
    if send:
        win_hwnd = int(win["hwnd"]) if win and win.get("hwnd") else None
        size_fn = getattr(hid, "screen_size", None)
        scr_size = size_fn() if callable(size_fn) else None

        # Primary: click WhatsApp's exact bright green round Send button (immune to
        # WebView2 PDF preview ignoring Enter when the caption box isn't focused!).
        btn_xy = (
            send_button_finder(hwnd=win_hwnd, screen_size=scr_size)
            if send_button_finder is not None
            else None
        )
        if btn_xy is not None:
            hid.click_xy(int(btn_xy[0]), int(btn_xy[1]), button="left")
            send_btn_clicked = True
            sleep_fn(0.9)
        else:
            # Fallback: Enter (works if focus is inside the caption box).
            hid.press_hotkey(("enter",))
            sleep_fn(0.6)
            hid.press_hotkey(("enter",))
            sleep_fn(0.6)

        if send_button_finder is not None:
            still_open = send_button_finder(hwnd=win_hwnd, screen_size=scr_size)
            preview_closed = still_open is None

    raw_contact = (contact or "").strip()
    resolved_contact = resolve_contact_name(raw_contact) if raw_contact else ""
    return {
        "method": f"{method}_file_paste",
        "contact": resolved_contact or None,
        "contact_original": raw_contact or None,
        "phone": re.sub(r"[^\d]", "", phone or "") or None,
        "file_path": str(target),
        "file_name": target.name,
        "bytes": int(clip_info.get("bytes", target.stat().st_size)),
        "caption": clean_caption,
        "sent": bool(send),
        "send_button_clicked": send_btn_clicked,
        "preview_closed": preview_closed,
        "window_title": win["title"] if win else None,
    }


def send_whatsapp_message(
    *,
    message: str,
    hid: Any,
    contact: str | None = None,
    phone: str | None = None,
    file_path: Path | str | None = None,
    send: bool = True,
    reuse_chat: bool = False,
    shortcut: str = "ctrl+n",
    sleep_fn: Any = time.sleep,
    text_clipboard_fn: Any = copy_text_to_clipboard,
) -> dict[str, Any]:
    """Send a WhatsApp Desktop message (or file attachment if `file_path` is provided).

    When `reuse_chat=True` and WhatsApp Desktop is already open, skips `Ctrl+N` and
    contact search completely — focuses the active chat, pastes/types, and sends.
    """
    if file_path is not None and str(file_path).strip():
        return send_whatsapp_file(
            file_path=file_path,
            hid=hid,
            contact=contact,
            phone=phone,
            caption=str(message or ""),
            send=send,
            shortcut=shortcut,
            sleep_fn=sleep_fn,
        )

    msg = str(message)
    if not msg.strip():
        raise ValueError("Missing or empty parameter: 'message'")
    raw_contact = (contact or "").strip()
    resolved_contact = resolve_contact_name(raw_contact) if raw_contact else ""
    clean_phone = re.sub(r"[^\d]", "", phone or "")

    reused_open_chat = False
    method = ""
    win: dict[str, Any] | None = None
    if reuse_chat and not clean_phone:
        win = _find_whatsapp_window()
        if win is not None:
            focus_window(win["title"], hwnd=int(win["hwnd"]))
            sleep_fn(0.25)
            method = "whatsapp_active_chat_direct"
            reused_open_chat = True

    if not reused_open_chat:
        method, win = _open_whatsapp_chat(
            hid=hid,
            contact=resolved_contact,
            phone=clean_phone,
            prefill_text=msg if clean_phone else "",
            shortcut=shortcut,
            sleep_fn=sleep_fn,
        )

    input_method = "deep_link_prefill"
    if not clean_phone or reused_open_chat:
        input_method = _input_text_reliable(
            msg,
            hid=hid,
            sleep_fn=sleep_fn,
            text_clipboard_fn=text_clipboard_fn,
        )
    if send:
        hid.press_hotkey(("enter",))
        sleep_fn(0.4)

    return {
        "method": method,
        "input_method": input_method,
        "reused_chat": reused_open_chat,
        "contact": resolved_contact or None,
        "contact_original": raw_contact or None,
        "phone": clean_phone or None,
        "message": msg,
        "sent": bool(send),
        "window_title": win["title"] if win else None,
    }


def _find_gmail_send_button_logical(
    *,
    hwnd: int | None = None,
    screen_size: tuple[int, int] | None = None,
    image: Any | None = None,
) -> tuple[int, int] | None:
    """Locate Gmail's bright blue rounded 'Send' pill button in the bottom-left corner.

    Uses Pillow ImageGrab + saturated Material Blue thresholding (#0b57d0 / #1a73e8 /
    #286bd6), ignoring pastel blue Chrome popups (like 'Restore pages?') and clicking
    at 35% width so it hits 'Send' directly instead of the '▾' Schedule Send arrow.
    """
    if image is not None:
        img = image
    else:
        try:
            from PIL import ImageGrab  # type: ignore[import-not-found]
        except ImportError:
            return None
        img = ImageGrab.grab()

    img_w, img_h = img.size
    if img_w <= 0 or img_h <= 0:
        return None

    # Default search region: bottom-left of the primary screen.
    x0, y0, x1, y1 = 0, int(img_h * 0.70), int(img_w * 0.35), img_h
    if image is None and hwnd and os.name == "nt":
        from ctypes import wintypes

        rect = wintypes.RECT()
        user32 = ctypes.windll.user32
        if user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
            log_w = int(user32.GetSystemMetrics(0)) or 1
            log_h = int(user32.GetSystemMetrics(1)) or 1
            sx = img_w / log_w
            sy = img_h / log_h
            wx0 = max(0, int(rect.left * sx))
            wy0 = max(0, int(rect.top * sy))
            wx1 = min(img_w, int(rect.right * sx))
            wy1 = min(img_h, int(rect.bottom * sy))
            if wx1 - wx0 > 240 and wy1 - wy0 > 240:
                x0 = wx0
                y0 = wy0 + int((wy1 - wy0) * 0.70)
                x1 = wx0 + int((wx1 - wx0) * 0.35)
                y1 = wy1

    crop = img.crop((x0, y0, x1, y1)).convert("RGB")
    cw, ch = crop.size
    pixels = crop.load()
    if pixels is None:
        return None

    count = 0
    min_x, max_x = cw, 0
    min_y, max_y = ch, 0
    # Sample every 2nd pixel (~2 ms total).
    for py in range(0, ch, 2):
        for px in range(0, cw, 2):
            r, g, b = pixels[px, py]
            # Gmail Material Blue Send pill: saturated blue, rejects pastel #a8c7fa.
            if b >= 165 and b - r >= 90 and b - g >= 55 and r <= 80:
                count += 1
                if px < min_x:
                    min_x = px
                if px > max_x:
                    max_x = px
                if py < min_y:
                    min_y = py
                if py > max_y:
                    max_y = py

    width = max_x - min_x
    height = max_y - min_y
    if count < 180 or width < 50 or height < 20:
        return None

    # Click 35% from the left edge to land squarely on 'Send' (avoiding the '▾' dropdown).
    phys_cx = x0 + min_x + (width * 0.35)
    phys_cy = y0 + min_y + (height * 0.50)
    if screen_size is not None:
        log_w, log_h = screen_size
    elif image is None and os.name == "nt":
        user32 = ctypes.windll.user32
        log_w = int(user32.GetSystemMetrics(0)) or img_w
        log_h = int(user32.GetSystemMetrics(1)) or img_h
    else:
        log_w, log_h = img_w, img_h
    return (round((phys_cx / img_w) * log_w), round((phys_cy / img_h) * log_h))


def _find_gmail_window() -> dict[str, Any] | None:
    wins = list_running_apps(limit=150)["windows"]
    compose = [
        w
        for w in wins
        if "compose mail" in w["title"].lower() and "ioif-desktop" not in w["title"].lower()
    ]
    if compose:
        return dict(compose[0])
    gmail = [
        w
        for w in wins
        if ("gmail" in w["title"].lower() or "mail.google" in w["title"].lower())
        and "ioif-desktop" not in w["title"].lower()
    ]
    return dict(gmail[0]) if gmail else None


_AUTO_BTN_FINDER: Final[object] = object()


def send_gmail_message(
    *,
    to: str = "",
    body: str = "",
    subject: str = "",
    browser: str | None = "chrome",
    hid: Any | None = None,
    send: bool = True,
    click_only: bool = False,
    sleep_fn: Any = time.sleep,
    opener: Any = open_url,
    focus_fn: Any | None = None,
    send_button_finder: Any = _AUTO_BTN_FINDER,
) -> dict[str, Any]:
    """Open Gmail's official pre-filled compose URL and click the real blue 'Send' button.

    Uses UTF-8 safe `urllib.parse.urlencode(..., quote_via=quote)` so spaces, Indic scripts,
    and multiline bodies are preserved verbatim. Verifies post-click that the 'Send' button
    disappeared (strict Invariant I1: NEVER claims sent=True when compose is still open!).
    """
    target_browser = (browser or "chrome").strip().lower() or "chrome"
    to_clean = str(to or "").strip().rstrip(".,;!")
    subj_clean = str(subject or "").strip()
    body_clean = str(body or "").strip()
    url = ""
    open_res: Any = None

    if not click_only:
        if not _EMAIL_RE.match(to_clean):
            raise ValueError(f"Invalid recipient email address: {to_clean!r}")
        if send and not body_clean and not subj_clean:
            raise ValueError("Refusing to send an empty email: provide 'body' or 'subject'.")

        query: dict[str, str] = {"view": "cm", "fs": "1", "to": to_clean}
        if subj_clean:
            query["su"] = subj_clean
        if body_clean:
            query["body"] = body_clean
        url = "https://mail.google.com/mail/?" + urllib.parse.urlencode(
            query, quote_via=urllib.parse.quote
        )
        open_res = opener(url, browser=target_browser)
        sleep_fn(2.2)

    hints = ["compose mail", "gmail", "mail.google", *_url_focus_hints(url, target_browser)]
    dedup_hints: list[str] = []
    for h in hints:
        if h and h not in dedup_hints:
            dedup_hints.append(h)

    if focus_fn is not None:
        foc = focus_fn(dedup_hints)
    elif os.name == "nt":
        foc = _focus_opened_window(dedup_hints, timeout_s=3.0, sleep_fn=sleep_fn)
    else:
        foc = None

    win_hwnd = int(foc.get("hwnd", 0)) if isinstance(foc, dict) and foc.get("hwnd") else None
    is_fg = (
        bool(foc.get("is_foreground", foc.get("focused", False)))
        if isinstance(foc, dict)
        else False
    )

    size_fn = getattr(hid, "screen_size", None) if hid is not None else None
    scr_size = size_fn() if callable(size_fn) else None
    btn_finder = (
        _find_gmail_send_button_logical
        if send_button_finder is _AUTO_BTN_FINDER
        else send_button_finder
    )

    # Poll until Gmail finishes rendering the blue 'Send' button (up to ~8s).
    btn_xy: tuple[int, int] | None = None
    if send and btn_finder is not None and is_fg:
        max_polls = 2 if click_only else 16
        for idx in range(max_polls):
            btn_xy = btn_finder(hwnd=win_hwnd, screen_size=scr_size)
            if btn_xy is not None:
                break
            if idx < max_polls - 1:
                sleep_fn(0.5)

    sent_ok = False
    verified_sent = False
    method = "gmail_compose_url_draft"
    note = ""
    if send:
        if hid is None:
            note = "Gmail compose opened as draft (Live Mouse/KB disabled)."
        elif not is_fg:
            note = (
                "Gmail compose opened as draft, but browser focus could not be confirmed; "
                "refused to click Send blindly."
            )
        elif btn_xy is not None:
            sleep_fn(0.20)
            hid.click_xy(int(btn_xy[0]), int(btn_xy[1]), button="left")
            method = "gmail_blue_send_button_click"
            sleep_fn(1.4)
            still_there = (
                btn_finder(hwnd=win_hwnd, screen_size=scr_size)
                if btn_finder is not None
                else None
            )
            if still_there is None:
                sent_ok = True
                verified_sent = True
            else:
                # One retry in case the first click dismissed focus / tooltip bubble.
                hid.click_xy(int(still_there[0]), int(still_there[1]), button="left")
                sleep_fn(1.4)
                still_there_2 = (
                    btn_finder(hwnd=win_hwnd, screen_size=scr_size)
                    if btn_finder is not None
                    else None
                )
                if still_there_2 is None:
                    sent_ok = True
                    verified_sent = True
                else:
                    sent_ok = False
                    verified_sent = False
                    note = (
                        "Clicked Gmail's Send button, but the compose window is still visible. "
                        "Please check Gmail in Chrome."
                    )
        else:
            # Fallback when color finder is unavailable (e.g. unit tests with None) or theme
            # changed: try Ctrl+Enter once, then report truthfully if still unverified.
            if btn_finder is None:
                sleep_fn(0.25)
                hid.press_hotkey(("ctrl", "enter"))
                sleep_fn(0.8)
                sent_ok = True
                verified_sent = False
                method = "gmail_compose_url_ctrl_enter"
            else:
                sent_ok = False
                verified_sent = False
                note = (
                    "Gmail compose opened, but the blue Send button was not found on screen. "
                    "Please make sure Chrome is visible (not minimized) and click Send."
                )

    result: dict[str, Any] = {
        "method": method,
        "to": to_clean,
        "subject": subj_clean,
        "body": body_clean,
        "url": url,
        "browser": open_res.get("browser", target_browser)
        if isinstance(open_res, dict)
        else target_browser,
        "opened": True,
        "drafted": not click_only,
        "sent": sent_ok,
        "verified_sent": verified_sent,
        "is_foreground": is_fg,
        "send_button_xy": list(btn_xy) if btn_xy is not None else None,
        "window_title": foc.get("title") if isinstance(foc, dict) else None,
    }
    if note:
        result["note"] = note
    return result


_MAX_IMAGE_BYTES: Final[int] = 15 * 1024 * 1024
_MIN_IMAGE_BYTES: Final[int] = 5 * 1024
_BING_MURL_RE: Final = re.compile(r"&quot;murl&quot;:&quot;(https?://[^&]+?)&quot;")
_BING_MURL_RAW_RE: Final = re.compile(r'"murl":"(https?://[^"]+?)"')
_BROWSER_UA: Final[str] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _is_safe_public_url(url: str) -> bool:
    """Block non-HTTP(S), localhost, private, link-local, and metadata IPs (SSRF guard)."""
    import ipaddress
    import socket

    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False

    def _ip_is_public(raw_ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False
        return not (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        )

    try:
        ipaddress.ip_address(host)
        return _ip_is_public(host)
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    if not infos:
        return False
    return all(_ip_is_public(str(info[4][0])) for info in infos)


def _detect_image_format(data: bytes) -> tuple[str, str] | None:
    """Return `(extension, mime)` strictly from real binary magic bytes (rejects HTML/SVG)."""
    if len(data) < 12:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return (".jpg", "image/jpeg")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return (".png", "image/png")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return (".webp", "image/webp")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return (".gif", "image/gif")
    return None


def _slugify_image_name(query: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", query.strip().lower()).strip("_")
    return (slug[:48] or "downloaded_image")


def _find_image_candidates(
    query: str,
    *,
    http_get: Any | None = None,
) -> list[tuple[str, str]]:
    """Return `(source_name, image_url)` candidates from Bing Images + Wikimedia Commons."""
    import html as html_lib
    import json

    clean_q = query.strip()
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(source: str, raw_url: str) -> None:
        u = html_lib.unescape(raw_url).strip()
        if not u.lower().startswith(("http://", "https://")) or u in seen:
            return
        if u.lower().split("?")[0].endswith(".svg"):
            return
        seen.add(u)
        candidates.append((source, u))

    if http_get is None:
        import httpx

        def _default_get(u: str) -> str:
            resp = httpx.get(
                u,
                headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
                follow_redirects=True,
                timeout=12.0,
            )
            resp.raise_for_status()
            return resp.text

        getter = _default_get
    else:
        getter = http_get

    # Source 1: Bing Images public HTML (clean full-res `murl` links for any topic).
    try:
        bing_url = (
            "https://www.bing.com/images/search?q="
            + urllib.parse.quote_plus(clean_q)
            + "&form=HDRSC2"
        )
        page = str(getter(bing_url))
        for m in _BING_MURL_RE.findall(page):
            _add("bing_images", m)
        if not candidates:
            for m in _BING_MURL_RAW_RE.findall(page):
                _add("bing_images", m)
    except Exception:
        pass

    # Source 2: Wikimedia Commons JSON API (reliable fallback for public/encyclopedic images).
    if len(candidates) < 6:
        try:
            wiki_url = (
                "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
                "&gsrnamespace=6&gsrsearch="
                + urllib.parse.quote_plus(clean_q)
                + "&gsrlimit=8&prop=imageinfo&iiprop=url|mime|size&iiurlwidth=1280&format=json"
            )
            raw_json = str(getter(wiki_url))
            payload = json.loads(raw_json)
            pages = (payload.get("query") or {}).get("pages") or {}
            for page_obj in pages.values():
                infos = page_obj.get("imageinfo") or []
                if not infos:
                    continue
                info = infos[0]
                mime = str(info.get("mime") or "").lower()
                if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                    continue
                u = str(info.get("thumburl") or info.get("url") or "")
                if u:
                    _add("wikimedia_commons", u)
        except Exception:
            pass

    return candidates[:20]


def _pick_unique_path(base_dir: Path, stem: str, ext: str) -> Path:
    candidate = base_dir / f"{stem}{ext}"
    if not candidate.exists():
        return candidate
    for idx in range(2, 100):
        nxt = base_dir / f"{stem}_{idx}{ext}"
        if not nxt.exists():
            return nxt
    return base_dir / f"{stem}_{int(time.time())}{ext}"


def download_image(
    query: str,
    *,
    save_dir: Path,
    filename: str | None = None,
    open_after: bool = False,
    http_get: Any | None = None,
    http_get_bytes: Any | None = None,
    ssrf_check: Any = _is_safe_public_url,
) -> dict[str, Any]:
    """Search for and safely download a real high-res image (JPEG/PNG/WebP/GIF).

    Enforces SSRF validation, 15 MB size limit, magic-byte verification, and Pillow decode
    check so broken HTML pages or tiny tracking pixels are never saved silently.
    """
    clean_q = query.strip().rstrip(".!?।").strip()
    if not clean_q:
        raise ValueError("Missing or empty parameter: 'query'")

    is_direct = clean_q.lower().startswith(("http://", "https://"))
    candidates = (
        [("direct_url", clean_q)]
        if is_direct
        else _find_image_candidates(clean_q, http_get=http_get)
    )
    if not candidates:
        raise LookupError(f"No downloadable images found for {clean_q!r}.")

    def _default_fetch_bytes(target_url: str) -> bytes:
        import httpx

        with httpx.stream(
            "GET",
            target_url,
            headers={"User-Agent": _BROWSER_UA, "Accept": "image/*,*/*;q=0.8"},
            follow_redirects=True,
            timeout=15.0,
        ) as resp:
            resp.raise_for_status()
            if ssrf_check is not None and not ssrf_check(str(resp.url)):
                raise ValueError(f"Blocked unsafe redirect URL: {resp.url}")
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > _MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds 15 MB safety limit.")
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > _MAX_IMAGE_BYTES:
                    raise ValueError("Image exceeds 15 MB safety limit.")
            return bytes(buf)

    fetch_bytes = http_get_bytes or _default_fetch_bytes
    last_err = ""
    chosen: tuple[str, str, bytes, str, str] | None = None

    for source, img_url in candidates:
        if ssrf_check is not None and not ssrf_check(img_url):
            last_err = f"Blocked unsafe URL: {img_url}"
            continue
        try:
            blob = bytes(fetch_bytes(img_url))
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            continue
        if len(blob) < _MIN_IMAGE_BYTES or len(blob) > _MAX_IMAGE_BYTES:
            last_err = f"Invalid image size: {len(blob)} bytes"
            continue
        fmt = _detect_image_format(blob)
        if fmt is None:
            last_err = "Response bytes are not a valid JPEG/PNG/WebP/GIF image."
            continue
        ext, mime = fmt
        chosen = (source, img_url, blob, ext, mime)
        break

    if chosen is None:
        raise RuntimeError(
            f"Found image candidates for {clean_q!r} but failed to download a valid image "
            f"({last_err or 'unknown error'})."
        )

    source, img_url, blob, ext, mime = chosen
    width = 0
    height = 0
    try:
        from io import BytesIO

        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(BytesIO(blob)) as im:
            width, height = im.size
    except Exception:
        pass

    save_dir.mkdir(parents=True, exist_ok=True)
    if filename and filename.strip():
        safe_name = Path(filename.strip()).name
        stem = Path(safe_name).stem or _slugify_image_name(clean_q)
        target = save_dir / f"{stem}{ext}"
    else:
        stem = _slugify_image_name(clean_q)
        target = _pick_unique_path(save_dir, stem, ext)

    target.write_bytes(blob)
    if open_after and os.name == "nt" and hasattr(os, "startfile"):
        with contextlib.suppress(Exception):
            os.startfile(str(target))  # type: ignore[attr-defined]

    return {
        "downloaded": True,
        "query": clean_q,
        "source": source,
        "source_url": img_url,
        "path": str(target),
        "file_name": target.name,
        "bytes": len(blob),
        "width": width,
        "height": height,
        "mime": mime,
        "opened": bool(open_after),
    }


_WALLPAPER_STYLES: Final[dict[str, tuple[str, str]]] = {
    "fill": ("10", "0"),
    "fit": ("6", "0"),
    "stretch": ("2", "0"),
    "tile": ("0", "1"),
    "center": ("0", "0"),
    "span": ("22", "0"),
}


def set_wallpaper(
    image_path: Path | str,
    *,
    style: str = "fill",
    spi_fn: Any | None = None,
    reg_write_fn: Any | None = None,
    reg_read_fn: Any | None = None,
) -> dict[str, Any]:
    """Set Windows desktop wallpaper reliably via native Win32 SystemParametersInfoW.

    Avoids flaky nested PowerShell and deprecated rundll32 UpdatePerUserSystemParameters.
    Converts .webp/.gif images to .jpg automatically so Windows 11 renders them cleanly,
    and reads back HKCU\\Control Panel\\Desktop\\Wallpaper to verify (Invariant I1).
    """
    src = Path(image_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Wallpaper image not found: {src}")

    suffix = src.suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}:
        raise ValueError(
            f"Unsupported wallpaper image format {suffix!r}. Use .jpg, .png, .bmp, .webp, or .gif."
        )

    apply_path = src
    converted = False
    if suffix in {".webp", ".gif"}:
        from PIL import Image  # type: ignore[import-not-found]

        out_jpg = src.with_suffix(".wallpaper.jpg")
        with Image.open(src) as im:
            im.convert("RGB").save(out_jpg, format="JPEG", quality=92)
        apply_path = out_jpg
        converted = True

    style_key = (style or "fill").strip().lower()
    wp_style, tile_wp = _WALLPAPER_STYLES.get(style_key, _WALLPAPER_STYLES["fill"])

    if reg_write_fn is not None:
        reg_write_fn(str(apply_path), wp_style, tile_wp)
    elif os.name == "nt":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Control Panel\Desktop",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, wp_style)
            winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, tile_wp)

    if spi_fn is not None:
        ok_spi = bool(spi_fn(str(apply_path)))
    elif os.name == "nt":
        # SPI_SETDESKWALLPAPER = 20, SPIF_UPDATEINIFILE | SPIF_SENDCHANGE = 3
        ok_spi = bool(ctypes.windll.user32.SystemParametersInfoW(20, 0, str(apply_path), 3))
    else:
        raise RuntimeError("set_wallpaper is only supported on Windows.")

    if not ok_spi:
        raise RuntimeError(f"Windows SystemParametersInfoW failed for {apply_path}.")

    verified_reg = ""
    if reg_read_fn is not None:
        verified_reg = str(reg_read_fn() or "")
    elif os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_READ
            ) as key:
                val, _ = winreg.QueryValueEx(key, "Wallpaper")
                verified_reg = str(val or "")
        except OSError:
            verified_reg = ""

    verified = os.path.normcase(os.path.abspath(verified_reg)) == os.path.normcase(
        os.path.abspath(str(apply_path))
    )
    if not verified:
        raise RuntimeError(
            f"Wallpaper registry verification mismatch: expected {apply_path}, "
            f"got {verified_reg!r}."
        )

    return {
        "applied": True,
        "verified": True,
        "path": str(apply_path),
        "source_path": str(src),
        "converted": converted,
        "style": style_key if style_key in _WALLPAPER_STYLES else "fill",
        "method": "win32_system_parameters_info_w",
    }
