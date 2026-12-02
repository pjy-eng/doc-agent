"""演示规则（非模型）的日期类型判断：质押登记日和质押期限届满日不是同一种事件。"""
from docagent import service
from docagent.storage import CaseStore

TEXT = """对外担保及股权质押说明
一、股权质押：杭州远桥投资合伙企业（有限合伙）持有的目标公司60%股权已质押给上海浦江商业银行。
二、质押登记日期：2026年8月12日。质押期限至2028年8月11日。
"""


def test_pledge_registration_and_pledge_end_are_different_date_types(tmp_settings, tmp_path):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "日期类型")
    f = tmp_path / "对外担保及股权质押说明.txt"
    f.write_text(TEXT, "utf-8")
    service.add_paths(store, c.case_id, [f])
    service.run_agent(store, c.case_id, tmp_settings)
    dates = {x.normalized["date"]: x.normalized["date_type"] for x in store.load_case(c.case_id).facts
             if x.field == "date" and x.evidence_status != "insufficient"}
    assert dates["2026-08-12"] == "pledge" and dates["2028-08-11"] == "expiry"


def test_litigant_quote_ends_at_the_party_name(tmp_settings, tmp_path):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "当事人引文")
    f = tmp_path / "民事判决书.txt"
    f.write_text("上海市恒川区人民法院\n\n民事判决书\n\n（2025）沪0199民初12345号\n\n原告：苏州立达精密机械有限公司，住所地苏州市示例区工业路18号。\n\n被告：上海恒远智能科技有限公司，住所地上海市浦东新区示例路88号。\n", "utf-8")  # 空行分段：.txt 按空行切文本块
    service.add_paths(store, c.case_id, [f])
    service.run_agent(store, c.case_id, tmp_settings)
    quotes = [s.quote for x in store.load_case(c.case_id).facts if x.field == "party" and x.normalized.get("role") in ("原告", "被告")
              for s in x.sources if x.evidence_status != "insufficient"]
    assert quotes and all(q.endswith("有限公司") for q in quotes), quotes
