"""将翻译设置映射到已确认支持思考开关的 Chat Completions 接口。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit


def thinking_protocol(base_url: str, model: str) -> str:
    """按实际请求地址和模型判断，不从自定义网关的模型名猜测协议。"""
    try:
        host = urlsplit(base_url).hostname
    except ValueError:
        return ""
    model = model.lower()
    if host == "api.deepseek.com" and model in {
        "deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek-v4-pro",
    }:
        return "deepseek"
    if host in {"open.bigmodel.cn", "api.z.ai"} and model in {
        "glm-4.5", "glm-4.5-air", "glm-4.5-airx", "glm-4.5-flash",
        "glm-4.6", "glm-4.6v", "glm-4.7", "glm-4.7-flash", "glm-4.7-flashx",
        "glm-5", "glm-5-turbo", "glm-5v-turbo", "glm-5.1", "glm-5.2",
    }:
        return "toggle"
    if host in {"api.siliconflow.cn", "api.siliconflow.com"} and model.removeprefix("pro/") in {
        "qwen/qwen3-8b", "qwen/qwen3-14b", "qwen/qwen3-32b",
        "qwen/qwen3-30b-a3b", "qwen/qwen3-235b-a22b",
        "deepseek-ai/deepseek-v3.1", "deepseek-ai/deepseek-v3.1-terminus",
        "deepseek-ai/deepseek-v3.2", "deepseek-ai/deepseek-v3.2-exp",
    }:
        return "enable_thinking"
    if host in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
                "dashscope-us.aliyuncs.com"}:
        if model in {"qwen4-max", "qwen3.8-max", "qwen3.8-flash", "qwen3.6-flash"}:
            return "effort"
        if model in {"qwen3.6-plus", "qwen3.5-plus", "qwen3.5-flash", "qwen-plus-2025-04-28"}:
            return "enable_thinking"
    if host == "openrouter.ai" and model.split(":", 1)[0] in {
        "deepseek/deepseek-v3.2", "deepseek/deepseek-v4-flash",
        "deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4-pro",
    }:
        return "openrouter"
    # 2.5 Flash 已重定向到无法关闭思考的 3.5 Flash-Lite。
    if host == "generativelanguage.googleapis.com" and model == "gemini-2.5-flash-lite":
        return "effort"
    if host == "api.openai.com" and re.fullmatch(
        r"gpt-5\.(?:1|2|4(?:-mini|-nano)?)(?:-\d{4}-\d{2}-\d{2})?", model,
    ):
        return "openai"
    return ""


def thinking_options(protocol: str, enabled: bool, effort: str) -> dict:
    """生成 SDK 请求参数。未知或强制思考的模型沿用服务商默认行为。"""
    if protocol == "deepseek" or protocol == "toggle":
        options = {"extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}}
        if protocol == "deepseek" and enabled:
            options["reasoning_effort"] = effort
        return options
    if protocol == "enable_thinking":
        return {"extra_body": {"enable_thinking": enabled}}
    if protocol == "openrouter":
        return {"extra_body": {"reasoning": {"enabled": enabled}}}
    if protocol in {"effort", "openai"}:
        return {"reasoning_effort": ("high" if effort == "max" else effort) if enabled else "none"}
    return {}
