"""提取模板、尽调清单、术语表的加载。

模板按文件类别选择（合同 / 主体证明 / 财务资料 / 函件 / 通用）。
清单为可配置的“演示尽调清单”，不是权威法律标准。
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from .config import PROJECT_ROOT
from .textutil import short_hash

CONFIG_DIR = PROJECT_ROOT / "config"

FIELD_LABELS = {
    "doc_topic": "文件主题",
    "party": "当事方/主体及角色",
    "date": "关键日期",
    "amount": "金额与币种",
    "equity": "持股关系",
    "obligation": "主要义务/承诺",
    "condition": "条件/先决条件",
    "entity_id": "主体编号",
    "legal_rep": "法定代表人",
    "audit_status": "审计状态",
    "request": "请求/待办事项",
    "case_ref": "案号/文号",
    "outcome": "判决/处罚结果",
    "scope": "调查范围/要求",
    "risk_clue": "风险线索",
}

DATE_TYPES = {
    "signing": "签署日期", "effective": "生效日期", "closing": "交割日期/期限", "issue": "签发日期",
    "expiry": "有效期届满", "incorporation": "成立日期", "letter": "函件日期", "period_end": "报告期末",
    "deadline": "履行/提交期限", "term_start": "期限起始", "other": "其他日期",
    "judgment": "判决日期", "penalty": "处罚日期", "equity_change": "股权变更", "pledge": "质押登记",
}
AMOUNT_TYPES = {
    "transaction_price": "交易价款", "registered_capital": "注册资本", "capital_contribution": "出资额",
    "installment": "分期付款", "revenue": "营业收入", "net_profit": "净利润", "total_assets": "总资产",
    "total_liabilities": "总负债", "deposit": "定金/保证金", "penalty": "违约金", "other": "其他金额",
    "judgment_amount": "判决金额", "fine": "罚款", "guarantee": "担保金额", "contract_value": "合同金额", "related_party": "关联交易金额",
}

TEMPLATES: dict[str, dict] = {
    "contract": {
        "label": "合同模板",
        "fields": ["doc_topic", "party", "entity_id", "date", "amount", "equity", "obligation", "condition", "risk_clue"],
        "guidance": "当事方及角色（转让方/受让方/目标公司等）、签署/交割日期、交易价款与分期、持股比例、主要义务、先决条件。",
    },
    "entity_cert": {
        "label": "主体证明模板",
        "fields": ["doc_topic", "party", "entity_id", "legal_rep", "date", "amount", "equity", "risk_clue"],
        "guidance": "主体名称、注册编号、法定代表人、注册资本、成立日期、签发日期、明确写出的有效期/届满日、股东及持股比例。",
    },
    "financial": {
        "label": "财务资料模板",
        "fields": ["doc_topic", "party", "date", "amount", "audit_status", "risk_clue"],
        "guidance": "报表主体、报告期末、营业收入/净利润/总资产/总负债（含币种与期间）、是否经审计。",
    },
    "correspondence": {
        "label": "函件模板",
        "fields": ["doc_topic", "party", "entity_id", "date", "amount", "request", "obligation"],
        "guidance": "发函方/收函方/代理关系、函件日期、函中引用的协议日期与金额、提出的请求与期限。",
    },
    "litigation": {
        "label": "诉讼文书模板",
        "fields": ["doc_topic", "party", "case_ref", "date", "amount", "outcome", "obligation", "risk_clue"],
        "guidance": "原告/被告、案号、案由、立案与判决日期、判项（谁向谁支付什么）、判决金额，以及是否已生效、是否可上诉等原文明确写出的情况。",
    },
    "compliance": {
        "label": "行政·合规文件模板",
        "fields": ["doc_topic", "party", "case_ref", "date", "amount", "outcome", "obligation", "risk_clue"],
        "guidance": "作出机关、当事人、文号、处罚/许可日期、处罚结果与罚款金额、履行期限和救济途径，只记录文书原文写出的内容。",
    },
    "client_request": {
        "label": "客户调查需求模板",
        "fields": ["doc_topic", "party", "date", "scope", "request"],
        "guidance": "委托人与目标公司、委托日期、调查范围（股权/财务/运营/诉讼/合规，每项一条 scope 并填写 dimension）、回复期限和交付要求。",
    },
    "generic": {
        "label": "通用模板",
        "fields": ["doc_topic", "party", "date", "amount"],
        "guidance": "仅提取文件主题、明确出现的主体、日期和金额。",
    },
}
CATEGORY_TO_TEMPLATE = {
    "contract": "contract", "entity_cert": "entity_cert", "financial": "financial",
    "correspondence": "correspondence", "litigation": "litigation", "compliance": "compliance",
    "client_request": "client_request", "other": "generic", "pending_manual": "generic",
}

SCENARIOS = {
    "cn_target_acquisition": {"label": "收购中国目标公司尽调（默认演示）", "checklist": "checklist_cn_target_acquisition.json", "validated": True},
    "cross_border_dd": {"label": "跨境投资尽调（默认演示）", "checklist": "checklist_cross_border_dd.json", "validated": True},
    "immigration": {"label": "移民/签证申请（扩展模板）", "checklist": "checklist_immigration.json", "validated": False},
    "litigation": {"label": "诉讼/仲裁准备（扩展模板）", "checklist": "checklist_litigation.json", "validated": False},
}


CLIENT_RULES = {
    "investment_fund": {"label": "投资机构", "items": [
        {"item_id":"CTX-INV-01","name":"投资决策与授权记录","description":"确认投资审批链及授权范围","required":True,"applicability":"applicable","accepted_categories":["entity_cert","correspondence","other","pending_manual"],"keywords":["投资决策","投资委员会","授权","investment committee","investment approval"]},
        {"item_id":"CTX-INV-02","name":"关联方及利益冲突披露","description":"核对交易关联关系与潜在利益冲突","required":True,"applicability":"applicable","accepted_categories":["compliance","correspondence","other","pending_manual"],"keywords":["关联方","利益冲突","related party","conflict of interest"]}
    ]},
    "law_firm": {"label": "律所", "items": [
        {"item_id":"CTX-LAW-01","name":"委托范围与利益冲突核查记录","description":"确认委托主体、服务范围及冲突检索结论","required":True,"applicability":"applicable","accepted_categories":["client_request","compliance","correspondence","other","pending_manual"],"keywords":["委托范围","利益冲突","engagement letter","conflict check"]},
        {"item_id":"CTX-LAW-02","name":"客户授权及案件期限信息","description":"核对授权文件、程序节点和期限","required":True,"applicability":"applicable","accepted_categories":["litigation","client_request","other","pending_manual"],"keywords":["授权委托","开庭","期限","power of attorney","hearing"]}
    ]},
    "insurer": {"label": "保险公司", "items": [
        {"item_id":"CTX-INS-01","name":"保单及承保范围","description":"根据险种和保单版本判断适用保障范围","required":True,"applicability":"applicable","accepted_categories":["contract","other","pending_manual"],"keywords":["保单","保险合同","承保","policy","coverage"]},
        {"item_id":"CTX-INS-02","name":"事故经过与理赔材料","description":"核对事故时间线、报案和损失证明材料","required":True,"applicability":"applicable","accepted_categories":["correspondence","other","pending_manual"],"keywords":["事故经过","报案","理赔","损失证明","claim","incident"]}
    ]}
}


def load_checklist(scenario: str, context: dict | None = None) -> dict:
    context = context or {}
    scope = context.get("engagement_scope") or scenario
    scope_scenario = {"cross_border_dd": "cross_border_dd", "litigation": "litigation"}.get(scope, scenario)
    spec = SCENARIOS.get(scope_scenario, SCENARIOS["cn_target_acquisition"])
    cfg = json.loads((CONFIG_DIR / spec["checklist"]).read_text("utf-8"))
    client_type = context.get("client_type") or "investment_fund"
    rules = CLIENT_RULES.get(client_type, CLIENT_RULES["investment_fund"])
    context_items = list(rules["items"])
    industry = (context.get("target_industry") or "").lower()
    jurisdiction = (context.get("target_jurisdiction") or "China").strip().lower()
    if any(k in industry for k in ("finance", "financial", "bank", "金融", "银行")):
        context_items.append({"item_id":"CTX-IND-FIN-01","name":"金融业务许可与监管资料","description":"按目标公司的金融业务类型确认许可和监管报送要求","required":True,"applicability":"manual","accepted_categories":["compliance","entity_cert","other","pending_manual"],"keywords":["金融许可","监管报送","financial license","regulatory filing"]})
    if any(k in industry for k in ("manufactur", "industrial", "制造", "工业")):
        context_items.append({"item_id":"CTX-IND-MFG-01","name":"生产经营及环境安全许可","description":"根据生产地点和经营范围确认适用许可","required":True,"applicability":"manual","accepted_categories":["compliance","entity_cert","other","pending_manual"],"keywords":["排污许可","安全生产","环评","environmental permit","safety permit"]})
    if jurisdiction and jurisdiction not in ("china", "中国", "prc", "cn"):
        context_items.append({"item_id":"CTX-JUR-01","name":"境外主体登记及文件形式要求","description":"确认当地登记证明、翻译及认证/公证要求","required":True,"applicability":"manual","accepted_categories":["entity_cert","other","pending_manual"],"keywords":["登记证明","公证","认证","company registry","notarization","legalization"]})
    cfg["items"].extend(context_items)
    basis = cfg.setdefault("knowledge_basis", {})
    basis["resolved_context"] = {
        "client_type": client_type, "client_type_label": rules["label"],
        "target_industry": context.get("target_industry") or "general",
        "target_jurisdiction": context.get("target_jurisdiction") or "China",
        "engagement_scope": context.get("engagement_scope") or scenario,
        "selection_key": "engagement_scope → checklist; client_type + industry + jurisdiction → context checks"
    }
    basis["scope"] = f"{basis.get('scope', spec['label'])}；按{rules['label']}规则和行业/法域上下文增加检查项，条件适用项需负责人确认"
    return cfg


def load_risk_rules() -> dict:
    """演示风险规则的阈值、严重程度和文案（config/risk_rules_demo.json）；不是法律标准，可按案件调整。"""
    return json.loads((CONFIG_DIR / "risk_rules_demo.json").read_text("utf-8"))


DIMENSION_LABELS = {"equity": "股权", "finance": "财务", "operation": "运营", "litigation": "诉讼", "compliance": "合规", "general": "综合"}
DIMENSION_LABELS_KO = {"equity": "지분", "finance": "재무", "operation": "운영", "litigation": "소송", "compliance": "컴플라이언스", "general": "종합"}


# ---------------------------------------------------------------- 术语表
GLOSSARY_FIELDS = ["zh", "en", "ko", "type", "note"]


def default_glossary_path() -> Path:
    return CONFIG_DIR / "glossary_default.csv"


def parse_glossary_csv(text: str) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        zh, en, ko = (r.get("zh") or "").strip(), (r.get("en") or "").strip(), (r.get("ko") or "").strip()
        if zh and (en or ko):
            rows.append({"zh": zh, "en": en, "ko": ko, "type": (r.get("type") or "").strip(), "note": (r.get("note") or "").strip()})
    return rows


def glossary_pairs(glossary: list[dict], src: str, tgt: str) -> list[tuple[str, str]]:
    """取出 (源语言术语, 目标语言术语) 对；任一侧为空的行跳过。mixed 按中文处理。"""
    src = "zh" if src == "mixed" else src
    out = []
    for g in glossary:
        a, b = (g.get(src) or "").strip(), (g.get(tgt) or "").strip()
        if a and b and a != b:
            out.append((a, b))
    return out


def glossary_to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=GLOSSARY_FIELDS)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in GLOSSARY_FIELDS})
    return buf.getvalue()


def load_glossary(case_dir: Path | None = None) -> list[dict]:
    """案件术语表优先（可编辑），否则使用默认术语表。"""
    if case_dir is not None:
        p = case_dir / "glossary.csv"
        if p.exists():
            return parse_glossary_csv(p.read_text("utf-8"))
    return parse_glossary_csv(default_glossary_path().read_text("utf-8"))


def glossary_version(rows: list[dict]) -> str:
    return short_hash(json.dumps(rows, ensure_ascii=False, sort_keys=True), 8)
