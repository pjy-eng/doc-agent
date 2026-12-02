from helpers import make_case, make_doc, make_fact

from docagent.checklist import evaluate_checklist
from docagent.templates import load_checklist

CFG = load_checklist("cn_target_acquisition")


def _eval(docs, facts=(), overrides=None):
    c = make_case()
    c.documents, c.facts = list(docs), list(facts)
    c.checklist_overrides = overrides or {}
    return {i.item_id: i for i in evaluate_checklist(c, CFG, {d.doc_id: d.original_name for d in docs})}


def test_checklist_has_eleven_base_items_then_client_context_items():
    ids = [i["item_id"] for i in CFG["items"]]
    assert ids[:11] == [f"K{n:02d}" for n in range(1, 12)]
    assert ids[11:] == ["CTX-INV-01", "CTX-INV-02"]  # 默认委托方是投资机构：按机构规则追加的核对项


def test_checklist_missing_and_expired():
    lic = make_doc("D001", "营业执照.pdf", "entity_cert")
    cert = make_fact("D001", "date", "有效期届满：2026-10-31", date="2026-10-31", date_type="expiry")
    items = _eval([lic], [cert])
    assert items["K01"].status == "expired" and items["K01"].matched_docs == ["D001"]
    assert items["K05"].status == "missing"
    fresh = _eval([lic], [make_fact("D001", "date", "有效期届满：2049-05-19", date="2049-05-19", date_type="expiry")])
    assert fresh["K01"].status == "provided"


def test_checklist_keywords_all_distinguishes_years():
    items = _eval([make_doc("D001", "审计报告_FY2024.pdf", "financial")])
    assert items["K04"].status == "provided" and items["K05"].status == "missing"


def test_checklist_year_can_come_from_period_facts_when_name_has_no_year():
    d = make_doc("D001", "审计报告.pdf", "financial")
    items = _eval([d], [make_fact("D001", "amount", "营业收入", amount=3.8e8, currency="CNY", amount_type="revenue", period="FY2025")])
    assert items["K05"].status == "provided" and items["K04"].status == "missing"


def test_checklist_ignores_duplicates_and_unparsed_files():
    dup = make_doc("D002", "营业执照(副本).pdf", "entity_cert", duplicate_of="D001")
    bad = make_doc("D003", "章程.pdf", "entity_cert", parse_status="needs_manual")
    items = _eval([dup, bad])
    assert items["K01"].status == "missing" and items["K02"].status == "missing"


def test_checklist_category_must_match_and_human_override_is_kept():
    items = _eval([make_doc("D001", "营业执照.pdf", "contract")], overrides={"K01": {"status": "provided", "note": "客户线下提供"}})
    assert items["K01"].status == "missing"  # 类别不符不算已提供
    assert items["K01"].human_status == "provided" and items["K01"].human_note == "客户线下提供"
