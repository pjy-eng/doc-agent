"""尽调资料清单核对：把案件里的文件对照可配置清单，判断每一项“已提供 / 缺失 / 已过期”。

匹配只看文件类别、文件名和标题区文字（调用方传入的 doc_text），不读全文：
合同正文里随处可见“担保”“关联交易”，如果读全文，任何合同都会被当成“担保说明”。
同类资料要按年度区分时（FY2024 / FY2025），清单项用 keywords_all，年份优先取文件名，其次取已核实事实的 period。
"""
from __future__ import annotations

import re
from datetime import date

from .models import Case, ChecklistItem, Document

YEAR_RE = re.compile(r"20\d\d")


def _expired_docs(case: Case, cfg: dict, docs: list[Document]) -> set[str]:
    """载明的有效期届满日早于核查日期、且类别属于证照类的文件。"""
    cats = set((cfg.get("expiry_rule") or {}).get("applies_to_categories", []))
    out = set()
    for d in docs:
        if d.category not in cats:
            continue
        for f in case.facts:
            if f.doc_id != d.doc_id or f.evidence_status == "insufficient":
                continue
            n = f.normalized
            if f.field == "date" and n.get("date_type") == "expiry" and n.get("date"):
                try:
                    if date.fromisoformat(n["date"]) < case.check_date:
                        out.add(d.doc_id)
                except ValueError:
                    continue
    return out


def _years_match(case: Case, d: Document, head: str, keywords_all: list[str]) -> bool:
    if not keywords_all:
        return True
    if YEAR_RE.search(d.original_name):
        return all(k in d.original_name for k in keywords_all)
    periods = " ".join(str(f.normalized.get("period") or "") for f in case.facts
                       if f.doc_id == d.doc_id and f.evidence_status != "insufficient")
    if periods.strip():
        return all(k in periods for k in keywords_all)
    return all(k in head for k in keywords_all)


def evaluate_checklist(case: Case, cfg: dict, doc_text: dict[str, str]) -> list[ChecklistItem]:
    """doc_text: doc_id → 文件名 + 标题区文字。返回清单各项的状态；人工覆盖写入 human_status/human_note（不改变程序判断）。"""
    docs = [d for d in case.documents if d.is_active()]
    expired = _expired_docs(case, cfg, docs)
    out: list[ChecklistItem] = []
    for raw in cfg.get("items", []):
        item = ChecklistItem(**raw)
        if item.applicability == "manual":
            item.status = "pending_confirmation"
        else:
            matched = []
            for d in docs:
                if item.accepted_categories and d.category not in item.accepted_categories:
                    continue
                head = (doc_text.get(d.doc_id, "") + " " + d.original_name).lower()
                if item.keywords and not any(k.lower() in head for k in item.keywords):
                    continue
                if not _years_match(case, d, head, item.keywords_all):
                    continue
                matched.append(d.doc_id)
            item.matched_docs = matched
            if not matched:
                item.status = "missing" if item.required else "optional_missing"
            elif all(m in expired for m in matched):
                item.status = "expired"
                item.note = "已提供的文件载明的有效期已届满，需要更新版本"
            else:
                item.status = "provided"
        ov = case.checklist_overrides.get(item.item_id)
        if ov:
            item.human_status, item.human_note = ov.get("status"), ov.get("note", "")
        out.append(item)
    return out


def effective_status(item: ChecklistItem) -> str:
    """人工确认优先于程序判断（但程序判断仍会显示，方便复核）。"""
    return item.human_status or item.status
