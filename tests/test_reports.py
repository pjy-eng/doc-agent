"""内部版（中文）与客户版（韩文）报告。

客户版：全部韩文标签，事实/风险用韩文译文，没有译文就显示原文并标注“（원문）”，不含证据不足项、内部说明、审批意见和执行日志。
内部版：中文，含缺件清单、风险及证据、补件前后对比、审批状态和方法说明。
"""
import re

import pytest
from helpers import make_case, make_doc, make_fact

from docagent.caseview import build_case_view
from docagent.models import ChecklistItem, RiskFinding, RoundRecord, SourceReference, TalentMatchResult, TalentRecommendation
from docagent.reports import KO_LABELS, render_html, render_markdown
from docagent.workflow import LEAD_CHECKS, PARTNER_CHECKS, record_approval

LIDA = "苏州立达精密机械有限公司"
QWEN = "本机 Qwen（qwen3-vl:8b-instruct）"
RISK_QUOTE = "被告应于判决生效后十日内支付货款"
INSUFFICIENT = "乙方应在三十日内付款（证据不足的事实）"
NOTE = "内部意见：报价偏高请再议"


@pytest.fixture
def rcase(store):
    c = make_case("CRP00001", title="恒远科技收购尽调", client_language="ko")
    c.documents = [make_doc("D1", "股权转让协议.docx", "contract"), make_doc("D2", "民事判决书.pdf", "litigation")]
    party = make_fact("D2", "party", f"{LIDA}（原告）", entity=LIDA, role="原告")
    party.translations = {"ko": "쑤저우리다정밀기계 유한회사(원고)"}
    amount = make_fact("D1", "amount", "转让价款人民币5,000万元", amount=5e7, currency="CNY", amount_type="transaction_price")  # 没有韩文译文
    signing = make_fact("D1", "date", "协议签署日期：2025年3月1日", date="2025-03-01", date_type="signing")
    signing.translations = {"ko": "계약 체결일: 2025년 3월 1일"}
    weak = make_fact("D1", "obligation", INSUFFICIENT, status="insufficient")
    c.facts = [party, amount, signing, weak]
    src = SourceReference(doc_id="D2", doc_name="民事判决书.pdf", block_id="b0001", page=3, location_label="第 3 页", quote=RISK_QUOTE, status="verified")
    c.risks = [RiskFinding(risk_id="R-LIT-1", rule_id="R-LIT", category="litigation", dimension="litigation", title="需核验：诉讼判决金额较大",
                           description="判决要求支付货款，需核验是否已履行", basis="规则 R-LIT：判决金额超过阈值", severity="high", sources=[src],
                           recommended_action="请客户提供履行凭证",
                           translations={"ko": {"title": "확인 필요: 소송 판결 금액이 큼", "description": "판결은 대금 지급을 명하고 있어 이행 여부 확인이 필요합니다"}}),
               RiskFinding(risk_id="R-MISS-1", rule_id="R-MISS", category="missing", dimension="finance", title="需核验：缺少审计报告", description="未提供审计报告",
                           basis="清单规则", severity="medium")]  # 没有译文
    c.checklist = [ChecklistItem(item_id="K01", name="审计报告", name_ko="감사보고서", description_ko="최근 2개 사업연도 감사보고서", required=True, status="missing"),
                   ChecklistItem(item_id="K02", name="营业执照", name_ko="영업집조", required=True, status="provided", matched_docs=["D1"])]
    c.rounds = [RoundRecord(run_id="r1", batch="initial", summary={"docs_added": ["股权转让协议.docx"], "resolved_missing": [], "new_missing": ["审计报告"],
                                                                    "new_risks": ["需核验：缺少审计报告"], "resolved_risks": [], "facts_added": 3}),
                RoundRecord(run_id="r2", batch="supplement", summary={"docs_added": ["审计报告2024.pdf"], "resolved_missing": ["财务报表"], "new_missing": [],
                                                                       "new_risks": [], "resolved_risks": ["需核验：缺少财务报表"], "facts_added": 5})]
    c.talent_match = TalentMatchResult(method="qwen3-embedding:0.6b（Ollama 本地向量） 向量检索 + 规则重排", fingerprint="fp",
                                       recommendations=[TalentRecommendation(employee_id="E001", name="陈语彤", title="Partner", score=0.91, rank=1)],
                                       selected_team_ids=["E001"])
    store.create_case(c)
    return store.load_case("CRP00001")


def view_of(store, case):
    return build_case_view(case, store)


def han(s: str) -> list[str]:
    return re.findall(r"[一-鿿]+", s)


