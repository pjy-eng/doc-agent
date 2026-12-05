"""模型调用层的统一接口。

三种实现明确区分：
- DemoLLM（mode="demo"）：规则 + 预置样例响应，不调用任何模型；
- OllamaLLM（mode="ollama"）：调用本机 Ollama 里的 Qwen 模型；
- AnthropicLLM（mode="claude"，别名 "real"）：调用 Claude Messages API。
真实调用失败时抛出 LLMError，由 Agent 决定重试/拆分/标记人工处理，
绝不静默切换为演示响应。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..config import Settings


class LLMError(Exception):
    def __init__(self, kind: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


@dataclass
class LLMResult:
    data: Any
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    attempts: int = 1
    latency_ms: int = 0
    notes: list[str] = field(default_factory=list)


def provider_label_for(mode: str, model: str = "") -> str:
    return {"demo": "演示规则（非模型）", "ollama": f"本机 Qwen（{model}）", "claude": f"API（{model}）"}.get(mode, mode)


class BaseLLM:
    mode = "base"
    model = ""
    is_model = True  # False 表示规则/预置响应，其结果不能当作模型能力

    @property
    def provider_label(self) -> str:
        return provider_label_for(self.mode, self.model)

    def classify(self, doc_name: str, ext: str, doc_text: str) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def translate(self, items: list[dict], src_lang: str, tgt_lang: str, glossary: list[dict]) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def extract(self, template_key: str, doc_meta: dict, blocks: list, chunk_info: str = "") -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def repair_citations(self, doc_meta: dict, failed: list[dict], blocks: list) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def risk_clues(self, doc_meta: dict, blocks: list) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def expert_reasons(self, query: str, candidates: list[dict]) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def ocr_image(self, png: bytes) -> LLMResult:
        raise LLMError("not_supported", f"{self.provider_label} 不提供识图（OCR 后备）能力")


def get_llm(settings: Settings, mode: str | None = None) -> BaseLLM:
    mode = (mode or settings.mode or "demo").lower()
    if mode == "real":  # 旧名称，等同 claude
        mode = "claude"
    if mode == "claude":
        from .openai_compat import OpenAICompatLLM, api_format
        from .real import AnthropicLLM

        if api_format() == "openai":  # 地址是 OpenAI 兼容的 chat/completions（多数中转站、DeepSeek 官方）
            return OpenAICompatLLM(settings)
        return AnthropicLLM(settings)  # 缺少密钥时抛出 LLMError("no_api_key")
    if mode == "ollama":
        from .ollama import OllamaLLM

        return OllamaLLM(settings)
    if mode == "demo":
        from .demo import DemoLLM

        return DemoLLM(settings)
    raise LLMError("bad_mode", f"未知运行模式: {mode}（可选 demo / ollama / claude）")
