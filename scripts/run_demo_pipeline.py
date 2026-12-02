"""无界面端到端检查（演示模式）：第一批资料 → 补件批 → 事实/来源校验 → 报告。

用法：  .venv/bin/python scripts/run_demo_pipeline.py [--data-dir 临时目录]
只使用虚构样例（samples/case_hengyuan）和演示规则，不调用任何模型；结果不能当作真实模型效果。
预期结果来自 samples/case_hengyuan/expected.json。每项检查打印 PASS/FAIL，任何一项失败则以退出码 1 结束。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docagent import service  # noqa: E402
from docagent.config import get_settings  # noqa: E402
from docagent.letters import render_supplement_request  # noqa: E402
from docagent.reports import render_html, render_markdown  # noqa: E402
from docagent.storage import CaseStore  # noqa: E402

CASE_DIR = ROOT / "samples" / "case_hengyuan"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=None, help="案件数据目录（默认新建临时目录，不影响界面里的案件）")
    args = ap.parse_args()
    if not (CASE_DIR / "expected.json").exists():
        print("缺少样例文件，请先运行：.venv/bin/python samples/generate_kroll_case.py")
        return 2
    expected = json.loads((CASE_DIR / "expected.json").read_text("utf-8"))
    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="docagent_e2e_"))
    settings = get_settings(mode="demo", data_dir=data_dir)
    store = CaseStore(settings)
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = ""):
        checks.append((name, bool(ok), detail))

    t0 = time.time()
    case = service.create_case(store, "E2E · 恒远科技收购尽调（虚构）")
    service.add_paths(store, case.case_id, [CASE_DIR / "initial" / n for n in expected["initial"]])
    run1 = service.run_agent(store, case.case_id, settings, trigger="e2e-initial")
    c1 = store.load_case(case.case_id)
    by = {d.original_name: d for d in c1.documents}

    check("第一批：运行结束", run1.status == "awaiting_review", f"status={run1.status}, steps={len(run1.steps)}")
    check("演示模式未产生 token", run1.usage["input_tokens"] == 0 and run1.usage["output_tokens"] == 0, str(run1.usage))
    check("DOCX 解析", by["公司章程_恒远科技.docx"].parse_status == "parsed")
    check("PDF 文本层解析", by["审计报告_FY2024_恒远科技.pdf"].parse_method.startswith("pdf_text_layer"))
    check("扫描 PDF 走 OCR", by["营业执照_恒远科技_扫描件.pdf"].ocr_pages == [1], by["营业执照_恒远科技_扫描件.pdf"].parse_method)
    check("图片走 OCR", by["股东名册_恒远科技.png"].parse_method == "ocr_tesseract")
    check("重复件被标出", by["公司章程_恒远科技(副本).docx"].duplicate_of == by["公司章程_恒远科技.docx"].doc_id)
    check("损坏文件转人工", by["董事会决议_扫描.pdf"].parse_status in ("needs_manual", "failed"))
    cats = {n: d.category for n, d in by.items()}
    check("新类别识别（诉讼/合规/客户需求）", (cats["民事判决书_(2025)沪0199民初12345号.pdf"], cats["行政处罚决定书_恒环罚〔2025〕88号.pdf"],
                                              cats["조사요청서_한빛인베스트먼트.docx"]) == ("litigation", "compliance", "client_request"), str(cats))
    ko = by["조사요청서_한빛인베스트먼트.docx"]
    check("韩文需求书：识别为韩文并译成中文", ko.language == "ko" and ko.translation.target_lang == "zh" and ko.translation.status == "done", ko.translation.status)
    check("中文文件在演示模式下如实标为“无预置译文”", by["审计报告_FY2024_恒远科技.pdf"].translation.status == "not_available_demo")

    facts = [f for f in c1.facts if f.evidence_status != "insufficient"]
    nm = [(f.field, f.normalized) for f in facts]
    amt = lambda t, v: any(n.get("amount_type") == t and n.get("amount") == v for _, n in nm)  # noqa: E731
    check("注册资本：执照 5,000 万 / 章程 6,000 万", amt("registered_capital", 50_000_000) and amt("registered_capital", 60_000_000))
    check("判决金额 1,280 万、罚款 45 万", amt("judgment_amount", 12_800_000) and amt("fine", 450_000))
    rev = sorted(n["amount"] for f, n in nm if n.get("amount_type") == "revenue" and n.get("period") == "FY2024")
    check("FY2024 营业收入两处数字（审计 3.2 亿 / 管理层 3.5 亿）", rev == [320_000_000, 350_000_000], str(rev))
    check("审计意见：保留意见", any(n.get("opinion") == "qualified" for _, n in nm))
    check("证书有效期至 2026-10-31", any(n.get("date_type") == "expiry" and n.get("date") == "2026-10-31" for _, n in nm))
    check("控制权变更条款被标为风险线索", any(f == "risk_clue" and n.get("dimension") == "operation" for f, n in nm))
    check("调查需求书覆盖五个维度", sorted(n.get("dimension") for f, n in nm if f == "scope") == ["compliance", "equity", "finance", "litigation", "operation"])
    bad = [f for f in c1.facts if f.evidence_status == "insufficient"]
    check("规则抽取的事实都能在原文核实（演示注入的编造摘录除外）", len(bad) <= 1 and all("15,000,000" in f.value for f in bad), str([f.value for f in bad]))

    rules1 = {r.rule_id for r in c1.risks}
    miss1 = [i.item_id for i in c1.checklist if i.status == "missing"]
    check("第一批清单：缺 K05/K09/K10（与 expected.json 一致）", miss1 == expected["missing_after_initial"], str(miss1))
    check("第一批风险：不一致×3、证照过期、诉讼、处罚、审计意见、控制权变更、缺件",
          {"R-INC-CAP", "R-INC-REP", "R-INC-REV", "R-EXP", "R-LIT", "R-PEN", "R-AUD", "R-COC", "R-MISS"} <= rules1 and not rules1 & {"R-PLEDGE", "R-RPT"}, str(sorted(rules1)))
    check("风险标题都是“需核验…”且有来源（缺件类以清单为依据）", all(r.title.startswith("需核验") for r in c1.risks)
          and all(r.sources for r in c1.risks if r.rule_id != "R-MISS"))

    view1 = store.read_json(case.case_id, "caseview.json")
    letter_zh, letter_ko = render_supplement_request(c1, view1, "zh"), render_supplement_request(c1, view1, "ko")
    check("补件请求函（中/韩）列出缺失的 3 项与已过期证书", all(n in letter_zh for n in ("FY2025 审计报告", "对外担保与股权质押说明", "关联交易说明", "高新技术企业证书.pdf"))
          and "자료 보완 요청서" in letter_ko and "초안 · 미발송" in letter_ko)

    service.add_paths(store, case.case_id, [CASE_DIR / "supplement" / n for n in expected["supplement"]], batch="supplement")
    run2 = service.run_agent(store, case.case_id, settings, trigger="e2e-supplement")
    c2 = store.load_case(case.case_id)
    check("补件批：运行结束", run2.status == "awaiting_review", f"status={run2.status}, steps={len(run2.steps)}")
    new = [f for f in c2.facts if f.doc_id not in {d.doc_id for d in c1.documents} and f.evidence_status != "insufficient"]
    nn = [(f.field, f.normalized) for f in new]
    check("补件：股权质押风险线索（远桥 60%）", any(f == "risk_clue" and n.get("dimension") == "equity" and n.get("percent") == 60.0 for f, n in nn))
    check("补件：FY2025 营业收入 3.8 亿", any(n.get("amount_type") == "revenue" and n.get("period") == "FY2025" and n.get("amount") == 380_000_000 for _, n in nn))
    check("补件：关联采购占比 35%", any(f == "risk_clue" and n.get("percent") == 35.0 for f, n in nn))
    check("补件：担保金额 9,000 万 / 3,000 万", any(n.get("amount_type") == "guarantee" and n.get("amount") == 90_000_000 for _, n in nn)
          and any(n.get("amount_type") == "guarantee" and n.get("amount") == 30_000_000 for _, n in nn))

    miss2 = [i.item_id for i in c2.checklist if i.status == "missing"]
    check("补件后清单：必需资料齐全", miss2 == expected["missing_after_supplement"], str(miss2))
    rules2 = {r.rule_id for r in c2.risks} - {"R-MISS"}
    check("补件后风险集合与 expected.json 一致", rules2 == set(expected["risks_after_supplement"]) | {"R-INC-CAP", "R-INC-REP", "R-INC-REV", "R-EXP"},
          str(sorted(rules2)))
    new_rules = rules2 - {r.rule_id for r in c1.risks}
    check("补件新增风险：股权质押、关联交易占比", new_rules == set(expected["risks_new_after_supplement"]), str(sorted(new_rules)))
    last = c2.rounds[-1].summary if len(c2.rounds) == 2 else {}
    check("补件轮次记录：补上 3 项缺件、新增质押与关联交易风险", [r.batch for r in c2.rounds] == ["initial", "supplement"]
          and len(last.get("resolved_missing", [])) == 3 and len(last.get("new_risks", [])) == 2, str(last.get("resolved_missing")))
    ids1, ids2 = {r.risk_id for r in c1.risks}, {r.risk_id for r in c2.risks}
    check("未变化的风险 ID 在补件后保持不变", {i for i in ids1 if not i.startswith("R-MISS")} <= ids2)

    view = store.read_json(case.case_id, "caseview.json")
    html_i, html_c = render_html(c2, view, "internal", mode="demo"), render_html(c2, view, "client", mode="demo")
    md = render_markdown(c2, view, "internal", mode="demo")
    check("内部报告为草稿并标注演示模式", "草稿" in html_i and "演示模式" in html_i)
    check("客户版不含内部证据不足项", "证据不足（未纳入摘要）" not in html_c)
    check("Markdown 报告含时间线", "关键事件时间线" in md)
    out = store.sub(case.case_id, "reports")
    (out / "e2e_internal.html").write_text(html_i, encoding="utf-8")
    (out / "e2e_client.html").write_text(html_c, encoding="utf-8")
    (out / "e2e_internal.md").write_text(md, encoding="utf-8")

    width = max(len(n) for n, _, _ in checks)
    for n, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {n.ljust(width)}  {detail}")
    failed = [n for n, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} 项通过；两次运行共 {len(run1.steps) + len(run2.steps)} 步，用时 {time.time() - t0:.1f}s；报告：{out}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
