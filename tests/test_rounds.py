from helpers import make_case

from docagent.letters import render_supplement_request
from docagent.materials import build_material_ledger
from docagent.rounds import diff_views


def _view(missing=(), provided=(), risks=(), docs=(), facts=0, expired=()):
    items = [{"item_id": n, "name": n, "name_ko": f"{n}(ko)", "description": "说明" + n, "description_ko": "설명" + n, "required": True,
              "effective_status": "missing"} for n in missing]
    items += [{"item_id": n, "name": n, "name_ko": f"{n}(ko)", "description": "", "description_ko": "", "required": True,
               "effective_status": "provided"} for n in provided]
    events = [{"expired": True, "doc_id": f"X{i}", "doc_name": n, "date": d, "kind": "expiry"} for i, (n, d) in enumerate(expired)]
    for it in items:
        it.setdefault("matched_docs", []), it.setdefault("matched_names", [])
    return {"checklist": items, "risks": [{"risk_id": rid, "title": t} for rid, t in risks],
            "doc_summaries": [{"doc_id": i, "name": n} for i, n in docs], "stats": {"facts_valid": facts},
            "events": events, "materials": build_material_ledger(make_case(), items, events)}


def test_diff_views_resolved_and_new():
    old = _view(missing=["对外担保与股权质押说明", "FY2025 审计报告"], risks=[("R-AUD-1", "需核验：审计意见为“保留意见”")], docs=[("D1", "a.pdf")], facts=10)
    new = _view(missing=["关联交易说明"], provided=["对外担保与股权质押说明", "FY2025 审计报告"],
                risks=[("R-AUD-1", "需核验：审计意见为“保留意见”"), ("R-PLEDGE-9", "需核验：远桥所持 60% 股权已质押")],
                docs=[("D1", "a.pdf"), ("D2", "对外担保及股权质押说明.docx")], facts=14)
    d = diff_views(old, new)
    assert d["resolved_missing"] == ["对外担保与股权质押说明", "FY2025 审计报告"] and d["new_missing"] == ["关联交易说明"]
    assert d["new_risks"] == ["需核验：远桥所持 60% 股权已质押"] and d["resolved_risks"] == []
    assert d["facts_added"] == 4 and d["docs_added"] == ["对外担保及股权质押说明.docx"]
    gone = diff_views(new, old)
    assert gone["resolved_risks"] == ["需核验：远桥所持 60% 股权已质押"] and gone["facts_added"] == 0  # 事实减少不报负数


def test_first_round_diff_against_none():
    new = _view(missing=["A"], risks=[("R1", "t1")], docs=[("D1", "a.pdf"), ("D2", "b.pdf")], facts=7)
    d = diff_views(None, new)
    assert d["resolved_missing"] == [] and d["new_missing"] == ["A"] and d["new_risks"] == ["t1"]
    assert d["facts_added"] == 7 and d["docs_added"] == ["a.pdf", "b.pdf"]


def test_human_override_counts_as_resolved():
    old = _view(missing=["K"])
    new = _view(provided=["K"])  # effective_status 已含人工确认
    assert diff_views(old, new)["resolved_missing"] == ["K"]


def test_letter_lists_missing_items_both_languages():
    case = make_case(title="恒远科技收购尽调", client_alias="한빛인베스트먼트")
    view = _view(missing=["对外担保与股权质押说明", "关联交易说明"], provided=["营业执照"], expired=[("高新技术企业证书.pdf", "2026-10-31")])
    zh = render_supplement_request(case, view, "zh")
    assert "补充资料请求函（草稿）" in zh and "对外担保与股权质押说明" in zh and "关联交易说明" in zh and "高新技术企业证书.pdf" in zh
    assert "营业执照" not in zh and "草稿，未发送" in zh
    ko = render_supplement_request(case, view, "ko")
    assert "자료 보완 요청서" in ko and "초안" in ko and "미발송" in ko and "对外担保与股权质押说明(ko)" in ko and "2026-10-31" in ko
    assert "한빛인베스트먼트" in ko


def test_letter_when_nothing_missing_and_name_ko_fallback():
    case = make_case(title="x")
    v = _view(provided=["A"])
    assert "没有需要补充" in render_supplement_request(case, v, "zh") and "보완이 필요한 자료가 없습니다" in render_supplement_request(case, v, "ko")
    v2 = _view(missing=["B"])
    v2["checklist"][0]["name_ko"] = ""
    assert "B" in render_supplement_request(case, v2, "ko")  # 没有韩文名时退回中文名，不留空
