from __future__ import annotations

import os

from .config import SummaryConfig
from .models import TrackedItem


def summarize_item(item: TrackedItem, config: SummaryConfig) -> str:
    summary = generate_ai_summary(item, config)
    if not summary:
        return format_item(item)
    return f"{format_item(item)}\n\n{summary}"


def generate_ai_summary(item: TrackedItem, config: SummaryConfig) -> str:
    if not config.enabled:
        return ""
    api_key = os.getenv(config.api_key_env)
    if not api_key:
        return ""

    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=config.base_url)
    text = item.content.strip()[: config.max_input_chars]
    if not text:
        return ""

    response = client.chat.completions.create(
        model=config.model,
        messages=[
            {
                "role": "system",
                "content": (
                    "你是一个严谨的信息追踪助手。请基于正文生成高密度摘要，\n"
                    "只输出中文 Markdown，并严格遵守以下格式：\n\n"
                    "**What It Covers**\n"
                    "- 用 2-4 个 bullet 概括文章核心内容。\n"
                    "- 聚焦事实、机制、观点或关键变化。\n\n"
                    "**Why It Matters**\n"
                    "- 用 2-3 个 bullet 说明其价值、影响或重要性。\n"
                    "- 可以从技术、行业、产品、趋势或个人决策角度分析。\n\n"
                    "**Recommended Actions**\n"
                    "- 用 1-3 个 bullet 给出可执行建议、后续行动或实践方向。\n"
                    "- 若正文不涉及行动建议，可输出“暂无明确行动建议”。\n\n"
                    "约束：\n"
                    "- 不要使用 Markdown 标题符号（如 #、##、###）\n"
                    "- 不要使用编号列表\n"
                    "- 不要输出引言、结语或免责声明\n"
                    "- 不要复述标题\n"
                    "- 不要编造正文不存在的信息\n"
                    "- 每个 bullet 尽量不超过 45 个中文字符\n"
                    "- 保持信息密度高，避免空泛形容词\n"
                    "- 避免“作者认为”“文章提到”等低信息表达"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"标题：{item.title}\n作者：{item.author or ''}\n"
                    f"链接：{item.url}\n正文：\n{text}"
                ),
            },
        ],
        temperature=0.2,
        max_tokens=config.max_output_tokens,
    )
    summary = response.choices[0].message.content or ""
    return summary.strip()


def format_item(item: TrackedItem) -> str:
    tags = f" #{' #'.join(item.tags)}" if item.tags else ""
    author = f" by {item.author}" if item.author else ""
    published = f"\n时间：{item.published_iso()}" if item.published_iso() else ""
    return f"[{item.source_name}] {item.title}{author}{tags}{published}\n{item.url}"
