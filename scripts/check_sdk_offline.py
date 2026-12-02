"""离线核对真实模型模式的 SDK 调用形状（不联网、不需要真实密钥）。

做法：用 httpx.MockTransport 替换 Anthropic 客户端的网络层，拦截 AnthropicLLM 发出的请求，
检查请求体字段，并返回一个伪造的响应，确认本项目能解析 SDK 的返回对象并做 Schema 校验与重试。

注意：这只证明“本项目代码与已安装 SDK 的接口一致”，不能证明真实 API 会接受该请求、
模型名可用或输出质量。真实调用需要配置 ANTHROPIC_API_KEY 后另行验证（见 README）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx2 as httpx  # anthropic SDK 2.x 使用 httpx2 作为 HTTP 层

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402

from docagent.config import get_settings  # noqa: E402
from docagent.llm.real import AnthropicLLM  # noqa: E402

captured: list[dict] = []
replies: list[str] = []


def handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    captured.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
    text = replies.pop(0)
    return httpx.Response(200, json={
        "id": "msg_offline_check", "type": "message", "role": "assistant", "model": body["model"],
        "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7},
    })


def make_llm(fallback: str) -> AnthropicLLM:
    s = get_settings(mode="real", refusal_fallback=fallback, llm_max_retries=1)
    import os
    os.environ.setdefault("ANTHROPIC_API_KEY", "sk-offline-placeholder")  # 仅用于构造客户端，请求不会离开本机
    llm = AnthropicLLM(s)
    llm.client = anthropic.Anthropic(api_key="sk-offline-placeholder", base_url="https://offline.invalid",
                                     http_client=httpx.Client(transport=httpx.MockTransport(handler)), max_retries=0)
    return llm


def main() -> int:
    results = []

    # 1) 默认路径：beta.messages.create + server-side fallback
    llm = make_llm("default")
    replies.append(json.dumps({"category": "contract", "template": "contract", "confidence": 0.9, "reason": "标题为股权转让协议", "language": "zh"}))
    r = llm.classify("合同.docx", "docx", "股权转让协议 甲方……")
    req = captured[-1]
    results.append(("beta 路径：请求发往 /v1/messages", req["url"].endswith("/v1/messages?beta=true") or "/v1/messages" in req["url"], req["url"]))
    results.append(("beta 路径：带 anthropic-beta 头", "server-side-fallback" in req["headers"].get("anthropic-beta", ""), req["headers"].get("anthropic-beta")))
    results.append(("请求体含 output_config.format=json_schema", req["body"].get("output_config", {}).get("format", {}).get("type") == "json_schema", ""))
    results.append(("请求体未带 temperature", "temperature" not in req["body"], ""))
    results.append(("返回解析并通过 Schema 校验", r.data["category"] == "contract" and r.input_tokens == 11, str(r.data)))

    # 2) 关闭 fallback：普通 messages.create
    llm = make_llm("off")
    replies.append(json.dumps({"category": "financial", "template": "financial", "confidence": 0.8, "reason": "管理层报表", "language": "en"}))
    r = llm.classify("FY2025.docx", "docx", "Management Accounts")
    req = captured[-1]
    results.append(("普通路径：无 beta 头", "anthropic-beta" not in req["headers"], ""))
    results.append(("普通路径：解析成功", r.data["category"] == "financial", ""))

    # 3) 第一次输出不合 Schema → 追加纠正消息后重试成功
    replies.extend(["不是 JSON", json.dumps({"category": "other", "template": "generic", "confidence": 0.3, "reason": "无法判断", "language": "unknown"})])
    r = llm.classify("x.txt", "txt", "……")
    req = captured[-1]
    roles = [m["role"] for m in req["body"]["messages"]]
    results.append(("Schema 失败后带纠正消息重试", r.attempts == 2 and roles == ["user", "assistant", "user"], f"attempts={r.attempts}, roles={roles}"))

    w = max(len(n) for n, _, _ in results)
    for n, ok, d in results:
        print(f"{'PASS' if ok else 'FAIL'}  {n.ljust(w)}  {d or ''}")
    print("\n说明：以上是离线接口核对（MockTransport），没有向任何服务发送请求；真实 API 调用尚未验证。")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
