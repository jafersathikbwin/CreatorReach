"""Application settings loaded from environment variables and the project .env file.

Real environment variables win over .env values (handy for Docker / hosting).
All paths are resolved relative to the project root, never the launch directory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"

_ENV_KEYS = {
    "YOUTUBE_API_KEY",
    "GROQ_API_KEYS",
    "DATABASE_PATH",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_EMAIL",
    "SMTP_PASSWORD",
    "SENDER_NAME",
    "REPLY_TO",
    "BRAND_NAME",
    "BRAND_DESCRIPTION",
    "POSTAL_ADDRESS",
    "DAILY_SEND_LIMIT",
    "SEND_DELAY_SECONDS",
    "APP_PASSWORD",
}


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        inner = value[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1]
    if " #" in value:  # unquoted value: drop trailing inline comment
        value = value.split(" #", 1)[0]
    return value.strip()


def parse_env_file(path: Path) -> Dict[str, str]:
    """Parse KEY=VALUE lines (supports quotes, comments, blank lines)."""
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, raw = stripped.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        data[key] = _unquote(raw)
    return data


def _to_int(value: object, default: int, minimum: Optional[int] = None) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        number = max(number, minimum)
    return number


@dataclass(frozen=True)
class Settings:
    youtube_api_key: str = ""
    groq_api_keys: str = ""
    database_path: str = "creatorreach.db"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_email: str = ""
    smtp_password: str = ""
    sender_name: str = ""
    reply_to: str = ""
    brand_name: str = "IncuBrix"
    brand_description: str = (
        "a growth platform that helps creators and brands turn audience attention "
        "into qualified business conversations"
    )
    postal_address: str = ""
    daily_send_limit: int = 50
    send_delay_seconds: int = 15
    app_password: str = ""

    def groq_keys(self) -> List[str]:
        """Cleaned list of Groq API keys used for failover."""
        return [k.strip().strip("\"'") for k in self.groq_api_keys.split(",") if k.strip()]

    def resolve_db_path(self) -> Path:
        path = Path(self.database_path)
        return path if path.is_absolute() else ROOT / path


def _load() -> Settings:
    merged: Dict[str, str] = parse_env_file(ENV_PATH)
    merged.update({k: v for k, v in os.environ.items() if k in _ENV_KEYS})
    defaults = Settings()

    def g(key: str, default: str = "") -> str:
        return str(merged.get(key) or default).strip()

    return Settings(
        youtube_api_key=g("YOUTUBE_API_KEY"),
        groq_api_keys=g("GROQ_API_KEYS"),
        database_path=g("DATABASE_PATH", defaults.database_path),
        smtp_host=g("SMTP_HOST"),
        smtp_port=_to_int(g("SMTP_PORT"), 587, 1),
        smtp_email=g("SMTP_EMAIL"),
        smtp_password=g("SMTP_PASSWORD"),
        sender_name=g("SENDER_NAME"),
        reply_to=g("REPLY_TO"),
        brand_name=g("BRAND_NAME", defaults.brand_name),
        brand_description=g("BRAND_DESCRIPTION", defaults.brand_description),
        postal_address=g("POSTAL_ADDRESS"),
        daily_send_limit=_to_int(g("DAILY_SEND_LIMIT"), defaults.daily_send_limit, 0),
        send_delay_seconds=_to_int(g("SEND_DELAY_SECONDS"), defaults.send_delay_seconds, 0),
        app_password=g("APP_PASSWORD"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return _load()


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


def _quote_env(value: str) -> str:
    cleaned = (value or "").replace("\r", "").replace("\n", " ").strip()
    cleaned = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{cleaned}"'


def save_env_values(values: Dict[str, str], env_path: Optional[Path] = None) -> Path:
    """Write/update keys in the .env file, keeping comments and unrelated keys."""
    path = env_path or ENV_PATH
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(values)
    out: List[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].replace("export ", "").strip()
            if key in remaining:
                out.append(f"{key}={_quote_env(str(remaining.pop(key)))}")
                continue
        out.append(line)
    for key, val in remaining.items():
        out.append(f"{key}={_quote_env(str(val))}")
    path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)  # keep secrets private on POSIX systems
    except OSError:
        pass
    for key in values:  # saved values must win over a stale process environment
        os.environ.pop(key, None)
    reload_settings()
    return path
