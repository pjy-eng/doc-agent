"""第 ⑤ 步立项/报价/脱敏沉淀（流程中已没有两级审批）。

用真实的 CaseStore、build_case_view、TalentStore、match_experts（TF-IDF 嵌入，不依赖 Ollama）；不使用模型。
"""
import json
from pathlib import Path

import pytest
from helpers import make_case, make_doc, make_fact

from docagent.caseview import build_case_view
from docagent.models import TalentMatchResult, TalentRecommendation
from docagent.rag import MatchCriteria, TalentStore, TfidfEmbedder, match_experts
from docagent.reports import report_status
from docagent.templates import load_glossary
from docagent.workflow import (WorkflowError, archive_case, archive_preview, authorize_archive, auto_scrub, deidentify, estimate_quote,
                               find_leaks, load_rates, project_state, register_project, scan_residuals, select_team, step_status)

SEED = Path(__file__).resolve().parents[1] / "samples" / "talent"
TARGET, REP, USCC, REF = "上海恒远智能科技有限公司", "张伟明", "91310115MA1H8K2X6P", "（2025）沪0199民初12345号"
CLIENT, YQ, LIDA = "韩光投资株式会社", "杭州远桥投资合伙企业（有限合伙）", "苏州立达精密机械有限公司"
CID = "CWF00001"


@pytest.fixture
def talent(tmp_path):
    s = TalentStore(tmp_path / "talent")
    s.ensure_seeded(SEED)
    return s


def _rec(talent, title, rank):
    e = next(x for x in talent.experts() if x["title"] == title)
    return TalentRecommendation(employee_id=e["employee_id"], name=e["name"], title=e["title"], score=0.9 - rank / 10, rank=rank, load=e["load"],
                                languages=e["languages"])


@pytest.fixture
def case(store, talent):
    c = make_case(CID, title="恒远科技收购尽调", client_language="ko")
    c.documents = [make_doc("D1", "股权转让协议.docx", "contract"), make_doc("D2", "营业执照.pdf", "entity_cert"), make_doc("D3", "民事判决书.pdf", "litigation")]
    c.facts = [
        make_fact("D2", "party", f"{TARGET}（目标公司）", entity=TARGET, role="目标公司", reg_no=USCC),
        make_fact("D2", "entity_id", f"{TARGET}：{USCC}", entity=TARGET, reg_no=USCC),
        make_fact("D2", "legal_rep", f"{TARGET}：{REP}", quote=f"法定代表人：{REP}", entity=TARGET, role="法定代表人"),
        make_fact("D1", "party", f"{YQ}（转让方）", entity=YQ, role="转让方"),
        make_fact("D1", "party", f"{CLIENT}（委托人）", entity=CLIENT, role="委托人"),
        make_fact("D3", "party", f"{LIDA}（原告）", entity=LIDA, role="原告"),
        make_fact("D3", "case_ref", REF, case_ref=REF),
        make_fact("D1", "doc_topic", "股权转让协议"),
    ]
    store.create_case(c)
    c.talent_match = TalentMatchResult(method="测试", fingerprint="fp1",
                                       recommendations=[_rec(talent, "Partner", 1), _rec(talent, "Manager", 2)])
    c.talent_match.selected_team_ids = [r.employee_id for r in c.talent_match.recommendations]
    store.save_case(c)
    return store.load_case(CID)


def view_of(store):
    return build_case_view(store.load_case(CID), store)


def test_legacy_note_team_is_migrated():
    tm = TalentMatchResult(review={"note": "E001,E004"})
    assert tm.selected_team_ids == ["E001", "E004"] and tm.review.note == ""


def test_report_confirmed_only_after_project(case, store):
    c, v = store.load_case(CID), view_of(store)
    assert [report_status(c, k, v)[0] for k in ("internal", "client")] == ["draft", "draft"]
    register_project(store, CID, None, "李负责人")
    c = store.load_case(CID)
    assert [report_status(c, k, v)[0] for k in ("internal", "client")] == ["approved", "approved"]
    assert "李负责人" in report_status(c, "internal", v)[1]
    select_team(store, CID, c.talent_match.selected_team_ids[:1], "李负责人")
    assert report_status(store.load_case(CID), "internal", v)[0] == "invalidated"


