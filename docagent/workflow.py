"""第 ③ 步资料待办核实、第 ⑤ 步立项 / 组队 / 报价 / 脱敏沉淀。

- 流程里不再有两级审批：拟组队保存后由操作人一键确认立项；立项快照绑定团队，之后换人需要重新确认立项。
  报告的“已确认”状态只看立项是否有效（见 reports.report_status）。
- 报价：按职级 × 预设工时 × 费率估算。费率来自 config/rates_demo.json，是虚构的示意数字，不是真实报价。
- 沉淀：Agent 生成脱敏案例卡（去掉主体名称、人名、注册编号、案号），再自动清除残留检查命中的内容；人不复核文本，只授权写入共享案例库。
  案例库变大只是让下次检索能召回更多记录，不是模型训练。脱敏只覆盖案件里已识别出的名称与编号，归档前仍需要人工复核。
- 以上操作都写入案件的审计记录（case.reviews），不调用任何模型，不向外部服务发送数据。
"""
from __future__ import annotations

import json
import math
import re

from .caseview import build_case_view, entity_aliases
from .llm.demo import CASE_REF_RE
from .models import CATEGORY_LABELS, Case, ProjectRecord, QuoteLine, ReviewRecord, now_iso
from .rag import DIM_ORDER, TalentStore
from .storage import CaseStore
from .templates import CONFIG_DIR, DIMENSION_LABELS, load_glossary
from .textutil import locate_quote, norm_for_match, normalize_entity_name

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
INDUSTRY_HINTS = [("智能", "智能制造"), ("自动化", "智能制造"), ("机器人", "智能制造"), ("半导体", "半导体"), ("医药", "生物医药"), ("生物", "生物医药"),
                  ("化工", "化工"), ("新能源", "新能源"), ("物流", "物流"), ("汽车", "汽车零部件"), ("金融", "金融科技"), ("零售", "消费零售")]
USCC_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Z]{18}(?![0-9A-Za-z])")


class WorkflowError(Exception):
    """审批 / 立项 / 沉淀的前置条件不满足；消息是给用户看的中文说明。"""


# ================================================================ 配置与小工具
def load_rates() -> dict:
    return json.loads((CONFIG_DIR / "rates_demo.json").read_text("utf-8"))


def _audit(case: Case, actor: str, target_type: str, target_id: str, action: str, after: str = "", note: str = "") -> None:
    case.reviews.append(ReviewRecord(record_id=f"RV-{len(case.reviews) + 1:04d}", actor=actor, target_type=target_type, target_id=target_id,
                                     action=action, after=after, note=note))


def selected_team(case: Case) -> list[dict]:
    """拟选团队（结构化的 selected_team_ids）及其在当前推荐中的冲突 / 负载 / 语言状态。"""
    tm = case.talent_match
    if not tm:
        return []
    recs = {r.employee_id: r for r in tm.recommendations}
    out = []
    for eid in tm.selected_team_ids:
        r = recs.get(eid)
        out.append({"employee_id": eid, "name": r.name if r else eid, "title": r.title if r else "", "team_name": r.team_name if r else "",
                    "conflict_status": r.conflict_status if r else "not_in_current_recommendations",
                    "load": r.load if r else None, "languages": list(r.languages) if r else []})
    return out


def select_team(store: CaseStore, case_id: str, ids: list[str], by: str = "", note: str = "") -> Case:
    """保存拟组队成员。已立项后换人 → 立项快照失效，需要按新团队重新确认立项。"""
    with store.lock(case_id):
        case = store.load_case(case_id)
        if not case.talent_match:
            raise WorkflowError("请先运行专家匹配")
        if case.project and case.project.archived_as:
            raise WorkflowError(f"项目已归档（{case.project.archived_as}），不能再修改团队")
        allowed = {r.employee_id for r in case.talent_match.recommendations}
        ids = list(dict.fromkeys(ids))
        bad = [x for x in ids if x not in allowed]
        if bad:
            raise WorkflowError(f"团队只能从推荐人员中选择（不在推荐里：{'、'.join(bad)}）")
        before = ",".join(case.talent_match.selected_team_ids)
        case.talent_match.selected_team_ids = ids
        case.talent_match.selected_by, case.talent_match.selected_at = by.strip(), now_iso()
        case.talent_match.selection_note = note.strip()
        case.reviews.append(ReviewRecord(record_id=f"RV-{len(case.reviews) + 1:04d}", actor=by.strip() or "未署名", target_type="team",
                                         target_id="selected_team", action="保存拟组队", before=before, after=",".join(ids), note=note.strip()))
        store.save_case(case)
        return case


