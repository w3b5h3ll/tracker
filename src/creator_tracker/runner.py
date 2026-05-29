from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

from .config import AppConfig, load_config
from .models import TrackedItem
from .notify import send_notification
from .sources import fetch_source
from .storage import Storage
from .summarizer import format_item, generate_ai_summary


def run_tracker_once(config_path: str | Path = "config.yaml") -> dict[str, int]:
    load_dotenv()
    config = load_config(Path(config_path))
    return run_tracker_with_config(config)


def run_tracker_with_config(config: AppConfig) -> dict[str, int]:
    enabled_sources = [source for source in config.sources if source.enabled]
    total_seen = 0
    total_new = 0
    total_errors = 0

    storage = Storage(config.database.path)
    try:
        for source in enabled_sources:
            try:
                items = fetch_source(source)
            except Exception:
                total_errors += 1
                continue

            total_seen += len(items)
            new_items = persist_new_items(storage, items)
            total_new += len(new_items)
            keep_items = 1 if source.summary_mode == "batch" else source.max_items
            storage.prune_source_items(source.id, keep_items)

            for item in items:
                if item not in new_items:
                    storage.update_content(item)
                existing_summary, existing_version = storage.summary_for_item(item)
                if (
                    item not in new_items
                    and existing_summary
                    and existing_version == config.summary.version
                ):
                    continue
                summary = generate_ai_summary(item, config.summary)
                if summary:
                    storage.update_summary(item, summary, config.summary.version)
                message = f"{format_item(item)}\n\n{summary}" if summary else format_item(item)
                if item in new_items:
                    send_notification(message, config.notifications)
    finally:
        storage.close()

    return {
        "sources": len(enabled_sources),
        "seen": total_seen,
        "new": total_new,
        "errors": total_errors,
    }


def persist_new_items(storage: Storage, items: list[TrackedItem]) -> list[TrackedItem]:
    return [item for item in items if storage.insert_new(item)]
