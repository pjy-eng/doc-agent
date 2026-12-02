"""报告导出：内部版（中文）/ 客户版（韩文），各有 HTML 与 Markdown。

报告只读取案件视图（caseview，与界面图表相同的一份已校验数据）；两种格式由同一份“内容块”渲染，内容不会不一致。
- 内部版：中文；含缺件清单、各维度风险及证据、关键事件、主体关系、文件摘要、补件前后对比、专家匹配与审批状态、方法与限制。
- 客户版：韩文；事实和风险用韩文译文，没有译文的显示原文并标注“（원문）”；不含证据不足项、内部说明、规则编号、审批人与意见、执行日志。
- “已审核”只看第 ⑤ 步两级审批的结果（见 report_status）：数据变化后审批失效，报告回到草稿。
- 报告不下“违法”结论，风险条目的口径是“需核验”。
"""
from __future__ import annotations

from datetime import datetime
from html import escape

from .llm.base import provider_label_for
from .materials import client_request_lines
from .models import CHECKLIST_LABELS, LANG_LABELS, Case
from .templates import DIMENSION_LABELS_KO
from .workflow import approval_state

CSS = """
body{font-family:-apple-system,"PingFang SC","Apple SD Gothic Neo","Hiragino Sans GB","Microsoft YaHei",sans-serif;max-width:980px;margin:24px auto;padding:0 20px;color:#1f2933;line-height:1.6}
h1{font-size:24px;margin-bottom:4px} h2{font-size:19px;border-bottom:2px solid #e4e7eb;padding-bottom:4px;margin-top:28px} h3{font-size:16px;margin:18px 0 6px}
.banner{padding:10px 14px;border-radius:6px;margin:10px 0;font-size:14px} .draft{background:#fff4e5;border:1px solid #f0b429}
.ok{background:#e3f9e5;border:1px solid #57ae5b} .demo{background:#fdecea;border:1px solid #e66a6a}
table{border-collapse:collapse;width:100%;font-size:13.5px;margin:6px 0} th,td{border:1px solid #d9e2ec;padding:5px 8px;text-align:left;vertical-align:top}
th{background:#f0f4f8} .muted{color:#7b8794;font-size:12.5px}
.tl{border-left:3px solid #2186eb;margin-left:8px;padding-left:16px} .tl div{margin:0 0 10px} .tl b{color:#2186eb} .src{color:#52606d;font-size:12.5px}
"""

# ---------------------------------------------------------------- 客户版（韩文）用语
KO_LABELS = {
    "client_title": "고객용 실사 요약", "overview": "개요", "parties": "주요 당사자", "party_name": "당사자", "party_roles": "문서상 역할", "party_regno": "등록번호",
    "risks": "주요 리스크", "timeline": "타임라인", "supplement": "보완이 필요한 자료", "doc_summary": "문서별 요약", "amounts": "금액",
    "no_events": "검증 가능한 일자가 있는 이벤트를 추출하지 못했습니다.", "no_risks": "현재 자료에서 확인이 필요한 리스크 항목이 없습니다.",
    "no_missing": "현재 기준으로 보완이 필요한 필수 자료가 없습니다.", "original": "（원문）",
}
KO_SEVERITY = {"high": "높음", "medium": "중간", "low": "낮음", "info": "참고"}
KO_CATEGORY = {"contract": "계약서", "entity_cert": "법인 증빙", "financial": "재무자료", "correspondence": "서신·설명서", "litigation": "소송문서",
               "compliance": "행정·준법 문서", "client_request": "고객 요청서", "other": "기타", "pending_manual": "수동 분류 필요"}
KO_LANG = {"zh": "중국어", "en": "영어", "ko": "한국어", "mixed": "중·영 혼합", "unknown": "미확인"}
KO_FIELDS = {"doc_topic": "문서 주제", "party": "당사자·주체 및 역할", "date": "주요 일자", "amount": "금액 및 통화", "equity": "지분 관계", "obligation": "주요 의무·약정",
             "condition": "조건·선행조건", "entity_id": "주체 번호", "legal_rep": "법정대표자", "audit_status": "감사 상태", "request": "요청·조치 사항",
             "case_ref": "사건번호·문서번호", "outcome": "판결·처분 결과", "scope": "조사 범위·요구사항", "risk_clue": "리스크 단서"}
