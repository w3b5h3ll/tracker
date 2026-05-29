from __future__ import annotations

import httpx

from .config import NotificationsConfig


def send_notification(message: str, config: NotificationsConfig) -> None:
    if config.console.enabled:
        print(message)
        print("-" * 80)

    if config.telegram.enabled:
        _send_telegram(message, config.telegram.bot_token, config.telegram.chat_id)


def _send_telegram(message: str, bot_token: str | None, chat_id: str | None) -> None:
    if not bot_token or not chat_id:
        raise ValueError("Telegram notification is enabled but bot_token/chat_id is missing")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    response = httpx.post(
        url,
        json={
            "chat_id": chat_id,
            "text": message[:3900],
            "disable_web_page_preview": False,
        },
        timeout=20,
    )
    response.raise_for_status()