MATERIAL_STATUSES = ("resolved", "not_applicable", "waived", "reopen")


def resolve_material(store: CaseStore, case_id: str, key: str, status: str, note: str, by: str) -> Case:
    """人工处理一条资料待办（确认已处理 / 不适用 / 接受说明），或撤销处理（reopen）。记录操作者、时间和说明。"""
    if status not in MATERIAL_STATUSES:
        raise WorkflowError("处理方式无效")
    if not by.strip():
        raise WorkflowError("请填写处理人")
    if status != "reopen" and not note.strip():
        raise WorkflowError("请填写处理说明（例如核对了哪份文件、客户如何答复）")
    with store.lock(case_id):
        case = store.load_case(case_id)
        view = build_case_view(case, store)
        mat = view["materials"]
        keys = {r["key"] for r in mat["open"] + mat["resolved"] + mat["not_applicable"]}
        if key not in keys or key.startswith("round:"):
            raise WorkflowError("该待办不存在或不能人工处理")
        before = json.dumps(case.material_overrides.get(key, {}), ensure_ascii=False)
        if status == "reopen":
            case.material_overrides.pop(key, None)
        else:
            case.material_overrides[key] = {"status": status, "note": note.strip(), "by": by.strip(), "at": now_iso()}
        case.reviews.append(ReviewRecord(record_id=f"RV-{len(case.reviews) + 1:04d}", actor=by.strip(), target_type="material", target_id=key,
                                         action="资料待办处理", before=before, after=status, note=note.strip()))
        store.save_case(case)
        return case


# ================================================================ 报价
def estimate_quote(team: list[dict], rates_cfg: dict) -> tuple[list[QuoteLine], float]:
    """团队里每个职级：人数 × 该职级预设工时 × 费率。费率表里没有的职级不计价，并在行上说明。"""
    rates, hours = rates_cfg["rates"], rates_cfg["hours"]
    counts: dict[str, int] = {}
    for m in team:
        counts[m.get("title", "")] = counts.get(m.get("title", ""), 0) + 1
    order = [r for r in rates if r in counts] + [r for r in counts if r not in rates]
    lines, total = [], 0.0
    for role in order:
        n = counts[role]
        if role in rates and role in hours:
            h = int(hours[role])
            line = QuoteLine(role=role, people=n, hours_each=h, hours=h * n, rate=rates[role], amount=float(rates[role] * h * n))
        else:
            line = QuoteLine(role=role, people=n, hours_each=0, hours=0, rate=0, amount=0.0, note="费率表中没有该职级，未计入报价")
        lines.append(line)
        total += line.amount
    return lines, total


def _duration(team: list[dict], rates_cfg: dict) -> dict:
    per_week = int(rates_cfg.get("hours_per_week", 40))
    longest = max([int(rates_cfg["hours"].get(m.get("title", ""), 0)) for m in team] + [0])
    return {"weeks": math.ceil(longest / per_week) if longest else 0,
            "note": f"按单人最大工时 {longest} 小时 ÷ 每周 {per_week} 小时估算，仅为示意；未计入客户补件和审批的等待时间"}


# ================================================================ 立项
def project_state(case: Case, view: dict | None = None) -> dict:
    """立项快照是否仍对应当前拟组队：none / valid / stale（立项后换了人）/ archived。"""
    p = case.project
    if not p:
        return {"status": "none", "reasons": []}
    if p.archived_as:
        return {"status": "archived", "reasons": [], "library_id": p.archived_as}
    sel = case.talent_match.selected_team_ids if case.talent_match else []
    if list(p.team_ids) != list(sel):
        return {"status": "stale", "reasons": ["立项团队与当前拟组队成员不一致，需要按新团队重新确认立项"]}
    return {"status": "valid", "reasons": []}


def project_preview(case: Case) -> dict:
    """立项前的预估：按当前拟组队估算报价与工期，供第 ⑤ 步展示。"""
    rates = load_rates()
    team = selected_team(case)
    lines, total = estimate_quote(team, rates)
    return {"team": team, "lines": [x.model_dump() for x in lines], "total": total, "currency": rates["currency"],
            "note": rates["note"], "duration": _duration(team, rates)}