# ---------------------------------------------------------------- 立项与报价
def test_quote_math():
    lines, total = estimate_quote([{"title": "Partner"}, {"title": "Manager"}], load_rates())
    assert total == 12 * 900000 + 80 * 450000 == 46_800_000
    by = {x.role: x for x in lines}
    assert by["Partner"].people == 1 and by["Partner"].hours == 12 and by["Partner"].amount == 10_800_000
    assert by["Manager"].amount == 36_000_000
    lines2, total2 = estimate_quote([{"title": "Analyst"}, {"title": "Analyst"}], load_rates())
    assert total2 == 2 * 120 * 250000 and lines2[0].people == 2 and lines2[0].hours == 240


def test_quote_rates_are_labelled_illustrative_and_unknown_titles_are_not_priced():
    cfg = load_rates()
    assert cfg["currency"] == "KRW" and cfg["note"] == "仅为示意的虚构费率"
    lines, total = estimate_quote([{"title": "Partner"}, {"title": "Intern"}], cfg)
    assert total == 12 * 900000
    intern = next(x for x in lines if x.role == "Intern")
    assert intern.amount == 0 and "费率表" in intern.note


def test_register_project_needs_no_approval_and_uses_the_saved_team(case, store):
    ids = [r.employee_id for r in case.talent_match.recommendations]
    p = register_project(store, CID, None, "李负责人")  # 不需要审批；默认用已保存的拟组队
    assert p.project_code == "DD-2026-0001" and p.team_ids == ids and p.quote_total == 12 * 900000 + 80 * 450000
    assert p.currency == "KRW" and "仅为示意" in p.note
    saved = store.load_case(CID).project
    assert saved.project_code == p.project_code and [m["employee_id"] for m in saved.team] == ids
    assert any(r.target_type == "project" for r in store.load_case(CID).reviews)
    assert project_state(store.load_case(CID), view_of(store))["status"] == "valid"
    with pytest.raises(WorkflowError, match="一致"):
        register_project(store, CID, ids[:1], "李负责人")
    select_team(store, CID, ids[:1], "王负责人")  # 立项后换人 → 立项快照失效
    st = project_state(store.load_case(CID), view_of(store))
    assert st["status"] == "stale" and st["reasons"]
    assert any(r.target_type == "team" for r in store.load_case(CID).reviews)  # 换人留痕


def test_register_project_team_must_come_from_recommendations(case, store, talent):
    other = next(e["employee_id"] for e in talent.experts() if e["employee_id"] not in {r.employee_id for r in case.talent_match.recommendations})
    with pytest.raises(WorkflowError, match="推荐"):
        register_project(store, CID, [other], "李负责人")
    c = store.load_case(CID)
    c.talent_match.selected_team_ids = []
    store.save_case(c)
    with pytest.raises(WorkflowError, match="至少"):
        register_project(store, CID, [], "李负责人")


# ---------------------------------------------------------------- 脱敏与沉淀
def _after_project(store):
    c = store.load_case(CID)
    register_project(store, CID, [r.employee_id for r in c.talent_match.recommendations], "李合伙人")
    return store.load_case(CID)


def test_deidentify_removes_names_and_ids(case, store):
    c = _after_project(store)
    d = deidentify(c, view_of(store), load_glossary(store.case_dir(CID)))
    text = json.dumps(d["card"], ensure_ascii=False)
    for secret in (TARGET, CLIENT, YQ, LIDA, REP, USCC, REF, "Hengyuan", "Hanbit"):
        assert secret not in text, secret
    assert d["leaks"] == [] and d["replacements"]
    pairs = {r["from"]: r["to"] for r in d["replacements"]}
    assert pairs[TARGET] == "某中国智能制造企业" and pairs[CLIENT] == "某韩国投资机构"
    assert REP in pairs and USCC in pairs and REF in pairs
    assert TARGET in d["before_summary"] and TARGET not in d["card"]["summary"]  # 界面并排展示脱敏前后
    assert d["card"]["team"] == c.project.team_ids and d["card"]["year"] == 2026 and d["card"]["jurisdiction"] == "中国"
    assert d["card"]["industry"] == "智能制造" and set(d["card"]["dimensions"]) <= {"equity", "finance", "operation", "litigation", "compliance"}


def test_deidentify_scrubs_names_inside_risk_titles(case, store):
    c = _after_project(store)
    v = view_of(store)
    v = {**v, "risks": [{"title": f"需核验：{LIDA}诉讼判决，案号 {REF}，代表人 {REP}", "dimension": "litigation", "severity": "high", "category": "litigation"}]}
    d = deidentify(c, v, load_glossary(store.case_dir(CID)))
    for secret in (LIDA, REF, REP):
        assert secret not in d["card"]["summary"]
        assert secret in d["before_summary"]


