import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import pytest
from PIL import Image

from docagent import service
from docagent.config import get_settings
from docagent.llm import LLMError, get_llm
from docagent.llm.base import LLMResult
from docagent.llm.demo import DemoLLM
from docagent.llm.ollama import OllamaLLM


class Stub:
    def __init__(self):
        self.responses: list[tuple[int, dict]] = []
        self.requests: list[dict] = []
        self.paths: list[str] = []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                stub.requests.append(body)
                stub.paths.append(self.path)
                code, data = stub.responses.pop(0) if stub.responses else (500, {"error": "no queued response"})
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_POST = _reply
            do_GET = _reply

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def queue(self, code: int, data: dict):
        self.responses.append((code, data))

    def chat(self, content: dict | str, pin: int = 50, pout: int = 20):
        self.queue(200, {"message": {"role": "assistant", "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)},
                         "prompt_eval_count": pin, "eval_count": pout, "done_reason": "stop"})


@pytest.fixture
def ollama_stub():
    s = Stub()
    yield s
    s.server.shutdown()


def settings_for(stub, tmp_path=None, **kw):
    return get_settings(mode="ollama", ollama_url=stub.url, llm_max_retries=1, ollama_timeout_s=5,
                        **({"data_dir": tmp_path} if tmp_path else {}), **kw)


CLS = {"category": "contract", "confidence": 0.9, "template": "contract", "reason": "协议", "language": "zh"}


def test_classify_sends_schema_and_parses(ollama_stub):
    ollama_stub.chat(CLS)
    r = OllamaLLM(settings_for(ollama_stub)).classify("a.docx", ".docx", "股权转让协议")
    body = ollama_stub.requests[-1]
    assert ollama_stub.paths[-1] == "/api/chat" and body["stream"] is False
    assert body["format"]["type"] == "object" and body["options"]["temperature"] == 0
    assert body["model"] == "qwen3-vl:8b-instruct"
    assert r.data["category"] == "contract" and r.input_tokens == 50 and r.output_tokens == 20


def test_invalid_json_retries_with_correction(ollama_stub):
    ollama_stub.chat("不是JSON")
    ollama_stub.chat(CLS)
    r = OllamaLLM(settings_for(ollama_stub)).classify("a.docx", ".docx", "股权转让协议")
    assert r.attempts == 2
    assert [m["role"] for m in ollama_stub.requests[-1]["messages"]] == ["system", "user", "assistant", "user"]


def test_model_missing_is_fatal(ollama_stub):
    ollama_stub.queue(404, {"error": "model 'qwen3-vl:8b-instruct' not found"})
    with pytest.raises(LLMError) as e:
        OllamaLLM(settings_for(ollama_stub)).classify("a.docx", ".docx", "x")
    assert e.value.kind == "model_not_found"


def test_unreachable_is_fatal():
    s = get_settings(mode="ollama", ollama_url="http://127.0.0.1:1", llm_max_retries=0, ollama_timeout_s=2)
    with pytest.raises(LLMError) as e:
        OllamaLLM(s).classify("a.docx", ".docx", "x")
    assert e.value.kind == "ollama_unreachable"


def test_get_llm_modes(tmp_settings, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    assert get_llm(tmp_settings, "demo").is_model is False
    assert isinstance(get_llm(tmp_settings, "ollama"), OllamaLLM)
    with pytest.raises(LLMError) as e:
        get_llm(tmp_settings, "real")
    assert e.value.kind == "no_api_key"


def test_provider_labels(tmp_settings):
    assert get_llm(tmp_settings, "demo").provider_label == "演示规则（非模型）"
    assert get_llm(tmp_settings, "ollama").provider_label == "本机 Qwen（qwen3-vl:8b-instruct）"


def test_ocr_image_sends_base64_image(ollama_stub):
    ollama_stub.chat({"lines": ["营业执照", "注册资本 人民币5,000万元"]})
    r = OllamaLLM(settings_for(ollama_stub)).ocr_image(b"\x89PNG fake")
    msg = ollama_stub.requests[-1]["messages"][-1]
    assert len(msg["images"]) == 1 and "5,000万" in r.data["lines"][1]


class VisionFake(DemoLLM):
    """规则 + 假的识图能力：只用来验证 Agent 的 OCR 后备分支。"""
    mode = "ollama"
    is_model = True
    model = "fake-vl"

    def ocr_image(self, png: bytes) -> LLMResult:
        return LLMResult(data={"lines": ["营业执照", "名称：上海恒远智能科技有限公司", "注册资本：人民币5,000万元"]},
                         provider="fake", model="fake-vl")


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (200, 80), "white").save(buf, "PNG")
    return buf.getvalue()


def test_agent_ocr_falls_back_to_vl_when_tesseract_missing(store, tmp_settings):
    s = get_settings(mode="ollama", data_dir=tmp_settings.data_dir, tesseract_cmd="no-such-binary")
    c = service.create_case(store, "t")
    service.add_files(store, c.case_id, [("执照.png", _png_bytes())])
    service.run_agent(store, c.case_id, s, llm=VisionFake(s))
    d = store.load_case(c.case_id).documents[0]
    assert "ocr_qwen_vl" in d.parse_method and d.is_active()
    assert store.load_blocks(c.case_id, d.doc_id)


def test_agent_stops_on_ollama_unreachable(store, tmp_settings):
    s = get_settings(mode="ollama", data_dir=tmp_settings.data_dir, ollama_url="http://127.0.0.1:1",
                     llm_max_retries=0, ollama_timeout_s=2)
    c = service.create_case(store, "t")
    service.add_files(store, c.case_id, [("说明.txt", "股权转让协议\n甲方：某公司".encode())])
    run = service.run_agent(store, c.case_id, s)
    case = store.load_case(c.case_id)
    assert run.status == "failed" and "Ollama" in run.error
    assert not [f for f in case.facts if f.origin == "demo_rules"]


def test_ollama_status_lists_models(ollama_stub):
    ollama_stub.queue(200, {"models": [{"name": "qwen3-vl:8b-instruct"}, {"name": "qwen3-embedding:0.6b"}]})
    from docagent.llm.ollama import ollama_status

    st = ollama_status(settings_for(ollama_stub))
    assert st["reachable"] and st["chat_model_ok"] and st["embed_model_ok"] and ollama_stub.paths[-1] == "/api/tags"
    ollama_stub.queue(200, {"models": [{"name": "llama3:latest"}]})
    st = ollama_status(settings_for(ollama_stub))
    assert st["reachable"] and not st["chat_model_ok"]
    assert not ollama_status(get_settings(ollama_url="http://127.0.0.1:1"))["reachable"]


def test_embed_returns_vectors_and_maps_errors(ollama_stub):
    from docagent.llm.ollama import ollama_embed

    ollama_stub.queue(200, {"embeddings": [[0.1, 0.2], [0.3, 0.4]]})
    v = ollama_embed(settings_for(ollama_stub), ["a", "b"])
    assert v == [[0.1, 0.2], [0.3, 0.4]]
    assert ollama_stub.paths[-1] == "/api/embed" and ollama_stub.requests[-1]["input"] == ["a", "b"]
    ollama_stub.queue(404, {"error": "model \"qwen3-embedding:0.6b\" not found"})
    with pytest.raises(LLMError) as e:
        ollama_embed(settings_for(ollama_stub), ["a"])
    assert e.value.kind == "model_not_found"


def test_schema_keeps_field_named_title():
    from docagent.llm.schemas import RiskClueOut, inline_schema, strict_schema

    props = strict_schema(RiskClueOut)["$defs"]["RiskClueItem"]["properties"]
    assert "title" in props and "follow_up" in props
    flat = inline_schema(RiskClueOut)
    assert "$ref" not in json.dumps(flat) and "$defs" not in flat
