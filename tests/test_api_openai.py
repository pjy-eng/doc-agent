"""API 模式的 OpenAI 兼容格式（/v1/chat/completions）：中转站和 DeepSeek 官方常用。用本机假服务器，不访问外网。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from docagent.config import get_settings
from docagent.llm import get_llm
from docagent.llm.openai_compat import OpenAICompatLLM, api_format, chat_url, models_url

OK = {"category": "entity_cert", "confidence": 0.9, "template": "entity_cert", "reason": "营业执照", "language": "zh"}


class Stub:
    def __init__(self):
        self.responses, self.requests, self.paths, self.headers = [], [], [], []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                stub.paths.append(self.path)
                self._send(200, {"data": [{"id": "deepseek-v4.1-flash"}, {"id": "deepseek-v4.1-pro"}, {"id": "gpt-x"}]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                stub.requests.append(json.loads(self.rfile.read(n)))
                stub.paths.append(self.path)
                stub.headers.append(dict(self.headers))
                code, data = stub.responses.pop(0)
                self._send(code, data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, text, finish="stop"):
        self.responses.append((200, {"model": "deepseek-v4.1-flash", "choices": [{"message": {"role": "assistant", "content": text},
                                                                                    "finish_reason": finish}],
                                     "usage": {"prompt_tokens": 40, "completion_tokens": 10}}))


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", s.url + "/v1/chat/completions")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.delenv("LLM_API_FORMAT", raising=False)
    yield s
    s.server.shutdown()


def _llm(model="deepseek-v4.1-flash"):
    return get_llm(get_settings(mode="claude", model=model, llm_max_retries=1))


def test_format_is_detected_from_address(monkeypatch):
    for url, fmt in [("https://eazydata.org/v1/chat/completions", "openai"), ("https://eazydata.org/v1", "openai"),
                     ("https://api.deepseek.com/anthropic", "anthropic"), ("https://api.anthropic.com", "anthropic")]:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        assert api_format() == fmt, url
    monkeypatch.setenv("LLM_API_FORMAT", "openai")
    assert api_format() == "openai"
    assert chat_url("https://x.org/v1") == chat_url("https://x.org") == "https://x.org/v1/chat/completions"
    assert models_url("https://x.org/v1/chat/completions") == "https://x.org/v1/models"


def test_chat_completions_request_and_parsing(stub):
    stub.reply("```json\n" + json.dumps(OK, ensure_ascii=False) + "\n```")
    llm = _llm()
    assert isinstance(llm, OpenAICompatLLM)
    r = llm.classify("营业执照.txt", ".txt", "营业执照")
    assert r.data["category"] == "entity_cert" and r.input_tokens == 40 and r.attempts == 1
    req = stub.requests[0]
    assert stub.paths[0] == "/v1/chat/completions" and stub.headers[0]["Authorization"] == "Bearer sk-test"
    assert req["model"] == "deepseek-v4.1-flash" and req["messages"][0]["role"] == "system"
    assert "JSON Schema" in req["messages"][1]["content"] and req["response_format"] == {"type": "json_object"}


def test_drops_json_mode_when_unsupported_and_retries_bad_json(stub):
    stub.responses.append((400, {"error": {"message": "response_format is not supported"}}))
    stub.reply('{"category": "营业执照"}')
    stub.reply(json.dumps(OK))
    r = _llm().classify("营业执照.txt", ".txt", "营业执照")
    assert r.attempts == 2 and "response_format" not in stub.requests[1]
    assert stub.requests[2]["messages"][-1]["content"].startswith("上一次输出未通过校验")


def test_wrong_model_name_lists_available_models(stub, monkeypatch):
    import server
    monkeypatch.setattr(server, "PUBLIC_DEMO", False)
    monkeypatch.setenv("LLM_MODEL", "deepseek4.1-flash")
    stub.responses.append((404, {"error": {"message": "model not found"}}))
    with pytest.raises(ValueError) as e:
        server._test_engine("claude")
    msg = str(e.value)
    assert "404" in msg and "model not found" in msg and "deepseek-v4.1-flash" in msg and "gpt-x" not in msg
    # 中转站用 503 + model_not_found 表示没有这个模型：不重试，直接给出可用模型
    stub.responses.append((503, {"error": {"code": "model_not_found", "message": "No channel for model deepseek4.1-flash"}}))
    with pytest.raises(ValueError) as e:
        server._test_engine("claude")
    assert "503" in str(e.value) and "deepseek-v4.1-pro" in str(e.value) and len(stub.requests) == 2
