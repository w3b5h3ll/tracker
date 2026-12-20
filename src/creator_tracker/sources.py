from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

import feedparser
import httpx

from .config import SourceConfig
from .models import TrackedItem


def fetch_source(source: SourceConfig) -> list[TrackedItem]:
    if source.type == "rss":
        return fetch_rss(source)
    if source.type == "apify_actor":
        return fetch_apify_actor(source)
    if source.type in {"twitterapi_user", "blipbird_user"}:
        return fetch_twitterapi_user(source)
    if source.type in {"twitterapi_search", "blipbird_search"}:
        return fetch_twitterapi_search(source)
    raise ValueError(f"Unsupported source type: {source.type}")


def fetch_rss(source: SourceConfig) -> list[TrackedItem]:
    if not source.url:
        raise ValueError(f"RSS source {source.id} is missing url")

    feed = feedparser.parse(source.url)
    items: list[TrackedItem] = []
    for entry in feed.entries[: source.max_items]:
        url = entry.get("link") or entry.get("id")
        if not url:
            continue

        title = entry.get("title") or "(untitled)"
        feed_content = _entry_content(entry)
        article_content = fetch_article_text(url, source.article_timeout_seconds) if source.fetch_full_content else ""
        content = article_content or feed_content
        published_at = _parse_rss_date(entry.get("published") or entry.get("updated"))

        items.append(
            TrackedItem(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=url,
                content=content,
                author=entry.get("author"),
                published_at=published_at,
                tags=source.tags,
                raw=dict(entry),
            )
        )

    return items


def fetch_apify_actor(source: SourceConfig) -> list[TrackedItem]:
    if not source.actor_id:
        raise ValueError(f"Apify source {source.id} is missing actor_id")
    token = os.getenv("APIFY_TOKEN")
    if not token:
        raise ValueError(f"Apify source {source.id} requires APIFY_TOKEN")

    from apify_client import ApifyClient

    client = ApifyClient(token)
    run = client.actor(source.actor_id).call(run_input=source.input)
    dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        return []

    dataset_items = client.dataset(dataset_id).list_items(limit=source.max_items).items
    return [_apify_item_to_tracked_item(source, item) for item in dataset_items]


def fetch_twitterapi_user(source: SourceConfig) -> list[TrackedItem]:
    if not source.username and not source.user_id:
        raise ValueError(f"X source {source.id} requires username or user_id")

    params: dict[str, Any] = {
        "includeReplies": str(source.include_replies).lower(),
    }
    if source.user_id:
        params["userId"] = source.user_id
    else:
        params["userName"] = source.username

    data = _twitterapi_get(source, "/twitter/user/last_tweets", params)
    tweets_data = data.get("tweets") or _nested_value(data, "data", "tweets") or []
    tweets = [
        _twitterapi_tweet_to_tracked_item(source, tweet)
        for tweet in tweets_data[: source.max_items]
    ]
    if source.summary_mode == "batch":
        return [build_batch_item(source, tweets)] if tweets else []
    return tweets


def fetch_twitterapi_search(source: SourceConfig) -> list[TrackedItem]:
    if not source.query:
        raise ValueError(f"X search source {source.id} requires query")

    data = _twitterapi_get(
        source,
        "/twitter/tweet/advanced_search",
        {"query": source.query, "queryType": source.query_type},
    )
    tweets_data = data.get("tweets") or _nested_value(data, "data", "tweets") or []
    return [
        _twitterapi_tweet_to_tracked_item(source, tweet)
        for tweet in tweets_data[: source.max_items]
    ]