def register_project(store: CaseStore, case_id: str, team_ids: list[str] | None, by: str) -> ProjectRecord:
    """按已保存的拟组队立项并估算报价。team_ids 为空时使用当前拟组队。"""
    by = by.strip() or "未署名"
    with store.lock(case_id):
        case = store.load_case(case_id)
        if case.project and case.project.archived_as:
            raise WorkflowError(f"项目已沉淀入库（{case.project.archived_as}），不能再修改组队")
        if not case.talent_match:
            raise WorkflowError("请先在第 ④ 步完成专家匹配")
        selected = list(case.talent_match.selected_team_ids)
        ids = list(dict.fromkeys(team_ids or selected))
        if not ids:
            raise WorkflowError("请先在第 ④ 步确认至少 1 名团队成员")
        recs = {r.employee_id: r for r in case.talent_match.recommendations}
        bad = [i for i in ids if i not in recs]
        if bad:
            raise WorkflowError(f"团队成员只能从第 ④ 步的推荐中选择（不在推荐里：{'、'.join(bad)}）")
        if ids != selected:
            raise WorkflowError("立项团队必须与第 ④ 步确认的团队一致；如需换人，请先回第 ④ 步保存")
        team = [{"employee_id": i, "name": recs[i].name, "title": recs[i].title} for i in ids]
        rates = load_rates()
        lines, total = estimate_quote(team, rates)
        project = ProjectRecord(project_code=f"DD-{case.check_date.year}-{case.case_id[-4:]}", team_ids=ids, team=team, quote_lines=lines,
                                quote_total=total, currency=rates["currency"], note=rates["note"], created_by=by)
        case.project = project
        _audit(case, by, "project", project.project_code, "立项", f"团队 {len(ids)} 人，报价合计 {total:,.0f} {rates['currency']}（{rates['note']}）")
        store.save_case(case)
        return project


# ================================================================ 脱敏
def find_leaks(text: str, secrets: list[str]) -> list[str]:
    """脱敏后仍然出现的敏感字符串（按与引用核对相同的规范化比较：全/半角、空白、大小写不影响）。"""
    nt = norm_for_match(text)
    return [s for s in secrets if norm_for_match(s) and norm_for_match(s) in nt]


def _replace_loose(text: str, secret: str, label: str) -> str:
    pos = 0
    while True:
        span = locate_quote(text, secret, pos)
        if not span:
            return text
        text = text[:span[0]] + label + text[span[1]:]
        pos = span[0] + len(label)


def _role_label(roles: list[str], industry: str) -> str:
    r = "、".join(roles)
    rules = [(("目标",), f"某中国{industry}企业" if industry else "某中国目标企业"), (("委托", "客户", "受让", "收购"), "某韩国投资机构"),
             (("转让", "出让", "卖方"), "某转让方主体"), (("原告", "被告", "诉讼"), "某诉讼相对方"), (("质权", "银行", "债权"), "某金融机构"),
             (("法院", "仲裁"), "某司法机构"), (("行政", "监管", "处罚"), "某行政机关"), (("股东", "持股", "合伙"), "某股东主体"),
             (("担保", "供应", "海外"), "某交易对手")]
    return next((label for keys, label in rules if any(k in r for k in keys)), "某关联方")


def _industry(case: Case, view: dict, target: str) -> str:
    texts = [target] + [f.value for f in case.facts if f.field in ("doc_topic", "scope")]
    for t in texts:
        for kw, name in INDUSTRY_HINTS:
            if kw in t:
                return name
    return ""


NAME_KEYS = ("entity", "holder", "target", "counterparty", "pledgee", "pledgor", "guarantor", "creditor", "plaintiff", "defendant")
_CITY = ("上海", "北京", "杭州", "苏州", "深圳", "广州", "宁波", "南京", "天津", "重庆", "成都", "武汉", "西安", "香港", "无锡", "青岛", "厦门", "合肥", "长沙")
_ZH_SUFFIX = ("（有限合伙）", "(有限合伙)", "有限责任公司", "股份有限公司", "有限公司", "株式会社", "合伙企业", "公司", "企业", "集团", "银行", "商业",
              "投资", "科技", "智能", "精密", "机械", "管理", "咨询", "实业", "贸易", "电子", "信息", "技术", "控股", "发展", "同心", "合伙")
_EN_GENERIC = {"co", "ltd", "limited", "inc", "llc", "ab", "gmbh", "corp", "corporation", "company", "technology", "technologies", "intelligent",
               "investment", "partnership", "management", "enterprise", "commercial", "bank", "precision", "machinery", "automation", "group",
               "holdings", "the", "and", "of", "shanghai", "beijing", "hangzhou", "suzhou", "ningbo", "shenzhen", "china", "korea"}
