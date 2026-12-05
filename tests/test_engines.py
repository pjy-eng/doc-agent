"""新建案例时选择分析模型（本地模型 / API）；本机运行不再接受演示规则；之后的扫描和重新分析沿用案例自己的模型。"""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import server
from docagent import service
from docagent.storage import CaseStore


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    root = tmp_path / "company_files" / "测试科技有限公司"
    root.mkdir(parents=True)
    (root / "营业执照.txt").write_text("营业执照 测试科技有限公司", "utf-8")
    monkeypatch.setenv("COMPANY_FILES_DIR", str(tmp_path / "company_files"))
    monkeypatch.setattr(server, "PUBLIC_DEMO", False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    status = {"reachable": True, "models": [], "chat_model_ok": True, "embed_model_ok": True, "error": ""}
    monkeypatch.setattr(server, "ollama_status", lambda s: dict(status))
    started = []
    monkeypatch.setattr(server, "_start_run", lambda cid, mode, trig: started.append((cid, mode, trig)) or True)
    return {"status": status, "started": started}


def _post(base, path, body):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def base(env):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_engines_report_availability(env, monkeypatch):
    e = server._engines()
    assert set(e) == {"ollama", "claude"} and e["ollama"]["available"] and not e["claude"]["available"]
    env["status"]["reachable"] = False
    assert "没有运行" in server._engines()["ollama"]["detail"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert server._engines()["claude"]["available"]


def test_demo_rules_only_on_public_demo(env, monkeypatch):
    with pytest.raises(ValueError, match="请选择分析模型"):
        server._check_engine("demo")
    monkeypatch.setattr(server, "PUBLIC_DEMO", True)
    server._check_engine("demo")
    assert not server._engines()["claude"]["available"]  # 公开站不能用 API


def test_create_requires_an_available_engine_and_remembers_it(base, env):
    code, r = _post(base, "/api/cases", {"target_company": "测试科技"})
    assert code == 400 and "请选择分析模型" in r["error"]
    code, r = _post(base, "/api/cases", {"target_company": "测试科技", "engine": "claude"})
    assert code == 400 and "API暂时不可用" in r["error"]
    code, r = _post(base, "/api/cases", {"target_company": "测试科技", "engine": "ollama"})
    assert code == 201 and r["run_started"] and env["started"][-1][1:] == ("ollama", "folder")
    _, store = server._context()
    assert store.load_case(r["case_id"]).analysis_mode == "ollama"
    # 重新分析：不带 engine 时沿用案例的模型；带 engine 时切换并记住
    code, _ = _post(base, "/api/run", {"case_id": r["case_id"], "mode": "demo"})
    assert code == 202 and env["started"][-1][1] == "ollama"
    code, err = _post(base, "/api/run", {"case_id": r["case_id"], "engine": "claude"})
    assert code == 400 and store.load_case(r["case_id"]).analysis_mode == "ollama"


def test_old_demo_case_must_pick_a_model_to_rerun(base, env):
    _, store = server._context()
    c = service.create_case(store, "旧案例")
    assert server._case_mode(store, c.case_id, "demo") == "demo"
    code, r = _post(base, "/api/run", {"case_id": c.case_id})
    assert code == 400 and "请选择分析模型" in r["error"]
    code, _ = _post(base, "/api/run", {"case_id": c.case_id, "engine": "ollama"})
    assert code == 202 and store.load_case(c.case_id).analysis_mode == "ollama"
