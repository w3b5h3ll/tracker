from __future__ import annotations

import argparse
import asyncio
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
import uvicorn
from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .config import AppConfig, SourceConfig, load_config
from .runner import run_tracker_with_config
from .storage import Storage


security = HTTPBasic()


class TrackerService:
    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.lock = asyncio.Lock()
        self.last_result: dict[str, Any] | None = None
        self.last_started_at: str | None = None
        self.last_finished_at: str | None = None
        self.last_error: str | None = None
        self.running = False
        self.background_task: asyncio.Task[None] | None = None

    def load_config(self) -> AppConfig:
        load_dotenv()
        return load_config(self.config_path)

    async def start(self) -> None:
        if self.background_task is None:
            self.background_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self.background_task is not None:
            self.background_task.cancel()
            try:
                await self.background_task
            except asyncio.CancelledError:
                pass

    async def run_once(self) -> dict[str, Any]:
        if self.lock.locked():
            raise RuntimeError("A tracker run is already in progress")

        async with self.lock:
            self.running = True
            self.last_started_at = now_iso()
            self.last_error = None
            try:
                config = self.load_config()
                result = await asyncio.to_thread(run_tracker_with_config, config)
                self.last_result = result
                self.last_finished_at = now_iso()
                return result
            except Exception as exc:
                self.last_error = str(exc)
                self.last_finished_at = now_iso()
                raise
            finally:
                self.running = False

    async def _loop(self) -> None:
        while True:
            config = self.load_config()
            await asyncio.sleep(max(config.web.polling_interval_seconds, 30))
            try:
                await self.run_once()
            except RuntimeError:
                continue
            except Exception:
                continue