_PUBLIC_BODY = ("法院", "局", "委员会", "政府", "仲裁委")
_SUSPECT_ZH = re.compile(r"[一-鿿]{2,12}?(?:股份有限公司|有限责任公司|有限公司|合伙企业|商业银行|银行|集团|事务所|株式会社)")
_SUSPECT_EN = re.compile(r"\b[A-Z][A-Za-z&-]+(?:\s+[A-Z][A-Za-z&-]+)*\s+(?:Co\.,?\s*Ltd\.?|Ltd\.?|Inc\.?|LLC|AB|GmbH|Corp\.?|Limited|Bank)(?![A-Za-z])")
_SUSPECT_KO = re.compile(r"[가-힣]{2,10}(?:주식회사|인베스트먼트|투자|은행|유한회사)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE_RE = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}-?\d{7,8}|01[016789]-?\d{3,4}-?\d{4})(?!\d)")
_GENERIC_PREFIX = ("某", "该", "本", "贵", "其", "目标", "关联", "子", "母", "分", "上市", "对方", "我方", "一家", "多家")


def _core(name: str) -> str:
    """名称里最能识别主体的字号部分（“上海恒远智能科技有限公司”→“恒远”，“Shanghai Hengyuan … Co., Ltd.”→“Hengyuan”）。"""
    if any(name.endswith(x) for x in _PUBLIC_BODY):
        return ""
    if re.search(r"[A-Za-z]", name) and not re.search(r"[一-鿿가-힣]", name):
        words = [w for w in re.findall(r"[A-Za-z]+", name) if w.lower() not in _EN_GENERIC]
        return words[0] if words and len(words[0]) >= 4 else ""
    if re.search(r"[가-힣]", name):
        return ""
    n = re.sub(r"[\s（）()]", lambda m: m.group(0) if m.group(0) in "（）()" else "", name)
    for c in _CITY:
        if n.startswith(c):
            n = n[len(c):].lstrip("市")
            break
    changed = True
    while changed:
        changed = False
        for suf in _ZH_SUFFIX:
            if n.endswith(suf) and len(n) > len(suf) + 1:
                n, changed = n[: -len(suf)], True
    return n[:4] if len(n) >= 2 else ""


def _name_groups(case: Case, view: dict, glossary: list[dict]) -> list[dict]:
    """案件里所有可识别主体的全部写法（中/英/韩别名、股东/质权人等字段、关系图节点），按同一主体合并。"""
    companies = [g for g in glossary if g.get("type") == "company"]
    found: dict[str, set] = {}
    for p in view.get("parties", []):
        if p.get("name"):
            found.setdefault(p["name"], set()).update(p.get("roles", []))
    for f in case.facts:
        for k in NAME_KEYS:
            v = f.normalized.get(k)
            if isinstance(v, str) and len(v.strip()) >= 2:
                found.setdefault(v.strip(), set()).update([f.normalized.get("role")] if k == "entity" and f.normalized.get("role") else
                                                          ["股东"] if k == "holder" else ["目标公司"] if k == "target" else [])
    persons = {n["label"] for n in (view.get("graph") or {}).get("nodes", []) if n.get("kind") == "person"} | set(_legal_reps(case))
    for name in list(found):
        if name in persons:
            found.pop(name)
    for n in (view.get("graph") or {}).get("nodes", []):
        if n.get("kind") in ("company", "court", "authority") and n.get("label"):
            found.setdefault(n["label"], set())
    if case.client_alias.strip():
        found.setdefault(case.client_alias.strip(), set()).add("委托人")
    groups: list[dict] = []
    for name, roles in found.items():
        variants = {name}
        for g in companies:
            forms = [g.get(k) for k in ("zh", "en", "ko") if g.get(k)]
            if any(normalize_entity_name(x) and (normalize_entity_name(x) in normalize_entity_name(name) or normalize_entity_name(name) in normalize_entity_name(x)) for x in forms):
                variants.update(forms)
        keys = {normalize_entity_name(v) for v in variants}
        grp = next((g for g in groups if g["keys"] & keys), None)
        if grp:
            grp["variants"] |= variants
            grp["keys"] |= keys
            grp["roles"] |= {r for r in roles if r}
        else:
            groups.append({"variants": variants, "keys": keys, "roles": {r for r in roles if r}})
    for g in groups:
        g["cores"] = sorted({c for v in g["variants"] for c in [_core(v)] if c})
    return groups


def _label_for(group: dict, industry: str) -> str:
    roles = list(group["roles"])
    if roles:
        return _role_label(roles, industry)
    names = " ".join(group["variants"])
    for keys, label in ((("银行", "Bank"), "某金融机构"), (("法院",), "某司法机构"), (("局", "委员会"), "某行政机关")):
        if any(k in names for k in keys):
            return label
    return "某关联方"


