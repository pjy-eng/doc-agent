"""演示模式：不调用任何模型。

- 分类：关键词/版式规则；
- 翻译：只返回 samples/demo_responses/translations.json 中为虚构样例预置的译文，
  没有预置译文的段落明确标为“演示模式无预置译文”，不会伪造翻译；
- 抽取：确定性的正则规则（可重复），输出格式与真实模型相同，同样经过程序引用校验；
- 可选“演示注入”：在一个英文函件上模拟模型返回错误页码 / 无法核实的摘录，用于展示校验逻辑。
演示模式的结果不能计入真实模型性能评估。
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from ..config import PROJECT_ROOT, Settings
from ..models import TextBlock
from ..templates import AMOUNT_TYPES, DATE_TYPES
from ..textutil import find_amounts, find_dates, find_reg_numbers, fmt_amount, has_negation, nfkc, norm_for_match
from .base import BaseLLM, LLMResult

FIXTURE_DIR = PROJECT_ROOT / "samples" / "demo_responses"

CN_COMPANY = r"[一-鿿A-Za-z（）()]{2,40}?(?:股份有限公司|有限责任公司|有限公司|合伙企业[（(]有限合伙[）)]|合伙企业)"
EN_COMPANY = r"[A-Z][A-Za-z&'.\-]*(?:\s+[A-Z&][A-Za-z&'.\-]*)*\s+(?:Limited|Ltd\.?|LLP|Inc\.?|Co\., Ltd\.|Corporation|AB\b|GmbH\b)(?:\s*\(Limited Partnership\))?"
COMPANY_RE = re.compile(f"({CN_COMPANY}|{EN_COMPANY})")
ROLE_PREFIX = re.compile(r"^(?:\d+|目标公司|转让方|受让方|甲方|乙方|股东|其余|以及|包括|由|及|和|与|系|即|为|名称)+")


def clean_company(name: str) -> str:
    return ROLE_PREFIX.sub("", name.strip())


ROLE_WORDS = ["转让方", "受让方", "甲方", "乙方", "丙方", "目标公司", "出让方", "买方", "卖方", "担保方"]
LITIGANT_RE = re.compile(r"^(?P<role>原告|被告|第三人|当事人)[：:]\s*(?P<rest>.+)$")
EN_ROLE_RE = re.compile(r"(?P<name>" + EN_COMPANY + r")\s*\(the \"(?P<role>Supplier|Buyer|Seller|Purchaser|Licensor|Licensee)\"\)")
ORG_HEAD_RE = re.compile(r"^(?P<org>[一-鿿]{3,20}?(?:人民法院|仲裁委员会|[一-鿿]局|委员会))\s*(?:\(虚构\))?$")  # 文书抬头的作出机关
KO_PARTY_RE = re.compile(r"^(?P<label>의뢰인|대상회사)\s*[:：]\s*(?P<rest>.+)$")
KO_SCOPE_RE = re.compile(r"^\(\d\)\s*(?P<kw>지분|재무|운영|소송|준법)\s*[:：]\s*(?P<body>.+)$")
KO_DIM = {"지분": "equity", "재무": "finance", "운영": "operation", "소송": "litigation", "준법": "compliance"}
DIM_ZH = {"equity": "股权", "finance": "财务", "operation": "运营", "litigation": "诉讼", "compliance": "合规"}
CASE_REF_RE = re.compile(r"[（(]\d{4}[）)][^\s，。,；;（()）]{1,14}?\d+号|[一-鿿]{1,6}[〔\[(]\d{4}[〕\])]\d+号")
ITEM_RE = re.compile(r"^[一二三四五六七八九十]+、")

CLASS_RULES = {
    "contract": {"title": [r"协议", r"合同", r"Agreement"],
                 "strong": [r"本协议由", r"转让方（甲方）", r"受让方（乙方）", r"This Agreement", r"hereby agree"],
                 "weak": [r"甲方", r"乙方", r"违约", r"先决条件", r"conditions precedent", r"签署"]},
    "entity_cert": {"title": [r"营业执照", r"CERTIFICATE OF", r"股东名册", r"章程", r"Register of Members", r"Incumbency", r"证书$"],
                    "strong": [r"统一社会信用代码", r"Company Number", r"登记机关", r"Name of Company", r"Date of Incorporation", r"证书编号", r"发证机关"],
                    "weak": [r"法定代表人", r"注册资本", r"成立日期", r"持股比例"]},
    "financial": {"title": [r"Management Accounts", r"财务报表", r"资产负债表", r"利润表", r"审计报告", r"管理层情况说明", r"管理层说明"],
                  "strong": [r"Revenue", r"Net profit", r"Total assets", r"营业收入", r"净利润", r"审计意见", r"保留意见"],
                  "weak": [r"Unaudited", r"未经审计", r"FY20\d\d"]},
    "correspondence": {"title": [r"^致[：:]", r"^Dear", r"LLP$", r"^关于[：:]", r"^(?!管理层).{0,30}说明$"],
                       "strong": [r"^Dear ", r"Yours faithfully", r"Yours sincerely", r"^Re:", r"^致[：:]", r"^关于[：:]", r"此致", r"随函"],
                       "weak": [r"We act for", r"please", r"请", r"联系人"]},
    "litigation": {"title": [r"民事判决书", r"民事裁定书", r"判决书", r"裁定书", r"仲裁裁决书", r"^裁决书$", r"起诉状"],
                   "strong": [r"原告", r"被告", r"判决如下", r"诉讼请求", r"被申请人", r"裁决如下", r"仲裁庭"],
                   "weak": [r"受理费", r"仲裁费", r"上诉", r"审理"]},
    "compliance": {"title": [r"行政处罚决定书", r"行政处罚", r"责令改正通知书", r"整改通知"],
                   "strong": [r"当事人[：:]", r"并处罚款", r"行政复议", r"处罚决定"],
                   "weak": [r"罚款", r"整改"]},
    "client_request": {"title": [r"실사\s*요청서", r"조사\s*요청", r"调查需求|尽调需求|尽职调查委托"],
                       "strong": [r"조사 범위", r"의뢰인", r"调查范围", r"委托人"],
                       "weak": [r"요청", r"확인해 주십시오", r"回复期限"]},
}
TEMPLATE_FOR = {"contract": "contract", "entity_cert": "entity_cert", "financial": "financial",
                "correspondence": "correspondence", "litigation": "litigation", "compliance": "compliance",
                "client_request": "client_request", "other": "generic"}

DATE_RULES = [  # (类型, 关键词)；顺序即优先级
    ("judgment", r"判决日期|作出判决|判决作出|判决时间"),
    ("penalty", r"处罚日期|作出处罚|处罚作出|处罚决定日期"),
    ("expiry", r"质押期限至|担保期限至|质押期限届满"),  # 质押/担保到期日不是登记事件，要排在 pledge 之前
    ("pledge", r"质押登记|出质登记|质押设立"),
    ("equity_change", r"股权变更|变更登记|工商变更"),
    ("letter", r"요청일|委托日期|函件日期"),
    ("expiry", r"有效期至|有效期限至|valid until|expir|届满|(?<!截)至\s*$"),
    ("closing", r"交割|closing|completion"),
    ("signing", r"签署|签订|签字|订立|dated|made on|entered into|signed"),
    ("issue", r"发证|核发|签发|date of issue|issued"),
    ("incorporation", r"成立日期|incorporat|设立日期|注册日期"),
    ("effective", r"生效|effective|take[s]? effect"),
    ("period_end", r"截至|as at|as of|year ended|period ended"),
    ("term_start", r"营业期限|期限自"),
]
DEADLINE_RE = re.compile(r"前|之前|以前|不晚于|before|no later than|not later than|within|内|까지|기한", re.I)
AMOUNT_RULES = [
    ("fine", r"罚款|罚金|\bfine\b"),
    ("related_party", r"关联(?:方)?(?:采购|交易|销售)?(?:金额|额)|related[- ]party"),
    ("guarantee", r"担保|债权本金|被担保"),
    ("contract_value", r"合同(?:总)?金额|合同总价|contract value|total contract"),
    ("installment", r"第[一二三四五六七八九十]期|期次|首期|instal+ment"),
    ("transaction_price", r"价款|对价|转让价|purchase price|consideration"),
    ("registered_capital", r"注册资本|registered capital"),
    ("capital_contribution", r"出资"),
    ("revenue", r"营业收入|revenue|turnover"),
    ("net_profit", r"净利润|net profit"),
    ("total_assets", r"总资产|total assets"),
    ("total_liabilities", r"总负债|total liabilities"),
    ("deposit", r"定金|保证金|deposit"),
    ("penalty", r"违约金|liquidated damages|penalty"),
]
OBLIGATION_RE = re.compile(r"应当|应于|应向|应按|须|必须|不得|保证|承诺|shall|must|undertake", re.I)
CONDITION_RE = re.compile(r"先决条件|前提条件|conditions? precedent|subject to", re.I)
REQUEST_RE = re.compile(r"^(please|kindly)|\bwe request\b|^请|烦请|如有问题请", re.I)
TOPIC_HINT = re.compile(r"协议|合同|章程|证明|执照|名册|报表|说明|决议|判决书|处罚决定书|审计报告|证书|요청서|Certificate|Agreement|Accounts|Resolution", re.I)


def _amount_type(window: str, sent: str) -> str | None:
    """金额类型：先看金额前 30 个字符里离金额最近的关键词（“营业收入…，净利润为…”这类多金额句才不会串），再看整句。"""
    best, best_end = None, -1
    for t, pat in AMOUNT_RULES:
        for m in re.finditer(pat, window, re.I):
            if m.end() > best_end:
                best, best_end = t, m.end()
    if best:
        return best
    for t, pat in AMOUNT_RULES:
        if re.search(pat, sent, re.I):
            return t
    return None


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。；;])|(?<=\.)\s+(?=[A-Z(\[])", text)
    return [p.strip() for p in parts if p and p.strip()]


def _sentence_at(text: str, pos: int) -> str:
    start = 0
    for s in _sentences(text):
        i = text.find(s, start)
        if i <= pos < i + len(s) + 1:
            return s
        start = i + len(s) if i >= 0 else start
    return text


def _clip(s: str, n: int = 300) -> str:
    """只在过长时截断，并在词边界处截断、标注省略号，避免半个单词。"""
    s = s.strip()
    if len(s) <= n:
        return s
    cut = s[:n]
    sp = cut.rfind(" ")
    if sp > n * 0.6:
        cut = cut[:sp]
    return cut.rstrip(" ,;，；") + "…"


def _snap_words(text: str, a: int, b: int) -> tuple[int, int]:
    """把窗口边界移到词边界（拉丁文本），避免摘录以半个单词开头或结尾。"""
    while 0 < a < len(text) and text[a - 1].isalnum() and text[a].isalnum() and text[a].isascii():
        a -= 1
    while 0 < b < len(text) and text[b - 1].isalnum() and text[b].isalnum() and text[b].isascii():
        b += 1
    return a, b


def _quote_around(text: str, start: int, end: int, n: int = 240) -> str:
    """摘录取所在整句；整句过长时取以命中位置为中心、对齐词边界的原文窗口（仍是原文连续子串）。"""
    span = text[start:end]
    sent = _sentence_at(text, start)
    if span in sent and len(sent) <= n:
        return sent
    if span in sent:
        i = text.find(sent)
        rel_s, rel_e = start - i, end - i
        a = max(0, rel_s - (n - (rel_e - rel_s)) // 2)
        a, b = _snap_words(sent, a, min(len(sent), a + n))
        return sent[a:b].strip()
    a = max(0, start - (n - (end - start)) // 2)  # 跨句：直接取原文窗口
    a, b = _snap_words(text, a, min(len(text), a + n))
    return text[a:b].strip()


class DemoLLM(BaseLLM):
    mode = "demo"
    model = "demo-rules-v1"
    is_model = False

    def __init__(self, settings: Settings):
        self.settings = settings
        self._fixtures = self._load_fixtures()

    # ------------------------------------------------------------ 预置译文
    def _load_fixtures(self) -> dict[str, list[tuple[str, str]]]:
        out: dict[str, list[tuple[str, str]]] = {"zh": [], "en": [], "ko": []}
        for fp in sorted(FIXTURE_DIR.glob("translations*.json")):  # 每个样例案卷各带一份预置译文
            for it in json.loads(fp.read_text("utf-8")).get("items", []):
                out.setdefault(it["tgt_lang"], []).append((norm_for_match(it["src"]), it["translation"]))
        return out

    def _r(self, data, notes=None) -> LLMResult:
        return LLMResult(data=data, provider="demo", model=self.model, notes=notes or [])

    # ------------------------------------------------------------ 模型专属任务（演示模式不提供）
    def risk_clues(self, doc_meta: dict, blocks: list[TextBlock]) -> LLMResult:
        return self._r({"clues": []}, ["演示模式不提出模型风险线索（风险项来自规则检查）"])

    def expert_reasons(self, query: str, candidates: list[dict]) -> LLMResult:
        return self._r({"items": []}, ["演示模式不生成模型推荐理由（理由来自检索命中的履历记录）"])

    # ------------------------------------------------------------ 分类
    def classify(self, doc_name: str, ext: str, doc_text: str) -> LLMResult:
        lines = [ln.strip() for ln in doc_text.splitlines() if ln.strip()]
        head = lines[:3]
        scores: dict[str, float] = {}
        hits: dict[str, list[str]] = {}
        for cat, rules in CLASS_RULES.items():
            s, h = 0.0, []
            for pat in rules["title"]:
                if any(re.search(pat, ln, re.I) for ln in head) or re.search(pat, doc_name, re.I):
                    s += 3
                    h.append(pat.strip("^$"))
            for pat in rules["strong"]:
                if any(re.search(pat, ln, re.I) for ln in lines):
                    s += 2
                    h.append(pat.strip("^$"))
            for pat in rules["weak"]:
                if re.search(pat, doc_text, re.I):
                    s += 1
            scores[cat], hits[cat] = s, h
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        (top, ts), (_, ss) = ranked[0], ranked[1]
        conf = 0.0 if ts == 0 else round(min(0.95, ts / (ts + ss + 2)), 2)
        if ts < 3:
            top, conf = "other", round(min(conf, 0.3), 2)
        reason = f"命中特征：{'、'.join(hits[top][:4])}" if top != "other" else "未命中足够的文件类型特征"
        return self._r({"category": top, "confidence": conf, "template": TEMPLATE_FOR[top], "reason": reason,
                        "language": "unknown"})

    # ------------------------------------------------------------ 翻译
    def translate(self, items: list[dict], src_lang: str, tgt_lang: str, glossary: list[dict]) -> LLMResult:
        pool = self._fixtures.get(tgt_lang, [])
        exact = {k: v for k, v in pool}
        out, missing = [], []
        for it in items:
            key = norm_for_match(it["text"])
            tr = exact.get(key)
            if tr is None and len(key) > 12:
                best, best_r = None, 0.0
                for k, v in pool:
                    r = difflib.SequenceMatcher(None, key, k).ratio()
                    if r > best_r:
                        best, best_r = v, r
                if best_r >= 0.9:
                    tr = best
            if tr is None:
                missing.append(it["id"])
            else:
                out.append({"id": it["id"], "translation": tr})
        notes = [f"演示模式：{len(missing)} 段没有预置译文，未翻译（不伪造）"] if missing else []
        return self._r({"items": out, "missing_demo": missing}, notes)

    # ------------------------------------------------------------ 抽取
    def extract(self, template_key: str, doc_meta: dict, blocks: list[TextBlock], chunk_info: str = "") -> LLMResult:
        facts: list[dict] = []
        category = doc_meta.get("category", "other")
        roles: dict[str, str] = {}  # 角色词 -> 名称（用于把“甲方”解析为具体主体）
        main_entity = ""

        def add(field, value, block: TextBlock, quote, **kw):
            facts.append({"field": field, "value": value, "sources": [{"block_id": block.block_id, "page": block.page, "quote": _clip(quote)}], **kw})

        # 表格行上下文（同一行的单元格）
        rows: dict[str, list[TextBlock]] = {}
        for b in blocks:
            if b.table_pos:
                rows.setdefault(b.table_pos.split(" 第")[0] + "|" + b.table_pos.split(" ")[1], []).append(b)
        headers: dict[str, list[TextBlock]] = {k.split("|")[0]: v for k, v in rows.items() if k.endswith("第1行")}

        for b in blocks:  # 先确定证照所载主体（OCR 文本中“名称”可能出现在编号之后）
            m = re.search(r"(?:名称|Name of Company)[：:]\s*(?P<name>.+)$", nfkc(b.text))
            if m and not main_entity:
                cm = COMPANY_RE.search(m.group("name"))
                main_entity = clean_company(cm.group(1)) if cm else m.group("name").strip()

        # ---------- 主题
        topic_block = next((b for b in blocks if re.match(r"^(Re:|关于[：:])", b.text)), None)
        if topic_block is None:
            topic_block = next((b for b in blocks[:4] if len(b.text) <= 60 and TOPIC_HINT.search(b.text)), None)
        if topic_block:
            t = re.sub(r"^(Re:|关于[：:])\s*", "", topic_block.text)
            add("doc_topic", _clip(t, 200), topic_block, topic_block.text)

        for b in blocks:
            text = b.text
            row_ctx = " ".join(x.text for x in rows.get((b.table_pos or "").split(" 第")[0] + "|" + (b.table_pos.split(" ")[1] if b.table_pos else ""), [])) if b.table_pos else ""

            # ---------- 当事方（标签：名称）
            m = re.match(r"^(?P<label>[^：:]{1,16})[：:]\s*(?P<rest>.+)$", text)
            if m and any(w in m.group("label") for w in ROLE_WORDS) and "（盖章）" not in m.group("label") and "（签字）" not in m.group("label"):
                cm = COMPANY_RE.search(m.group("rest"))
                name = clean_company(cm.group(1)) if cm else re.split(r"[（(，,]", m.group("rest"))[0].strip()
                role = m.group("label").strip()
                for w in ROLE_WORDS:
                    if w in role:
                        roles[w] = name
                add("party", f"{name}（{role}）", b, text, role=role, entity=name)
            m = LITIGANT_RE.match(nfkc(text))
            if m:
                cm = COMPANY_RE.search(m.group("rest"))
                if cm:
                    name = clean_company(cm.group(1))
                    add("party", f"{name}（{m.group('role')}）", b, nfkc(text)[:m.end("role") + 1 + len(name)], role=m.group("role"), entity=name)
            if category in ("litigation", "compliance") and b.order <= 2:  # 文书抬头：作出判决/处罚的机关
                m = ORG_HEAD_RE.match(nfkc(text).strip())
                if m:
                    court = m.group("org").endswith(("法院", "仲裁委员会"))
                    role = "审理法院" if court else "处罚机关"
                    add("party", f"{m.group('org')}（{role}）", b, text.strip(), role=role, entity=m.group("org"))
            for m in EN_ROLE_RE.finditer(text):
                add("party", f"{m.group('name')}（{m.group('role')}）", b, m.group(0)[:160], role=m.group("role"), entity=m.group("name"))
            m = KO_PARTY_RE.match(text)
            if m:
                rest = m.group("rest")
                zh = re.search(r"[（(]([^()（）]*[一-鿿][^()（）]*)[)）]", rest)
                ko = re.split(r"\s*[（(]", rest)[0].strip()
                name = zh.group(1).strip() if (zh and m.group("label") == "대상회사") else ko
                add("party", f"{name}（{'委托人（客户）' if m.group('label') == '의뢰인' else '目标公司'}）", b, text,
                    role="委托人" if m.group("label") == "의뢰인" else "目标公司", entity=name)
            m = re.search(r"(名称|Name of Company)[：:]\s*", nfkc(text))
            if m and main_entity and main_entity in nfkc(text):
                add("party", f"{main_entity}（证照所载主体）", b, nfkc(text)[m.start():m.end() + len(main_entity) + 2],
                    role="证照所载主体", entity=main_entity)
            if category == "financial" and b.order <= 2 and COMPANY_RE.fullmatch(nfkc(text).strip()):
                add("party", f"{text.strip()}（报表主体）", b, text, role="报表主体", entity=text.strip())
            m = re.search(r"We act for (?P<name>" + EN_COMPANY + r")\s*\(the \"(?P<role>[A-Za-z ]+)\"\)", text)
            if m:
                add("party", f"{m.group('name')}（{m.group('role')}，发函律师的委托人）", b, m.group(0), role=f"{m.group('role')}（委托人）", entity=m.group("name"))
            m = re.match(r"^To:\s*(?P<name>.+)$", text)
            if m:
                add("party", f"{m.group('name').strip()}（收函方）", b, text, role="收函方", entity=m.group("name").strip())
            if b.order == 1 and category == "correspondence" and re.search(r"(LLP|Limited|律师事务所)$", text):
                add("party", f"{text}（发函方）", b, text, role="发函方", entity=text)
            m = re.search(r"(?P<name>" + EN_COMPANY + r")\s*\((?:Unified Social Credit Code:\s*\w+\)\s*\()?the \"Company\"\)", text)
            if m:
                add("party", f"{m.group('name')}（目标公司，the Company）", b, m.group(0)[:120], role="目标公司", entity=m.group("name"))

            # ---------- 主体编号
            for reg in find_reg_numbers(text):
                nt0 = nfkc(text)
                pos = nt0.find(reg)
                prior = [cm for cm in COMPANY_RE.finditer(nt0) if cm.end() <= pos and pos - cm.end() < 40]
                ent = clean_company(prior[-1].group(1)) if prior else (main_entity or "")
                if not ent:
                    continue
                qs = max(prior[-1].start() if prior else pos - 30, pos - 80, 0)
                add("entity_id", f"{ent}：{reg}", b, nt0[qs:pos + len(reg) + 1], entity=ent, reg_no=reg)

            # ---------- 法定代表人
            m = re.search(r"法定代表人[：:\s]*([一-鿿]{2,4})", text)
            if m and category == "entity_cert":
                add("legal_rep", f"{main_entity or '主体'}：{m.group(1)}", b, m.group(0), entity=main_entity, role="法定代表人")

            # ---------- 日期
            nt = nfkc(text)
            for dt, s, e, raw in find_dates(nt):
                window = nt[max(0, s - 25):s]
                sent = _sentence_at(nt, s) if not b.table_pos else (row_ctx or nt)
                dtype = None
                if re.match(r"\s*(前|之前|以前|内|까지)", nt[e:e + 4]):
                    dtype = "deadline"
                if dtype is None and category in ("litigation", "compliance") and re.fullmatch(r"\s*" + re.escape(raw) + r"\s*", nt):
                    dtype = "judgment" if category == "litigation" else "penalty"  # 文书末尾单独一行的落款日期
                if category == "correspondence" and (re.fullmatch(r"\s*(Date:|日期[：:])?\s*" + re.escape(raw) + r"\s*", nt)):
                    dtype = "letter"
                for scope in (window, sent):
                    if dtype:
                        break
                    for t, pat in DATE_RULES:
                        if t == "expiry" and scope is sent and re.search(r"至\s*$", pat):
                            pass
                        if re.search(pat, scope, re.I):
                            dtype = t
                            break
                if dtype is None and DEADLINE_RE.search(sent):
                    dtype = "deadline"
                dtype = dtype or "other"
                add("date", f"{DATE_TYPES[dtype]}：{dt.isoformat()}", b, _quote_around(nt, s, e), date=dt.isoformat(), date_type=dtype)

            # ---------- 金额
            for a in find_amounts(nt):
                window = nt[max(0, a["start"] - 30):a["start"]]
                sent = row_ctx or _sentence_at(nt, a["start"])
                atype = _amount_type(window, sent) or "other"
                if category == "litigation":
                    if re.search(r"受理费|诉讼费|保全费|仲裁费", window):
                        atype = "other"
                    elif ITEM_RE.match(nt) and re.search(r"支付|给付|偿还|赔偿|返还", nt):
                        atype = "judgment_amount"  # 只把判项里的金额当作判决金额，诉称/理由部分的不算
                extra = {}
                if atype in ("revenue", "net_profit", "total_assets", "total_liabilities"):
                    for scope in (window, sent):
                        yrs = list(re.finditer(r"(20\d{2})\s*年度?|FY\s?(20\d{2})", scope))
                        if yrs:
                            extra["period"] = "FY" + (yrs[-1].group(1) or yrs[-1].group(2))
                            break
                add("amount", f"{AMOUNT_TYPES[atype]}：{fmt_amount(a['amount'], a['currency'])}", b,
                    _quote_around(nt, a["start"], a["end"]), amount=a["amount"], currency=a["currency"], amount_type=atype, **extra)

            # ---------- 财务表格（表头给出币种和期间）
            if b.table_pos and category == "financial" and re.fullmatch(r"[\d,]+(\.\d+)?", text.strip()):
                tname = b.table_pos.split(" 第")[0]
                col = b.table_pos.split(" ")[-1]
                head = next((h for h in headers.get(tname, []) if h.table_pos.endswith(col)), None)
                label_cell = next((x for x in rows.get(tname + "|" + b.table_pos.split(" ")[1], []) if x.table_pos.endswith("第1列")), None)
                if head and label_cell:
                    cur = "CNY" if re.search(r"RMB|CNY|人民币", head.text) else ("USD" if "USD" in head.text else "")
                    period = re.sub(r"\s*\(.*?\)", "", head.text).strip()
                    atype = next((t for t, pat in AMOUNT_RULES if re.search(pat, label_cell.text, re.I)), "other")
                    v = float(text.replace(",", ""))
                    add("amount", f"{AMOUNT_TYPES[atype]}（{period}）：{fmt_amount(v, cur or '?')}", b, text,
                        amount=v, currency=cur or None, amount_type=atype, period=period)

            # ---------- 客户调查需求（韩文）
            m = KO_SCOPE_RE.match(text)
            if m:
                dim = KO_DIM[m.group("kw")]
                add("scope", f"{DIM_ZH[dim]}（{m.group('kw')}）：{_clip(m.group('body'), 120)}", b, text, dimension=dim)
            if category == "client_request" and re.match(r"^회신 기한", text):
                add("request", _clip(text), b, text)

            # ---------- 案号/文号、判项与处罚结果
            if category in ("litigation", "compliance"):
                cm = CASE_REF_RE.search(nt)
                if cm:
                    add("case_ref", cm.group(0), b, cm.group(0), case_ref=cm.group(0))
                if ITEM_RE.match(nt) or re.match(r"^处罚决定[：:]", nt):
                    add("outcome", _clip(nt, 200), b, nt)

            # ---------- 审计意见
            if category == "financial" and ("审计" in doc_meta.get("name", "") or any("审计报告" in x.text for x in blocks[:3])) \
                    and (ITEM_RE.match(nt) and "意见" in nt or re.search(r"qualified opinion|adverse opinion|disclaimer of opinion|unmodified opinion", nt, re.I)):
                op = ("unqualified" if re.search(r"无保留意见|unmodified opinion", nt, re.I) else "adverse" if re.search(r"否定意见|adverse opinion", nt, re.I)
                      else "disclaimer" if re.search(r"无法表示意见|disclaimer of opinion", nt, re.I) else "qualified" if re.search(r"保留意见|qualified opinion", nt, re.I) else None)
                if op:
                    add("audit_status", "审计意见：" + {"unqualified": "无保留意见", "qualified": "保留意见", "adverse": "否定意见", "disclaimer": "无法表示意见"}[op], b, nt, opinion=op)

            # ---------- 风险线索（规则：只抓原文明确写出的事项，口径是“需核实”）
            if not b.table_pos:
                for sn in _sentences(nt):
                    if re.search(r"change of control|控制权变更|경영권 변경", sn, re.I) and re.search(r"terminat|终止|解除|해지", sn, re.I):
                        add("risk_clue", "控制权变更条款：控制权变更时对方可终止合同（需核实本次交易是否触发）", b, sn, dimension="operation")
                    if re.search(r"已质押|质押给|已出质|出质给", sn) and not has_negation(sn, "zh"):
                        hm = re.search(r"(?P<holder>" + CN_COMPANY + r")持有的?(?:目标公司|" + CN_COMPANY + r")?(?P<pct>\d+(?:\.\d+)?)%的?股权", sn)
                        pm = re.search(r"质押给(?P<p>[^，。；;,]+)", sn)
                        if hm and pm:
                            add("risk_clue", f"股权质押：{clean_company(hm.group('holder'))} 持有的 {float(hm.group('pct')):g}% 股权已质押给 {pm.group('p').strip()}", b, sn,
                                dimension="equity", holder=clean_company(hm.group("holder")), percent=float(hm.group("pct")), entity=pm.group("p").strip())
                        else:
                            add("risk_clue", f"股权质押：{_clip(sn, 120)}", b, sn, dimension="equity")
                    if re.search(r"对外担保|连带责任保证|提供.{0,8}担保", sn) and find_amounts(sn):
                        add("risk_clue", f"对外担保：{_clip(sn, 120)}", b, sn, dimension="finance")
                    pctm = re.search(r"(\d+(?:\.\d+)?)\s*%", sn)
                    if "关联" in sn and pctm and re.search(r"采购|交易|销售", sn):
                        add("risk_clue", f"关联交易占比 {float(pctm.group(1)):g}%：{_clip(sn, 100)}", b, sn, dimension="finance", percent=float(pctm.group(1)))

            # ---------- 持股
            for m in re.finditer(r"(?P<holder>甲方|乙方|" + CN_COMPANY + r")持有(?P<target>目标公司|" + CN_COMPANY + r")(?P<pct>\d+(?:\.\d+)?)%的?股权", nt):
                add("equity", "", b, m.group(0), holder=m.group("holder"), target=m.group("target"), percent=float(m.group("pct")))
            for m in re.finditer(r"(?P<pct>\d+(?:\.\d+)?)%的股权由(?P<holder>" + CN_COMPANY + r")持有", nt):
                add("equity", "", b, _quote_around(nt, m.start(), m.end()), holder=clean_company(m.group("holder")), target="目标公司", percent=float(m.group("pct")))
            for m in re.finditer(r"(?P<holder>" + CN_COMPANY + r")认缴出资(?:(?!持股)[^。;；])*?[,，]持股(?P<pct>\d+(?:\.\d+)?)%", nt):
                add("equity", "", b, m.group(0), holder=clean_company(m.group("holder")), target="本文件所述公司", percent=float(m.group("pct")))
            if category == "entity_cert" and "%" in nt and not b.table_pos and "持有" not in nt and "持股" not in nt:
                comps = list(COMPANY_RE.finditer(nt))
                for k, cm in enumerate(comps):  # 名册行：主体名称 + 其后第一个百分比
                    seg_end = comps[k + 1].start() if k + 1 < len(comps) else len(nt)
                    pm = re.search(r"(\d+(?:\.\d+)?)\s*%", nt[cm.end():seg_end])
                    if pm:
                        add("equity", "", b, nt[cm.start():cm.end() + pm.end()], holder=clean_company(cm.group(1)),
                            target="本文件所述公司", percent=float(pm.group(1)))

            # ---------- 义务 / 条件 / 请求 / 审计状态
            if category in ("contract", "correspondence") and not b.table_pos:
                for s in _sentences(nt):
                    if CONDITION_RE.search(s):
                        add("condition", _clip(s), b, s)
                    elif OBLIGATION_RE.search(s) and len(s) > 12:
                        add("obligation", _clip(s), b, s)
                    if category == "correspondence" and REQUEST_RE.search(s):
                        add("request", _clip(s), b, s)
            if re.search(r"未经审计|unaudited|have not been audited", nt, re.I):
                add("audit_status", "未经审计", b, _sentence_at(nt, re.search(r"未经审计|unaudited|have not been audited", nt, re.I).start()))

        # 把“甲方/乙方/目标公司”解析为具体主体名称
        title_company = ""
        if blocks:
            cm = COMPANY_RE.search(nfkc(blocks[0].text))
            title_company = cm.group(1) if cm else ""
        for f in facts:
            if f["field"] == "equity":
                f["holder"] = roles.get(f["holder"], f["holder"])
                if f["target"] in ("目标公司",):
                    f["target"] = roles.get("目标公司", f["target"])
                if f["target"] == "本文件所述公司":
                    f["target"] = title_company or main_entity or f["target"]
                f["value"] = f"{f['holder']} 持有 {f['target']} {f['percent']:g}%"

        notes: list[str] = []
        if self.settings.demo_inject_citation_faults and category in ("correspondence", "litigation") and doc_meta.get("ext") == ".pdf":
            notes += self._inject_faults(facts, blocks)
        questions = self._questions(facts, category)
        return self._r({"facts": facts, "open_questions": questions}, notes)

    def _questions(self, facts: list[dict], category: str) -> list[str]:
        q = []
        if any(f["field"] == "condition" for f in facts):
            q.append("先决条件目前是否已全部满足？需向客户核实（演示规则生成）")
        if any(f["field"] == "audit_status" for f in facts):
            q.append("财务数据未经审计，是否需要审计报告？（演示规则生成）")
        return q

    def _inject_faults(self, facts: list[dict], blocks: list[TextBlock]) -> list[str]:
        """演示注入：模拟模型的两类典型引用错误，供程序校验发现。"""
        notes = []
        pages = sorted({b.page for b in blocks if b.page})
        target = next((f for f in facts if f["field"] == "amount" and f["sources"][0].get("page") == 1), None)
        if target and len(pages) > 1:
            target["sources"][0]["page"] = 2
            target["sources"][0]["block_id"] = next(b.block_id for b in blocks if b.page == 2)
            notes.append("[演示注入] 模拟模型为一条金额给出了错误页码/文本块")
        if blocks:
            facts.append({"field": "amount", "value": "违约金：USD 15,000,000", "amount": 15000000.0, "currency": "USD",
                          "amount_type": "penalty",
                          "sources": [{"block_id": blocks[-1].block_id, "page": blocks[-1].page,
                                       "quote": "liquidated damages of USD 15,000,000"}]})
            notes.append("[演示注入] 模拟模型输出一条原文中不存在的摘录")
        return notes

    # ------------------------------------------------------------ 引用修正
    def repair_citations(self, doc_meta: dict, failed: list[dict], blocks: list) -> LLMResult:
        return self._r({"items": [{"fact_ref": f["fact_ref"], "status": "not_found", "block_id": None, "quote": None} for f in failed]},
                       ["演示模式：无法向模型退回修正，未核实的摘录将标记为“证据不足”"])