KO_ROLES = {"目标公司": "대상회사", "转让方": "양도인", "受让方": "양수인", "委托人": "의뢰인", "原告": "원고", "被告": "피고", "质权人": "질권자", "出质人": "출질자",
            "股东": "주주", "法定代表人": "법정대표자", "担保人": "보증인", "法院": "법원", "出具方": "발급 기관", "审计机构": "감사인"}
KO_EVENTS = {"incorporation": "설립", "signing": "계약 체결", "effective": "효력 발생", "closing": "거래 종결", "issue": "발급", "expiry": "만료", "judgment": "판결",
             "penalty": "행정처분", "pledge": "지분 질권 설정", "equity_change": "지분 변동", "deadline": "이행·제출 기한"}
SEVERITY_ZH = {"high": "高", "medium": "中", "low": "低", "info": "提示"}
CLIENT_HIDDEN_FIELDS = ("obligation", "condition", "request", "risk_clue")  # 客户版不列这些内部分析性质的栏目


# ================================================================ 状态
def report_status(case: Case, kind: str, view: dict) -> tuple[str, str]:
    """报告是否“已审核”只看第 ⑤ 步的两级审批：负责人和合伙人都有效、且合伙人结论为“接案”才算已审核。内部版与客户版相同。"""
    st = approval_state(case, view)
    lead, partner = st["lead"], st["partner"]
    if lead["status"] == "valid" and partner["status"] == "valid" and partner["decision"] == "接案":
        a, b = case.approvals["lead"], case.approvals["partner"]
        return "approved", f"已审核（项目负责人 {a.by}：{a.decision}；合伙人 {b.by}：{b.decision}，{b.at}）"
    if "invalidated" in (lead["status"], partner["status"]):
        return "invalidated", "审核已失效：审批后数据或推荐人员已变化，需重新审批（当前为草稿）"
    if partner["status"] == "valid":
        return "draft", f"草稿：合伙人结论为“{partner['decision']}”，报告不标为已审核"
    return "draft", "草稿：未经两级人工审批（项目负责人 → 合伙人），不得直接对外使用"


def _status_ko(status: str) -> str:
    return {"approved": "검토 완료 — 내부 2단계 승인(프로젝트 책임자 → 파트너)이 끝난 문서입니다.",
            "invalidated": "검토 무효 — 승인 이후 자료가 바뀌어 재승인이 필요합니다(현재는 초안).",
            }.get(status, "초안 — 내부 승인 전 문서이므로 고객에게 전달하기 전에 검토가 필요합니다.")


# ================================================================ 内容块 → HTML / Markdown
def _cell(x) -> str:
    return str(x if x not in (None, "") else "—")


def _to_html(blocks: list[tuple], lang: str, title: str) -> str:
    h = [f"<!doctype html><html lang='{lang}'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>{escape(title)}</title><style>{CSS}</style></head><body>"]
    for b in blocks:
        k = b[0]
        if k == "title":
            h.append(f"<h1>{escape(b[1])}</h1>")
        elif k == "meta":
            h.append(f"<div class='muted'>{escape(b[1])}</div>")
        elif k == "banner":
            h.append(f"<div class='banner {b[1]}'>{escape(b[2])}</div>")
        elif k == "h2":
            h.append(f"<h2>{escape(b[1])}</h2>")
        elif k == "h3":
            h.append(f"<h3>{escape(b[1])}</h3>")
        elif k == "p":
            h.append(f"<p>{escape(b[1])}</p>")
        elif k == "muted":
            h.append(f"<p class='muted'>{escape(b[1])}</p>")
        elif k == "ul":
            h.append("<ul>" + "".join(f"<li>{escape(x)}</li>" for x in b[1]) + "</ul>")
        elif k == "tl":
            h.append("<div class='tl'>" + "".join(f"<div><b>{escape(d)}</b> {escape(t)}" + (f"<div class='src'>{escape(s)}</div>" if s else "") + "</div>"
                                                  for d, t, s in b[1]) + "</div>")
        elif k == "table":
            h.append("<table><tr>" + "".join(f"<th>{escape(x)}</th>" for x in b[1]) + "</tr>"
                     + "".join("<tr>" + "".join(f"<td>{escape(_cell(c))}</td>" for c in r) + "</tr>" for r in b[2]) + "</table>")
    h.append("</body></html>")
    return "".join(h)


def _md_text(s) -> str:
    return _cell(s).replace("|", "\\|").replace("\n", " ")


