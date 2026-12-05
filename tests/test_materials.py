"""统一资料待办台账：页面、审批摘要、补件函、邮件、报告同一口径；过期新旧版本去重；待确认不算齐备；风险跨领域聚合。"""
import pytest
from helpers import make_case, make_doc, make_fact

from docagent.caseview import build_case_view
from docagent.letters import email_body, render_supplement_request
from docagent.outreach import email_draft, outreach_state, record_email, set_material_check
from docagent.models import ChecklistItem, RiskFinding, TalentMatchResult, TalentRecommendation
from docagent.reports import render_markdown
from docagent.workflow import WorkflowError, resolve_material

CID = "CMAT0001"


@pytest.fixture
def case(store):
    c = make_case(CID, title="材料台账测试")
    c.documents = [make_doc("D1", "营业执照.pdf", "entity_cert"), make_doc("D2", "高新技术企业证书.pdf", "entity_cert"),
                   make_doc("D3", "董事会决议_扫描.pdf", "pending_manual", parse_status="needs_manual", parse_notes=["PDF 没有页面"])]
    c.facts = [make_fact("D2", "date", "有效期至 2026-10-31", date="2026-10-31", date_type="expiry")]
    c.checklist = [ChecklistItem(item_id="K01", name="营业执照", status="provided", matched_docs=["D1"]),
                   ChecklistItem(item_id="K05", name="FY2025 审计报告", status="missing"),
                   ChecklistItem(item_id="CTX-1", name="行业许可", status="pending_confirmation", applicability="manual")]
    c.risks = [RiskFinding(risk_id=f"R{i}", rule_id="R", category="x", dimension=dim, title=f"需核验：{i}", description="d", basis="b", severity=sev)
               for i, (dim, sev) in enumerate([("equity", "high"), ("finance", "high"), ("litigation", "high"), ("compliance", "high"),
                                               ("equity", "medium"), ("finance", "medium"), ("operation", "medium")])]
    store.create_case(c)
    return store.load_case(CID)


def view(store):
    return build_case_view(store.load_case(CID), store)


def test_ledger_kinds_and_counts_do_not_double_count(case, store):
    m = view(store)["materials"]
    kinds = {r["key"]: r["kind"] for r in m["open"]}
    assert kinds == {"missing:K05": "missing", "expired:D2": "expired", "confirm:CTX-1": "confirm", "parse:D3": "parse_failed"}
    assert m["counts"]["open"] == 4 == sum(m["counts"][k] for k in ("missing", "expired", "confirm", "parse_failed"))
    assert m["counts"]["client_requests"] == 3  # 待确认是内部事项，不发给客户


def test_pending_confirmation_is_not_treated_as_complete(case, store):
    v = view(store)
    assert any(r["kind"] == "confirm" for r in v["materials"]["open"]) and "待确认适用性 1" in v["materials"]["summary"]


def test_letter_email_and_report_use_the_same_ledger(case, store):
    c, v = store.load_case(CID), view(store)
    letter, mail = render_supplement_request(c, v, "zh"), email_body(c, v)
    for text in (letter, mail):
        assert "FY2025 审计报告" in text and "高新技术企业证书.pdf（有效期至 2026-10-31）" in text and "董事会决议_扫描.pdf" in text
        assert "行业许可" not in text
    o = outreach_state(c, v)
    assert len(o["items"]) == 4 and o["pending"] == 4 and not o["request_items"]
    assert "过期需更新 1" in render_markdown(c, v, "internal")


CONTACT = {"email": "dd@target.example.com", "name": "林晓", "company": "目标公司", "source": "文件夹说明 _联系人.txt"}


def test_auto_email_lists_only_items_a_human_verified_and_waits_until_all_are_checked(case, store):
    keys = {r["kind"]: r["key"] for r in view(store)["materials"]["open"]}
    d = email_draft(store.load_case(CID), view(store), CONTACT)
    assert not d["ready"] and d["to"] == "dd@target.example.com" and any("没有核实" in b for b in d["blockers"])
    set_material_check(store, CID, keys["missing"], "confirmed", "核实人")
    set_material_check(store, CID, keys["expired"], "confirmed", "核实人")
    set_material_check(store, CID, keys["parse_failed"], "not_true", "核实人")  # 不属实 → 转为已处理，不进邮件
    set_material_check(store, CID, keys["confirm"], "not_true", "核实人")  # 适用性项“不需要” → 不适用
    c, v = store.load_case(CID), view(store)
    assert c.material_overrides[keys["parse_failed"]]["status"] == "resolved"
    assert c.material_overrides[keys["confirm"]]["status"] == "not_applicable"
    d = email_draft(c, v, CONTACT)
    assert d["ready"] and d["subject"].startswith("尽职调查资料补充请求") and "林晓您好" in d["body"]
    assert "FY2025 审计报告" in d["body"] and "高新技术企业证书" in d["body"] and "董事会决议" not in d["body"] and "行业许可" not in d["body"]
    assert not outreach_state(c, v)["sent_current"]
    record_email(store, CID, d, "核实人", False, "未配置 SMTP")
    c = store.load_case(CID)
    assert outreach_state(c, view(store))["sent_current"] and c.emails[-1]["delivered"] is False


