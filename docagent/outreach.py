"""第 ③ 步补件：人工只核实缺件是否属实，收件人与邮件内容由 Agent 自动填写，人只点发送。

- 核实：资料待办里每一项由人判断“属实”（确实缺，写进补件邮件）或“不属实”（实际已有 / 不适用，转为已处理）。
  “属实”记在 case.material_checks[key]，不改变台账；“不属实”走 workflow.resolve_material，进入台账历史并写审计记录。
- 邮件：收件人来自公司文件夹的联系人说明或文件正文中的邮箱（见 folders.resolve_contact）；正文只列人工核实为属实的项。
  全部待办核实完、且有收件人时才能发送。发送记录写入 case.emails。
"""
from __future__ import annotations

from .materials import client_request_lines
from .models import Case, ReviewRecord, now_iso
from .storage import CaseStore
from .workflow import WorkflowError, resolve_material

NOT_TRUE_LABEL = {"missing": "不属实：资料实际已提供", "expired": "不属实：文件仍在有效期内", "parse_failed": "不属实：文件可以正常读取",
                  "confirm": "不需要：本案不适用"}


def _requestable(r: dict) -> bool:
    return bool(r.get("client_request")) or r["kind"] == "confirm"


def outreach_state(case: Case, view: dict) -> dict:
    mat = view.get("materials") or {"open": []}
    items = []
    for r in mat.get("open", []):
        chk = case.material_checks.get(r["key"])
        items.append({"key": r["key"], "kind": r["kind"], "kind_label": r.get("kind_label", ""), "name": r["name"], "name_ko": r.get("name_ko", ""), "reason": r.get("reason", ""),
                      "action": r.get("action", ""), "doc_ids": r.get("doc_ids", []), "verdict": (chk or {}).get("verdict", ""),
                      "checked_by": (chk or {}).get("by", ""), "not_true_label": NOT_TRUE_LABEL.get(r["kind"], "不属实")})
    pending = sum(1 for x in items if not x["verdict"])
    confirmed = {x["key"] for x in items if x["verdict"] == "confirmed"}
    lines = {r["key"]: r["text"] for r in client_request_lines(mat, "zh")}
    request_items = []
    for r in mat.get("open", []):
        if r["key"] not in confirmed or not _requestable(r):
            continue
        text = lines.get(r["key"]) or (r["name"] + (f" — {r['description']}" if r.get("description") else ""))
        request_items.append({"key": r["key"], "text": text})
    last = case.emails[-1] if case.emails else None
    keys = {x["key"] for x in request_items}
    sent_current = bool(last and keys and keys <= set(last.get("keys", [])))
    return {"items": items, "pending": pending, "request_items": request_items, "sent_current": sent_current, "last_email": last}


def set_material_check(store: CaseStore, case_id: str, key: str, verdict: str, by: str) -> Case:
    """verdict: confirmed（属实，需补）/ not_true（不属实）/ reset（撤销核实）。"""
    from .caseview import build_case_view
    by = by.strip() or "未署名"
    if verdict not in ("confirmed", "not_true", "reset"):
        raise WorkflowError("核实结果无效")
    case = store.load_case(case_id)
    view = build_case_view(case, store)
    mat = view["materials"]
    item = next((r for r in mat["open"] if r["key"] == key), None)
    if verdict == "not_true":
        if not item:
            raise WorkflowError("该缺件项已不在待办中")
        status = "not_applicable" if item["kind"] == "confirm" else "resolved"
        case = resolve_material(store, case_id, key, status, f"人工核实：{NOT_TRUE_LABEL.get(item['kind'], '不属实')}", by)
    elif verdict == "reset":
        if key in case.material_overrides:
            case = resolve_material(store, case_id, key, "reopen", "", by)
    if verdict == "confirmed" and not item:
        raise WorkflowError("该缺件项已不在待办中")
    with store.lock(case_id):
        case = store.load_case(case_id)
        if verdict == "confirmed":
            case.material_checks[key] = {"verdict": "confirmed", "by": by, "at": now_iso()}
        else:
            case.material_checks.pop(key, None)
        case.reviews.append(ReviewRecord(record_id=f"RV-{len(case.reviews) + 1:04d}", actor=by, target_type="material_check", target_id=key,
                                         action="核实缺件", after=verdict))
        store.save_case(case)
        return case


def email_draft(case: Case, view: dict, contact: dict) -> dict:
    o = outreach_state(case, view)
    company = contact.get("company") or case.target_company or "贵司"
    greet = f"{contact['name']}您好：" if contact.get("name") else "您好："
    items = "\n".join(f"{i}. {x['text']}" for i, x in enumerate(o["request_items"], 1))
    body = (f"{greet}\n\n我们正在开展{case.target_company or case.title}的尽职调查。经核对贵方已提供的资料，烦请补充以下事项：\n\n{items}\n\n"
            "如相关资料暂无法提供，请告知预计提供时间及原因。资料仅用于本项目尽职调查。\n\n感谢配合。")
    blockers = []
    if o["pending"]:
        blockers.append(f"还有 {o['pending']} 项缺件没有核实")
    if not o["request_items"]:
        blockers.append("没有核实为属实的缺件，无需发送")
    if not contact.get("email"):
        blockers.append("没有找到收件人邮箱：请在公司文件夹里放一份“_联系人.txt”")
    return {"to": contact.get("email", ""), "to_name": contact.get("name", ""), "company": company, "contact_source": contact.get("source", ""),
            "subject": f"尽职调查资料补充请求｜{case.target_company or case.title}", "body": body,
            "keys": [x["key"] for x in o["request_items"]], "ready": not blockers, "blockers": blockers}


def record_email(store: CaseStore, case_id: str, draft: dict, by: str, delivered: bool, note: str = "") -> dict:
    entry = {"to": draft["to"], "subject": draft["subject"], "body": draft["body"], "keys": draft["keys"], "by": by.strip() or "未署名",
             "at": now_iso(), "delivered": delivered, "note": note}
    with store.lock(case_id):
        case = store.load_case(case_id)
        case.emails.append(entry)
        case.reviews.append(ReviewRecord(record_id=f"RV-{len(case.reviews) + 1:04d}", actor=entry["by"], target_type="email", target_id=draft["to"],
                                         action="发送补件邮件" if delivered else "记录补件邮件（未实际投递）", after=f"{len(draft['keys'])} 项", note=note))
        store.save_case(case)
    return entry
