"""API 模式：通过 Anthropic Messages 接口调用模型（anthropic Python SDK）。

两种调用方式，按 ANTHROPIC_BASE_URL 自动选择（也可用 LLM_API_COMPAT=1/0 强制）：
- 官方 Anthropic（*.anthropic.com）：用 output_config.format 传 JSON Schema（结构化输出），可选服务端回退。
- 兼容模式（其他地址，如 DeepSeek 的 https://api.deepseek.com/anthropic）：这些服务只实现了接口的一部分，
  不支持 output_config.format 和 beta 参数，所以把 JSON Schema 写进提示词，只用 model/max_tokens/system/messages，
  收到后去掉可能的代码块围栏再按 Schema 校验，不通过时把错误发回让模型修正。

发送内容：解析得到的文档文本块（分类时为前若干段，翻译/抽取时为分块后的段落）、
相关术语表条目和任务说明；不发送原始文件、图片和人才库数据。
发送目标：ANTHROPIC_BASE_URL（未设置时为 api.anthropic.com）。

接口依据：anthropic SDK 的 messages.create(model, max_tokens, system, messages,
output_config={"effort", "format": {"type": "json_schema", "schema"}})；
可选 beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default")。
注意：本仓库开发时没有 API 密钥，真实调用路径尚未经过实际 API 验证。
"""
from __future__ import annotations

import json
import os
import re
import time

from pydantic import BaseModel, ValidationError

from ..config import Settings
from .base import LLMError, LLMResult
from .prompts import SYSTEM, PromptedLLM
from .schemas import strict_schema

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def use_compat(settings: Settings) -> bool:
    flag = os.getenv("LLM_API_COMPAT", "auto").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return not settings.api_host.lower().endswith("anthropic.com")


def schema_instruction(schema: dict) -> str:
    return ("\n\n输出要求：只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码块。"
            "JSON 必须符合下面的 JSON Schema：required 里的字段都要有；enum 字段只能取列出的值；不要添加 Schema 以外的字段。\n"
            + json.dumps(schema, ensure_ascii=False, separators=(",", ":")))


def json_text(text: str) -> str:
    """兼容模式下模型偶尔包一层 ```json 围栏或在前后加说明：取第一个 { 到最后一个 }。"""
    t = _FENCE_RE.sub("", text.strip())
    i, j = t.find("{"), t.rfind("}")
    return t[i:j + 1] if i >= 0 and j > i else t


class AnthropicLLM(PromptedLLM):
    mode = "claude"

    def __init__(self, settings: Settings):
        if not settings.has_api_key:
            raise LLMError("no_api_key", "还没有配置 API 密钥：在“模型设置”里填写 API 地址、模型名称和密钥并保存（或在 .env 里设置 ANTHROPIC_API_KEY）。")
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover
            raise LLMError("dependency", f"未安装 anthropic SDK: {e}")
        self.settings = settings
        self.model = settings.model
        self._anthropic = anthropic
        # 超时由 SDK 执行；重试由本类显式执行，以便把每次重试记录到 Agent 日志
        self.client = anthropic.Anthropic(timeout=settings.llm_timeout_s, max_retries=0)
        self.compat = use_compat(settings)
        self.host = settings.api_host

    # ------------------------------------------------------------ 核心调用
    def _call(self, user: str, out_model: type[BaseModel], max_tokens: int | None = None) -> LLMResult:
        a = self._anthropic
        schema = strict_schema(out_model)
        messages: list[dict] = [{"role": "user", "content": user + (schema_instruction(schema) if self.compat else "")}]
        usage_in = usage_out = 0
        last = ""
        t0 = time.time()
        for attempt in range(1, self.settings.llm_max_retries + 2):
            kwargs = dict(model=self.model, max_tokens=max_tokens or self.settings.llm_max_tokens, system=SYSTEM, messages=messages)
            if not self.compat:
                kwargs["output_config"] = {"effort": self.settings.effort, "format": {"type": "json_schema", "schema": schema}}
            try:
                if self.settings.refusal_fallback == "default" and not self.compat:
                    resp = self.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
                else:
                    resp = self.client.messages.create(**kwargs)
            except a.AuthenticationError:
                raise LLMError("auth", f"API 密钥无效（401），请检查 {self.host} 的密钥")
            except a.PermissionDeniedError:
                raise LLMError("permission", "API 密钥无权访问该模型或功能（403）")
            except a.NotFoundError as e:
                raise LLMError("model_not_found", f"{self.host} 返回 404：模型 {self.model} 不存在，或地址不是 Anthropic 格式的接口"
                                                  f"（如果是 OpenAI 格式的 /v1/chat/completions，请把接口格式选成 OpenAI 兼容）。服务返回："
                                                  f"{str(getattr(e, 'message', e))[:200]}")
            except a.BadRequestError as e:
                raise LLMError("bad_request", f"请求被拒绝（400）：{str(getattr(e, 'message', e))[:200]}")
            except a.RateLimitError as e:
                wait = min(30.0, float(e.response.headers.get("retry-after", "5") or 5))
                last = f"限流（429），{wait:.0f}s 后重试"
                time.sleep(wait)
                continue
            except a.APITimeoutError:
                last = f"请求超时（>{self.settings.llm_timeout_s:.0f}s）"
                continue
            except a.APIConnectionError:
                last = "网络连接失败"
                time.sleep(2)
                continue
            except a.APIStatusError as e:
                if e.status_code >= 500:
                    last = f"服务端错误（{e.status_code}）"
                    time.sleep(3)
                    continue
                raise LLMError("api_error", f"API 错误（{e.status_code}）")
            u = getattr(resp, "usage", None)
            usage_in += getattr(u, "input_tokens", 0) or 0
            usage_out += getattr(u, "output_tokens", 0) or 0
            if resp.stop_reason == "refusal":
                raise LLMError("refusal", "模型拒绝了该请求（refusal），已标记人工处理")
            if resp.stop_reason == "max_tokens":
                raise LLMError("truncated", "模型输出达到 max_tokens 被截断", retryable=True)
            text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            try:
                data = out_model.model_validate_json(json_text(text) if self.compat else text)
            except ValidationError as ve:
                last = f"输出未通过 Schema 校验：{ve.error_count()} 处错误"
                messages = messages + [{"role": "assistant", "content": text if self.compat else resp.content},
                                       {"role": "user", "content": f"上一次输出未通过校验（{str(ve)[:300]}）。请只输出符合要求的 JSON。"}]
                continue
            return LLMResult(data=data.model_dump(), provider=self.host if self.compat else "anthropic", model=getattr(resp, "model", self.model),
                             input_tokens=usage_in, output_tokens=usage_out, attempts=attempt,
                             latency_ms=int((time.time() - t0) * 1000))
        raise LLMError("exhausted", f"重试 {self.settings.llm_max_retries} 次后仍失败：{last}", retryable=False)
