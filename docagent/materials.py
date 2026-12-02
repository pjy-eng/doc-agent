"""资料待办台账：页面顶部、第 ③ 步待办、审批摘要、补件函、补件邮件和报告共用的唯一口径。

每一项都有稳定的 key，分为：
- missing        必需资料缺失（清单项）
- expired        已提供但有效期已届满，需要更新（按清单项或按文件去重，同一份文件只算一次）
- confirm        适用性待确认（清单里需人工判断的条件项；未确认前不能算“齐备”）
- parse_failed   文件无法读取，需要客户重新提交或人工处理
以上四类是“未完成”。另有：
- resolved       已处理：本轮补件补齐、发现有效新版本、或人工确认已处理（保留历史）
- not_applicable 人工确认不适用
人工处理记录写在 case.material_overrides[key]（status / note / by / at），任何一次处理都会改变案件视图指纹，从而使依赖旧数据的审批失效。
"""
from __future__ import annotations

import re
from datetime import date

from .models import CATEGORY_LABELS, Case

OPEN_KINDS = ("missing", "expired", "confirm", "parse_failed")
KIND_LABELS = {"missing": "缺失", "expired": "过期需更新", "confirm": "待确认适用性", "parse_failed": "无法读取需重新提交",
               "resolved": "已处理", "not_applicable": "不适用"}
OVERRIDE_LABELS = {"resolved": "人工确认已处理", "not_applicable": "人工确认不适用", "waived": "接受客户说明，不再追补"}
PARSE_FAILED = ("needs_manual", "unsupported", "failed")
_NAME_NOISE = re.compile(r"(扫描件|扫描|副本|复印件|新版|更新|续期|最新|copy|scan|final|v\d+)", re.I)


def _stem(name: str) -> str:
    s = name.rsplit(".", 1)[0]
    s = _NAME_NOISE.sub("", s)
    return re.sub(r"[\d_\-\s()（）\[\]【】.·]+", "", s).lower()


def _expiry_dates(case: Case, doc_id: str) -> list[str]:
    return [f.normalized["date"] for f in case.facts
            if f.doc_id == doc_id and f.field == "date" and f.normalized.get("date_type") == "expiry"
            and f.normalized.get("date") and f.evidence_status != "insufficient"]


def _valid_successor(case: Case, doc_id: str) -> dict | None:
    """同类文件里有一份载明有效期未届满、名称相近的新文件 → 视为已提供有效新版本。"""
    old = case.doc(doc_id)
    if not old:
        return None
    stem = _stem(old.original_name)
    for d in case.documents:
        if d.doc_id == doc_id or not d.is_active() or d.category != old.category:
            continue
        s = _stem(d.original_name)
        if not (len(min(s, stem, key=len)) >= 3 and (s in stem or stem in s)):
            continue
        for x in _expiry_dates(case, d.doc_id):
            try:
                if date.fromisoformat(x) >= case.check_date:
                    return {"doc_id": d.doc_id, "doc_name": d.original_name, "expiry": x}
            except ValueError:
                continue
    return None


