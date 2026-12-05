"""API 模式的另一种接口格式：OpenAI 兼容的 /v1/chat/completions。

很多模型服务和中转站（DeepSeek 官方、各类 API 中转）提供的是这种格式。用标准库 urllib 调用，不引入 openai SDK。
发送内容与 Anthropic 格式相同：解析得到的文本块、术语表条目和任务说明；JSON 输出要求写在提示词里，
另外请求 response_format=json_object（服务不支持时自动去掉再试）。收到后去掉代码块围栏，按 Schema 校验，
不通过时把错误发回让模型修正。
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from pydantic import BaseModel, ValidationError

from ..config import Settings
from .base import LLMError, LLMResult
from .prompts import SYSTEM, PromptedLLM
from .real import json_text, schema_instruction
from .schemas import strict_schema


# 有些服务前面有 Cloudflare，会拦截 urllib 默认的 “Python-urllib/x.y” 标识（403 error code 1010），所以写明客户端名称
USER_AGENT = os.getenv("LLM_USER_AGENT", "doc-agent/1.0")


def api_key() -> str:
    return os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") or os.getenv("OPENAI_API_KEY") or ""


def base_url() -> str:
    return (os.getenv("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").strip().rstrip("/")


def api_format() -> str:
    """openai / anthropic。LLM_API_FORMAT 未指定时按地址判断：官方 Anthropic 或路径含 /anthropic → anthropic，其余 → openai。"""
    fmt = os.getenv("LLM_API_FORMAT", "auto").strip().lower()
    if fmt in ("openai", "anthropic"):
        return fmt
    url = base_url().lower()
    if "chat/completions" in url:
        return "openai"
    u = urlparse(url)
    if u.netloc.endswith("anthropic.com") or "/anthropic" in u.path:
        return "anthropic"
    return "openai"


def _root(url: str) -> str:
    """去掉 /chat/completions 与 /v1，得到服务根地址。"""
    for tail in ("/chat/completions", "/v1"):
        if url.endswith(tail):
            url = url[: -len(tail)]
    return url


def chat_url(url: str) -> str:
    return url if url.endswith("/chat/completions") else _root(url) + "/v1/chat/completions"


def models_url(url: str) -> str:
    return _root(url) + "/v1/models"


class OpenAICompatLLM(PromptedLLM):
    mode = "claude"  # 与 Anthropic 格式共用“API”这一档
    compat = True

    def __init__(self, settings: Settings):
        if not api_key():
            raise LLMError("no_api_key", "还没有配置 API 密钥：在“模型设置”里填写 API 地址、模型名称和密钥并保存。")
        self.settings = settings
        self.model = settings.model
        self.url = chat_url(base_url())
        self.host = urlparse(self.url).netloc
        self.json_mode = os.getenv("LLM_JSON_MODE", "1").strip().lower() not in ("0", "false", "no")

    def _request(self, method: str, url: str, body: dict | None, timeout: float) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": USER_AGENT, "Authorization": f"Bearer {api_key()}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def list_models(self) -> list[str]:
        """服务提供的模型名（GET /v1/models）；拿不到时返回空列表。"""
        try:
            data = self._request("GET", models_url(base_url()), None, 15)
        except Exception:
            return []
        return sorted(str(m.get("id", "")) for m in data.get("data", []) if isinstance(m, dict) and m.get("id"))

    def _call(self, user: str, out_model: type[BaseModel], max_tokens: int | None = None) -> LLMResult:
        schema = strict_schema(out_model)
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user + schema_instruction(schema)}]
        usage_in = usage_out = 0
        last = ""
        t0 = time.time()
        attempt = 0
        tries = self.settings.llm_max_retries + 1
        while attempt < tries:
            attempt += 1
            body = {"model": self.model, "messages": messages, "max_tokens": max_tokens or self.settings.llm_max_tokens, "temperature": 0}
            if self.json_mode:
                body["response_format"] = {"type": "json_object"}
            try:
                resp = self._request("POST", self.url, body, self.settings.llm_timeout_s)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:300]
                if e.code == 400 and self.json_mode and "response_format" in detail:
                    self.json_mode, attempt = False, attempt - 1  # 服务不支持 json_object：去掉后重发，不算一次重试
                    continue
                if e.code == 401:
                    raise LLMError("auth", f"API 密钥无效（401）：{detail}")
                if e.code == 403:
                    cf = "1010" in detail or "cloudflare" in detail.lower()
                    raise LLMError("permission", f"没有权限（403）：{detail}" + ("。这是服务前面的 Cloudflare 拦截了本程序的请求，不是密钥问题；"
                                                                          "可以在 .env 里设 LLM_USER_AGENT 换一个客户端名称，或联系服务商放行" if cf else ""))
                if e.code == 404 or "model_not_found" in detail:  # 中转站常用 503 + code=model_not_found 表示没有这个模型
                    raise LLMError("model_not_found", f"{self.url} 返回 {e.code}：模型 {self.model} 不存在，或地址不对。服务返回：{detail}")
                if e.code == 429:
                    wait = min(30.0, float(e.headers.get("retry-after", "5") or 5))
                    last = f"限流（429），{wait:.0f}s 后重试"
                    time.sleep(wait)
                    continue
                if e.code >= 500:
                    last = f"服务端错误（{e.code}）：{detail[:120]}"
                    time.sleep(3)
                    continue
                raise LLMError("bad_request", f"请求被拒绝（{e.code}）：{detail}")
            except (socket.timeout, TimeoutError):
                last = f"请求超时（>{self.settings.llm_timeout_s:.0f}s）"
                continue
            except urllib.error.URLError as e:
                last = f"网络连接失败：{e.reason}"
                time.sleep(2)
                continue
            except json.JSONDecodeError:
                raise LLMError("bad_response", f"{self.url} 返回的不是 JSON，请确认这是 OpenAI 兼容的 chat/completions 地址")
            u = resp.get("usage") or {}
            usage_in += int(u.get("prompt_tokens") or 0)
            usage_out += int(u.get("completion_tokens") or 0)
            choice = (resp.get("choices") or [{}])[0]
            if resp.get("error"):
                raise LLMError("api_error", f"服务返回错误：{str(resp['error'])[:200]}")
            if choice.get("finish_reason") == "length":
                raise LLMError("truncated", "模型输出达到 max_tokens 被截断", retryable=True)
            text = (choice.get("message") or {}).get("content") or ""
            try:
                data = out_model.model_validate_json(json_text(text))
            except ValidationError as ve:
                last = f"输出未通过 Schema 校验：{ve.error_count()} 处错误"
                messages = messages + [{"role": "assistant", "content": text},
                                       {"role": "user", "content": f"上一次输出未通过校验（{str(ve)[:300]}）。请只输出符合要求的 JSON。"}]
                continue
            return LLMResult(data=data.model_dump(), provider=self.host, model=resp.get("model") or self.model,
                             input_tokens=usage_in, output_tokens=usage_out, attempts=attempt,
                             latency_ms=int((time.time() - t0) * 1000))
        raise LLMError("exhausted", f"重试 {self.settings.llm_max_retries} 次后仍失败：{last}", retryable=False)