def create_app(config_path: str = "config.yaml") -> FastAPI:
    service = TrackerService(Path(config_path))
    app = FastAPI(title="Creator Tracker")
    app.state.service = service

    @app.on_event("startup")
    async def startup() -> None:
        await service.start()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        await service.stop()

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return INDEX_HTML.replace("__PAGE_MODE__", "public")

    @app.get("/admin", response_class=HTMLResponse)
    async def admin(_: HTTPBasicCredentials = Depends(require_admin)) -> str:
        return INDEX_HTML.replace("__PAGE_MODE__", "admin")

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        config = service.load_config()
        storage = Storage(config.database.path)
        try:
            stats = storage.stats()
        finally:
            storage.close()

        return {
            "running": service.running,
            "last_started_at": service.last_started_at,
            "last_finished_at": service.last_finished_at,
            "last_result": service.last_result,
            "last_error": service.last_error,
            "polling_interval_seconds": config.web.polling_interval_seconds,
            "summary_enabled": config.summary.enabled,
            "summary_model": config.summary.model,
            "source_count": len(config.sources),
            "enabled_source_count": len([source for source in config.sources if source.enabled]),
            "stats": stats,
        }

    @app.get("/api/sources")
    async def sources() -> list[dict[str, Any]]:
        config = service.load_config()
        return [source_to_dict(source) for source in config.sources]

    @app.post("/api/sources")
    async def create_source(
        payload: dict[str, Any] = Body(...),
        _: HTTPBasicCredentials = Depends(require_admin),
    ) -> dict[str, Any]:
        source = SourceConfig.model_validate(clean_source_payload(payload))
        raw = read_config_raw(service.config_path)
        sources_raw = raw.setdefault("sources", [])
        if any(item.get("id") == source.id for item in sources_raw):
            raise HTTPException(status_code=409, detail=f"Source id already exists: {source.id}")
        sources_raw.append(source_to_config_dict(source))
        write_config_raw(service.config_path, raw)
        return source_to_dict(source)

    @app.put("/api/sources/{source_id}")
    async def update_source(
        source_id: str,
        payload: dict[str, Any] = Body(...),
        _: HTTPBasicCredentials = Depends(require_admin),
    ) -> dict[str, Any]:
        payload = clean_source_payload(payload)
        payload["id"] = source_id
        source = SourceConfig.model_validate(payload)
        raw = read_config_raw(service.config_path)
        sources_raw = raw.setdefault("sources", [])
        for index, item in enumerate(sources_raw):
            if item.get("id") == source_id:
                sources_raw[index] = source_to_config_dict(source)
                write_config_raw(service.config_path, raw)
                return source_to_dict(source)
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

    @app.delete("/api/sources/{source_id}")
    async def delete_source(
        source_id: str,
        _: HTTPBasicCredentials = Depends(require_admin),
    ) -> dict[str, Any]:
        raw = read_config_raw(service.config_path)
        sources_raw = raw.setdefault("sources", [])
        next_sources = [item for item in sources_raw if item.get("id") != source_id]
        if len(next_sources) == len(sources_raw):
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")
        raw["sources"] = next_sources
        write_config_raw(service.config_path, raw)
        return {"deleted": source_id}

    @app.get("/api/items")
    async def items(limit: int = 100, source_id: str | None = None) -> list[dict[str, Any]]:
        config = service.load_config()
        storage = Storage(config.database.path)
        try:
            return storage.list_items(limit=max(1, min(limit, 500)), source_id=source_id)
        finally:
            storage.close()

    @app.post("/api/run")
    async def run_now(_: HTTPBasicCredentials = Depends(require_admin)) -> dict[str, Any]:
        try:
            return await service.run_once()
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return app


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def require_admin(credentials: HTTPBasicCredentials = Depends(security)) -> HTTPBasicCredentials:
    load_dotenv()
    expected_username = os.getenv("ADMIN_USERNAME", "admin")
    expected_password = os.getenv("ADMIN_PASSWORD", "admin")
    username_ok = secrets.compare_digest(credentials.username, expected_username)
    password_ok = secrets.compare_digest(credentials.password, expected_password)
    if not (username_ok and password_ok):
        raise HTTPException(
            status_code=401,
            detail="Invalid admin credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials


def read_config_raw(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        return yaml.safe_load(file) or {}


def write_config_raw(path: Path, raw: dict[str, Any]) -> None:
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(raw, file, allow_unicode=True, sort_keys=False)


def clean_source_payload(payload: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        if value == "":
            continue
        cleaned[key] = value

    if isinstance(cleaned.get("tags"), str):
        cleaned["tags"] = [
            tag.strip()
            for tag in cleaned["tags"].split(",")
            if tag.strip()
        ]
    return cleaned


def source_to_dict(source: SourceConfig) -> dict[str, Any]:
    return source.model_dump(mode="json")


def source_to_config_dict(source: SourceConfig) -> dict[str, Any]:
    data = source.model_dump(mode="json", exclude_none=True)
    defaults = SourceConfig(id=source.id, name=source.name, type=source.type).model_dump(mode="json")
    return {
        key: value
        for key, value in data.items()
        if key in {"id", "name", "type"} or defaults.get(key) != value
    }


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run Creator Tracker web service.")
    parser.add_argument("--config", default="config.yaml", help="Path to config YAML file.")
    parser.add_argument("--host", help="Host to bind. Defaults to config.web.host.")
    parser.add_argument("--port", type=int, help="Port to bind. Defaults to config.web.port.")
    args = parser.parse_args()

    config = load_config(Path(args.config))
    host = args.host or config.web.host
    port = args.port or config.web.port
    uvicorn.run(create_app(args.config), host=host, port=port)


INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Creator Tracker</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f7f7f5;
      --surface: #ffffff;
      --surface-soft: #fbfbfa;
      --ink: #151515;
      --muted: #72716d;
      --line: #e7e5df;
      --line-strong: #d8d5cc;
      --accent: #111111;
      --accent-soft: #ededeb;
      --green: #14845f;
      --blue: #3f64ad;
      --red: #b42318;
      --shadow: 0 18px 50px rgba(35, 35, 30, 0.08);
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background:
        linear-gradient(180deg, rgba(255,255,255,0.9), rgba(247,247,245,0.88)),
        radial-gradient(circle at 18% 0%, rgba(255,255,255,1), rgba(247,247,245,0) 32%);
      color: var(--ink);
      letter-spacing: 0;
    }
    .app {
      width: min(1440px, 100vw);
      margin: 0 auto;
      display: grid;
      grid-template-columns: 292px minmax(0, 1fr);
      min-height: 100vh;
    }
    .sidebar {
      position: sticky;
      top: 0;
      height: 100vh;
      padding: 22px 18px;
      border-right: 1px solid var(--line);
      background: rgba(251, 251, 250, 0.78);
      backdrop-filter: blur(18px);
      overflow: auto;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 24px;
    }
    .mark {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      display: grid;
      place-items: center;
      background: var(--ink);
      color: white;
      font-weight: 850;
      font-size: 16px;
    }
    h1 {
      font-size: 20px;
      line-height: 1.15;
      margin: 0;
      font-weight: 820;
    }
    .subtle {
      color: var(--muted);
      font-size: 12px;
      margin-top: 3px;
      overflow-wrap: anywhere;
    }
    .mode-link {
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      margin-top: 10px;
      padding: 0 10px;
      border: 1px solid var(--line);
      border-radius: 999px;
      color: var(--ink);
      background: var(--surface);
      font-size: 12px;
      font-weight: 760;
      text-decoration: none;
    }
    .nav-card {
      border: 1px solid var(--line);
      background: var(--surface);
      border-radius: 8px;
      padding: 10px;
      box-shadow: var(--shadow);
      margin-bottom: 14px;
    }
    .nav-row, .source {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 10px;
      align-items: center;
      min-height: 38px;
      padding: 8px 9px;
      border-radius: 7px;
      cursor: pointer;
      user-select: none;
    }
    .nav-row.active, .source.active {
      background: var(--accent-soft);
    }
    .nav-label, .source-name {
      font-weight: 760;
      font-size: 13px;
      overflow-wrap: anywhere;
    }
    .nav-value {
      color: var(--ink);
      font-weight: 780;
      font-size: 12px;
    }
    .section-title {
      display: flex;
      justify-content: space-between;
      align-items: center;
      color: var(--muted);
      font-size: 11px;
      font-weight: 800;
      text-transform: uppercase;
      margin: 18px 6px 8px;
    }
    .source {
      grid-template-columns: 1fr;
      border: 1px solid transparent;
    }
    .source:hover {
      background: var(--surface);
      border-color: var(--line);
    }
    .source.active {
      border-color: var(--line-strong);
    }
    .source-actions {
      display: flex;
      gap: 6px;
      margin-top: 8px;
      flex-wrap: wrap;
    }
    .source-actions button {
      height: 28px;
      padding: 0 10px;
      font-size: 12px;
    }
    .source-meta, .item-meta {
      color: var(--muted);
      font-size: 12px;
      margin-top: 4px;
      overflow-wrap: anywhere;
    }
    .content {
      min-width: 0;
      padding: 22px 28px 52px;
    }
    .topbar {
      min-height: 48px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      margin-bottom: 22px;
    }
    .page-title {
      font-size: 28px;
      font-weight: 850;
      line-height: 1.1;
      margin: 0;
    }
    .toolbar {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
    }
    button {
      appearance: none;
      border: 1px solid var(--ink);
      background: var(--ink);
      color: white;
      height: 38px;
      padding: 0 14px;
      border-radius: 999px;
      font-weight: 760;
      cursor: pointer;
    }
    button.secondary {
      background: var(--surface);
      color: var(--ink);
      border-color: var(--line-strong);
    }
    button:disabled {
      cursor: wait;
      opacity: 0.62;
    }
    .insight {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 18px;
      align-items: center;
      padding: 18px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      margin-bottom: 16px;
    }
    .admin-panel {
      display: none;
      padding: 18px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      margin-bottom: 16px;
    }
    .admin-panel h3 {
      margin: 0 0 14px;
      font-size: 16px;
    }
    .source-form {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }
    .field {
      display: grid;
      gap: 6px;
    }
    .field.wide {
      grid-column: 1 / -1;
    }
    label {
      color: var(--muted);
      font-size: 11px;
      font-weight: 850;
      text-transform: uppercase;
    }
    input, select {
      width: 100%;
      height: 38px;
      border: 1px solid var(--line-strong);
      border-radius: 7px;
      background: var(--surface-soft);
      color: var(--ink);
      padding: 0 10px;
      font: inherit;
    }
    input[type="checkbox"] {
      width: 18px;
      height: 18px;
    }
    .check-row {
      display: flex;
      align-items: center;
      gap: 8px;
      min-height: 38px;
    }
    .form-actions {
      grid-column: 1 / -1;
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }
    .status {
      color: var(--muted);
      font-size: 13px;
      overflow-wrap: anywhere;
    }
    .status strong {
      color: var(--ink);
      font-weight: 780;
    }
    .mini-metrics {
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    .metric {
      min-width: 96px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface-soft);
    }
    .label {
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      font-weight: 800;
    }
    .value {
      font-size: 20px;
      font-weight: 850;
      margin-top: 5px;
      line-height: 1;
    }
    .feed {
      display: grid;
      gap: 10px;
    }
    .item {
      display: grid;
      grid-template-columns: 78px minmax(0, 1fr);
      gap: 16px;
      padding: 18px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: 0 1px 0 rgba(20, 20, 20, 0.02);
      transition: border-color 160ms ease, transform 160ms ease, box-shadow 160ms ease;
    }
    .item:hover {
      border-color: var(--line-strong);
      transform: translateY(-1px);
      box-shadow: var(--shadow);
    }
    .item-source-badge {
      width: 54px;
      height: 54px;
      border-radius: 8px;
      display: grid;
      place-items: center;
      background: #f0efeb;
      border: 1px solid var(--line);
      color: var(--ink);
      font-weight: 850;
      font-size: 18px;
    }
    .item-title {
      font-size: 18px;
      font-weight: 820;
      line-height: 1.34;
      margin: 0;
      overflow-wrap: anywhere;
    }
    .item-title a {
      color: var(--ink);
      text-decoration: none;
    }
    .item-title a:hover { color: var(--blue); }
    .summary {
      margin: 12px 0 0;
      color: #34342f;
      line-height: 1.58;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    .ai-summary {
      margin-top: 14px;
      padding-top: 12px;
      border-top: 1px solid var(--line);
    }
    .ai-summary-label {
      color: var(--muted);
      font-size: 11px;
      font-weight: 850;
      text-transform: uppercase;
      margin-bottom: 6px;
    }
    .ai-summary-body {
      color: #242420;
      font-size: 14px;
      line-height: 1.55;
      overflow-wrap: anywhere;
    }
    .ai-summary-body.pending {
      color: var(--muted);
      font-style: italic;
    }
    .ai-summary-body h2,
    .ai-summary-body h3 {
      margin: 0 0 10px;
      font-size: 18px;
      line-height: 1.35;
    }
    .ai-summary-body p {
      margin: 0 0 12px;
    }
    .ai-summary-body p:last-child,
    .ai-summary-body ol:last-child,
    .ai-summary-body ul:last-child {
      margin-bottom: 0;
    }
    .ai-summary-body ol,
    .ai-summary-body ul {
      margin: 0 0 12px;
      padding-left: 22px;
    }
    .ai-summary-body li {
      margin: 6px 0;
    }
    .ai-summary-body strong {
      font-weight: 820;
    }
    .ai-summary-body a {
      color: var(--blue);
      text-decoration: none;
    }
    .ai-summary-body a:hover {
      text-decoration: underline;
    }
    .tag {
      display: inline-flex;
      align-items: center;
      min-height: 22px;
      font-size: 11px;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 0 8px;
      margin: 8px 6px 0 0;
      background: var(--surface-soft);
      color: #4f4e49;
    }
    .empty {
      border: 1px dashed var(--line-strong);
      border-radius: 8px;
      padding: 34px;
      color: var(--muted);
      background: rgba(255, 255, 255, 0.7);
    }
    .error { color: var(--red); }
    .ok { color: var(--green); }

    @media (max-width: 940px) {
      .app { grid-template-columns: 1fr; }
      .sidebar {
        position: static;
        height: auto;
        border-right: 0;
        border-bottom: 1px solid var(--line);
      }
      .content { padding: 20px 18px 44px; }
      .insight { grid-template-columns: 1fr; }
      .mini-metrics { justify-content: flex-start; }
    }
    @media (max-width: 560px) {
      .topbar { align-items: flex-start; flex-direction: column; }
      .toolbar, button { width: 100%; }
      .item { grid-template-columns: 1fr; }
      .item-source-badge { width: 44px; height: 44px; }
      .page-title { font-size: 24px; }
    }
  </style>
</head>
<body>
  <div class="app" data-mode="__PAGE_MODE__">
    <aside class="sidebar">
      <div class="brand">
        <div class="mark">C</div>
        <div>
          <h1>Creator Tracker</h1>
          <div class="subtle" id="subtitle">Loading tracker status</div>
          <a class="mode-link" id="modeLink" href="/admin">Admin</a>
        </div>
      </div>
      <div class="nav-card">
        <div class="nav-row active" id="allEntriesNav" role="button" tabindex="0"><div class="nav-label">All entries</div><div class="nav-value" id="totalItems">0</div></div>
        <div class="nav-row"><div class="nav-label">Sources</div><div class="nav-value" id="sourceCount">0</div></div>
        <div class="nav-row" id="lastNewNav"><div class="nav-label">Last new</div><div class="nav-value" id="lastNew">0</div></div>
        <div class="nav-row" id="intervalNav"><div class="nav-label">Refresh every</div><div class="nav-value" id="interval">0m</div></div>
      </div>
      <div class="section-title"><span>Feeds</span><span id="feedCount">0</span></div>
      <div id="sources"></div>
    </aside>
    <main class="content">
      <section class="topbar">
        <div>
          <h2 class="page-title" id="pageTitle">Today</h2>
          <div class="subtle" id="pageSubtitle">Noise-free updates from your configured creators and feeds.</div>
        </div>
        <div class="toolbar" id="toolbar" style="display: none;">
          <button class="secondary" id="addSourceBtn">Add source</button>
          <button id="runBtn">Run now</button>
          <button class="secondary" id="refreshBtn">Refresh</button>
        </div>
      </section>
      <section class="insight" id="insightPanel" style="display: none;">
        <div class="status" id="statusLine">Loading</div>
        <div class="mini-metrics">
          <div class="metric"><div class="label">Model</div><div class="value" id="modelName">-</div></div>
          <div class="metric"><div class="label">State</div><div class="value" id="runState">Idle</div></div>
        </div>
      </section>
      <section class="admin-panel" id="sourceEditor">
        <h3 id="sourceEditorTitle">Add source</h3>
        <form class="source-form" id="sourceForm">
          <div class="field">
            <label for="sourceId">ID</label>
            <input id="sourceId" name="id" required />
          </div>
          <div class="field">
            <label for="sourceName">Name</label>
            <input id="sourceName" name="name" required />
          </div>
          <div class="field">
            <label for="sourceType">Type</label>
            <select id="sourceType" name="type">
              <option value="rss">rss</option>
              <option value="blipbird_user">blipbird_user</option>
              <option value="blipbird_search">blipbird_search</option>
              <option value="twitterapi_user">twitterapi_user</option>
              <option value="twitterapi_search">twitterapi_search</option>
              <option value="apify_actor">apify_actor</option>
            </select>
          </div>
          <div class="field">
            <label for="sourceMaxItems">Max items</label>
            <input id="sourceMaxItems" name="max_items" type="number" min="1" max="100" value="8" />
          </div>
          <div class="field wide">
            <label for="sourceUrl">RSS URL</label>
            <input id="sourceUrl" name="url" placeholder="https://example.com/feed.xml" />
          </div>
          <div class="field">
            <label for="sourceUsername">X username</label>
            <input id="sourceUsername" name="username" placeholder="evilcos" />
          </div>
          <div class="field">
            <label for="sourceQuery">X search query</label>
            <input id="sourceQuery" name="query" placeholder="from:someone AI" />
          </div>
          <div class="field">
            <label for="sourceActorId">Apify actor id</label>
            <input id="sourceActorId" name="actor_id" placeholder="actor/name" />
          </div>
          <div class="field">
            <label for="sourceTags">Tags</label>
            <input id="sourceTags" name="tags" placeholder="blog,tech" />
          </div>
          <div class="field">
            <label for="sourceSummaryMode">Summary mode</label>
            <select id="sourceSummaryMode" name="summary_mode">
              <option value="item">item</option>
              <option value="batch">batch</option>
            </select>
          </div>
          <div class="field">
            <label for="sourceQueryType">Query type</label>
            <select id="sourceQueryType" name="query_type">
              <option value="Latest">Latest</option>
              <option value="Top">Top</option>
            </select>
          </div>
          <div class="field check-row">
            <input id="sourceEnabled" name="enabled" type="checkbox" checked />
            <label for="sourceEnabled">Enabled</label>
          </div>
          <div class="field check-row">
            <input id="sourceFetchFullContent" name="fetch_full_content" type="checkbox" />
            <label for="sourceFetchFullContent">Fetch full content</label>
          </div>
          <div class="field check-row">
            <input id="sourceIncludeReplies" name="include_replies" type="checkbox" />
            <label for="sourceIncludeReplies">Include replies</label>
          </div>
          <div class="form-actions">
            <button type="submit" id="saveSourceBtn">Save source</button>
            <button type="button" class="secondary" id="cancelSourceBtn">Cancel</button>
          </div>
        </form>
      </section>
      <section class="feed" id="items"></section>
    </main>
  </div>
  <script>
    const PAGE_MODE = document.querySelector(".app").dataset.mode;
    const state = { status: null, sources: [], items: [], selectedSourceId: null };
    let editingSourceId = null;
    const $ = (id) => document.getElementById(id);

    async function api(path, options) {
      const response = await fetch(path, options);
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || response.statusText);
      }
      return response.json();
    }

    function fmtDate(value) {
      if (!value) return "Never";
      const date = new Date(value);
      if (Number.isNaN(date.getTime())) return value;
      return date.toLocaleString();
    }

    function intervalLabel(seconds) {
      if (!seconds) return "0m";
      if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
      return `${Math.round(seconds / 3600)}h`;
    }

    function renderStatus() {
      const s = state.status || {};
      $("subtitle").textContent = `${s.enabled_source_count || 0} enabled sources · ${s.summary_model || "no model"}`;
      $("modeLink").textContent = PAGE_MODE === "admin" ? "Reader" : "Admin";
      $("modeLink").href = PAGE_MODE === "admin" ? "/" : "/admin";
      $("totalItems").textContent = s.stats?.total_items ?? 0;
      $("sourceCount").textContent = `${s.enabled_source_count ?? 0}/${s.source_count ?? 0}`;
      $("lastNew").textContent = s.last_result?.new ?? 0;
      $("interval").textContent = intervalLabel(s.polling_interval_seconds);
      $("feedCount").textContent = s.enabled_source_count ?? 0;
      $("modelName").textContent = compactModel(s.summary_model || "-");
      $("runState").textContent = s.running ? "Running" : "Idle";
      $("allEntriesNav").classList.toggle("active", !state.selectedSourceId);
      $("toolbar").style.display = PAGE_MODE === "admin" ? "flex" : "none";
      $("insightPanel").style.display = PAGE_MODE === "admin" ? "grid" : "none";
      $("sourceEditor").style.display = PAGE_MODE === "admin" && editingSourceId !== null ? "block" : "none";
      $("lastNewNav").style.display = PAGE_MODE === "admin" ? "grid" : "none";
      $("intervalNav").style.display = PAGE_MODE === "admin" ? "grid" : "none";
      $("runBtn").disabled = Boolean(s.running);
      const result = s.last_result ? ` · last run: ${s.last_result.new} new / ${s.last_result.seen} seen` : "";
      const error = s.last_error ? ` · ${s.last_error}` : "";
      $("statusLine").className = `status ${s.last_error ? "error" : "ok"}`;
      $("statusLine").innerHTML = `<strong>${s.running ? "Running" : "Idle"}</strong> · finished ${escapeHtml(fmtDate(s.last_finished_at))}${escapeHtml(result)}${escapeHtml(error)}`;
    }

    function renderSources() {
      const box = $("sources");
      if (!state.sources.length) {
        box.innerHTML = `<div class="empty">No sources configured yet.</div>`;
        return;
      }
      box.innerHTML = state.sources.map((source) => `
        <div class="source ${state.selectedSourceId === source.id ? "active" : ""}" data-source-id="${escapeAttr(source.id)}" role="button" tabindex="0">
          <div class="source-name">${escapeHtml(source.name)}</div>
          ${PAGE_MODE === "admin" ? `
            <div class="source-meta">${escapeHtml(source.type)} · ${source.enabled ? "enabled" : "paused"}</div>
            <div class="source-meta">${escapeHtml(source.url || source.actor_id || source.username || source.query || "")}</div>
            <div>${source.tags.map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`).join("")}</div>
            <div class="source-actions">
              <button type="button" class="secondary" data-action="edit" data-source-id="${escapeAttr(source.id)}">Edit</button>
              <button type="button" class="secondary" data-action="delete" data-source-id="${escapeAttr(source.id)}">Delete</button>
            </div>
          ` : ""}
        </div>
      `).join("");
      box.querySelectorAll(".source").forEach((element) => {
        element.addEventListener("click", (event) => {
          if (event.target.closest("button")) return;
          selectSource(element.dataset.sourceId);
        });
        element.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            selectSource(element.dataset.sourceId);
          }
        });
      });
      box.querySelectorAll("[data-action='edit']").forEach((button) => {
        button.addEventListener("click", () => openSourceEditor(state.sources.find((source) => source.id === button.dataset.sourceId)));
      });
      box.querySelectorAll("[data-action='delete']").forEach((button) => {
        button.addEventListener("click", () => deleteSource(button.dataset.sourceId));
      });
    }

    function renderItems() {
      const box = $("items");
      const selected = selectedSource();
      $("pageTitle").textContent = selected ? selected.name : "Today";
      $("pageSubtitle").textContent = selected
        ? `Filtered entries from ${selected.name}.`
        : PAGE_MODE === "admin"
          ? "Manage runs, inspect sources, and review collected entries."
          : "Noise-free updates from your configured creators and feeds.";
      if (!state.items.length) {
        box.innerHTML = `<div class="empty">${selected ? "No entries for this source yet." : "No tracked items yet."}</div>`;
        return;
      }
      const pendingText = PAGE_MODE === "admin"
        ? "Pending. Click Run now to generate an AI summary for this article."
        : "Pending summary.";
      box.innerHTML = state.items.map((item) => `
        <article class="item">
          <div class="item-source-badge">${escapeHtml(sourceInitial(item.source_name))}</div>
          <div>
            <h3 class="item-title"><a href="${escapeAttr(item.url)}" target="_blank" rel="noreferrer">${escapeHtml(item.title)}</a></h3>
            <div class="item-meta">${escapeHtml(item.source_name)}${item.author ? " · " + escapeHtml(item.author) : ""} · ${fmtDate(item.published_at || item.created_at)}</div>
            <div>${item.tags.map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`).join("")}</div>
            <div class="ai-summary">
              <div class="ai-summary-label">AI Summary</div>
              <div class="ai-summary-body ${item.summary ? "" : "pending"}">${item.summary ? renderMarkdown(item.summary) : escapeHtml(pendingText)}</div>
            </div>
          </div>
        </article>
      `).join("");
    }

    function compactModel(value) {
      return value.replace("deepseek-", "ds-").replace("v4-", "");
    }

    function sourceInitial(value) {
      const text = String(value || "C").trim();
      return [...text][0] || "C";
    }

    function openSourceEditor(source = null) {
      editingSourceId = source ? source.id : "";
      $("sourceEditorTitle").textContent = source ? `Edit ${source.name}` : "Add source";
      $("sourceId").disabled = Boolean(source);
      $("sourceId").value = source?.id || "";
      $("sourceName").value = source?.name || "";
      $("sourceType").value = source?.type || "rss";
      $("sourceMaxItems").value = source?.max_items || 8;
      $("sourceUrl").value = source?.url || "";
      $("sourceUsername").value = source?.username || "";
      $("sourceQuery").value = source?.query || "";
      $("sourceActorId").value = source?.actor_id || "";
      $("sourceTags").value = (source?.tags || []).join(",");
      $("sourceSummaryMode").value = source?.summary_mode || "item";
      $("sourceQueryType").value = source?.query_type || "Latest";
      $("sourceEnabled").checked = source?.enabled ?? true;
      $("sourceFetchFullContent").checked = source?.fetch_full_content ?? false;
      $("sourceIncludeReplies").checked = source?.include_replies ?? false;
      renderStatus();
      $("sourceEditor").scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function closeSourceEditor() {
      editingSourceId = null;
      $("sourceForm").reset();
      $("sourceId").disabled = false;
      renderStatus();
    }

    function sourcePayloadFromForm() {
      return {
        id: $("sourceId").value.trim(),
        name: $("sourceName").value.trim(),
        type: $("sourceType").value,
        enabled: $("sourceEnabled").checked,
        url: $("sourceUrl").value.trim(),
        username: $("sourceUsername").value.trim(),
        query: $("sourceQuery").value.trim(),
        actor_id: $("sourceActorId").value.trim(),
        tags: $("sourceTags").value,
        max_items: Number($("sourceMaxItems").value || 8),
        summary_mode: $("sourceSummaryMode").value,
        query_type: $("sourceQueryType").value,
        fetch_full_content: $("sourceFetchFullContent").checked,
        include_replies: $("sourceIncludeReplies").checked,
      };
    }

    async function saveSource(event) {
      event.preventDefault();
      const payload = sourcePayloadFromForm();
      const isEditing = Boolean(editingSourceId);
      const path = isEditing ? `/api/sources/${encodeURIComponent(editingSourceId)}` : "/api/sources";
      await api(path, {
        method: isEditing ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closeSourceEditor();
      await refresh();
    }

    async function deleteSource(sourceId) {
      if (!sourceId) return;
      if (!confirm(`Delete source ${sourceId}?`)) return;
      await api(`/api/sources/${encodeURIComponent(sourceId)}`, { method: "DELETE" });
      if (state.selectedSourceId === sourceId) {
        state.selectedSourceId = null;
      }
      await refresh();
    }

    function trimText(text, size) {
      return text.length > size ? `${text.slice(0, size)}...` : text;
    }

    function renderMarkdown(markdown) {
      const lines = String(markdown || "").replace(/\\r\\n/g, "\\n").split("\\n");
      const blocks = [];
      let listItems = [];
      let listType = null;
      let paragraph = [];

      function flushParagraph() {
        if (paragraph.length) {
          blocks.push(`<p>${inlineMarkdown(paragraph.join(" "))}</p>`);
          paragraph = [];
        }
      }

      function flushList() {
        if (listItems.length) {
          const tag = listType === "ol" ? "ol" : "ul";
          blocks.push(`<${tag}>${listItems.map((item) => `<li>${inlineMarkdown(item)}</li>`).join("")}</${tag}>`);
          listItems = [];
          listType = null;
        }
      }

      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line) {
          flushParagraph();
          flushList();
          continue;
        }

        const heading = line.match(/^(#{2,3})\\s+(.+)$/);
        if (heading) {
          flushParagraph();
          flushList();
          const level = heading[1].length;
          blocks.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
          continue;
        }

        const ordered = line.match(/^\\d+[\\.)]\\s+(.+)$/);
        if (ordered) {
          flushParagraph();
          if (listType && listType !== "ol") flushList();
          listType = "ol";
          listItems.push(ordered[1]);
          continue;
        }

        const unordered = line.match(/^[-*]\\s+(.+)$/);
        if (unordered) {
          flushParagraph();
          if (listType && listType !== "ul") flushList();
          listType = "ul";
          listItems.push(unordered[1]);
          continue;
        }

        flushList();
        paragraph.push(line);
      }

      flushParagraph();
      flushList();
      return blocks.join("");
    }

    function inlineMarkdown(value) {
      let html = escapeHtml(value);
      html = html.replace(/\\*\\*(.+?)\\*\\*/g, "<strong>$1</strong>");
      html = html.replace(/\\[([^\\]]+)\\]\\((https?:\\/\\/[^)\\s]+)\\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
      return html;
    }

    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
      }[char]));
    }

    function escapeAttr(value) {
      return escapeHtml(value).replace(/`/g, "&#096;");
    }

    function selectedSource() {
      return state.sources.find((source) => source.id === state.selectedSourceId);
    }

    async function selectSource(sourceId) {
      state.selectedSourceId = sourceId || null;
      renderStatus();
      renderSources();
      await refreshItems();
    }

    async function refreshItems() {
      const query = state.selectedSourceId
        ? `?limit=8&source_id=${encodeURIComponent(state.selectedSourceId)}`
        : "?limit=8";
      state.items = await api(`/api/items${query}`);
      renderItems();
    }

    async function refresh() {
      const [status, sources] = await Promise.all([
        api("/api/status"),
        api("/api/sources")
      ]);
      state.status = status;
      state.sources = sources;
      if (state.selectedSourceId && !state.sources.some((source) => source.id === state.selectedSourceId)) {
        state.selectedSourceId = null;
      }
      renderStatus();
      renderSources();
      await refreshItems();
    }

    $("allEntriesNav").addEventListener("click", () => selectSource(null));
    $("allEntriesNav").addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectSource(null);
      }
    });
    $("addSourceBtn").addEventListener("click", () => openSourceEditor(null));
    $("cancelSourceBtn").addEventListener("click", closeSourceEditor);
    $("sourceForm").addEventListener("submit", saveSource);
    $("runBtn").addEventListener("click", async () => {
      $("runBtn").disabled = true;
      $("statusLine").textContent = "Running";
      try {
        await api("/api/run", { method: "POST" });
      } catch (error) {
        $("statusLine").className = "status error";
        $("statusLine").textContent = error.message;
      } finally {
        await refresh();
      }
    });
    $("refreshBtn").addEventListener("click", refresh);
    refresh();
    setInterval(refresh, 15000);
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