def _to_md(blocks: list[tuple]) -> str:
    out: list[str] = []
    for b in blocks:
        k = b[0]
        if k == "title":
            out += [f"# {b[1]}", ""]
        elif k == "meta":
            out += [f"> {b[1]}", ""]
        elif k == "banner":
            out += [f"> **{b[2]}**", ""]
        elif k == "h2":
            out += ["", f"## {b[1]}", ""]
        elif k == "h3":
            out += ["", f"### {b[1]}", ""]
        elif k in ("p", "muted"):
            out += [b[1], ""]
        elif k == "ul":
            out += [f"- {x}" for x in b[1]] + [""]
        elif k == "tl":
            out += [f"- **{d}** {t}" + (f" —— {s}" if s else "") for d, t, s in b[1]] + [""]
        elif k == "table":
            out += ["| " + " | ".join(_md_text(x) for x in b[1]) + " |", "|" + "---|" * len(b[1])]
            out += ["| " + " | ".join(_md_text(c) for c in r) + " |" for r in b[2]] + [""]
    return "\n".join(out)


# ================================================================ 小工具
def _src_full(sources: list[dict], limit: int = 2) -> str:
    return "；".join(f"{s.get('doc_name', '')} {s.get('location_label', '')}{'（OCR）' if s.get('from_ocr') else ''}"
                    f"{'（位置已更正）' if s.get('status') == 'corrected' else ''}：“{s.get('quote', '')}”" for s in sources[:limit])


def _src_ref(sources: list[dict]) -> str:
    return "；".join(f"{s.get('doc_name', '')} {s.get('location_label', '')}".strip() for s in sources[:2])


def _live_risks(view: dict) -> list[dict]:
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    return sorted((r for r in view["risks"] if (r.get("review") or {}).get("status") != "dismissed"), key=lambda r: order.get(r["severity"], 9))


def _tr(text: str | None, tr: str | None) -> str:
    """客户版文字：有译文用译文，没有就显示原文并标注（원문），不假装已翻译。"""
    return tr if tr else f"{text or ''}{KO_LABELS['original']}"


def _data_note(label: str) -> str:
    if label == provider_label_for("demo"):
        return "演示模式：没有调用任何模型，数据不离开本机；分类/抽取为确定性规则，翻译使用预置样例译文。"
    if label.startswith("本机 Qwen"):
        return "文本块和术语表会发送到本机 Ollama（默认 localhost）处理；本地运行不等于满足任何合规或数据出境要求。"
    if label.startswith("Claude API"):
        return "文本块、术语表和任务说明会发送到 Anthropic 的 Claude API 处理；资料不允许外发时不要使用该模式。"
    return "未识别的运行方式，请核对数据去向。"


