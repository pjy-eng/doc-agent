"""运行配置：全部来自环境变量 / .env，密钥不写入源码与日志。"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:  # .env 可选
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env", override=False)
except Exception:  # pragma: no cover
    pass


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    # 运行模式：demo（规则 + 预置响应，不调用任何模型）/ ollama（本机 Qwen）/ claude（Claude API，旧名 real）
    mode: str = field(default_factory=lambda: os.getenv("AGENT_MODE", "demo").strip().lower())
    model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "claude-opus-5-5"))
    effort: str = field(default_factory=lambda: os.getenv("LLM_EFFORT", "low"))
    refusal_fallback: str = field(default_factory=lambda: os.getenv("ANTHROPIC_REFUSAL_FALLBACK", "default"))
    llm_timeout_s: float = field(default_factory=lambda: _float("LLM_TIMEOUT_SECONDS", 90.0))
    llm_max_retries: int = field(default_factory=lambda: _int("LLM_MAX_RETRIES", 2))
    llm_max_tokens: int = field(default_factory=lambda: _int("LLM_MAX_TOKENS", 12000))
    # 价格未配置时只记录 token，不输出费用
    price_in_per_mtok: float | None = field(default_factory=lambda: _float("LLM_PRICE_INPUT_PER_MTOK", -1) if os.getenv("LLM_PRICE_INPUT_PER_MTOK") else None)
    price_out_per_mtok: float | None = field(default_factory=lambda: _float("LLM_PRICE_OUTPUT_PER_MTOK", -1) if os.getenv("LLM_PRICE_OUTPUT_PER_MTOK") else None)

    # 本机 Ollama：默认只访问 localhost，文本和图片不离开这台电脑（除非把 OLLAMA_URL 改成远程地址）
    ollama_url: str = field(default_factory=lambda: os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/"))
    ollama_model: str = field(default_factory=lambda: os.getenv("OLLAMA_MODEL", "qwen3-vl:8b-instruct"))
    ollama_embed_model: str = field(default_factory=lambda: os.getenv("OLLAMA_EMBED_MODEL", "qwen3-embedding:0.6b"))
    ollama_num_ctx: int = field(default_factory=lambda: _int("OLLAMA_NUM_CTX", 16384))
    ollama_timeout_s: float = field(default_factory=lambda: _float("OLLAMA_TIMEOUT_SECONDS", 600.0))

    max_agent_steps: int = field(default_factory=lambda: _int("MAX_AGENT_STEPS", 400))
    tool_max_retries: int = field(default_factory=lambda: _int("TOOL_MAX_RETRIES", 1))
    ocr_timeout_s: float = field(default_factory=lambda: _float("OCR_TIMEOUT_SECONDS", 90.0))
    ocr_langs: str = field(default_factory=lambda: os.getenv("OCR_LANGS", "chi_sim+eng"))
    tesseract_cmd: str = field(default_factory=lambda: os.getenv("TESSERACT_CMD", "tesseract"))
    translate_chunk_chars: int = field(default_factory=lambda: _int("TRANSLATE_CHUNK_CHARS", 1500))
    extract_chunk_chars: int = field(default_factory=lambda: _int("EXTRACT_CHUNK_CHARS", 6000))
    max_upload_mb: int = field(default_factory=lambda: _int("MAX_UPLOAD_MB", 30))

    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", str(PROJECT_ROOT / "data"))))
    # 演示：在一条抽取结果上模拟“模型返回错误页码/无法核实的摘录”，用于展示引用校验
    demo_inject_citation_faults: bool = field(default_factory=lambda: os.getenv("DEMO_INJECT_CITATION_FAULTS", "true").lower() == "true")

    @property
    def has_api_key(self) -> bool:
        return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))

    @property
    def api_host(self) -> str:
        base = os.getenv("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
        return urlparse(base).netloc or base

    def tesseract_path(self) -> str | None:
        return shutil.which(self.tesseract_cmd)

    def limits(self) -> dict:
        return {
            "max_agent_steps": self.max_agent_steps,
            "tool_max_retries": self.tool_max_retries,
            "llm_max_retries": self.llm_max_retries,
            "llm_timeout_s": self.llm_timeout_s,
            "ocr_timeout_s": self.ocr_timeout_s,
        }


def get_settings(**overrides) -> Settings:
    s = Settings()
    for k, v in overrides.items():
        setattr(s, k, v)
    return s