def test_email_needs_a_recipient(case, store):
    for r in view(store)["materials"]["open"]:
        set_material_check(store, CID, r["key"], "confirmed", "核实人")
    d = email_draft(store.load_case(CID), view(store), {})
    assert not d["ready"] and any("收件人" in b for b in d["blockers"])
    assert "行业许可" in d["body"]  # 适用性项核实为需要时也向客户索取


def test_reset_check_reopens_a_not_true_item(case, store):
    key = next(r["key"] for r in view(store)["materials"]["open"] if r["kind"] == "missing")
    set_material_check(store, CID, key, "not_true", "核实人")
    assert key not in {r["key"] for r in view(store)["materials"]["open"]}
    set_material_check(store, CID, key, "reset", "核实人")
    assert key in {r["key"] for r in view(store)["materials"]["open"]}


def test_valid_new_version_resolves_expired_and_keeps_history(case, store):
    c = store.load_case(CID)
    c.documents.append(make_doc("D4", "高新技术企业证书_续期.pdf", "entity_cert"))
    c.facts.append(make_fact("D4", "date", "有效期至 2029-10-31", date="2029-10-31", date_type="expiry"))
    store.save_case(c)
    m = view(store)["materials"]
    assert "expired:D2" not in {r["key"] for r in m["open"]}
    done = next(r for r in m["resolved"] if r["key"] == "expired:D2")
    assert done["resolution"] == "发现有效新版本" and "续期" in done["resolution_note"]


def test_human_resolution_needs_note_and_is_audited_and_reversible(case, store):
    with pytest.raises(WorkflowError, match="说明"):
        resolve_material(store, CID, "parse:D3", "resolved", "", "王负责人")
    fp = view(store)["fingerprint"]
    resolve_material(store, CID, "parse:D3", "resolved", "已人工核对纸质原件", "王负责人")
    v = view(store)
    assert "parse:D3" not in {r["key"] for r in v["materials"]["open"]} and v["fingerprint"] != fp  # 处理后审批依据随之变化
    rec = next(r for r in v["materials"]["resolved"] if r["key"] == "parse:D3")
    assert rec["by"] == "王负责人" and rec["resolution_note"] == "已人工核对纸质原件"
    assert store.load_case(CID).reviews[-1].target_id == "parse:D3"
    resolve_material(store, CID, "parse:D3", "reopen", "", "王负责人")
    assert "parse:D3" in {r["key"] for r in view(store)["materials"]["open"]}


def test_resolved_rounds_keep_history(case, store):
    from docagent.models import RoundRecord
    c = store.load_case(CID)
    c.rounds = [RoundRecord(run_id="r1", batch="initial"), RoundRecord(run_id="r2", batch="supplement-1", docs_added=["审计.pdf"],
                                                                      summary={"resolved_missing": ["关联交易说明"]})]
    store.save_case(c)
    res = view(store)["materials"]["resolved"]
    assert any(r["name"] == "关联交易说明" and "第 2 轮" in r["resolution"] for r in res)


def test_risk_summary_aggregates_all_dimensions_and_dismissal_updates_it(case, store):
    v = view(store)
    assert v["risk_summary"]["by_severity"]["high"] == 4 and v["risk_summary"]["by_severity"]["medium"] == 3 and v["risk_summary"]["open"] == 7
    c = store.load_case(CID)
    c.risks[0].review.status = "dismissed"
    store.save_case(c)
    v = view(store)
    assert v["risk_summary"]["by_severity"]["high"] == 3 and v["risk_summary"]["open"] == 6 and v["risk_summary"]["dismissed"] == 1
    assert len(v["risks"]) == 7  # 驳回的风险保留在列表里
