from helpers import make_case, make_doc, make_fact

from docagent.models import ChecklistItem, ReviewState, RiskFinding
from docagent.risks import carry_over_reviews, detect_risks
from docagent.templates import load_risk_rules

CFG = load_risk_rules()


def _case(*docs):
    c = make_case()
    c.documents = list(docs)
    return c


def _risks(facts, docs=(), checklist=()):
    c = _case(*docs)
    c.facts = list(facts)
    return detect_risks(c, list(facts), list(checklist), CFG)


def _by(risks, rule):
    return [r for r in risks if r.rule_id == rule]


def _cap(doc_id, amount, name):
    return make_fact(doc_id, "amount", f"注册资本：CNY {amount:,.0f}", amount=amount, currency="CNY", amount_type="registered_capital",
                     doc_name=name, quote=f"注册资本 {amount}")


def test_registered_capital_inconsistency():
    r = _by(_risks([_cap("D001", 50_000_000, "营业执照.pdf"), _cap("D002", 60_000_000, "章程.docx")]), "R-INC-CAP")
    assert len(r) == 1 and {s.doc_id for s in r[0].sources} == {"D001", "D002"} and r[0].severity == "medium"
    assert not _by(_risks([_cap("D001", 50_000_000, "a"), _cap("D002", 50_000_000, "b")]), "R-INC-CAP")


def test_legal_rep_inconsistency():
    f1 = make_fact("D001", "legal_rep", "上海恒远智能科技有限公司：张伟明", entity="上海恒远智能科技有限公司")
    f2 = make_fact("D002", "legal_rep", "上海恒远智能科技有限公司：张维明", entity="上海恒远智能科技有限公司")
    assert len(_by(_risks([f1, f2]), "R-INC-REP")) == 1
    f3 = make_fact("D002", "legal_rep", "上海恒远智能科技有限公司：张 伟明", entity="上海恒远智能科技有限公司")
    assert not _by(_risks([f1, f3]), "R-INC-REP")  # 规范化（去空白）后相同，不报


def test_revenue_difference_uses_one_percent_tolerance_per_period():
    def rev(doc, v, period="FY2024"):
        return make_fact(doc, "amount", "营业收入", amount=v, currency="CNY", amount_type="revenue", period=period)
    assert len(_by(_risks([rev("D001", 3.2e8), rev("D002", 3.5e8)]), "R-INC-REV")) == 1
    assert not _by(_risks([rev("D001", 3.2e8), rev("D002", 3.202e8)]), "R-INC-REV")
    assert not _by(_risks([rev("D001", 3.2e8, "FY2024"), rev("D002", 3.8e8, "FY2025")]), "R-INC-REV")  # 不同期间不比较


def test_litigation_severity_threshold():
    def jd(doc, v):
        return make_fact(doc, "amount", f"判决金额：CNY {v:,}", amount=float(v), currency="CNY", amount_type="judgment_amount")
    assert _by(_risks([jd("D001", 12_800_000)]), "R-LIT")[0].severity == "high"
    assert _by(_risks([jd("D001", 3_000_000)]), "R-LIT")[0].severity == "medium"


def test_penalty_severity_threshold():
    def fine(v):
        return make_fact("D001", "amount", "罚款", amount=float(v), currency="CNY", amount_type="fine")
    assert _by(_risks([fine(450_000)]), "R-PEN")[0].severity == "medium"
    assert _by(_risks([fine(1_500_000)]), "R-PEN")[0].severity == "high"


def test_expired_certificate_vs_valid_one():
    d = make_doc("D001", "高新技术企业证书.pdf", "entity_cert")
    def exp(date):
        return make_fact("D001", "date", f"有效期届满：{date}", date=date, date_type="expiry")
    r = _by(_risks([exp("2026-10-31")], [d]), "R-EXP")
    assert len(r) == 1 and r[0].severity == "high" and r[0].dimension == "compliance"
    assert not _by(_risks([exp("2026-12-01")], [d]), "R-EXP") and not _by(_risks([exp("2027-01-01")], [d]), "R-EXP")  # 当天仍有效
    contract = make_doc("D002", "担保说明.docx", "correspondence")
    assert not _by(_risks([make_fact("D002", "date", "x", date="2026-01-01", date_type="expiry")], [contract]), "R-EXP")  # 只检查证照类


def test_expired_certificate_downgraded_when_renewed_version_provided():
    old = make_doc("D001", "质量管理体系认证证书_ISO9001.pdf", "entity_cert")
    new = make_doc("D002", "质量管理体系认证证书_ISO9001_2026换证.pdf", "entity_cert")
    other = make_doc("D003", "高新技术企业证书.pdf", "entity_cert")
    f_old = make_fact("D001", "date", "有效期届满：2026-11-20", date="2026-11-20", date_type="expiry")
    f_new = make_fact("D002", "date", "有效期届满：2029-11-30", date="2029-11-30", date_type="expiry")
    f_other = make_fact("D003", "date", "有效期届满：2030-01-01", date="2030-01-01", date_type="expiry")
    r = _by(_risks([f_old, f_new], [old, new]), "R-EXP")
    assert len(r) == 1 and r[0].severity == "low" and r[0].title.startswith("已提供新证书，待确认") and "2029-11-30" in r[0].title
    assert r[0].risk_id == _by(_risks([f_old], [old]), "R-EXP")[0].risk_id  # 同一问题 ID 不变
    assert _by(_risks([f_old, f_other], [old, other]), "R-EXP")[0].severity == "high"  # 名称不同的其他证书不算续期
    f_new_expired = make_fact("D002", "date", "有效期届满：2026-11-30", date="2026-11-30", date_type="expiry")
    assert _by(_risks([f_old, f_new_expired], [old, new]), "R-EXP")[0].severity == "high"  # 新文件也过期了不算


