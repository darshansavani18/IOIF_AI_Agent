"""Lightweight zero-dependency .env loader/writer for one-time API key persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

DEFAULT_ENV_PATH: Final[Path] = Path(__file__).resolve().parents[2] / ".env"

PROVIDER_ENV_VARS: Final[dict[str, str]] = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


def load_dotenv_file(env_path: Path = DEFAULT_ENV_PATH, *, override: bool = False) -> int:
    """Load KEY=VALUE pairs from `.env` into `os.environ` without external packages."""
    if not env_path.is_file():
        return 0
    loaded = 0
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if not key:
            continue
        if override or key not in os.environ or not os.environ[key].strip():
            os.environ[key] = val
            loaded += 1
    return loaded


def save_provider_key(
    provider: str,
    api_key: str,
    *,
    env_path: Path = DEFAULT_ENV_PATH,
) -> str:
    """Persist one provider API key in gitignored `.env` and activate it in `os.environ`."""
    kind = provider.strip().lower()
    env_var = PROVIDER_ENV_VARS.get(kind)
    if env_var is None:
        raise ValueError(f"Provider {provider!r} does not use a saved API key.")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError("API key cannot contain newlines.")

    lines: list[str] = []
    replaced = False
    if env_path.is_file():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            if raw.strip().startswith(f"{env_var}="):
                lines.append(f"{env_var}={cleaned}")
                replaced = True
            else:
                lines.append(raw)
    if not replaced:
        lines.append(f"{env_var}={cleaned}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[env_var] = cleaned
    return env_var


def provider_key_status() -> dict[str, bool]:
    """Return boolean readiness flags ONLY (never exposes raw API keys)."""
    return {
        "gemini": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "groq": bool(os.environ.get("GROQ_API_KEY", "").strip()),
        "openrouter": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
        "ollama": True,
    }
