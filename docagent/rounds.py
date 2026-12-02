"""补件轮次对比：这一轮相比上一轮，哪些缺件补上了、新增了哪些风险、多了多少事实。

只比较两份案件视图（caseview）：缺件看清单的“有效状态”（含人工确认），风险按 risk_id 比较，
所以同一个问题在重新分析后不会被当成“新风险”。
"""
from __future__ import annotations


def _missing(view: dict) -> dict[str, str]:
    return {i["item_id"]: i["name"] for i in view.get("checklist", []) if i.get("required", True) and i.get("effective_status") == "missing"}


def diff_views(old: dict | None, new: dict) -> dict:
    old = old or {}
    old_missing, new_missing = _missing(old), _missing(new)
    old_names = {i["item_id"]: i["name"] for i in old.get("checklist", [])}
    new_status = {i["item_id"]: i.get("effective_status") for i in new.get("checklist", [])}
    old_risks = {r["risk_id"]: r["title"] for r in old.get("risks", [])}
    new_risks = {r["risk_id"]: r["title"] for r in new.get("risks", [])}
    old_docs = {d["doc_id"] for d in old.get("doc_summaries", [])}
    return {
        "resolved_missing": [name for k, name in old_missing.items() if new_status.get(k) not in (None, "missing")],
        "new_missing": [name for k, name in new_missing.items() if k not in old_missing],
        "new_risks": [t for k, t in new_risks.items() if k not in old_risks],
        "resolved_risks": [t for k, t in old_risks.items() if k not in new_risks],
        "facts_added": max(0, new.get("stats", {}).get("facts_valid", 0) - old.get("stats", {}).get("facts_valid", 0)),
        "docs_added": [d["name"] for d in new.get("doc_summaries", []) if d["doc_id"] not in old_docs],
    }