# ================================================================ 内部版（中文）
def _internal_blocks(case: Case, view: dict, label: str, status: tuple[str, str], extra: dict) -> list[tuple]:
    demo = label == provider_label_for("demo")
    b: list[tuple] = [("title", f"{case.title} · 内部审阅版"),
                      ("meta", f"案件编号 {case.case_id} · 生成时间 {datetime.now():%Y-%m-%d %H:%M} · 核对日期 {case.check_date} · 数据指纹 {view['fingerprint']}"),
                      ("banner", "ok" if status[0] == "approved" else "draft", status[1]),
                      ("banner", "demo" if demo else "ok", f"分析方式：{label}" + ("。演示模式生成：未调用大模型，结果不能作为真实模型效果评估。" if demo else ""))]
    st = view["stats"]
    cats = "、".join(f"{k} {v} 份" for k, v in view["documents_by_category"].items())
    b += [("h2", "一、案件总览"), ("p", f"共收到文件 {st['documents']} 份（{cats}）；有效事实 {st['facts_valid']} 条，证据不足 {st['facts_insufficient']} 条已从正文排除；资料待办：{view['materials']['summary']}。")]
    if view["parties"]:
        b += [("h3", "相关主体"), ("table", ["主体", "文件中所载角色", "编号", "出现文件"],
                                   [[p["name"], "；".join(p["roles"]), "、".join(p["reg_nos"]), "、".join(p["docs"])] for p in view["parties"]])]
    if view["amounts"]:
        b += [("h3", "金额"), ("table", ["内容", "来源"], [[a["value"], _src_full(a["sources"], 1)] for a in view["amounts"]])]

    b += [("h2", "二、缺件清单"),
          ("table", ["编号", "资料", "状态", "已匹配文件", "说明"],
           [[it["item_id"], it["name"] + ("" if it["required"] else "（可选）"), CHECKLIST_LABELS.get(it["effective_status"], it["effective_status"]),
             "、".join(it["matched_names"]), it["human_note"] or it["note"]] for it in view["checklist"]])] if view["checklist"] else [("h2", "二、缺件清单"), ("muted", "尚未生成资料清单。")]
    mat = view["materials"]
    b += [("h3", f"资料待办（{mat['summary']}）")]
    if mat["open"]:
        b.append(("table", ["类型", "资料 / 文件", "原因", "建议处理"], [[r["kind_label"], r["name"], r["reason"], r["action"]] for r in mat["open"]]))
    if mat["resolved"] or mat["not_applicable"]:
        b.append(("table", ["已处理", "资料", "处理方式", "说明", "处理人"],
                  [[r["kind_label"], r["name"], r["resolution"], r["resolution_note"], r["by"]] for r in mat["resolved"] + mat["not_applicable"]]))

    b.append(("h2", "三、风险预警"))
    risks = _live_risks(view)
    if risks:
        b += [("muted", "口径是“需核验”，由程序按规则从已核实事实和清单得出（模型线索只作低优先级提示），不是违法认定。"),
              ("table", ["规则", "等级", "维度", "标题与说明", "依据", "证据", "审核"],
               [[r["rule_id"], SEVERITY_ZH.get(r["severity"], r["severity"]), r["dimension_label"], f"{r['title']}：{r['description']}", r["basis"], _src_full(r["sources"]), r["review"]["label"]] for r in risks])]
    else:
        b.append(("muted", "没有需核验的风险事项。"))

    b.append(("h2", "四、关键事件时间线"))
    if view["events"]:
        b.append(("tl", [(e["date"], f"{e['icon']} {e['title']}｜{e['value']}" + ("　⚠ 需核验" if e["risk"] else ""), _src_full(e["sources"], 1)) for e in view["events"]]))
    else:
        b.append(("muted", "未提取到带有可核实日期的业务事件，不生成时间线。"))

    b.append(("h2", "五、主体与关系"))
    g = view.get("graph", {"nodes": [], "edges": []})
    names = {n["id"]: n["label"] for n in g["nodes"]}
    if g["edges"]:
        b.append(("table", ["从", "关系", "到", "标记"], [[names.get(e["src"], e["src"]), e["label"], names.get(e["dst"], e["dst"]), "⚠ 需核验" if e.get("risk") else ""] for e in g["edges"]]))
    else:
        b.append(("muted", "没有足够的已核实事实生成关系图。"))

    b.append(("h2", "六、文件摘要"))
    for d in view["doc_summaries"]:
        b.append(("h3", f"{d['doc_id']} {d['name']}"))
        if d["duplicate_of"]:
            b.append(("muted", f"与 {d['duplicate_of']} 内容完全相同，作为重复文件不再单独分析。"))
            continue
        b.append(("p", f"类别：{d['category_label']}；语言：{d['language']}；解析：{d['parse_method']}" + (f"；建议名称：{d['suggested_name']}" if d["suggested_name"] else "")))
        if d["parse_status"] in ("needs_manual", "unsupported"):
            b.append(("p", "⚠ 文件无法自动解析，需人工处理。" + "；".join(d["parse_notes"])))
            continue
        if d["topic"]:
            b.append(("p", f"主题：{d['topic']['value']}"))
        for sec in d["sections"]:
            b.append(("p", sec["label"]))
            b.append(("ul", [it["value"] + ("（人工修改）" if it["edited_by_human"] else "") + (f"　〔{_src_full(it['sources'], 1)}〕" if it["sources"] else "") for it in sec["items"]]))
        notes = [f"❓ {q['text']}（{q['label']}）" for q in d["open_questions"]] + [f"✗ 证据不足（未纳入摘要）：{x['value']} —— {'；'.join(x['notes'])}" for x in d["insufficient"]]
        notes += [f"译文一致性检查提示 {d['translation']['flags']} 条，需人工复核。"] if d["translation"]["flags"] else []
        notes += [f"🛡 {s}" for s in d["security_flags"]]
        if d["validity_note"] and d["category"] == "entity_cert":
            notes.append(f"有效期：{d['validity_note']}")
        if notes:
            b.append(("ul", notes))

    b.append(("h2", "七、补件前后对比"))
    if case.rounds:
        b.append(("table", ["轮次", "类型", "新增文件", "补上的缺件", "新增缺件", "新增风险", "已消除风险", "新增事实"],
                  [[i + 1, r.batch, "、".join(r.summary.get("docs_added", [])), "、".join(r.summary.get("resolved_missing", [])), "、".join(r.summary.get("new_missing", [])),
                    "、".join(r.summary.get("new_risks", [])), "、".join(r.summary.get("resolved_risks", [])), r.summary.get("facts_added", 0)] for i, r in enumerate(case.rounds)]))
    else:
        b.append(("muted", "还没有运行记录。"))

    b.append(("h2", "八、专家匹配与审批状态"))
    tm = case.talent_match
    if tm:
        b += [("p", f"检索方法：{tm.method}"),
              ("table", ["排名", "姓名", "职级", "综合分", "利益冲突检查"],
               [[r.rank, r.name, r.title, f"{r.score:.2f}", f"{r.conflict_status}：{r.conflict_note}" if r.conflict_note else r.conflict_status] for r in tm.recommendations])]
        if tm.excluded:
            b.append(("ul", [f"已排除 {e['name']}（{e['kind']}）：{e['reason']}" for e in tm.excluded]))
        b += [("muted", n) for n in tm.notes]
    else:
        b.append(("muted", "尚未运行专家匹配。"))
    ast = approval_state(case, view)
    rows = []
    for role, label_ in (("lead", "项目负责人（能不能做）"), ("partner", "合伙人（要不要做）")):
        a = case.approvals.get(role)
        rows.append([label_, {"none": "未审批", "valid": "有效", "invalidated": "已失效"}[ast[role]["status"]], a.decision if a else "", a.by if a else "", a.at if a else "",
                     a.note if a else "", "、".join(k for k, v in a.checks.items() if v) if a else ""])
    b += [("h3", "审批状态"), ("table", ["级别", "状态", "结论", "审批人", "时间", "意见", "已勾选核对项"], rows)]
    if case.project:
        p = case.project
        b += [("h3", "立项与报价"), ("p", f"项目编号 {p.project_code}；团队：{'、'.join(m['name'] for m in p.team)}；报价合计 {p.quote_total:,.0f} {p.currency}（{p.note}）。"
                                         + (f"已沉淀为案例库 {p.archived_as}。" if p.archived_as else ""))]

    b += [("h2", "九、方法与限制"),
          ("ul", [f"分析方式：{label}。{_data_note(label)}",
                  f"每条事实的来源位置和摘录均由程序核对，证据不足 {st['facts_insufficient']} 条已从正文排除，位置被更正 {st['facts_corrected']} 条。",
                  "PDF 引用使用实际页码；DOCX/TXT 使用段落或表格位置，不编造页码；OCR 来源已标注，可能存在识别误差。",
                  "风险预警是“需核验”事项，不引用法条，不直接认定违法；资料清单、规则阈值和费率均为可配置的演示数据。",
                  "本报告为辅助材料，法律与咨询判断由专业人员作出。"] + [f"{k}：{v}" for k, v in extra.get("appendix", {}).items()]),
          ("muted", "（虚构案例演示，仅用于课程作业）")]
    return b


