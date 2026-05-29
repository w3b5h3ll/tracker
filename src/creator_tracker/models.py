from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class TrackedItem:
    source_id: str
    source_name: str
    title: str
    url: str
    content: str = ""
    author: str | None = None
    published_at: datetime | None = None
    tags: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def published_iso(self) -> str | None:
        if self.published_at is None:
            return None
        value = self.published_at
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()

