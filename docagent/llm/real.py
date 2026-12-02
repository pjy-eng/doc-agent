"""真实模型模式：调用 Claude Messages API（anthropic Python SDK）。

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
import time

from pydantic import BaseModel, ValidationError

from ..config import Settings
from .base import LLMError, LLMResult
from .prompts import SYSTEM, PromptedLLM
from .schemas import strict_schema

class AnthropicLLM(PromptedLLM):
    mode = "claude"

    def __init__(self, settings: Settings):
        if not settings.has_api_key:
            raise LLMError("no_api_key", "真实模型模式需要配置 ANTHROPIC_API_KEY（见 .env.example）。当前未配置，请改用演示模式。")
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover
            raise LLMError("dependency", f"未安装 anthropic SDK: {e}")
        self.settings = settings
        self.model = settings.model
        self._anthropic = anthropic
        # 超时由 SDK 执行；重试由本类显式执行，以便把每次重试记录到 Agent 日志
        self.client = anthropic.Anthropic(timeout=settings.llm_timeout_s, max_retries=0)

    # ------------------------------------------------------------ 核心调用
    def _call(self, user: str, out_model: type[BaseModel], max_tokens: int | None = None) -> LLMResult:
        a = self._anthropic
        schema = strict_schema(out_model)
        messages: list[dict] = [{"role": "user", "content": user}]
        usage_in = usage_out = 0
        last = ""
        t0 = time.time()
        for attempt in range(1, self.settings.llm_max_retries + 2):
            kwargs = dict(model=self.model, max_tokens=max_tokens or self.settings.llm_max_tokens, system=SYSTEM,
                          messages=messages,
                          output_config={"effort": self.settings.effort, "format": {"type": "json_schema", "schema": schema}})
            try:
                if self.settings.refusal_fallback == "default":
                    resp = self.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
                else:
                    resp = self.client.messages.create(**kwargs)
            except a.AuthenticationError:
                raise LLMError("auth", "API 密钥无效（401），请检查 ANTHROPIC_API_KEY")
            except a.PermissionDeniedError:
                raise LLMError("permission", "API 密钥无权访问该模型或功能（403）")
            except a.NotFoundError:
                raise LLMError("model_not_found", f"模型 {self.model} 不存在或不可用（404），请检查 LLM_MODEL")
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
            text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
            try:
                data = out_model.model_validate_json(text)
            except ValidationError as ve:
                last = f"输出未通过 Schema 校验：{ve.error_count()} 处错误"
                messages = messages + [{"role": "assistant", "content": resp.content},
                                       {"role": "user", "content": f"上一次输出未通过校验（{str(ve)[:300]}）。请只输出符合要求的 JSON。"}]
                continue
            return LLMResult(data=data.model_dump(), provider="anthropic", model=getattr(resp, "model", self.model),
                             input_tokens=usage_in, output_tokens=usage_out, attempts=attempt,
                             latency_ms=int((time.time() - t0) * 1000))
        raise LLMError("exhausted", f"重试 {self.settings.llm_max_retries} 次后仍失败：{last}", retryable=False)