# ================================================================ 客户版（韩文）
def _client_blocks(case: Case, view: dict, label: str, status: tuple[str, str]) -> list[tuple]:
    L = KO_LABELS
    demo = label == provider_label_for("demo")
    b: list[tuple] = [("title", f"{case.title} · {L['client_title']}"),
                      ("meta", f"사건번호 {case.case_id} · 기준일 {case.check_date} · 데이터 지문 {view['fingerprint']} · 분석 방식: {label}"),
                      ("banner", "ok" if status[0] == "approved" else "draft", _status_ko(status[0]))]
    if demo:
        b.append(("banner", "demo", "데모 모드로 생성되었습니다(규칙 기반, 모델 미사용). 모델 성능을 평가하는 자료가 아닙니다."))
    b.append(("muted", "본 요약은 제출하신 자료를 자동 분석한 뒤 담당자가 검토하여 제공하는 소통용 자료이며 법률 의견이 아닙니다. 리스크 항목은 ‘확인 필요’ 사항이지 위법 여부의 판단이 아닙니다."))

    cats = ", ".join(f"{KO_CATEGORY.get(k, k)} {v}건" for k, v in _ko_category_counts(view).items())
    b += [("h2", L["overview"]), ("p", f"접수 문서 {view['stats']['documents']}건 ({cats})."),]
    if view["parties"]:
        b += [("h3", L["parties"]), ("table", [L["party_name"], L["party_roles"], L["party_regno"]],
                                     [[p["name"], ", ".join(KO_ROLES.get(r, r) for r in p["roles"]), ", ".join(p["reg_nos"])] for p in view["parties"]])]
    if view["amounts"]:
        b += [("h3", L["amounts"]), ("ul", [_tr(a["value"], a.get("value_tr")) for a in view["amounts"]])]

    b.append(("h2", L["risks"]))
    risks = _live_risks(view)
    if risks:
        for r in risks:
            ref = _src_ref(r["sources"])
            b.append(("p", f"[{KO_SEVERITY.get(r['severity'], r['severity'])}｜{DIMENSION_LABELS_KO.get(r['dimension'], r['dimension'])}] "
                           f"{_tr(r['title'], r.get('title_tr'))} — {_tr(r['description'], r.get('description_tr'))}" + (f"（출처: {ref}）" if ref else "")))
    else:
        b.append(("muted", L["no_risks"]))

    b.append(("h2", L["timeline"]))
    if view["events"]:
        b.append(("tl", [(e["date"], f"{KO_EVENTS.get(e['kind'], e['kind'])} — {_tr(e['value'], e.get('value_tr'))}" + ("　⚠ 확인 필요" if e["risk"] else ""), e["doc_name"])
                         for e in view["events"]]))
    else:
        b.append(("muted", L["no_events"]))

    b.append(("h2", L["supplement"]))
    missing = client_request_lines(view["materials"], "ko")
    if missing:
        b.append(("ul", [x["text"] for x in missing]))
    else:
        b.append(("muted", L["no_missing"]))

    b.append(("h2", L["doc_summary"]))
    for d in view["doc_summaries"]:
        b.append(("h3", f"{d['doc_id']} {d['name']}"))
        if d["duplicate_of"]:
            b.append(("muted", f"{d['duplicate_of']}와 내용이 동일한 중복 파일이므로 별도로 분석하지 않았습니다."))
            continue
        b.append(("p", f"{KO_CATEGORY.get(d['category'], d['category'])} · {KO_LANG.get(_lang_key(d['language']), d['language'])}"))
        if d["parse_status"] in ("needs_manual", "unsupported"):
            b.append(("p", "⚠ 자동 분석이 불가능하여 수동 처리가 필요합니다."))
            continue
        if d["topic"]:
            b.append(("p", f"{KO_FIELDS['doc_topic']}: {_tr(d['topic']['value'], d['topic'].get('value_tr'))}"))
        for sec in d["sections"]:
            if sec["field"] in CLIENT_HIDDEN_FIELDS:
                continue
            b.append(("p", KO_FIELDS.get(sec["field"], sec["label"])))
            b.append(("ul", [_tr(it["value"], it.get("value_tr")) for it in sec["items"]]))
    b.append(("muted", "(가상 사례 데모 — 수업 과제용)"))
    return b