def test_deidentify_scrubs_every_case_party_even_in_free_text(case, store):
    c = _after_project(store)
    c.facts.append(make_fact("D1", "party", "陌生公司（关联方）", entity="陌生公司", role="关联方"))
    store.save_case(c)
    c = store.load_case(CID)
    v = view_of(store)
    v = {**v, "risks": [{"title": "需核验：陌生公司 与上海 恒远智能科技有限公司（含空格写法）的往来", "dimension": "finance", "severity": "medium",
                         "category": "related_party"}]}
    d = deidentify(c, v, load_glossary(store.case_dir(CID)))
    assert "陌生公司" not in d["card"]["summary"] and "恒远" not in d["card"]["summary"]
    assert d["leaks"] == []


def test_deidentify_handles_width_and_spacing_variants(case, store):
    from docagent.models import RiskFinding

    c = _after_project(store)
    c.risks = [RiskFinding(risk_id="R-X", rule_id="R-LIT", category="litigation", dimension="litigation", title="需核验：编号９１３１０１１５ＭＡ１Ｈ８Ｋ２Ｘ６Ｐ的诉讼",
                           description="d", basis="b", severity="high")]  # 全角写法
    store.save_case(c)
    d = deidentify(store.load_case(CID), view_of(store), load_glossary(store.case_dir(CID)))
    assert "９１３１" not in d["card"]["summary"] and USCC not in d["card"]["summary"] and d["leaks"] == []
    assert "９１３１０１１５" in d["before_summary"]


def test_find_leaks_uses_the_citation_normalisation():
    assert find_leaks("编号９１３１０１１５ＭＡ１Ｈ８Ｋ２Ｘ６Ｐ与上海 恒远智能科技有限公司", [USCC, TARGET, "不在其中"]) == [USCC, TARGET]
    assert find_leaks("某中国智能制造企业", [USCC, TARGET]) == []


def test_archive_refuses_when_deidentification_reports_leaks(case, store, talent, monkeypatch):
    import docagent.workflow as wf

    _after_project(store)
    real = wf.deidentify
    monkeypatch.setattr(wf, "deidentify", lambda *a, **k: {**real(*a, **k), "leaks": [TARGET]})
    n = len(talent.cases())
    with pytest.raises(WorkflowError, match="脱敏"):
        archive_case(store, talent, CID, True, "李合伙人")
    assert len(talent.cases()) == n and store.load_case(CID).project.archived_as == ""


def test_archive_requires_authorization_and_adds_to_library(case, store, talent):
    c = _after_project(store)
    n = len(talent.cases())
    with pytest.raises(WorkflowError, match="授权"):
        archive_case(store, talent, CID, False, "李合伙人")
    assert len(talent.cases()) == n
    lib = archive_case(store, talent, CID, True, "李合伙人")
    assert lib == f"LIB-{n + 1:03d}" and len(talent.cases()) == n + 1
    card = talent.cases()[-1]
    assert card["case_id"] == lib and TARGET not in json.dumps(card, ensure_ascii=False)
    saved = store.load_case(CID).project
    assert saved.archived_as == lib and saved.archived_by == "李合伙人"
    # 写入后，下次检索能召回这个案例
    view = view_of(store)
    res = match_experts(store.load_case(CID), view, talent, TfidfEmbedder(), MatchCriteria(), None, {})
    assert lib in [r["record_id"] for r in res.recalled]


def test_archive_requires_project_and_is_not_repeated(case, store, talent):
    with pytest.raises(WorkflowError, match="立项"):
        archive_case(store, talent, CID, True, "李合伙人")
    c = store.load_case(CID)
    register_project(store, CID, [r.employee_id for r in c.talent_match.recommendations], "李合伙人")
    archive_case(store, talent, CID, True, "李合伙人")
    n = len(talent.cases())
    with pytest.raises(WorkflowError, match="已沉淀"):
        archive_case(store, talent, CID, True, "李合伙人")
    assert len(talent.cases()) == n


def test_library_lives_in_the_shared_talent_dir_not_in_the_case_dir(case, store, talent):
    _after_project(store)
    archive_case(store, talent, CID, True, "李合伙人")
    assert not list(store.case_dir(CID).rglob("case_library.json"))
    assert (talent.root / "case_library.json").exists() and store.case_dir(CID) not in talent.root.parents


