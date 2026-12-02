"""第 ⑤ 步两级人工审批、第 ⑥ 步立项/报价/脱敏沉淀。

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
from docagent.workflow import (LEAD_CHECKS, LEAD_DECISIONS, PARTNER_CHECKS, PARTNER_DECISIONS, WorkflowError, approval_inputs,
                               approval_state, archive_case, deidentify, estimate_quote, find_leaks, load_rates, record_approval,
                               project_state, register_project, scan_residuals, select_team)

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


def lead(store, decision="可行", checks=None, note="", by="王负责人"):
    return record_approval(store, CID, "lead", decision, {k: True for k in LEAD_CHECKS} if checks is None else checks, note, by)


def partner(store, decision="接案", checks=None, note="", by="李合伙人"):
    return record_approval(store, CID, "partner", decision, {k: True for k in PARTNER_CHECKS} if checks is None else checks, note, by)


def approve_both(store):
    lead(store)
    return partner(store)


# ---------------------------------------------------------------- 两级审批
def test_constants_follow_the_one_page_spec():
    assert LEAD_DECISIONS == ["可行", "有条件可行", "不可行"] and PARTNER_DECISIONS == ["接案", "不接", "补充信息后再议"]
    assert LEAD_CHECKS == ["需求范围清楚", "方法可行", "人员可配置", "工期可行"]
    assert PARTNER_CHECKS == ["客户风险可接受", "无未解决的利益冲突", "预算合理", "商业价值充分"]


def test_partner_blocked_before_lead(case, store):
    with pytest.raises(WorkflowError, match="项目负责人"):
        partner(store)
    assert store.load_case(CID).approvals == {}


def test_lead_then_partner_records_who_when_and_fingerprint(case, store):
    approve_both(store)
    c = store.load_case(CID)
    v = view_of(store)
    assert c.approvals["lead"].by == "王负责人" and c.approvals["partner"].by == "李合伙人"
    assert c.approvals["lead"].at and c.approvals["lead"].fingerprint
    st = approval_state(c, v)
    assert st["lead"] == {"status": "valid", "decision": "可行"} and st["partner"] == {"status": "valid", "decision": "接案"}
    assert [r.target_id for r in c.reviews if r.target_type == "approval"] == ["lead", "partner"]  # 审批写入审计记录


def test_rerun_invalidates_approvals(case, store):
    approve_both(store)
    c = store.load_case(CID)
    assert report_status(c, "internal", view_of(store))[0] == "approved"
    c.facts.append(make_fact("D1", "party", "宁波恒信企业管理有限公司（股东）", entity="宁波恒信企业管理有限公司", role="股东"))  # 资料变化 → 指纹变化
    store.save_case(c)
    c2, v2 = store.load_case(CID), view_of(store)
    st = approval_state(c2, v2)
    assert st["lead"]["status"] == "invalidated" and st["partner"]["status"] == "invalidated"
    status, text = report_status(c2, "internal", v2)
    assert status == "invalidated" and "失效" in text and report_status(c2, "client", v2)[0] == "invalidated"
    with pytest.raises(WorkflowError, match="接案"):
        register_project(store, CID, [r.employee_id for r in c2.talent_match.recommendations[:1]], "李合伙人")


def test_changing_selected_team_invalidates_approvals_and_says_why(case, store):
    approve_both(store)
    ids = store.load_case(CID).talent_match.selected_team_ids
    select_team(store, CID, ids[:1], "王负责人")
    st = approval_state(store.load_case(CID), view_of(store))
    assert st["lead"]["status"] == "invalidated" and st["partner"]["status"] == "invalidated"
    assert "拟选团队成员变化" in st["lead"]["reasons"]
    assert any(r.target_type == "team" for r in store.load_case(CID).reviews)  # 换人留痕


def test_conflict_result_change_of_selected_member_invalidates(case, store):
    approve_both(store)
    c = store.load_case(CID)
    c.talent_match.recommendations[0].conflict_status = "conflict_excluded"
    store.save_case(c)
    st = approval_state(store.load_case(CID), view_of(store))
    assert st["lead"]["status"] == "invalidated" and any("冲突" in r for r in st["lead"]["reasons"])


def test_display_only_changes_do_not_invalidate(case, store):
    approve_both(store)
    c = store.load_case(CID)
    c.talent_match = c.talent_match.model_copy(update={"fingerprint": "fp2", "method": "重新排序", "notes": ["界面说明"]})
    store.save_case(c)
    st = approval_state(store.load_case(CID), view_of(store))
    assert st["lead"]["status"] == "valid" and st["partner"]["status"] == "valid"


def test_approval_needs_a_saved_team(case, store):
    c = store.load_case(CID)
    c.talent_match.selected_team_ids = []
    store.save_case(c)
    with pytest.raises(WorkflowError, match="拟组队"):
        lead(store)
    lead(store, "不可行", note="人手不足")  # 否定结论不需要团队


def test_legacy_note_team_is_migrated():
    tm = TalentMatchResult(review={"note": "E001,E004"})
    assert tm.selected_team_ids == ["E001", "E004"] and tm.review.note == ""


def test_report_approved_only_with_accept(case, store):
    lead(store)
    partner(store, "补充信息后再议", note="先补充质押登记文件")
    c, v = store.load_case(CID), view_of(store)
    for kind in ("internal", "client"):
        status, text = report_status(c, kind, v)
        assert status == "draft" and "补充信息后再议" in text
    partner(store, "接案")
    c = store.load_case(CID)
    assert [report_status(c, k, v)[0] for k in ("internal", "client")] == ["approved", "approved"]
    assert "李合伙人" in report_status(c, "internal", v)[1]
    partner(store, "不接", note="利益冲突")
    assert report_status(store.load_case(CID), "internal", v)[0] == "draft"


def test_rerecording_lead_invalidates_partner(case, store):
    approve_both(store)
    lead(store, "有条件可行", note="需补齐质押文件")
    st = approval_state(store.load_case(CID), view_of(store))
    assert st["lead"] == {"status": "valid", "decision": "有条件可行"} and st["partner"]["status"] == "invalidated"
    assert report_status(store.load_case(CID), "internal", view_of(store))[0] != "approved"


def test_partner_cannot_accept_when_lead_says_infeasible(case, store):
    lead(store, "不可行", note="工期不够")
    with pytest.raises(WorkflowError, match="不可行"):
        partner(store, "接案")
    partner(store, "不接", note="负责人判断不可行")  # 不接是允许的
    assert store.load_case(CID).approvals["partner"].decision == "不接"


def test_decision_rules(case, store):
    with pytest.raises(WorkflowError, match="审批人"):
        lead(store, by="  ")
    with pytest.raises(WorkflowError, match="结论"):
        lead(store, "随便")
    with pytest.raises(WorkflowError, match="核对项"):
        lead(store, checks={**{k: True for k in LEAD_CHECKS}, "方法可行": False})  # 可行必须全部勾选
    with pytest.raises(WorkflowError, match="核对项"):
        lead(store, checks={"不存在的核对项": True})
    with pytest.raises(WorkflowError, match="意见"):
        lead(store, "不可行", note="")  # 非“可行”必须写意见
    with pytest.raises(WorkflowError, match="角色"):
        record_approval(store, CID, "boss", "可行", {}, "", "x")
    assert store.load_case(CID).approvals == {}
    lead(store, "有条件可行", checks={"需求范围清楚": True}, note="补齐文件后可行")  # 有条件可行允许部分勾选，但要写意见
    assert store.load_case(CID).approvals["lead"].checks["需求范围清楚"] is True


def test_approval_inputs_summarise_scope_team_risks_conflicts_and_budget(case, store):
    v = view_of(store)
    c = store.load_case(CID)
    inp = approval_inputs(c, v)
    assert set(inp) == {"lead", "partner"}
    ld, pt = inp["lead"], inp["partner"]
    assert [t["employee_id"] for t in ld["team"]] == [r.employee_id for r in c.talent_match.recommendations]
    assert {"scope", "method", "team", "duration", "missing", "risks"} <= set(ld)
    assert ld["duration"]["weeks"] > 0 and "示意" in ld["duration"]["note"]
    assert pt["budget"]["total"] == estimate_quote([{"title": r.title} for r in c.talent_match.recommendations], load_rates())[1]
    assert pt["budget"]["currency"] == "KRW" and "示意" in pt["budget"]["note"]
    assert {"client", "client_risk", "conflicts", "budget", "value_note", "lead_decision"} <= set(pt)
    assert CLIENT in pt["client"] and "未做客户背景核查" in pt["client_risk"]
    assert pt["lead_decision"] == {"status": "none", "decision": ""}


def test_approval_inputs_without_talent_match_says_so(case, store):
    c = store.load_case(CID)
    c.talent_match = None
    inp = approval_inputs(c, view_of(store))
    assert inp["lead"]["team"] == [] and "尚未运行" in inp["lead"]["team_note"] and inp["partner"]["budget"]["total"] == 0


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


def test_register_project_requires_valid_accept(case, store):
    ids = [r.employee_id for r in case.talent_match.recommendations]
    with pytest.raises(WorkflowError, match="接案"):
        register_project(store, CID, ids, "李合伙人")  # 还没有审批
    lead(store)
    partner(store, "补充信息后再议", note="补件")
    with pytest.raises(WorkflowError, match="接案"):
        register_project(store, CID, ids, "李合伙人")
    partner(store, "接案")
    p = register_project(store, CID, ids, "李合伙人")
    assert p.project_code == "DD-2026-0001" and p.team_ids == ids and p.quote_total == 12 * 900000 + 80 * 450000
    assert p.currency == "KRW" and "仅为示意" in p.note
    saved = store.load_case(CID).project
    assert saved.project_code == p.project_code and [m["employee_id"] for m in saved.team] == ids
    assert any(r.target_type == "project" for r in store.load_case(CID).reviews)


def test_register_project_uses_the_approved_team_and_quote_matches(case, store):
    approve_both(store)
    ids = store.load_case(CID).talent_match.selected_team_ids
    with pytest.raises(WorkflowError, match="审批时"):
        register_project(store, CID, ids[:1], "李合伙人")
    p = register_project(store, CID, ids, "李合伙人")
    c = store.load_case(CID)
    assert [m["employee_id"] for m in p.team] == ids and p.quote_total == c.approvals["partner"].basis_detail["quote_total"]
    assert project_state(c, view_of(store))["status"] == "valid"
    select_team(store, CID, ids[:1], "王负责人")  # 立项后换人 → 立项快照失效
    st = project_state(store.load_case(CID), view_of(store))
    assert st["status"] == "stale" and st["reasons"]


def test_register_project_team_must_come_from_recommendations(case, store, talent):
    approve_both(store)
    other = next(e["employee_id"] for e in talent.experts() if e["employee_id"] not in {r.employee_id for r in case.talent_match.recommendations})
    with pytest.raises(WorkflowError, match="推荐"):
        register_project(store, CID, [other], "李合伙人")
    with pytest.raises(WorkflowError, match="至少"):
        register_project(store, CID, [], "李合伙人")


# ---------------------------------------------------------------- 脱敏与沉淀
def _after_project(store):
    approve_both(store)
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
    approve_both(store)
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


def test_archive_refused_when_approval_invalidated_and_nothing_written(case, store, talent):
    _after_project(store)
    c = store.load_case(CID)
    c.facts.append(make_fact("D1", "party", "宁波恒信企业管理有限公司（股东）", entity="宁波恒信企业管理有限公司", role="股东"))
    store.save_case(c)
    n = len(talent.cases())
    with pytest.raises(WorkflowError, match="不能归档"):
        archive_case(store, talent, CID, True, "李合伙人")
    assert len(talent.cases()) == n and store.load_case(CID).project.archived_as == ""


def test_archive_refused_when_project_snapshot_is_from_an_old_approval(case, store, talent):
    _after_project(store)
    lead(store, note="补充意见")  # 负责人重新给出结论 → 合伙人重新审批 → 立项快照对应的是旧审批
    partner(store, "接案", note="再次确认")
    with pytest.raises(WorkflowError, match="重新确认立项"):
        archive_case(store, talent, CID, True, "李合伙人")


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