def _sensitive_terms(case: Case, view: dict, glossary: list[dict]) -> dict:
    """独立于替换表的检查词表：所有主体写法、字号、人名、文件名、编号。"""
    groups = _name_groups(case, view, glossary)
    reps = _legal_reps(case)
    persons = sorted({n["label"] for n in (view.get("graph") or {}).get("nodes", []) if n.get("kind") == "person"} | set(reps))
    ids = sorted({f.normalized[k] for f in case.facts for k in ("reg_no", "case_ref") if f.normalized.get(k)} |
                 {r for p in view.get("parties", []) for r in p.get("reg_nos", [])})
    files = sorted({d.original_name for d in case.documents} | {d.original_name.rsplit(".", 1)[0] for d in case.documents if len(d.original_name.rsplit(".", 1)[0]) >= 4})
    return {"names": sorted({v for g in groups for v in g["variants"]}), "cores": sorted({c for g in groups for c in g["cores"]}),
            "persons": persons, "ids": ids, "files": files}


def _legal_reps(case: Case) -> list[str]:
    reps: list[str] = []
    for f in case.facts:
        if f.field == "legal_rep":
            m = re.search(r"法定代表人[：:\s]*([一-鿿]{2,4})", f.sources[0].quote if f.sources else "") or re.search(r"[：:]\s*([一-鿿]{2,4})\s*$", f.value)
            if m and m.group(1) not in reps:
                reps.append(m.group(1))
    return reps


def scan_residuals(text: str, case: Case, view: dict, glossary: list[dict]) -> dict:
    """脱敏残留检查。leaks：确定的残留（已知名称、字号、人名、文件名、编号、邮箱电话），必须删除；
    suspected：按名称形态（“××有限公司”“… Co., Ltd.”“…주식회사”）找到的疑似名称，需人工确认是否可识别。"""
    terms = _sensitive_terms(case, view, glossary)
    leaks: list[dict] = []

    def add(term, kind):
        span = locate_quote(text, term)
        if span and not any(x["term"] == term for x in leaks):
            leaks.append({"term": term, "kind": kind, "start": span[0], "end": span[1], "context": text[max(0, span[0] - 12): span[1] + 12]})

    for kind in ("names", "persons", "ids", "files"):
        for t in sorted(terms[kind], key=len, reverse=True):
            if len(norm_for_match(t)) >= 2:
                add(t, {"names": "主体名称", "persons": "人名", "ids": "编号", "files": "文件名"}[kind])
    for c in terms["cores"]:
        pat = re.compile(rf"(?<![A-Za-z]){re.escape(c)}(?![A-Za-z])", re.I) if c.isascii() else re.compile(re.escape(c))
        m = pat.search(text)
        if m and not any(x["start"] <= m.start() < x["end"] for x in leaks):
            leaks.append({"term": c, "kind": "名称字号", "start": m.start(), "end": m.end(), "context": text[max(0, m.start() - 12): m.end() + 12]})
    for rx, kind in ((USCC_RE, "统一社会信用代码"), (CASE_REF_RE, "案号"), (_EMAIL_RE, "邮箱"), (_PHONE_RE, "电话")):
        for m in rx.finditer(text):
            if not any(x["start"] <= m.start() < x["end"] for x in leaks):
                leaks.append({"term": m.group(0), "kind": kind, "start": m.start(), "end": m.end(), "context": text[max(0, m.start() - 12): m.end() + 12]})
    suspected = []
    for rx in (_SUSPECT_ZH, _SUSPECT_EN, _SUSPECT_KO):
        for m in rx.finditer(text):
            t = m.group(0).strip()
            if t.startswith(_GENERIC_PREFIX) or any(x["start"] <= m.start() < x["end"] for x in leaks):
                continue
            if t not in [x["term"] for x in suspected]:
                suspected.append({"term": t, "kind": "疑似名称", "start": m.start(), "end": m.end(), "context": text[max(0, m.start() - 12): m.end() + 12]})
    leaks.sort(key=lambda x: x["start"])
    return {"leaks": leaks, "suspected": suspected, "checked_terms": sum(len(v) for v in terms.values()),
            "note": "自动检查覆盖案件中已识别的主体写法、字号、人名、文件名、编号及常见名称形态；不能保证绝对匿名，仍需人工复核全文。"}