def test_archive_refused_when_team_changed_after_project_and_nothing_written(case, store, talent):
    _after_project(store)
    select_team(store, CID, store.load_case(CID).talent_match.selected_team_ids[:1], "王负责人")
    n = len(talent.cases())
    with pytest.raises(WorkflowError, match="重新确认立项"):
        archive_case(store, talent, CID, True, "李合伙人")
    assert len(talent.cases()) == n and store.load_case(CID).project.archived_as == ""


def test_auto_scrub_removes_leaks_and_suspected_names(case, store):
    c = _after_project(store)
    v, g = view_of(store), load_glossary(store.case_dir(CID))
    text, removed = auto_scrub("某企业与 Hengyuan 及宁波新华精工有限公司往来，联系 13812345678", c, v, g)
    assert "Hengyuan" not in text and "新华精工" not in text and "13812345678" not in text and len(removed) >= 3
    r = scan_residuals(text, c, v, g)
    assert not r["leaks"] and not r["suspected"]


def test_authorize_archive_writes_without_human_review(case, store, talent):
    _after_project(store)
    prev = archive_preview(store.load_case(CID), view_of(store), load_glossary(store.case_dir(CID)))
    assert prev["clean"] and TARGET not in prev["card"]["summary"]
    n = len(talent.cases())
    lib = authorize_archive(store, talent, CID, "李负责人")
    card = talent.cases()[-1]
    assert lib == f"LIB-{n + 1:03d}" and card["case_id"] == lib and "授权写入" in card["deid_status"] and "未逐句人工复核" in card["deid_status"]
    rv = store.load_case(CID).project.deid_review
    assert rv["mode"] == "auto" and rv["by"] == "李负责人"
    assert step_status(store.load_case(CID), view_of(store))[4]["status"] == "done"


def test_step_status_has_five_steps_and_marks_human_actions(case, store):
    st = step_status(store.load_case(CID), view_of(store))
    assert len(st) == 5
    assert st[4]["status"] == "attention" and st[4]["action"] == "确认立项"
    register_project(store, CID, None, "李负责人")
    assert step_status(store.load_case(CID), view_of(store))[4]["action"] == "授权写入"
    assert len(step_status(None, None)) == 5


def test_archive_blocks_injected_residuals_and_records_review(case, store, talent):
    _after_project(store)
    d = deidentify(store.load_case(CID), view_of(store), load_glossary(store.case_dir(CID)))
    assert d["card"]["deid_status"] == "待人工复核的脱敏草稿" and "已脱敏" not in d["card"]["summary"]
    n = len(talent.cases())
    for bad in (d["card"]["summary"] + " Hengyuan 的供应商", d["card"]["summary"] + " 远桥 关联", d["card"]["summary"] + " 联系 13812345678"):
        with pytest.raises(WorkflowError, match="可识别"):
            archive_case(store, talent, CID, True, "李合伙人", summary=bad)
    sus = d["card"]["summary"] + " 另与宁波新华精工有限公司有往来"
    with pytest.raises(WorkflowError, match="疑似"):
        archive_case(store, talent, CID, True, "李合伙人", summary=sus)
    assert len(talent.cases()) == n
    edited = d["card"]["summary"] + "（复核人补充：交易背景已泛化）"
    lib = archive_case(store, talent, CID, True, "李合伙人", summary=edited)
    card = talent.cases()[-1]
    assert card["case_id"] == lib and card["summary"] == edited and "人工复核通过" in card["deid_status"]
    assert card["stage"].startswith("接案阶段") and card["findings_status"].startswith("待核验")
    rv = store.load_case(CID).project.deid_review
    assert rv["edited"] and rv["by"] == "李合伙人" and rv["draft"] == d["card"]["summary"]


def test_scan_residuals_is_independent_of_the_replacement_table(case, store):
    c = _after_project(store)
    v = view_of(store)
    g = load_glossary(store.case_dir(CID))
    r = scan_residuals("某中国智能制造企业与 Hanbit 及 立达 合作；文件 股权转让协议.docx", c, v, g)
    found = {x["term"] for x in r["leaks"]}
    assert {"Hanbit", "立达", "股权转让协议.docx"} <= found
    assert scan_residuals("某中国智能制造企业的目标公司与某金融机构", c, v, g) == {**scan_residuals("某中国智能制造企业的目标公司与某金融机构", c, v, g)}
    assert scan_residuals("某中国智能制造企业的目标公司与某金融机构", c, v, g)["leaks"] == []
