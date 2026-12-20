# Creator Tracker

一个纯代码的博主/社交媒体追踪工作流，使用 Prefect 编排，支持 RSS/RSSHub、Apify Actor、SQLite 去重、OpenAI 摘要和 Telegram 推送。

## 快速开始

```bash
./init.sh
./run.sh
```

服务器首次部署：

```bash
git clone git@github.com:w3b5h3ll/tracker.git
cd tracker
./init.sh
```

如果在受限环境里运行，建议把 Prefect 的本地目录放到项目内：

```bash
export PREFECT_HOME="$PWD/.prefect"
export PREFECT_MEMO_STORE_PATH="$PREFECT_HOME/memo_store.toml"
export PREFECT_SERVER_ANALYTICS_ENABLED=false
```

之后日常运行只需要：

```bash
./run.sh
```

或者：

```bash
make run
```

## Web 服务

前台启动 Web 服务：

```bash
./run-web.sh
```

或者：

```bash
make web
```

后台服务管理：

```bash
./run-web.sh start
./run-web.sh status
./run-web.sh restart
./run-web.sh stop
```

也可以使用 Makefile：

```bash
make web-start
make web-status
make web-restart
make web-stop
```

后台启动的日志默认写入 `logs/web.log`，进程号记录在 `.creator-tracker-web.pid`。

默认访问地址：

```text
http://127.0.0.1:8765
```

Web 服务会按 `config.yaml` 里的 `web.polling_interval_seconds` 周期自动抓取，也可以在页面里手动触发。

## 配置

编辑 `config.yaml` 添加要追踪的信息源：

- `rss`: 普通 RSS 或 RSSHub 地址。
- `apify_actor`: Apify Store 里的 Actor，比如 Instagram/TikTok/X scraper。

- `blipbird_user` 和 `blipbird_search` 分别抓取 X 用户动态和搜索结果。[TwitterAPI.io](https://twitterapi.io/) 已停服。迁移时保留原有 `id`、`username` 或 `query`，只把对应的 `twitterapi_user` 或 `twitterapi_search` 改为新的类型。

每次轮询或手动刷新只读第一页，按返回条数计费。`max_items` 是本地截断，去重和批量摘要不会降低本次读取费用。停用对应信息源即可停止请求。

环境变量放在 `.env` 或 shell 中：

- `DEEPSEEK_API_KEY`: 可选，启用 DeepSeek AI 摘要。
- `DEEPSEEK_MODEL`: 可选，默认 `deepseek-v4-flash`。`deepseek-chat` 和 `deepseek-reasoner` 会在 2026-07-24 弃用。
- `BLIPBIRD_API_KEY`：仅供上述两种新类型使用，不复用旧来源的 `api_key_env`。
- `APIFY_TOKEN`: 可选，启用 Apify Actor。
- `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`: 可选，启用 Telegram 推送。

## Token 成本控制

- `summary.max_input_chars`: 每次 AI 摘要最多发送的正文字符数，默认 `6000`。
- `summary.max_output_tokens`: 每次 AI 摘要最多输出 token 数，默认 `700`。
- `source.fetch_full_content`: RSS 是否抓取全文。长文博客可设为 `false`，只用 feed 摘要，能明显降低 token 消耗。
- 不要频繁修改 `summary.version`，版本变化会让已缓存摘要重新生成。

## 定时运行

本地调试可以直接运行：

```bash
creator-tracker --config config.yaml
```

用 Prefect 管理定时任务：

```bash
prefect server start
prefect worker start --pool default-process-pool
prefect deploy src/creator_tracker/flow.py:creator_tracker_flow \
  --name creator-tracker-30min \
  --pool default-process-pool \
  --cron "*/30 * * * *"
```

## 数据

默认 SQLite 数据库在 `data/tracker.sqlite3`。去重依据是 source id、URL、发布时间和内容 hash。