def deidentify(case: Case, view: dict, glossary: list[dict]) -> dict:
    """生成待人工复核的脱敏草稿。返回 card（拟入库）、before_summary（脱敏前，仅界面对比）、replacements、leaks/suspected（独立残留检查）。"""
    groups = _name_groups(case, view, glossary)
    parties = [p for p in view.get("parties", []) if p.get("name")]
    target = next((p["name"] for p in parties if any("目标" in x for x in p.get("roles", []))), "")
    industry = _industry(case, view, target)

    entries: list[tuple[str, str, str]] = []  # (原文, 替换为, 类别)
    by_label: dict[str, list[dict]] = {}
    for g in groups:
        by_label.setdefault(_label_for(g, industry), []).append(g)
    for label, gs in by_label.items():
        for i, g in enumerate(gs):
            to = label if len(gs) == 1 else f"{label}{chr(65 + i)}"
            entries += [(v, to, "company") for v in g["variants"]]
            g["label"] = to
    docs_by_len = sorted(case.documents, key=lambda d: -len(d.original_name))
    file_entries = [(d.original_name, f"[{CATEGORY_LABELS.get(d.category, '文件')}]", "file") for d in docs_by_len]
    for p in parties:
        for reg in p.get("reg_nos", []):
            entries.append((reg, "[注册编号已删除]", "id"))
    for f in case.facts:
        if f.field == "entity_id" and f.normalized.get("reg_no"):
            entries.append((f.normalized["reg_no"], "[注册编号已删除]", "id"))
        if f.field == "case_ref" and f.normalized.get("case_ref"):
            entries.append((f.normalized["case_ref"], "[案号已删除]", "case_ref"))
    reps = _legal_reps(case)
    entries += [(n, "某法定代表人" if len(reps) == 1 else f"某法定代表人{chr(65 + i)}", "person") for i, n in enumerate(reps)]
    others = sorted({n["label"] for n in (view.get("graph") or {}).get("nodes", []) if n.get("kind") == "person"} - set(reps))
    entries += [(n, f"某自然人{chr(65 + i)}", "person") for i, n in enumerate(others)]

    # ---- 脱敏前的内部摘要（带名称）
    client = next((p["name"] for p in parties if any(k in x for x in p.get("roles", []) for k in ("委托", "客户"))), case.client_alias or "客户")
    regs = next((p["reg_nos"][0] for p in parties if p.get("reg_nos") and any("目标" in x for x in p.get("roles", []))), "")
    inner = [x for x in (f"统一社会信用代码 {regs}" if regs else "", f"法定代表人{reps[0]}" if reps else "") if x]
    clause = f"（{'，'.join(inner)}）" if inner else ""
    live = sorted((r for r in view.get("risks", []) if (r.get("review") or {}).get("status") != "dismissed"), key=lambda r: SEVERITY_ORDER.get(r["severity"], 9))
    counts = view.get("risk_counts", {})
    dims = [d for d in DIM_ORDER if sum((counts.get(d) or {}).values())] or list(DIM_ORDER)
    refs = [f.normalized["case_ref"] for f in case.facts if f.field == "case_ref" and f.normalized.get("case_ref")]
    before = (f"{client}拟收购{target or '目标公司'}{clause}，开展跨境并购尽调（接案阶段）。重点工作：{'、'.join(DIMENSION_LABELS[d] for d in dims)}。"
              + (f"接案阶段发现的待核验线索（非已证实结论）：{'；'.join(r['title'] for r in live[:6])}。" if live else "")
              + (f"涉及案号：{'、'.join(refs)}。" if refs else ""))

    # ---- 替换：文件名 → 主体全部写法（长的先换）→ 编号兜底 → 残余字号
    after = before
    done, repl = set(), []
    for src, to, kind in file_entries + sorted(entries, key=lambda e: -len(e[0])):
        if not src.strip() or src in done:
            continue
        done.add(src)
        new = _replace_loose(after, src, to)
        repl.append({"from": src, "to": to, "kind": kind, "applied": new != after})
        after = new
    for m in sorted(set(USCC_RE.findall(after)) | set(CASE_REF_RE.findall(after)), key=len, reverse=True):
        kind, to = ("id", "[注册编号已删除]") if USCC_RE.fullmatch(m) else ("case_ref", "[案号已删除]")
        after = _replace_loose(after, m, to)
        repl.append({"from": m, "to": to, "kind": kind})
    for g in groups:
        for c in g["cores"]:
            pat = re.compile(rf"(?<![A-Za-z]){re.escape(c)}(?![A-Za-z])", re.I) if c.isascii() else re.compile(re.escape(c))
            if pat.search(after):
                after = pat.sub("××", after)
                repl.append({"from": c, "to": "××", "kind": "core"})
    check = scan_residuals(after, case, view, glossary)
    kind_name = {"cn_target_acquisition": "跨境并购尽调"}.get(case.scenario, "尽职调查")
    card = {"year": case.check_date.year, "type": kind_name, "stage": "接案阶段案例（未结案）", "industry": industry or "未标注行业",
            "jurisdiction": "中国", "dimensions": dims, "summary": after,
            "findings_status": "待核验线索，非已证实结论", "deid_status": "待人工复核的脱敏草稿",
            "team": list(case.project.team_ids) if case.project else [],
            "team_role": "接案阶段拟执行成员（未记录实际工时与结果，不构成专家业绩）"}
    return {"card": card, "before_summary": before, "replacements": repl, "leaks": [x["term"] for x in check["leaks"]],
            "residuals": check, "status": "draft_needs_review"}


