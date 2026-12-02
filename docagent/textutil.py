"""文本工具：规范化、语言识别、日期/金额/编号解析。

这些函数被引用校验、规则检查、翻译一致性检查和演示模式抽取器共同使用，
保证“同一个日期/金额”在各处的判定口径一致。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from typing import Iterable

CJK_RE = re.compile(r"[一-鿿]")
LATIN_RE = re.compile(r"[A-Za-z]")
HANGUL_RE = re.compile(r"[가-힣]")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def short_hash(s: str, n: int = 10) -> str:
    return sha256_text(s)[:n]


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def norm_for_match(s: str) -> str:
    """用于引用核对的规范化：NFKC、去所有空白、统一引号、小写。"""
    s = nfkc(s)
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = s.replace("〔", "(").replace("〕", ")").replace("【", "[").replace("】", "]")
    s = re.sub(r"\s+", "", s)
    return s.lower()


def locate_quote(text: str, quote: str, start_from: int = 0) -> tuple[int, int] | None:
    """在原文里定位一段摘录，规则与引用校验相同（norm_for_match：NFKC、去空白、统一引号、小写）。

    返回摘录在**原文**中的 [起, 止) 位置；摘录是按归一化后的文字保存的，所以不能直接 str.find。找不到返回 None。
    """
    nq = norm_for_match(quote)
    if not nq:
        return None
    chars: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        n = norm_for_match(ch)
        chars.extend(n)
        origin.extend([i] * len(n))
    norm = "".join(chars)
    first = next((k for k, o in enumerate(origin) if o >= start_from), len(origin))
    pos = norm.find(nq, first)
    return None if pos < 0 else (origin[pos], origin[pos + len(nq) - 1] + 1)


def clean_ocr_text(s: str) -> str:
    """去掉 OCR 在中文字符之间插入的空格，保留英文单词间空格。"""
    s = re.sub(r"(?<=[一-鿿（）：，。、；])\s+(?=[一-鿿（）：，。、；0-9])", "", s)
    s = re.sub(r"(?<=[0-9])\s+(?=[一-鿿])", "", s)
    s = re.sub(r"(?<=[一-鿿])\s*[:：]\s*", "：", s)  # “名称 : xx” → “名称：xx”
    s = re.sub(r"([（(])\s+", r"\1", s)
    s = re.sub(r"\s+([）)])", r"\1", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def detect_lang(text: str) -> str:
    cjk = len(CJK_RE.findall(text or ""))
    latin = len(LATIN_RE.findall(text or ""))
    ko = len(HANGUL_RE.findall(text or ""))
    if cjk == 0 and latin == 0 and ko == 0:
        return "unknown"
    if ko >= 2 and ko >= cjk + latin / 5.0:  # 韩文句子里常括注中文公司名，汉字不到一半时仍是韩文
        return "ko"
    # 一个汉字约等于一个英文单词（约 5 个字母）的信息量
    zh_w, en_w = cjk, latin / 5.0
    if zh_w >= 2 * en_w and cjk >= 2:
        return "zh"
    if en_w >= 2 * zh_w:
        return "en"
    return "mixed"


def detect_doc_lang(block_texts: Iterable[str]) -> str:
    w_by = {"zh": 0.0, "en": 0.0, "ko": 0.0}
    for t in block_texts:
        lang = detect_lang(t)
        w = max(len(t), 1)
        if lang in w_by:
            w_by[lang] += w
        elif lang == "mixed":
            w_by["zh"] += w / 2
            w_by["en"] += w / 2
    tot = sum(w_by.values())
    if tot == 0:
        return "unknown"
    for lang, w in w_by.items():
        if w / tot >= 0.8:
            return lang
    return "mixed"


# ---------------------------------------------------------------- 日期
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

DATE_PATTERNS = [
    ("cn", re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")),
    ("ko", re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")),
    ("iso", re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")),
    ("dmy", re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?,?\s+(\d{4})", re.I)),
    ("mdy", re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)),
]


def find_dates(text: str) -> list[tuple[date, int, int, str]]:
    """返回 (日期, 起点, 终点, 原文)；无法构成合法日期的不返回。"""
    out: list[tuple[date, int, int, str]] = []
    taken: list[tuple[int, int]] = []
    t = nfkc(text)
    for kind, pat in DATE_PATTERNS:
        for m in pat.finditer(t):
            if any(not (m.end() <= a or m.start() >= b) for a, b in taken):
                continue
            try:
                if kind in ("cn", "ko", "iso"):
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                elif kind == "dmy":
                    d, mo, y = int(m.group(1)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(3))
                else:
                    mo, d, y = MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2)), int(m.group(3))
                dt = date(y, mo, d)
            except (ValueError, KeyError):
                continue
            out.append((dt, m.start(), m.end(), m.group(0)))
            taken.append((m.start(), m.end()))
    out.sort(key=lambda x: x[1])
    return out


# ---------------------------------------------------------------- 金额
CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "贰": 2, "两": 2, "三": 3, "叁": 3, "四": 4, "肆": 4,
             "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7, "八": 8, "捌": 8, "九": 9, "玖": 9}
CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
CN_BIG = {"万": 10_000, "亿": 100_000_000}


def parse_cn_number(s: str) -> float | None:
    """解析中文大写/小写数字，如“伍仟万”=50,000,000，“壹仟贰佰万”=12,000,000。"""
    if not s or not any(c in CN_DIGITS or c in CN_UNITS or c in CN_BIG for c in s):
        return None
    total, section, num = 0, 0, 0
    for c in s:
        if c in CN_DIGITS:
            num = CN_DIGITS[c]
        elif c in CN_UNITS:
            section += (num or 1) * CN_UNITS[c]
            num = 0
        elif c in CN_BIG:
            section += num
            total += section * CN_BIG[c]
            section, num = 0, 0
        else:
            return None
    return float(total + section + num)


CURRENCY_ALIASES = {
    "usd": "USD", "us$": "USD", "$": "USD", "美元": "USD", "美金": "USD",
    "rmb": "CNY", "cny": "CNY", "人民币": "CNY", "¥": "CNY", "元人民币": "CNY", "元": "CNY",
    "hkd": "HKD", "港元": "HKD", "港币": "HKD", "eur": "EUR", "€": "EUR", "欧元": "EUR",
    "위안": "CNY", "인민폐": "CNY", "원": "KRW", "krw": "KRW", "달러": "USD", "미화": "USD",
}
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_SCALE = r"(million|billion|m\b|万|亿)?"
AMOUNT_PATTERNS = [
    # USD 12,000,000 / US$12.5 million / 美元 12,000,000 / 人民币5,000万元
    re.compile(r"(USD|US\$|RMB|CNY|HKD|EUR|美元|人民币|港元|港币|欧元|¥|€|\$)\s?" + _NUM + r"\s*" + _SCALE + r"\s*(?:元)?", re.I),
    # 12,000,000 美元 / 5,000 万元 / 8,650 万元人民币
    re.compile(_NUM + r"\s*" + _SCALE + r"\s*(美元|美金|元人民币|港元|港币|欧元|元)"),
    # 人民币伍仟万元整
    re.compile(r"(人民币|美元|港元)\s*([零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟]+)\s*元"),
]
SCALE_MULT = {"million": 1e6, "m": 1e6, "billion": 1e9, "万": 1e4, "亿": 1e8, "만": 1e4, "억": 1e8, "천만": 1e7}
# 韩文金额：1억 2,800만 위안 / 5,000만 위안 / 5천만 원 / 12,000,000 달러
_KO_CUR = r"(위안|원|달러)"
KO_AMOUNT_PATTERNS = [
    ("combo", re.compile(_NUM + r"\s*억\s*" + _NUM + r"\s*만\s*" + _KO_CUR)),
    ("scaled", re.compile(_NUM + r"\s*(천만|만|억)?\s*" + _KO_CUR)),
]


def find_amounts(text: str) -> list[dict]:
    """返回 [{amount, currency, start, end, raw}]。"""
    t = nfkc(text)
    found: list[dict] = []
    taken: list[tuple[int, int]] = []
    for kind, pat in KO_AMOUNT_PATTERNS:
        for m in pat.finditer(t):
            if any(not (m.end() <= a or m.start() >= b) for a, b in taken):
                continue
            if kind == "combo":
                v = float(m.group(1).replace(",", "")) * 1e8 + float(m.group(2).replace(",", "")) * 1e4
                cur = m.group(3)
            else:
                v = float(m.group(1).replace(",", "")) * SCALE_MULT.get(m.group(2) or "", 1)
                cur = m.group(3)
                if v < 100 and not m.group(2):
                    continue
            found.append({"amount": v, "currency": CURRENCY_ALIASES[cur], "start": m.start(), "end": m.end(), "raw": m.group(0)})
            taken.append((m.start(), m.end()))
    for i, pat in enumerate(AMOUNT_PATTERNS):
        for m in pat.finditer(t):
            if any(not (m.end() <= a or m.start() >= b) for a, b in taken):
                continue
            try:
                if i == 0:
                    cur, num, scale = m.group(1), m.group(2), m.group(3)
                elif i == 1:
                    num, scale, cur = m.group(1), m.group(2), m.group(3)
                else:
                    cur, cn = m.group(1), m.group(2)
                    v = parse_cn_number(cn)
                    if v is None:
                        continue
                    found.append({"amount": v, "currency": CURRENCY_ALIASES.get(cur.lower(), cur), "start": m.start(), "end": m.end(), "raw": m.group(0)})
                    taken.append((m.start(), m.end()))
                    continue
                v = float(num.replace(",", ""))
                if scale:
                    v *= SCALE_MULT.get(scale.lower(), 1)
                if v < 100 and not scale:  # 过滤 “第 5 条” 之类的小数字
                    continue
                currency = CURRENCY_ALIASES.get(cur.lower(), cur.upper())
            except (ValueError, AttributeError):
                continue
            found.append({"amount": v, "currency": currency, "start": m.start(), "end": m.end(), "raw": m.group(0)})
            taken.append((m.start(), m.end()))
    found.sort(key=lambda x: x["start"])
    return found


def fmt_amount(amount: float, currency: str) -> str:
    if amount == int(amount):
        return f"{currency} {int(amount):,}"
    return f"{currency} {amount:,.2f}"


# ---------------------------------------------------------------- 编号与否定
REG_NO_PATTERNS = [
    re.compile(r"(?<![0-9A-Z])([0-9]{2}[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10})(?![0-9A-Z])"),  # 统一社会信用代码（18 位）
    re.compile(r"(?:Company|Registration|BVI Company)\s+(?:No\.?|Number)\s*:?\s*([0-9]{5,10})", re.I),
]


def find_reg_numbers(text: str) -> list[str]:
    t = nfkc(text)
    out = []
    for p in REG_NO_PATTERNS:
        out.extend(m.group(1) for m in p.finditer(t))
    return list(dict.fromkeys(out))


NEG_ZH = re.compile(r"不得|不应|不会|不能|不予|未|无|非|否|不")
NEG_KO = re.compile(r"않|없|못|아니|미지급|미제출|미이행|미납|불가")
NEG_EN = re.compile(r"\b(not|no|never|none|without|nor|neither|cannot|n't|unless|fail(?:s|ed)? to)\b", re.I)


_NOT_NEGATION = re.compile(r"no later than|not later than|no less than|not less than|no more than|not more than|不晚于|不少于|不超过|不低于", re.I)


def has_negation(text: str, lang: str) -> bool:
    text = _NOT_NEGATION.sub(" ", text)  # 比较级短语不是否定
    if lang == "zh":
        return bool(NEG_ZH.search(text))
    if lang == "ko":
        return bool(NEG_KO.search(text))
    return bool(NEG_EN.search(text))


def numbers_in(text: str) -> set[str]:
    """抽取文本中的“关键数字”（金额按数值归一，其余按数字串），用于译文一致性检查。"""
    t = nfkc(text)
    vals: set[str] = set()
    for a in find_amounts(t):
        vals.add(f"AMT:{a['amount']:.2f}")
    for d in find_dates(t):
        vals.add(f"DATE:{d[0].isoformat()}")
    # 编号：不含千分位逗号的 5 位以上数字或 18 位信用代码（不依赖英文标签，避免中英文标签不同造成误报）
    for r in re.findall(r"(?<![\d,.A-Z])(\d{5,}|\d{2}[0-9A-Z]{16})(?![\d,.A-Z])", t):
        vals.add(f"ID:{r}")
    pct = re.findall(r"(\d+(?:\.\d+)?)\s*%", t)
    for p in pct:
        vals.add(f"PCT:{float(p):.2f}")
    return vals


PARTNERSHIP_SUFFIX = re.compile(r"\((?:特殊普通合伙|有限合伙|普通合伙|limited partnership|general partnership|l\.?p\.?)\)\s*$")


def normalize_entity_name(name: str) -> str:
    """用于比较主体名称：全角转半角、去空白和标点、去掉括号里的合伙类型（扫描件 OCR 常丢失“（有限合伙）”）。"""
    s = nfkc(name).lower().strip()
    s = PARTNERSHIP_SUFFIX.sub("", s)
    s = s.replace("limited", "ltd").replace("company", "co").replace("corporation", "corp")
    s = re.sub(r"[\s\.,，。()（）\"'“”]", "", s)
    return s
