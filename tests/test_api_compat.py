"""API 模式：官方 Anthropic 用结构化输出；其他地址（如 DeepSeek 的 Anthropic 兼容接口）走兼容模式。
用本机假服务器模拟 /v1/messages，检查实际发出的请求和对回复的处理，不访问外网。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from docagent.config import get_settings
from docagent.llm.real import AnthropicLLM, json_text, use_compat

OK = {"category": "entity_cert", "confidence": 0.9, "template": "entity_cert", "reason": "营业执照", "language": "zh"}


class Stub:
    def __init__(self):
        self.responses, self.requests, self.paths = [], [], []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                stub.requests.append(json.loads(self.rfile.read(n)))
                stub.paths.append(self.path)
                text = stub.responses.pop(0) if stub.responses else "{}"
                raw = json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": "deepseek-flash",
                                  "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                                  "usage": {"input_tokens": 30, "output_tokens": 12}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", s.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("LLM_API_COMPAT", raising=False)
    monkeypatch.setenv("LLM_API_FORMAT", "anthropic")
    yield s
    s.server.shutdown()


def _llm(**kw):
    return AnthropicLLM(get_settings(mode="claude", model="deepseek-flash", llm_max_retries=1, **kw))


def test_compat_is_chosen_by_address(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    assert not use_compat(get_settings())
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    assert use_compat(get_settings())
    monkeypatch.setenv("LLM_API_COMPAT", "0")
    assert not use_compat(get_settings())


def test_compat_puts_schema_in_prompt_and_skips_claude_only_params(stub):
    stub.responses.append("```json\n" + json.dumps(OK, ensure_ascii=False) + "\n```")
    llm = _llm()
    r = llm.classify("营业执照.txt", ".txt", "营业执照\n统一社会信用代码：X")
    assert llm.compat and r.data["category"] == "entity_cert" and r.provider.startswith("127.0.0.1") and r.attempts == 1
    req = stub.requests[0]
    assert "output_config" not in req and "fallbacks" not in req and "beta" not in stub.paths[0]
    assert "JSON Schema" in req["messages"][0]["content"] and '"category"' in req["messages"][0]["content"]


def test_compat_sends_validation_error_back_and_retries(stub):
    stub.responses += ['{"category": "营业执照"}', "好的：" + json.dumps(OK, ensure_ascii=False)]
    r = _llm().classify("营业执照.txt", ".txt", "营业执照")
    assert r.attempts == 2 and r.data["template"] == "entity_cert"
    retry = stub.requests[1]["messages"]
    assert retry[1] == {"role": "assistant", "content": '{"category": "营业执照"}'} and "未通过校验" in retry[2]["content"]


def test_official_mode_uses_structured_output(stub, monkeypatch):
    monkeypatch.setenv("LLM_API_COMPAT", "0")
    stub.responses.append(json.dumps(OK))
    llm = _llm(refusal_fallback="off")
    llm.classify("营业执照.txt", ".txt", "营业执照")
    req = stub.requests[0]
    assert not llm.compat and req["output_config"]["format"]["type"] == "json_schema"
    assert "JSON Schema" not in req["messages"][0]["content"]


def test_json_text_strips_fences_and_chatter():
    assert json_text('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert json_text('结果如下：{"a": {"b": 2}} 以上') == '{"a": {"b": 2}}'


def test_server_connection_test(stub, monkeypatch):
    import server
    monkeypatch.setattr(server, "PUBLIC_DEMO", False)
    stub.responses.append(json.dumps(OK))
    r = server._test_engine("claude")
    assert r["ok"] and r["compat"] and r["category"] == "entity_cert" and r["tokens"] == 42
    with pytest.raises(ValueError):
        server._test_engine("demo")