def auto_scrub(text: str, case: Case, view: dict, glossary: list[dict], max_passes: int = 5) -> tuple[str, list[dict]]:
    """不经人工复核时由 Agent 自动清除残留：确定残留与疑似名称都替换为“××”，直到残留检查不再命中（最多 max_passes 轮）。"""
    removed: list[dict] = []
    for _ in range(max_passes):
        check = scan_residuals(text, case, view, glossary)
        hits = check["leaks"] + check["suspected"]
        if not hits:
            break
        for h in sorted(hits, key=lambda x: -x["start"]):
            text = text[:h["start"]] + "××" + text[h["end"]:]
            removed.append({"term": h["term"], "kind": h["kind"]})
    return text, removed


def archive_preview(case: Case, view: dict, glossary: list[dict]) -> dict:
    """第 ⑤ 步展示用：Agent 自动脱敏后将要写入案例库的内容与检查结果（人不需要复核文本）。"""
    d = deidentify(case, view, glossary)
    final, removed = auto_scrub(d["card"]["summary"], case, view, glossary)
    check = scan_residuals(final, case, view, glossary)
    return {"card": {**d["card"], "summary": final}, "replacements": len(d["replacements"]) + len(removed),
            "auto_removed": removed, "clean": not (check["leaks"] or check["suspected"]), "checked_terms": check["checked_terms"],
            "note": check["note"]}


def authorize_archive(store: CaseStore, talent_store: TalentStore, case_id: str, by: str) -> str:
    """人工只做授权：Agent 生成并自动清理脱敏文本，残留检查全部通过后写入案例库。"""
    case = store.load_case(case_id)
    view = build_case_view(case, store)
    glossary = load_glossary(store.case_dir(case_id))
    prev = archive_preview(case, view, glossary)
    if not prev["clean"]:
        raise WorkflowError("自动脱敏后残留检查仍有命中，未写入案例库；请联系知识管理员处理")
    return archive_case(store, talent_store, case_id, True, by.strip() or "未署名", prev["card"]["summary"], [], auto=True)


def archive_case(store: CaseStore, talent_store: TalentStore, case_id: str, authorized: bool, by: str,
                 summary: str | None = None, confirmed_suspected: list[str] | None = None, auto: bool = False) -> str:
    """把脱敏案例卡写入共享案例库，返回 LIB 编号。
    前置条件：已立项、立项快照与当前团队一致、人工授权、文本没有确定残留，疑似名称已确认或已被自动清除。
    任何一步不满足都不写入；写入后保存失败会回滚案例库。"""
    if not authorized:
        raise WorkflowError("写入案例库需要先授权")
    if not by.strip():
        raise WorkflowError("请填写操作人姓名")
    with store.lock(case_id):
        case = store.load_case(case_id)
        if case.project is None:
            raise WorkflowError("尚未立项，不能沉淀案例")
        if case.project.archived_as:
            raise WorkflowError(f"该项目已沉淀为 {case.project.archived_as}，不重复写入")
        view = build_case_view(case, store)
        ps = project_state(case, view)
        if ps["status"] != "valid":
            raise WorkflowError("当前不能归档：" + "；".join(ps["reasons"]))
        glossary = load_glossary(store.case_dir(case_id))
        d = deidentify(case, view, glossary)
        final = (summary if summary is not None else d["card"]["summary"]).strip()
        if not final:
            raise WorkflowError("拟归档文本为空")
        check = scan_residuals(final, case, view, glossary)
        leaks = [x["term"] for x in check["leaks"]] or (d["leaks"] if summary is None else [])
        if leaks:
            raise WorkflowError(f"脱敏后仍含 {len(leaks)} 处可识别信息（{'、'.join(leaks[:5])}），未写入案例库，请修改后再试")
        pending = [x["term"] for x in check["suspected"] if x["term"] not in (confirmed_suspected or [])]
        if pending:
            raise WorkflowError(f"有 {len(pending)} 处疑似名称需逐条确认不可识别（{'、'.join(pending[:5])}），或修改文本后再试")
        how = (f"Agent 自动脱敏并通过残留检查；{by.strip()} 授权写入（未逐句人工复核）" if auto
               else f"人工复核通过（{by.strip()}）")
        card = {**d["card"], "summary": final, "deid_status": f"{how}；自动残留检查未发现已知名称/编号，不保证绝对匿名"}
        lib_id = talent_store.add_case(card)
        try:
            case.project.archived_as, case.project.archived_by, case.project.archived_at = lib_id, by.strip(), now_iso()
            case.project.deid_review = {"draft": d["card"]["summary"], "final": final, "edited": final != d["card"]["summary"], "by": by.strip(),
                                        "at": now_iso(), "confirmed_suspected": list(confirmed_suspected or []), "checked_terms": check["checked_terms"],
                                        "mode": "auto" if auto else "manual"}
            _audit(case, by.strip(), "library", lib_id, "沉淀案例",
                   f"脱敏替换 {len(d['replacements'])} 处；" + ("Agent 自动清理残留，人工授权写入" if auto else f"人工{'修改' if final != d['card']['summary'] else '未修改'}草稿"))
            store.save_case(case)
        except Exception:
            talent_store.remove_case(lib_id)
            raise
        return lib_id