def test_pledge_audit_coc_related_party_rules():
    pledge = make_fact("D001", "risk_clue", "股权质押：远桥 持有的 60% 股权已质押给某银行", dimension="equity", percent=60.0)
    aud = make_fact("D002", "audit_status", "审计意见：保留意见", opinion="qualified")
    ok_aud = make_fact("D003", "audit_status", "审计意见：无保留意见", opinion="unqualified")
    coc = make_fact("D004", "risk_clue", "控制权变更条款：…", dimension="operation")
    rpt = make_fact("D005", "risk_clue", "关联交易占比 35%：…", dimension="finance", percent=35.0)
    low = make_fact("D006", "risk_clue", "关联交易占比 20%：…", dimension="finance", percent=20.0)
    r = _risks([pledge, aud, ok_aud, coc, rpt, low])
    assert [x.severity for x in _by(r, "R-PLEDGE")] == ["high"] and [x.severity for x in _by(r, "R-AUD")] == ["high"]
    assert len(_by(r, "R-AUD")) == 1 and [x.severity for x in _by(r, "R-COC")] == ["medium"]
    assert len(_by(r, "R-RPT")) == 1 and _by(r, "R-RPT")[0].sources[0].doc_id == "D005"


def test_insufficient_facts_never_create_risks():
    pledge = make_fact("D001", "risk_clue", "股权质押：…", status="insufficient", dimension="equity")
    aud = make_fact("D002", "audit_status", "审计意见：保留意见", status="insufficient", opinion="qualified")
    r = _risks([pledge, aud])
    assert not _by(r, "R-PLEDGE") and not _by(r, "R-AUD")


def test_missing_required_items_become_risks_unless_overridden():
    items = [ChecklistItem(item_id="K05", name="FY2025 审计报告", status="missing"),
             ChecklistItem(item_id="K09", name="对外担保与股权质押说明", status="missing", human_status="not_applicable"),
             ChecklistItem(item_id="K11", name="客户调查需求书", status="provided")]
    r = _by(_risks([], checklist=items), "R-MISS")
    assert [x.title for x in r] == ["需核验：缺少 FY2025 审计报告"] and r[0].dimension == "general" and r[0].category == "missing"


def test_model_clue_is_low_and_needs_verified_source():
    clue = make_fact("D001", "risk_clue", "供应商集中度偏高", dimension="operation", doc_name="合同.pdf")
    clue.origin, clue.fact_type, clue.note = "llm", "model_inference", "请客户提供前五大供应商清单"
    r = _by(_risks([clue]), "R-MODEL")
    assert len(r) == 1 and r[0].severity == "low" and r[0].origin == "model" and r[0].dimension == "operation"
    assert r[0].recommended_action == "请客户提供前五大供应商清单" and r[0].basis_type == "model_inference"


def test_all_titles_use_verify_phrasing_and_every_risk_has_sources_or_checklist_basis():
    facts = [_cap("D001", 5e7, "a"), _cap("D002", 6e7, "b"),
             make_fact("D003", "amount", "罚款", amount=450000.0, currency="CNY", amount_type="fine")]
    r = _risks(facts)
    assert r and all(x.title.startswith("需核验") and x.recommended_action for x in r)
    assert all(x.sources for x in r)


def test_risk_ids_stable_across_runs():
    facts = [_cap("D001", 5e7, "a"), _cap("D002", 6e7, "b"), make_fact("D003", "amount", "罚款", amount=450000.0, currency="CNY", amount_type="fine")]
    a, b = _risks(facts), _risks(list(reversed(facts)))
    assert {x.risk_id for x in a} == {x.risk_id for x in b} and all(x.risk_id.startswith(x.rule_id + "-") for x in a)


def test_carry_over_reviews_keeps_same_and_invalidates_changed():
    old = RiskFinding(risk_id="R-PEN-1", rule_id="R-PEN", category="penalty", title="t", description="d", basis="b", fingerprint="aaa",
                      review=ReviewState(status="confirmed", reviewer="李律师", at="x", note="ok", reviewed_fingerprint="aaa"))
    same = old.model_copy(update={"review": ReviewState()})
    changed = old.model_copy(update={"review": ReviewState(), "fingerprint": "bbb"})
    assert carry_over_reviews([old], [same])[0].review.status == "confirmed"
    out = carry_over_reviews([old], [changed])[0]
    assert out.review.status == "invalidated" and out.review.reviewed_fingerprint == "aaa"
