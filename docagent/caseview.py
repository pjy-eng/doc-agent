"""案件视图：把经过引用校验的事实汇总为一份数据，供摘要、图表和报告共同读取。

只使用 evidence_status 为 verified/corrected 且未被人工驳回的事实；“证据不足”的事实单独列出。
摘要正文由程序从已核实事实拼装（每条都带来源），模型推测（open_questions）单独标注。
"""
from __future__ import annotations

import json
from datetime import date

from .checklist import effective_status
from .graph import build_graph
from .materials import build_material_ledger, valid_successor
from .models import CATEGORY_LABELS, FACT_TYPE_LABELS, LANG_LABELS, REVIEW_LABELS, Case
from .storage import CaseStore
from .templates import DATE_TYPES, DIMENSION_LABELS, FIELD_LABELS, load_glossary, load_risk_rules
from .textutil import normalize_entity_name, short_hash

# 事件线只保留有业务含义的日期（其他日期、报告期末、函件日期、营业期限起始不进入事件线，仍在各文件摘要里可查）
EVENT_KINDS = {
    "incorporation": ("🏢", "成立"), "signing": ("✍️", "签署"), "effective": ("✅", "生效"), "closing": ("🔚", "交割/期限"),
    "issue": ("📄", "签发"), "expiry": ("⏳", "有效期届满"), "judgment": ("⚖️", "判决"), "penalty": ("🧾", "行政处罚"),
    "pledge": ("🔒", "股权质押登记"), "equity_change": ("🔁", "股权变更"), "deadline": ("📌", "提交/履行期限"),
}
ALWAYS_RISK_EVENTS = {"judgment", "penalty", "pledge"}
SEVERITIES = ("high", "medium", "low", "info")

SECTION_ORDER = ["party", "entity_id", "legal_rep", "case_ref", "date", "amount", "outcome", "equity", "obligation", "condition", "request",
                 "scope", "audit_status", "risk_clue"]


def _src(f) -> list[dict]:
    return [s.model_dump() for s in f.sources if s.status != "insufficient"]


def entity_aliases(glossary: list[dict], zh_only: bool = False) -> dict[str, str]:
    """规范化名称 → 标准写法。zh_only=True 时标准写法只用中文名（关系图用，节点文字短）。"""
    m = {}
    for g in glossary:
        if g.get("type") == "company":
            canon = g["zh"] if (zh_only or g["zh"] == g["en"]) else f"{g['zh']}（{g['en']}）"
            for k in ("zh", "en", "ko"):
                if g.get(k):
                    m[normalize_entity_name(g[k])] = canon
    return m


def build_events(case: Case, valid: list, doc_by_id: dict, expiry_categories: list[str]) -> list[dict]:
    """业务事件线：每个事件说明“哪份文件、什么事、是否需要核验”，而不是把所有日期堆在一起。"""
    events = []
    for f in valid:
        n = f.normalized
        kind = n.get("date_type", "other")
        if f.field != "date" or not n.get("date") or kind not in EVENT_KINDS:
            continue
        d = doc_by_id.get(f.doc_id)
        icon, label = EVENT_KINDS[kind]
        expired = False
        if kind == "expiry":
            try:
                expired = date.fromisoformat(n["date"]) < case.check_date and d is not None and d.category in expiry_categories
            except ValueError:
                pass
        name = d.original_name if d else f.doc_id
        renewed = valid_successor(case, f.doc_id) if expired else None  # 已有有效新版本：仍标“已过期”（补件台账依赖），但不再算风险
        tag = ("（已过期，已提供新版本）" if renewed else "（已过期）") if expired else ""
        events.append({
            "date": n["date"], "kind": kind, "kind_label": label, "icon": icon,
            "title": f"{label}{tag}：{name}", "doc_id": f.doc_id, "doc_name": name,
            "fact_id": f.fact_id, "value": f.value, "value_tr": f.translations.get(case.client_language), "detail": next((x.quote for x in f.sources if x.status != "insufficient"), ""),
            "risk": kind in ALWAYS_RISK_EVENTS or (expired and not renewed), "expired": expired, "renewed_by": renewed["doc_id"] if renewed else "",
            "sources": _src(f),
        })
    events.sort(key=lambda e: (e["date"], e["doc_id"], e["kind"]))
    return events