# ================================================================ 五步的真实状态（流程栏、页首与按钮共用）
STEP_STATUS_LABELS = {"not_started": "未开始", "in_progress": "进行中", "attention": "需要你", "waiting": "等待客户", "blocked": "受阻",
                      "done": "已完成"}


def step_status(case: Case | None, view: dict | None, active_run: dict | None = None) -> list[dict]:
    """每一步：status / label / reason / action。status 为 attention 表示需要人来操作。"""
    from .outreach import outreach_state

    def s(status, reason="", action=""):
        return {"status": status, "label": STEP_STATUS_LABELS[status], "reason": reason, "action": action}
    if not case or view is None:
        return [s("attention", "输入目标公司名称，Agent 去资料库找文件夹", "新建案例")] + [s("not_started")] * 4
    out = []
    docs = case.documents
    if docs:
        out.append(s("done", f"已从{'文件夹' if case.source_folder else '案件'}读取 {len(docs)} 份文件"))
    else:
        out.append(s("attention", "没有找到可读取的文件：请把资料放进公司文件夹后重新扫描", "重新扫描文件夹"))
    pending_docs = [d for d in docs if d.parse_status in ("pending", "ocr_pending") and not d.duplicate_of]
    if active_run and active_run.get("running"):
        out.append(s("in_progress", "Agent 正在解析、翻译和核对来源"))
    elif not case.run_ids:
        out.append(s("not_started", "读取文件后自动运行") if docs else s("not_started", "等待文件"))
    elif active_run and active_run.get("status") == "failed":
        out.append(s("blocked", f"上次运行失败：{active_run.get('error', '')}", "重新运行"))
    elif pending_docs:
        out.append(s("in_progress", f"{len(pending_docs)} 份新文件等待分析"))
    else:
        out.append(s("done", "解析、翻译与来源核对已完成"))
    if not case.run_ids:
        out.append(s("not_started", "分析后生成缺件清单"))
    else:
        o = outreach_state(case, view)
        if o["pending"]:
            out.append(s("attention", f"有 {o['pending']} 项缺件待你核实", "核实缺件"))
        elif o["request_items"] and not o["sent_current"]:
            out.append(s("attention", f"补件邮件已写好（{len(o['request_items'])} 项），待你发送", "发送邮件"))
        elif o["request_items"]:
            out.append(s("waiting", "补件邮件已发送，客户回传后放进文件夹并重新扫描"))
        else:
            out.append(s("done", "资料齐备，无需补件"))
    tm = case.talent_match
    if not tm:
        out.append(s("not_started", "进入此步时 Agent 自动匹配"))
    elif not tm.selected_team_ids:
        out.append(s("attention", "Agent 已推荐人选，待你确认团队", "确认团队"))
    else:
        out.append(s("done", f"团队 {len(tm.selected_team_ids)} 人"))
    ps = project_state(case, view)
    if ps["status"] == "none":
        out.append(s("attention", "确认立项", "确认立项") if tm and tm.selected_team_ids else s("not_started", "确认团队后立项"))
    elif ps["status"] == "stale":
        out.append(s("attention", ps["reasons"][0], "重新确认立项"))
    elif ps["status"] == "archived":
        out.append(s("done", f"已写入案例库 {ps['library_id']}"))
    else:
        out.append(s("attention", "已立项，待你授权写入案例库", "授权写入"))
    return out
