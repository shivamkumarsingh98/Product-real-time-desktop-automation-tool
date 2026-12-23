"""Secure local configuration vault (random per-install token + Windows Credential Manager support)."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

CONFIG_DIR = Path.home() / ".deskpilot"
CONFIG_FILE = CONFIG_DIR / "config.json"
TOKEN_ENV_KEY = "DESKPILOT_OWNER_TOKEN"
API_KEY_SERVICE = "DeskPilot"


def get_or_create_owner_token(config_path: Path | None = None) -> str:
    """Return a persistent per-install cryptographic owner token (never a static hardcoded string)."""
    path = config_path or CONFIG_FILE
    data = load_config(path)
    tok = str(data.get("owner_token", "")).strip()
    if len(tok) >= 32:
        return tok
    new_tok = secrets.token_urlsafe(32)
    data["owner_token"] = new_tok
    save_config(data, path)
    return new_tok


def load_config(config_path: Path | None = None) -> dict[str, object]:
    path = config_path or CONFIG_FILE
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(data: dict[str, object], config_path: Path | None = None) -> None:
    path = config_path or CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def store_api_key(provider_name: str, api_key: str) -> tuple[bool, str]:
    """Store API key in OS Credential Manager via keyring (never writes plaintext keys to config)."""
    clean_key = api_key.strip()
    if not clean_key:
        return False, "empty_api_key"
    try:
        import keyring  # type: ignore[import-not-found]

        keyring.set_password(API_KEY_SERVICE, provider_name.strip().lower(), clean_key)
        return True, "stored_in_credential_manager"
    except ImportError:
        return False, "keyring_not_installed"
    except Exception as exc:
        return False, f"credential_manager_error:{type(exc).__name__}"


def retrieve_api_key(provider_name: str) -> str:
    """Read API key from OS Credential Manager, falling back to DESKPILOT_API_KEY env var."""
    try:
        import keyring  # type: ignore[import-not-found]

        found = keyring.get_password(API_KEY_SERVICE, provider_name.strip().lower())
        if found:
            return str(found)
    except Exception:
        pass
    return os.environ.get("DESKPILOT_API_KEY", "").strip()
