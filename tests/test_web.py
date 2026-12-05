from __future__ import annotations

import json

from docagent import service
from docagent.config import get_settings
from docagent.storage import CaseStore
from scripts.precompute_demo import generate
from server import WEB, _precomputed_manifest


def test_standalone_frontend_has_all_five_steps():
    html = (WEB / "index.html").read_text("utf-8")
    js = (WEB / "app.js").read_text("utf-8")
    assert 'id="content"' in html
    assert 'src="/assets/app.js"' in html
    for title in ("新建案例", "Agent 自动处理", "补件与分析", "专家匹配", "立项与沉淀"):
        assert title in js
    assert "人工审批" not in js and "/api/approval" not in js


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
    assert not case.approvals and case.target_company and case.source_folder
    assert case.project is not None and case.project.team_ids == case.talent_match.selected_team_ids
    assert case.talent_match is not None
    assert (target.root / "talent" / "experts.json").is_file()


def test_precomputed_manifest_is_honest_without_qwen_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr("server.PROJECT_ROOT", tmp_path)
    result = _precomputed_manifest()
    assert result["mode"] == "unknown"


def test_public_demo_reseeds_demo_case_after_storage_reset(tmp_path, monkeypatch):
    """Render 免费实例没有持久磁盘：重启后公开演示必须自动恢复演示案卷，原件才能继续查看。"""
    import server
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server, "PUBLIC_DEMO", True)
    _, store = server._context("demo")
    assert store.exists("CKDEMO01")
    case = store.load_case("CKDEMO01")
    assert case.documents and all(store.original_path("CKDEMO01", d.stored_name).is_file() for d in case.documents)


def test_local_mode_does_not_auto_seed_demo_case(tmp_path, monkeypatch):
    import server
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server, "PUBLIC_DEMO", False)
    _, store = server._context("demo")
    assert not store.exists("CKDEMO01")


def test_frontend_reports_missing_case_instead_of_corrupt_pdf():
    js = (WEB / "app.js").read_text("utf-8")
    # 原件预览失败时要读取真实 HTTP 状态，404（案件已不在服务器上）不能说成“PDF 损坏”
    assert "originalFailureMessage" in js and "res.status===404" in js
    # 阅读器请求失败时不能把原始 JSON 错误塞进阅读器
    assert "readerFailureHtml" in js
    # 首次加载走 refresh()：网址里的案件不存在时回退到可用案件，而不是报“本地服务连接失败”
    assert "async function init(){try{await refresh()" in js
