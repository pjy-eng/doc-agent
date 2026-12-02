"""翻译分块与译文一致性检查（程序规则，不依赖模型）。"""
from __future__ import annotations

from typing import Optional

from .models import Case, TextBlock
from .templates import glossary_pairs
from .textutil import HANGUL_RE, has_negation, numbers_in


def translation_target(doc_lang: str, case: Case) -> Optional[str]:
    """所有源文件统一翻译到案件指定的工作语言。"""
    tgt = case.target_language
    if doc_lang == "unknown":
        return tgt
    return None if tgt == doc_lang else tgt


def make_chunks(blocks: list[TextBlock], max_chars: int) -> list[list[TextBlock]]:
    """按段落分块，不在段落中间截断；超长段落单独成块（不静默截断）。"""
    chunks, cur, size = [], [], 0
    for b in blocks:
        n = len(b.text)
        if cur and size + n > max_chars:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


def check_translation(src: str, tgt: str, src_lang: str, tgt_lang: str, glossary: list[dict]) -> list[str]:
    flags: list[str] = []
    a, b = numbers_in(src), numbers_in(tgt)
    miss = sorted(a - b)
    if miss:
        flags.append("关键字段不一致：译文中缺少 " + "、".join(m.split(":", 1)[1] for m in miss[:4]))
    extra = sorted(b - a)
    if extra:
        flags.append("关键字段不一致：译文出现原文没有的 " + "、".join(m.split(":", 1)[1] for m in extra[:4]))
    if has_negation(src, src_lang) and not has_negation(tgt, tgt_lang):
        flags.append("否定表达可能丢失")
    for s_term, t_term in glossary_pairs(glossary, src_lang, tgt_lang):
        if len(s_term) < 2 and HANGUL_RE.search(s_term):  # 갑/을 这类一个字的韩文词同时是常见助词，子串判断会处处误报，不检查
            continue
        if s_term.lower() in src.lower() and t_term.lower() not in tgt.lower():
            flags.append(f"术语未按术语表翻译：{s_term} → 应为「{t_term}」")
    return flags