def build_material_ledger(case: Case, checklist: list[dict], events: list[dict]) -> dict:
    overrides = case.material_overrides
    docs = {d.doc_id: d for d in case.documents}
    raw: list[dict] = []
    exp_by_doc = {e.get("doc_id"): e.get("date", "") for e in events if e.get("expired")}

    for it in checklist:
        st = it["effective_status"]
        base = {"item_id": it["item_id"], "name": it["name"], "name_ko": it.get("name_ko", ""), "description": it.get("description", ""),
                "description_ko": it.get("description_ko", ""), "doc_ids": list(it.get("matched_docs", [])),
                "doc_names": list(it.get("matched_names", []))}
        if st == "missing" and it.get("required", True):
            raw.append({**base, "key": f"missing:{it['item_id']}", "kind": "missing",
                        "reason": "清单要求的必需资料尚未在案件文件中找到", "action": "向客户补件，或确认不适用", "client_request": True})
        elif st == "expired":
            raw.append({**base, "key": f"expired:{it['item_id']}", "kind": "expired",
                        "expiry": next((exp_by_doc[d] for d in base["doc_ids"] if d in exp_by_doc), ""),
                        "reason": it.get("note") or "已提供文件载明的有效期已届满", "action": "请客户提供续期后的有效文件或办理中证明", "client_request": True})
        elif st == "pending_confirmation":
            raw.append({**base, "key": f"confirm:{it['item_id']}", "kind": "confirm",
                        "reason": "该项是否适用于本案需由负责人判断；未确认前不视为齐备", "action": "确认适用（并核对资料）或标记不适用", "client_request": False})
        elif st == "not_applicable":
            raw.append({**base, "key": f"confirm:{it['item_id']}", "kind": "not_applicable", "reason": it.get("human_note") or "清单人工确认不适用",
                        "action": "", "client_request": False})

    covered = {d for r in raw if r["kind"] == "expired" for d in r["doc_ids"]}
    seen = set()
    for e in events:
        did = e.get("doc_id")
        if not e.get("expired") or did in covered or did in seen:
            continue
        seen.add(did)
        raw.append({"key": f"expired:{did}", "kind": "expired", "item_id": "", "name": e.get("doc_name", did), "name_ko": "",
                    "description": "", "description_ko": "", "doc_ids": [did], "doc_names": [e.get("doc_name", did)],
                    "expiry": e.get("date", ""), "reason": f"文件载明有效期 {e.get('date', '')} 早于核对日期 {case.check_date.isoformat()}",
                    "action": "请客户提供续期后的有效文件或办理中证明", "client_request": True})

    for d in case.documents:
        if d.duplicate_of or d.parse_status not in PARSE_FAILED:
            continue
        note = "；".join(d.parse_notes) or "文件无法解析"
        raw.append({"key": f"parse:{d.doc_id}", "kind": "parse_failed", "item_id": "", "name": d.original_name, "name_ko": "",
                    "description": "", "description_ko": "", "doc_ids": [d.doc_id], "doc_names": [d.original_name],
                    "reason": f"无法读取：{note}", "action": "下载原件人工核对；如确属损坏，请客户重新提交清晰完整版本", "client_request": True})

    open_items, resolved, not_applicable = [], [], []
    for r in raw:
        ov = overrides.get(r["key"])
        if r["kind"] == "expired" and not ov:
            succ = next((s for s in (_valid_successor(case, x) for x in r["doc_ids"]) if s), None)
            if succ:
                resolved.append({**r, "kind": "resolved", "from_kind": "expired", "resolution": "发现有效新版本",
                                 "resolution_note": f"{succ['doc_name']}（有效期至 {succ['expiry']}）", "by": "系统比对", "at": ""})
                continue
        if ov:
            target = not_applicable if ov.get("status") == "not_applicable" else resolved
            target.append({**r, "kind": "not_applicable" if target is not_applicable else "resolved", "from_kind": r["kind"],
                           "resolution": OVERRIDE_LABELS.get(ov.get("status"), ov.get("status", "")), "resolution_note": ov.get("note", ""),
                           "by": ov.get("by", ""), "at": ov.get("at", "")})
            continue
        if r["kind"] == "not_applicable":
            not_applicable.append({**r, "from_kind": "confirm", "resolution": "清单人工确认不适用", "resolution_note": r["reason"], "by": "", "at": ""})
            continue
        open_items.append(r)

    for idx, rd in enumerate(case.rounds, 1):
        for name in rd.summary.get("resolved_missing", []):
            resolved.append({"key": f"round:{idx}:{name}", "kind": "resolved", "from_kind": "missing", "name": name, "doc_ids": [],
                             "doc_names": [], "resolution": f"第 {idx} 轮补件补齐（{rd.batch}）", "resolution_note": "、".join(rd.docs_added),
                             "by": "补件比对", "at": rd.at})

    order = {k: i for i, k in enumerate(OPEN_KINDS)}
    open_items.sort(key=lambda r: (order[r["kind"]], r["key"]))
    for r in open_items + resolved + not_applicable:
        r["kind_label"] = KIND_LABELS[r["kind"]]
        r["categories"] = [CATEGORY_LABELS.get(docs[x].category, docs[x].category) for x in r.get("doc_ids", []) if x in docs]
    counts = {k: sum(1 for r in open_items if r["kind"] == k) for k in OPEN_KINDS}
    counts["open"] = len(open_items)
    counts["client_requests"] = sum(1 for r in open_items if r["client_request"])
    counts["resolved"], counts["not_applicable"] = len(resolved), len(not_applicable)
    return {"open": open_items, "resolved": resolved, "not_applicable": not_applicable, "counts": counts,
            "summary": summary_text(counts)}


def summary_text(counts: dict) -> str:
    parts = [f"{KIND_LABELS[k]} {counts[k]}" for k in OPEN_KINDS if counts.get(k)]
    return " · ".join(parts) if parts else "当前没有未完成的资料待办"


def client_request_lines(ledger: dict, lang: str = "zh") -> list[dict]:
    """补件函 / 邮件正文要向客户提出的事项（缺失、过期、无法读取），与台账同源。"""
    out = []
    for r in ledger.get("open", []):
        if not r.get("client_request"):
            continue
        name = (r.get("name_ko") if lang == "ko" else "") or r["name"]
        desc = (r.get("description_ko") if lang == "ko" else r.get("description")) or ""
        if r["kind"] == "missing":
            text = name + (f" — {desc}" if desc else "")
        elif r["kind"] == "expired":
            exp = r.get("expiry")
            text = (f"{name}（有效期至 {exp}）：请提供续期后的有效文件或办理中的证明" if lang == "zh"
                    else f"{name}（유효기간 {exp}）: 갱신된 유효 문서 또는 갱신 절차 진행 증빙을 제출해 주십시오") if exp else \
                   (f"{name}：已提供文件有效期已届满，请提供更新版本" if lang == "zh" else f"{name}: 유효기간이 만료되었으니 갱신본을 제출해 주십시오")
        else:
            text = (f"{name}：文件无法读取，请重新提交清晰完整的版本" if lang == "zh"
                    else f"{name}: 파일을 읽을 수 없으니 선명하고 완전한 파일을 다시 제출해 주십시오")
        out.append({"key": r["key"], "kind": r["kind"], "text": text})
    return out
