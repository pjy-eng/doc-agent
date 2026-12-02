"""演示规则（非模型）在虚构的“恒远科技”案卷第一批资料上的端到端检查。

OCR 部分用本机 tesseract（营业执照扫描件、股东名册图片）；没有 tesseract 时这些用例会被跳过。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "samples"))

from docagent import service  # noqa: E402
from docagent.config import get_settings  # noqa: E402
from docagent.letters import render_supplement_request  # noqa: E402
from docagent.storage import CaseStore  # noqa: E402

pytestmark = pytest.mark.skipif(not get_settings().tesseract_path(), reason="需要本机 tesseract（brew install tesseract tesseract-lang）")

JUDGMENT = "民事判决书_(2025)沪0199民初12345号.pdf"
PENALTY = "行政处罚决定书_恒环罚〔2025〕88号.pdf"
REQUEST = "조사요청서_한빛인베스트먼트.docx"


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    from generate_kroll_case import generate

    out = tmp_path_factory.mktemp("kroll")
    expected = generate(out)
    return out, expected


@pytest.fixture(scope="module")
def demo_initial(generated, tmp_path_factory):
    out, _ = generated
    s = get_settings(mode="demo", data_dir=tmp_path_factory.mktemp("data"))
    store = CaseStore(s)
    c = service.create_case(store, "恒远科技收购尽调（虚构）")
    service.add_paths(store, c.case_id, sorted((out / "initial").iterdir()))
    run = service.run_agent(store, c.case_id, s)
    assert run.status == "awaiting_review", run.error
    return store, c.case_id, run


@pytest.fixture(scope="module")
def demo_initial_case(demo_initial):
    store, case_id, _ = demo_initial
    return store.load_case(case_id)


@pytest.fixture(scope="module")
def demo_initial_view(demo_initial):
    store, case_id, _ = demo_initial
    return store.read_json(case_id, "caseview.json")


def test_generator_writes_expected_and_files(generated):
    out, expected = generated
    assert len(list((out / "initial").iterdir())) == 12 and len(list((out / "supplement").iterdir())) == 3
    assert json.loads((out / "expected.json").read_text("utf-8")) == expected
    assert expected["missing_after_initial"] == ["K05", "K09", "K10"] and expected["missing_after_supplement"] == []
    assert expected["inconsistencies"] == ["registered_capital", "legal_rep", "revenue_2024"]


def test_demo_rules_classify_new_categories(demo_initial_case):
    cats = {d.original_name: d.category for d in demo_initial_case.documents}
    assert cats[JUDGMENT] == "litigation"
    assert cats[PENALTY] == "compliance"
    assert cats[REQUEST] == "client_request"
    assert cats["审计报告_FY2024_恒远科技.pdf"] == "financial"
    assert cats["高新技术企业证书.pdf"] == "entity_cert"
    assert cats["营业执照_恒远科技_扫描件.pdf"] == "entity_cert"


def test_demo_rules_extract_key_facts(demo_initial_case):
    norm = [(f.field, f.normalized) for f in demo_initial_case.facts if f.evidence_status != "insufficient"]
    assert any(n.get("amount_type") == "registered_capital" and n.get("amount") == 60_000_000 for _, n in norm)  # 章程
    assert any(n.get("amount_type") == "registered_capital" and n.get("amount") == 50_000_000 for _, n in norm)  # 执照（OCR）
    assert any(n.get("amount_type") == "judgment_amount" and n.get("amount") == 12_800_000 for _, n in norm)
    assert any(n.get("amount_type") == "fine" and n.get("amount") == 450_000 for _, n in norm)
    assert any(n.get("amount_type") == "contract_value" and n.get("currency") == "USD" for _, n in norm)
    assert any(f == "case_ref" for f, _ in norm)
    assert any(n.get("opinion") == "qualified" for _, n in norm)
    assert any(n.get("dimension") == "operation" for f, n in norm if f == "risk_clue")  # 控制权变更条款
    assert any(n.get("date_type") == "expiry" and n.get("date") == "2026-10-31" for _, n in norm)  # 证书到期日


def test_demo_rules_extract_court_and_authority_parties(demo_initial_case):
    roles = {(f.normalized.get("role"), f.normalized.get("entity")) for f in demo_initial_case.facts
             if f.field == "party" and f.evidence_status != "insufficient"}
    assert ("审理法院", "上海市恒川区人民法院") in roles
    assert ("处罚机关", "恒川区生态环境局") in roles  # 机关名后面的“（虚构）”标注不属于名称


def test_demo_rules_revenue_has_period_and_legal_rep_entity(demo_initial_case):
    rev = {(f.doc_id, f.normalized.get("period")): f.normalized["amount"] for f in demo_initial_case.facts
           if f.normalized.get("amount_type") == "revenue" and f.evidence_status != "insufficient"}
    assert sorted(rev.values()) == [320_000_000, 350_000_000] and {p for _, p in rev} == {"FY2024"}
    reps = [(f.normalized.get("entity"), f.value) for f in demo_initial_case.facts if f.field == "legal_rep"]
    assert all("恒远" in str(e) for e, _ in reps), reps  # 章程里的法定代表人也要归到公司名下，而不是“主体”
    assert {v.split("：")[-1] for _, v in reps} == {"张伟明", "张维明"}


def test_korean_request_doc_detected_as_ko(demo_initial_case):
    d = next(d for d in demo_initial_case.documents if d.original_name.startswith("조사요청서"))
    assert d.language == "ko" and d.translation.target_lang == "zh"
    scopes = [f.normalized.get("dimension") for f in demo_initial_case.facts if f.doc_id == d.doc_id and f.field == "scope"]
    assert sorted(scopes) == ["compliance", "equity", "finance", "litigation", "operation"]


def test_duplicate_and_damaged_files_are_handled(demo_initial_case):
    by = {d.original_name: d for d in demo_initial_case.documents}
    assert by["公司章程_恒远科技(副本).docx"].duplicate_of == by["公司章程_恒远科技.docx"].doc_id
    assert by["董事会决议_扫描.pdf"].parse_status in ("needs_manual", "failed")


def test_quote_of_every_kept_fact_is_verified(demo_initial_case):
    bad = [f for f in demo_initial_case.facts if f.evidence_status == "insufficient" and f.origin == "demo_rules"]
    assert len(bad) <= 2, [(f.field, f.value) for f in bad]  # 允许演示注入的错误引用，规则本身不应产出无法核实的摘录


def test_checklist_after_initial_batch_matches_expected(generated, demo_initial_case):
    _, expected = generated
    missing = [i.item_id for i in demo_initial_case.checklist if i.status == "missing"]
    assert [x for x in missing if x.startswith("K")] == expected["missing_after_initial"]  # K05 FY2025 审计、K09 担保/质押说明、K10 关联交易说明
    assert [x for x in missing if x.startswith("CTX-")] == ["CTX-INV-01", "CTX-INV-02"]  # 投资机构规则追加项，样例资料未提供
    st = {i.item_id: i.status for i in demo_initial_case.checklist}
    assert st["K04"] == "provided" and st["K01"] == "provided" and st["K07"] == "provided" and st["K11"] == "provided"


def test_risks_after_initial_batch(generated, demo_initial_case):
    rules = {r.rule_id for r in demo_initial_case.risks}
    assert {"R-INC-CAP", "R-INC-REP", "R-INC-REV", "R-EXP", "R-LIT", "R-PEN", "R-AUD", "R-COC", "R-MISS"} <= rules
    assert not rules & {"R-PLEDGE", "R-RPT"}  # 质押和关联交易要等补件后才出现
    exp = next(r for r in demo_initial_case.risks if r.rule_id == "R-EXP")
    assert "高新技术企业证书" in exp.title and exp.severity == "high"
    assert all(r.title.startswith("需核验") for r in demo_initial_case.risks)
    assert all(r.sources for r in demo_initial_case.risks if r.rule_id != "R-MISS")
    lit = next(r for r in demo_initial_case.risks if r.rule_id == "R-LIT")
    assert lit.severity == "high" and "12,800,000" in lit.title


def test_view_has_events_graph_and_counts(demo_initial_view):
    ev = demo_initial_view["events"]
    assert [e["date"] for e in ev] == sorted(e["date"] for e in ev)
    assert {e["kind"] for e in ev if e["risk"]} >= {"judgment", "penalty", "expiry"}
    assert any(e["expired"] and "高新技术企业证书" in e["doc_name"] for e in ev)
    g = demo_initial_view["graph"]
    labels = {n["label"] for n in g["nodes"]}
    assert "上海恒远智能科技有限公司" in labels and "苏州立达精密机械有限公司" in labels and "恒川区生态环境局" in labels
    assert sum(1 for e in g["edges"] if e["label"].startswith("持股")) == 3  # 章程与名册的同一持股关系合并，不重复画
    reps = [e for e in g["edges"] if e["label"] == "法定代表人"]
    assert len(reps) == 2 and all(e["risk"] for e in reps)
    mat = demo_initial_view["materials"]
    assert mat["counts"]["missing"] == 5 and mat["counts"]["expired"] == 1  # 3 项基础清单 + 2 项机构规则；高新证书过期
    assert demo_initial_view["stats"]["missing_required"] == 6
    assert any(r["kind"] == "expired" and "高新技术企业证书" in r["name"] for r in mat["open"])
    assert demo_initial_view["risk_counts"]["litigation"]["high"] == 1


@pytest.fixture(scope="module")
def demo_two_round(generated, tmp_path_factory):
    out, _ = generated
    s = get_settings(mode="demo", data_dir=tmp_path_factory.mktemp("data2"))
    store = CaseStore(s)
    c = service.create_case(store, "恒远科技收购尽调（虚构，两轮）")
    service.add_paths(store, c.case_id, sorted((out / "initial").iterdir()))
    service.run_agent(store, c.case_id, s)
    letter_before = {lang: render_supplement_request(store.load_case(c.case_id), store.read_json(c.case_id, "caseview.json"), lang) for lang in ("zh", "ko")}
    service.add_paths(store, c.case_id, sorted((out / "supplement").iterdir()), batch="supplement")
    service.run_agent(store, c.case_id, s, trigger="supplement")
    case = store.load_case(c.case_id)
    return case, store.read_json(c.case_id, "caseview.json"), letter_before


def test_supplement_round_resolves_and_adds_pledge(demo_two_round):
    case, _, _ = demo_two_round
    assert [r.batch for r in case.rounds] == ["initial", "supplement"]
    last = case.rounds[-1].summary
    assert set(last["resolved_missing"]) >= {"FY2025 审计报告", "对外担保与股权质押说明", "关联交易说明"} and last["new_missing"] == []
    assert any("质押" in t for t in last["new_risks"]) and any("关联交易" in t for t in last["new_risks"])
    assert len(case.rounds[-1].docs_added) == 3 and case.rounds[-1].summary["facts_added"] > 0


def test_request_letter_lists_the_three_missing_items_then_nothing(demo_two_round):
    case, view, before = demo_two_round
    for name in ("FY2025 审计报告", "对外担保与股权质押说明", "关联交易说明", "高新技术企业证书.pdf"):
        assert name in before["zh"], name
    assert "FY2025 감사보고서" in before["ko"] and "대외 보증 및 지분 질권 설정 설명서" in before["ko"] and "초안 · 미발송" in before["ko"]
    after = render_supplement_request(case, view, "zh")
    assert "FY2025 审计报告" not in after and "高新技术企业证书.pdf" in after  # 证书过期仍需更新，缺件已齐


def test_doc_summaries_show_case_ref_scope_and_risk_clue(demo_initial_view):
    def fields(prefix):
        d = next(d for d in demo_initial_view["doc_summaries"] if d["name"].startswith(prefix))
        return {s["field"]: s for s in d["sections"]}
    assert "case_ref" in fields("民事判决书") and "case_ref" in fields("行政处罚决定书")
    scope = fields("조사요청서")["scope"]
    assert scope["label"] == "调查范围/要求" and len(scope["items"]) == 5
    assert "risk_clue" in fields("Supply_Agreement")  # 控制权变更条款


def test_reader_marks_cover_risk_evidence_on_real_documents(demo_initial, demo_initial_view):
    from docagent.reader import build_reader_html, marks_for_doc
    store, case_id, _ = demo_initial
    case = store.load_case(case_id)
    d = next(d for d in case.documents if d.original_name.startswith("民事判决书"))
    marks = marks_for_doc(demo_initial_view, d.doc_id)
    assert {"risk", "party", "amount"} <= {m.kind for m in marks}
    html = build_reader_html(d.original_name, store.load_blocks(case_id, d.doc_id), store.load_translation(case_id, d.doc_id, "ko"), marks, "zh", "ko",
                             missing_reason=d.translation.note)
    assert 'class="k-risk"' in html and "1,280万元" in html and "未翻译" in html  # 演示模式没有该文件的预置译文