def build_case_view(case: Case, store: CaseStore) -> dict:
    glossary = load_glossary(store.case_dir(case.case_id))
    aliases = entity_aliases(glossary)
    dismissed = set(case.dismissed_facts)
    valid = [f for f in case.facts if f.evidence_status != "insufficient" and f.fact_id not in dismissed]
    insufficient = [f for f in case.facts if f.evidence_status == "insufficient" and f.fact_id not in dismissed]
    doc_by_id = {d.doc_id: d for d in case.documents}
    lang = case.client_language  # 事实/风险的客户语言译文（没有译文就是 None）

    # ---------------- 时间线（只用已核实的日期事实）
    timeline = []
    for f in valid:
        if f.field == "date" and f.normalized.get("date"):
            d = doc_by_id.get(f.doc_id)
            timeline.append({
                "date": f.normalized["date"], "date_type": f.normalized.get("date_type", "other"),
                "type_label": DATE_TYPES.get(f.normalized.get("date_type", "other"), "其他日期"),
                "doc_id": f.doc_id, "doc_name": d.original_name if d else f.doc_id,
                "category": CATEGORY_LABELS.get(d.category, "") if d else "",
                "fact_id": f.fact_id, "value": f.value, "value_tr": f.translations.get(lang), "edited_by_human": f.edited_by_human,
                "sources": _src(f),
            })
    timeline.sort(key=lambda e: (e["date"], e["doc_id"]))

    # ---------------- 主体（按术语表别名合并中英文名称）
    parties: dict[str, dict] = {}
    for f in valid:
        if f.field in ("party", "entity_id") and f.normalized.get("entity"):
            raw = f.normalized["entity"]
            canon = aliases.get(normalize_entity_name(raw), raw)
            p = parties.setdefault(canon, {"name": canon, "roles": [], "reg_nos": [], "docs": [], "fact_ids": []})
            if f.normalized.get("role") and f.normalized["role"] not in p["roles"]:
                p["roles"].append(f.normalized["role"])
            if f.normalized.get("reg_no") and f.normalized["reg_no"] not in p["reg_nos"]:
                p["reg_nos"].append(f.normalized["reg_no"])
            if f.doc_id not in p["docs"]:
                p["docs"].append(f.doc_id)
            p["fact_ids"].append(f.fact_id)

    # ---------------- 单文件摘要
    doc_summaries = []
    for d in case.documents:
        fs = [f for f in valid if f.doc_id == d.doc_id]
        topic = next((f for f in fs if f.field == "doc_topic"), None)
        sections = []
        for field in SECTION_ORDER:
            items = [{"fact_id": f.fact_id, "value": f.value, "value_tr": f.translations.get(lang), "fact_type": f.fact_type,
                      "fact_type_label": FACT_TYPE_LABELS[f.fact_type], "edited_by_human": f.edited_by_human,
                      "evidence_status": f.evidence_status, "sources": _src(f)} for f in fs if f.field == field]
            if items:
                sections.append({"field": field, "label": FIELD_LABELS[field], "items": items})
        expiry = [f for f in fs if f.field == "date" and f.normalized.get("date_type") == "expiry"]
        doc_summaries.append({
            "doc_id": d.doc_id, "name": d.original_name, "suggested_name": d.suggested_name,
            "category": d.category, "category_label": CATEGORY_LABELS.get(d.category, d.category),
            "language": LANG_LABELS.get(d.language, d.language), "parse_status": d.parse_status,
            "parse_method": d.parse_method, "duplicate_of": d.duplicate_of, "ocr_pages": d.ocr_pages,
            "page_count": d.page_count, "paragraph_count": d.paragraph_count,
            "topic": {"value": topic.value, "value_tr": topic.translations.get(lang), "sources": _src(topic)} if topic else None,
            "sections": sections,
            "validity_note": "" if expiry else "未提供明确有效期（不判定是否过期）",
            "open_questions": [{"text": q, "fact_type": "model_inference",
                                "label": "模型推测" if d.analysis_mode in ("ollama", "claude") else "演示规则生成的待核查问题（非模型）"}
                               for q in d.open_questions],
            "insufficient": [{"fact_id": f.fact_id, "value": f.value,
                              "notes": [s.verify_note for s in f.sources]} for f in insufficient if f.doc_id == d.doc_id],
            "translation": d.translation.model_dump(), "security_flags": d.security_flags,
            "parse_notes": d.parse_notes, "analysis_mode": d.analysis_mode,
        })

    amounts = [{"fact_id": f.fact_id, "doc_id": f.doc_id, "value": f.value, "value_tr": f.translations.get(lang), **{k: f.normalized.get(k) for k in ("amount", "currency", "amount_type", "period")},
                "sources": _src(f)} for f in valid if f.field == "amount"]
    by_cat: dict[str, int] = {}
    for d in case.documents:
        k = "重复文件" if d.duplicate_of else (CATEGORY_LABELS.get(d.category, d.category) if d.is_active() else "待人工处理")
        by_cat[k] = by_cat.get(k, 0) + 1

    rules = load_risk_rules()
    events = build_events(case, valid, doc_by_id, rules.get("expiry_categories", []))
    checklist = [{"item_id": it.item_id, "name": it.name, "name_ko": it.name_ko, "description": it.description,
                  "description_ko": it.description_ko, "required": it.required, "status": it.status,
                  "effective_status": effective_status(it), "matched_docs": it.matched_docs,
                  "matched_names": [doc_by_id[i].original_name for i in it.matched_docs if i in doc_by_id],
                  "note": it.note, "human_status": it.human_status, "human_note": it.human_note} for it in case.checklist]
    risks = [{"risk_id": r.risk_id, "rule_id": r.rule_id, "category": r.category, "dimension": r.dimension,
              "dimension_label": DIMENSION_LABELS.get(r.dimension, r.dimension), "origin": r.origin, "title": r.title,
              "description": r.description, "title_tr": (r.translations.get(lang) or {}).get("title"),
              "description_tr": (r.translations.get(lang) or {}).get("description"), "action_tr": (r.translations.get(lang) or {}).get("action"), "basis": r.basis, "basis_type": r.basis_type, "severity": r.severity,
              "recommended_action": r.recommended_action, "fingerprint": r.fingerprint,
              "review": {**r.review.model_dump(), "label": REVIEW_LABELS[r.review.status]},
              "sources": [x.model_dump() for x in r.sources if x.status != "insufficient"]} for r in case.risks]
    risk_counts = {dim: {sev: 0 for sev in SEVERITIES} for dim in DIMENSION_LABELS}
    for r in case.risks:
        if r.review.status != "dismissed":
            risk_counts[r.dimension][r.severity] += 1
    graph = build_graph(case, valid, entity_aliases(glossary, zh_only=True))
    materials = build_material_ledger(case, checklist, events)
    # 风险汇总口径：全部领域聚合；已驳回的不计入“未处理”，但保留在列表和处理历史里
    by_sev = {sev: sum(risk_counts[d][sev] for d in risk_counts) for sev in SEVERITIES}
    dismissed_n = sum(1 for r in case.risks if r.review.status == "dismissed")
    risk_summary = {"by_severity": by_sev, "open": sum(by_sev.values()), "dismissed": dismissed_n, "total": len(case.risks),
                    "confirmed": sum(1 for r in case.risks if r.review.status == "confirmed"),
                    "basis": "全部领域聚合；已驳回的风险不计入未处理数，仍保留在列表和处理记录中"}

    view = {
        "case": {"case_id": case.case_id, "title": case.title, "scenario": case.scenario,
                 "client_language": case.client_language, "internal_language": case.internal_language, "check_date": case.check_date.isoformat()},
        "documents_by_category": by_cat,
        "parties": list(parties.values()),
        "timeline": timeline,
        "events": events,
        "checklist": checklist,
        "risks": risks,
        "risk_counts": risk_counts,
        "risk_summary": risk_summary,
        "materials": materials,
        "graph": graph,
        "amounts": amounts,
        "doc_summaries": doc_summaries,
        "insufficient_facts": [{"fact_id": f.fact_id, "doc_id": f.doc_id, "value": f.value,
                                "notes": [s.verify_note for s in f.sources]} for f in insufficient],
        "stats": {
            "documents": len(case.documents),
            "active_documents": sum(1 for d in case.documents if d.is_active()),
            "duplicates": sum(1 for d in case.documents if d.duplicate_of),
            "needs_manual": sum(1 for d in case.documents if d.parse_status in ("needs_manual", "unsupported")),
            "facts_valid": len(valid), "facts_insufficient": len(insufficient),
            "facts_corrected": sum(1 for f in valid if f.evidence_status == "corrected"),
            "missing_required": materials["counts"]["missing"] + materials["counts"]["expired"],
            "materials_open": materials["counts"]["open"],
        },
    }
    view["fingerprint"] = short_hash(json.dumps(view, ensure_ascii=False, sort_keys=True, default=str), 16)
    return view
