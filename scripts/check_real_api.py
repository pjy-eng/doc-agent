"""真实模型最小调用验证：只发送一次分类请求（一段虚构短文本），打印结果与 token 用量。

用法：  ANTHROPIC_API_KEY=... .venv/bin/python scripts/check_real_api.py
会把下面这段虚构文本发送到 Anthropic API（或 ANTHROPIC_BASE_URL 指定的地址）。不会发送任何案件文件。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docagent.config import get_settings  # noqa: E402
from docagent.llm.base import LLMError  # noqa: E402

SAMPLE = "股权转让协议（虚构样例）\n甲方（转让方）：杭州远桥投资合伙企业（有限合伙）\n乙方（受让方）：Pacific Bridge Capital Limited"


def main() -> int:
    s = get_settings(mode="real")
    if not s.has_api_key:
        print("未配置 ANTHROPIC_API_KEY：真实模型调用无法验证（演示模式不受影响）。")
        return 2
    from docagent.llm.real import AnthropicLLM
    print(f"发送到：{s.api_host}　模型：{s.model}　effort：{s.effort}　超时：{s.llm_timeout_s:.0f}s")
    try:
        r = AnthropicLLM(s).classify("股权转让协议_虚构.docx", "docx", SAMPLE)
    except LLMError as e:
        print(f"FAIL  {e.kind}: {e}")
        return 1
    print(f"PASS  返回 {r.data}")
    print(f"      模型 {r.model}　输入 {r.input_tokens} / 输出 {r.output_tokens} tokens　尝试 {r.attempts} 次　耗时 {r.latency_ms} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
