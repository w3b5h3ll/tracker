from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


ENV_PATTERN = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")


class DatabaseConfig(BaseModel):
    path: Path = Path("data/tracker.sqlite3")


class SummaryConfig(BaseModel):
    enabled: bool = False
    provider: Literal["deepseek", "openai_compatible"] = "deepseek"
    model: str = "deepseek-v4-flash"
    base_url: str | None = None
    api_key_env: str = "OPENAI_API_KEY"
    max_input_chars: int = 6000
    max_output_tokens: int = 700
    version: str = "v3"


class ConsoleNotificationConfig(BaseModel):
    enabled: bool = True


class TelegramNotificationConfig(BaseModel):
    enabled: bool = False
    bot_token: str | None = None
    chat_id: str | None = None


class NotificationsConfig(BaseModel):
    console: ConsoleNotificationConfig = Field(default_factory=ConsoleNotificationConfig)
    telegram: TelegramNotificationConfig = Field(default_factory=TelegramNotificationConfig)


class WebConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    polling_interval_seconds: int = 1800


class SourceConfig(BaseModel):
    id: str
    name: str
    type: Literal["rss", "apify_actor", "twitterapi_user", "twitterapi_search", "blipbird_user", "blipbird_search"]
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    url: str | None = None
    actor_id: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    max_items: int = 8
    fetch_full_content: bool = True
    article_timeout_seconds: float = 12.0
    username: str | None = None
    user_id: str | None = None
    query: str | None = None
    query_type: Literal["Latest", "Top"] = "Latest"
    include_replies: bool = False
    api_key_env: str = "TWITTERAPI_IO_KEY"
    summary_mode: Literal["item", "batch"] = "item"


class AppConfig(BaseModel):
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    summary: SummaryConfig = Field(default_factory=SummaryConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    web: WebConfig = Field(default_factory=WebConfig)
    sources: list[SourceConfig] = Field(default_factory=list)


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            key, default = match.group(1), match.group(2)
            return os.getenv(key, default or "")

        return ENV_PATTERN.sub(replace, value)

    if isinstance(value, list):
        return [_expand_env(item) for item in value]

    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}

    return value


def load_config(path: Path) -> AppConfig:
    with path.open("r", encoding="utf-8") as file:
        raw = yaml.safe_load(file) or {}
    return AppConfig.model_validate(_expand_env(raw))