# ---------------------------------------------------------------- 客户版
@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_client_report_is_korean_and_uses_translations(rcase, store, render):
    out = render(rcase, view_of(store, rcase), "client", QWEN)
    assert "주요 리스크" in out and "고객용 실사 요약" in out
    assert "쑤저우리다정밀기계 유한회사(원고)" in out and "계약 체결일: 2025년 3월 1일" in out
    assert "확인 필요: 소송 판결 금액이 큼" in out and "판결은 대금 지급을 명하고 있어" in out
    assert "证据不足" not in out and INSUFFICIENT not in out


@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_client_report_marks_untranslated(rcase, store, render):
    out = render(rcase, view_of(store, rcase), "client", QWEN)
    assert "转让价款人民币5,000万元（원문）" in out  # 事实没有译文：显示原文并标注
    assert "需核验：缺少审计报告（원문）" in out  # 风险没有译文也一样
    assert "（원문）" not in out.replace("转让价款人民币5,000万元（원문）", "").replace("需核验：缺少审计报告（원문）", "").replace("未提供审计报告（원문）", "")


@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_client_report_excludes_internal_content(rcase, store, render):
    record_approval(store, "CRP00001", "lead", "有条件可行", {}, NOTE, "王负责人")
    c = store.load_case("CRP00001")
    out = render(c, view_of(store, c), "client", QWEN)
    for secret in (NOTE, "执行日志", "审批意见", RISK_QUOTE, "规则 R-LIT", "请客户提供履行凭证", "证据不足", "R-LIT"):
        assert secret not in out, secret
    assert "감사보고서" in out and "최근 2개 사업연도 감사보고서" in out  # 补件请求用韩文名称


def test_client_report_headings_are_korean(rcase, store):
    html = render_html(rcase, view_of(store, rcase), "client", QWEN)
    heads = re.findall(r"<(?:h2|th)[^>]*>(.*?)</(?:h2|th)>", html)
    assert heads and not [h for h in heads if han(h)], [h for h in heads if han(h)]
    assert KO_LABELS["client_title"] == "고객용 실사 요약" and KO_LABELS["risks"] == "주요 리스크" and KO_LABELS["timeline"] == "타임라인"


def test_client_report_status_is_draft_until_both_levels_approve(rcase, store):
    html = render_html(rcase, view_of(store, rcase), "client", QWEN)
    assert "초안" in html and "검토 완료" not in html
    record_approval(store, "CRP00001", "lead", "可行", {k: True for k in LEAD_CHECKS}, "", "王负责人")
    record_approval(store, "CRP00001", "partner", "接案", {k: True for k in PARTNER_CHECKS}, "", "李合伙人")
    c = store.load_case("CRP00001")
    ok = render_html(c, view_of(store, c), "client", QWEN)
    assert "검토 완료" in ok and "초안" not in ok.split("<h2>")[0]
    assert "王负责人" not in ok and "李合伙人" not in ok  # 审批人姓名是内部信息


# ---------------------------------------------------------------- 内部版
@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_internal_report_has_checklist_risks_rounds(rcase, store, render):
    out = render(rcase, view_of(store, rcase), "internal", QWEN)
    assert "缺件清单" in out and "审计报告" in out
    assert "R-LIT" in out and "需核验：诉讼判决金额较大" in out and RISK_QUOTE in out
    assert "补件前后" in out and "审计报告2024.pdf" in out and "财务报表" in out
    assert INSUFFICIENT in out and "证据不足" in out  # 内部版保留证据不足项


@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_internal_report_shows_approval_state_and_talent_match(rcase, store, render):
    record_approval(store, "CRP00001", "lead", "有条件可行", {}, NOTE, "王负责人")
    c = store.load_case("CRP00001")
    out = render(c, view_of(store, c), "internal", QWEN)
    assert "审批状态" in out and "王负责人" in out and "有条件可行" in out and NOTE in out
    assert "陈语彤" in out and "向量检索 + 规则重排" in out


@pytest.mark.parametrize("kind", ["internal", "client"])
@pytest.mark.parametrize("render", [render_html, render_markdown])
def test_provider_label_in_reports(rcase, store, kind, render):
    assert QWEN in render(rcase, view_of(store, rcase), kind, QWEN)


def test_demo_label_is_not_presented_as_a_model(rcase, store):
    out = render_markdown(rcase, view_of(store, rcase), "internal", "演示规则（非模型）")
    assert "演示规则（非模型）" in out and "不能作为真实模型效果评估" in out
    assert "不能作为真实模型效果评估" not in render_markdown(rcase, view_of(store, rcase), "internal", QWEN)