def _twitterapi_get(source: SourceConfig, path: str, params: dict[str, Any]) -> dict[str, Any]:
    blipbird = source.type in {"blipbird_user", "blipbird_search"}
    host = "api.blipbird.com" if blipbird else "api.twitterapi.io"
    key_env = "BLIPBIRD_API_KEY" if blipbird else source.api_key_env
    if not blipbird and key_env == "BLIPBIRD_API_KEY":
        raise ValueError("Use a blipbird_user or blipbird_search source for BLIPBIRD_API_KEY")
    api_key = os.getenv(key_env, "").strip()
    if not api_key:
        raise ValueError(f"X source {source.id} requires {key_env}")

    response = httpx.get(
        f"https://{host}{path}",
        follow_redirects=False,
        headers={"x-api-key": api_key},
        params=params,
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") == "error":
        raise ValueError(data.get("message") or f"X source {source.id} failed")
    return data


def _twitterapi_tweet_to_tracked_item(source: SourceConfig, tweet: dict[str, Any]) -> TrackedItem:
    author = _nested_value(tweet, "author", "userName") or source.username
    title = tweet.get("text") or "(tweet)"
    url = tweet.get("url") or f"https://x.com/{author}/status/{tweet.get('id')}"

    return TrackedItem(
        source_id=source.id,
        source_name=source.name,
        title=str(title)[:140],
        url=str(url),
        content=str(tweet.get("text") or ""),
        author=str(author) if author else None,
        published_at=_parse_any_date(tweet.get("createdAt")),
        tags=source.tags,
        raw=tweet,
    )


def build_batch_item(source: SourceConfig, items: list[TrackedItem]) -> TrackedItem:
    newest = max((item.published_at for item in items if item.published_at), default=None)
    oldest = min((item.published_at for item in items if item.published_at), default=None)
    digest_key = newest.date().isoformat() if newest else "latest"
    author = items[0].author if items else source.username
    username = source.username or author or source.id
    title = f"{source.name} 最近 {len(items)} 条 X 动态"
    url = f"https://x.com/{username}" if username else f"batch:{source.id}:{digest_key}"
    content = "\n\n".join(
        format_batch_tweet(index, item)
        for index, item in enumerate(
            sorted(items, key=lambda item: item.published_at or datetime.min, reverse=True),
            start=1,
        )
    )

    return TrackedItem(
        source_id=source.id,
        source_name=source.name,
        title=title,
        url=url,
        content=content,
        author=author,
        published_at=newest,
        tags=source.tags + ["digest"],
        raw={
            "mode": "twitterapi_user_batch",
            "count": len(items),
            "oldest": oldest.isoformat() if oldest else None,
            "newest": newest.isoformat() if newest else None,
            "tweets": [item.raw for item in items],
        },
    )


def format_batch_tweet(index: int, item: TrackedItem) -> str:
    published = item.published_iso() or ""
    return f"{index}. {published}\n{item.content}\n{item.url}"


def _apify_item_to_tracked_item(source: SourceConfig, item: dict[str, Any]) -> TrackedItem:
    url = (
        item.get("url")
        or item.get("tweetUrl")
        or item.get("postUrl")
        or item.get("link")
        or item.get("twitterUrl")
        or item.get("shortCode")
        or item.get("id")
        or f"apify:{source.id}:{hash(str(item))}"
    )
    title = (
        item.get("title")
        or item.get("fullText")
        or item.get("tweetText")
        or item.get("caption")
        or item.get("text")
        or item.get("description")
        or "(untitled)"
    )
    content = (
        item.get("fullText")
        or item.get("tweetText")
        or item.get("text")
        or item.get("caption")
        or item.get("description")
        or ""
    )
    author = (
        item.get("ownerUsername")
        or item.get("author")
        or item.get("username")
        or item.get("userName")
        or _nested_value(item, "user", "username")
        or _nested_value(item, "author", "userName")
    )
    published_at = _parse_any_date(
        item.get("timestamp")
        or item.get("publishedAt")
        or item.get("createdAt")
        or item.get("created_at")
        or item.get("date")
    )

    return TrackedItem(
        source_id=source.id,
        source_name=source.name,
        title=str(title),
        url=str(url),
        content=str(content),
        author=str(author) if author else None,
        published_at=published_at,
        tags=source.tags,
        raw=item,
    )


def _nested_value(item: dict[str, Any], *keys: str) -> Any:
    value: Any = item
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _entry_content(entry: Any) -> str:
    if entry.get("summary"):
        return str(entry.get("summary"))
    if entry.get("description"):
        return str(entry.get("description"))
    contents = entry.get("content") or []
    if contents:
        return str(contents[0].get("value", ""))
    return ""


def fetch_article_text(url: str, timeout_seconds: float) -> str:
    try:
        response = httpx.get(
            url,
            follow_redirects=True,
            timeout=timeout_seconds,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0 Safari/537.36 CreatorTracker/0.1"
                )
            },
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return ""

    parser = ReadableTextParser()
    try:
        parser.feed(response.text)
    except Exception:
        return ""
    return normalize_text(parser.text())


class ReadableTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg", "nav", "footer", "header"}:
            self.skip_depth += 1
        if tag in {"p", "br", "li", "h1", "h2", "h3", "blockquote", "pre"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg", "nav", "footer", "header"}:
            self.skip_depth = max(0, self.skip_depth - 1)
        if tag in {"p", "li", "h1", "h2", "h3", "blockquote", "pre", "article", "section"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def text(self) -> str:
        return " ".join(self.parts)


def normalize_text(value: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def _parse_rss_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return _parse_any_date(value)


def _parse_any_date(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None
