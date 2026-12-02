from __future__ import annotations

import json

from docagent import service
from docagent.config import get_settings
from docagent.storage import CaseStore
from scripts.precompute_demo import generate
from server import WEB, _precomputed_manifest


def test_standalone_frontend_has_all_six_steps():
    html = (WEB / "index.html").read_text("utf-8")
    js = (WEB / "app.js").read_text("utf-8")
    assert 'id="content"' in html
    assert 'src="/assets/app.js"' in html
    for title in ("客户上传资料", "Agent 自动处理", "补件与分析", "RAG 专家匹配", "人工审批", "执行与沉淀"):
        assert title in js


def test_precompute_demo_mode_and_load(tmp_path, monkeypatch):
    out, work = tmp_path / "precomputed", tmp_path / "work-data"
    generate("demo", out, work)
    manifest = json.loads((out / "manifest.json").read_text("utf-8"))
    assert manifest["mode"] == "demo"
    assert manifest["provider"] == "演示规则（非模型）"

    target = CaseStore(get_settings(mode="demo", data_dir=tmp_path / "target-data"))
    assert service.load_precomputed(target, out) == "CKDEMO01"
    case = target.load_case("CKDEMO01")
    assert len(case.rounds) == 2
    assert {"lead", "partner"} <= set(case.approvals)
    assert case.project is not None
    assert case.talent_match is not None
    assert (target.root / "talent" / "experts.json").is_file()


def test_precomputed_manifest_is_honest_without_qwen_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr("server.PROJECT_ROOT", tmp_path)
    result = _precomputed_manifest()
    assert result["mode"] == "unknown"