def _lang_key(label: str) -> str:
    return next((k for k, v in LANG_LABELS.items() if v == label), "unknown")


def _ko_category_counts(view: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for d in view["doc_summaries"]:
        k = "duplicate" if d["duplicate_of"] else d["category"]
        out[k] = out.get(k, 0) + 1
    return {("중복 파일" if k == "duplicate" else k): v for k, v in out.items()}


# ================================================================ 对外接口
def _prepare(case: Case, view: dict, kind: str, provider_label: str, mode: str, extra: dict | None):
    label = provider_label or provider_label_for(mode)
    status = report_status(case, kind, view)
    blocks = _internal_blocks(case, view, label, status, extra or {}) if kind == "internal" else _client_blocks(case, view, label, status)
    return blocks


def render_html(case: Case, view: dict, kind: str = "internal", provider_label: str = "", mode: str = "demo", extra: dict | None = None) -> str:
    blocks = _prepare(case, view, kind, provider_label, mode, extra)
    return _to_html(blocks, "zh" if kind == "internal" else "ko", blocks[0][1])


def render_markdown(case: Case, view: dict, kind: str = "internal", provider_label: str = "", mode: str = "demo", extra: dict | None = None) -> str:
    return _to_md(_prepare(case, view, kind, provider_label, mode, extra))
