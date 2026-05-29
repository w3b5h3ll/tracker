from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv
from prefect import flow, get_run_logger, task

from .config import AppConfig, SourceConfig, load_config
from .models import TrackedItem
from .notify import send_notification
from .runner import persist_new_items
from .sources import fetch_source
from .storage import Storage
from .summarizer import summarize_item


@task(retries=3, retry_delay_seconds=30)
def fetch_source_task(source: SourceConfig) -> list[TrackedItem]:
    return fetch_source(source)


@task
def persist_new_items_task(config: AppConfig, items: list[TrackedItem]) -> list[TrackedItem]:
    storage = Storage(config.database.path)
    try:
        return persist_new_items(storage, items)
    finally:
        storage.close()


@task(retries=2, retry_delay_seconds=20)
def summarize_task(config: AppConfig, item: TrackedItem) -> str:
    return summarize_item(item, config.summary)


@task(retries=2, retry_delay_seconds=20)
def notify_task(config: AppConfig, message: str) -> None:
    send_notification(message, config.notifications)


@flow(name="creator-tracker")
def creator_tracker_flow(config_path: str = "config.yaml") -> dict[str, int]:
    logger = get_run_logger()
    load_dotenv()
    config = load_config(Path(config_path))
    enabled_sources = [source for source in config.sources if source.enabled]

    total_seen = 0
    total_new = 0

    for source in enabled_sources:
        logger.info("Fetching %s (%s)", source.name, source.type)
        items = fetch_source_task(source)
        total_seen += len(items)
        new_items = persist_new_items_task(config, items)
        total_new += len(new_items)
        logger.info("%s: %d fetched, %d new", source.name, len(items), len(new_items))

        for item in new_items:
            message = summarize_task(config, item)
            notify_task(config, message)

    result = {"sources": len(enabled_sources), "seen": total_seen, "new": total_new}
    logger.info("Done: %s", result)
    return result


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run the creator tracker Prefect flow.")
    parser.add_argument("--config", default="config.yaml", help="Path to config YAML file.")
    args = parser.parse_args()
    creator_tracker_flow(args.config)


if __name__ == "__main__":
    main()
