"""Secret loader/writer supporting Windows DPAPI encrypted vault with .env fallback."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from safety.dpapi_vault import DEFAULT_DPAPI_VAULT_PATH, DpapiSecretVault, is_dpapi_available

DEFAULT_ENV_PATH: Final[Path] = Path(__file__).resolve().parents[2] / ".env"

PROVIDER_ENV_VARS: Final[dict[str, str]] = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


def load_dotenv_file(
    env_path: Path = DEFAULT_ENV_PATH,
    *,
    override: bool = False,
    vault_path: Path | None = None,
) -> int:
    """Load KEY=VALUE pairs from `.env` and overlay Windows DPAPI encrypted vault secrets."""
    loaded = 0
    if env_path.is_file():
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

    effective_vault = (
        vault_path
        if vault_path is not None
        else (DEFAULT_DPAPI_VAULT_PATH if env_path == DEFAULT_ENV_PATH else None)
    )
    if effective_vault is not None and is_dpapi_available() and effective_vault.is_file():
        loaded += DpapiSecretVault(effective_vault).load_into_env(override=override)
    return loaded


def _remove_env_key_line(env_path: Path, env_var: str) -> None:
    if not env_path.is_file():
        return
    kept = [
        raw
        for raw in env_path.read_text(encoding="utf-8").splitlines()
        if not raw.strip().startswith(f"{env_var}=")
    ]
    env_path.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")


def save_provider_key(
    provider: str,
    api_key: str,
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    vault_path: Path | None = None,
    use_dpapi: bool | None = None,
) -> str:
    """Persist a provider key in Windows DPAPI vault (preferred) or gitignored `.env` fallback."""
    kind = provider.strip().lower()
    env_var = PROVIDER_ENV_VARS.get(kind)
    if env_var is None:
        raise ValueError(f"Provider {provider!r} does not use a saved API key.")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError("API key cannot contain newlines.")

    enable_dpapi = (
        use_dpapi
        if use_dpapi is not None
        else (is_dpapi_available() and (vault_path is not None or env_path == DEFAULT_ENV_PATH))
    )
    if enable_dpapi and is_dpapi_available():
        vault = DpapiSecretVault(vault_path or DEFAULT_DPAPI_VAULT_PATH)
        vault.set_secret(env_var, cleaned)
        _remove_env_key_line(env_path, env_var)
        os.environ[env_var] = cleaned
        return env_var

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


def migrate_dotenv_to_dpapi(
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    vault_path: Path = DEFAULT_DPAPI_VAULT_PATH,
    scrub_plaintext: bool = True,
) -> list[str]:
    """Migrate plaintext provider keys from `.env` into user-bound Windows DPAPI vault."""
    if not is_dpapi_available():
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    if not env_path.is_file():
        return []
    vault = DpapiSecretVault(vault_path)
    migrated: list[str] = []
    kept: list[str] = []
    known = set(PROVIDER_ENV_VARS.values())
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            kept.append(raw)
            continue
        k, v = stripped.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k in known and v:
            vault.set_secret(k, v)
            os.environ[k] = v
            migrated.append(k)
            if not scrub_plaintext:
                kept.append(raw)
        else:
            kept.append(raw)
    if scrub_plaintext and migrated:
        env_path.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
    return migrated


def provider_key_status() -> dict[str, bool]:
    """Return boolean readiness flags ONLY (never exposes raw API keys)."""
    return {
        "gemini": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "groq": bool(os.environ.get("GROQ_API_KEY", "").strip()),
        "openrouter": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
        "ollama": True,
    }
