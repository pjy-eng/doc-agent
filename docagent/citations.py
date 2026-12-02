"""引用校验：模型（或演示规则）返回的页码/文本块/摘录一律不直接信任，由程序核对。

结果：
- verified  ：摘录存在于声称的文本块（或声称的页）中；位置以解析结果为准；
- corrected ：摘录存在于同一文件的其他位置，已按原文更正位置；
- insufficient：原文中找不到该摘录，或摘录不支持所述数值 → “证据不足”，不进入摘要和图表。
"""
from __future__ import annotations

from .models import Document, SourceReference, TextBlock
from .textutil import find_amounts, find_dates, nfkc, norm_for_match


def _method(b: TextBlock, doc: Document) -> str:
    if b.source == "ocr":
        return "ocr_tesseract"
    if b.source == "docx":
        return "docx" if doc.parse_method == "docx" else doc.parse_method
    if b.source == "txt":
        return doc.parse_method or "txt"
    return "pdf_text_layer" if doc.parse_method != "pdf_text_pypdf" else "pdf_text_pypdf"


def _ref_from_block(b: TextBlock, doc: Document, quote: str, status: str, note: str, claimed: str) -> SourceReference:
    return SourceReference(
        doc_id=doc.doc_id, doc_name=doc.original_name, block_id=b.block_id,
        page=b.page if doc.ext in (".pdf", ".png", ".jpg", ".jpeg") else None,  # DOCX/TXT 绝不给页码
        paragraph_index=b.paragraph_index, table_pos=b.table_pos, location_label=b.location_label(),
        quote=quote, parse_method=_method(b, doc), from_ocr=b.source == "ocr", status=status,
        verify_note=note, claimed_location=claimed,
    )


def verify_source(claim: dict, blocks: list[TextBlock], doc: Document) -> SourceReference:
    quote = (claim.get("quote") or "").strip()
    bid, page = claim.get("block_id"), claim.get("page")
    claimed = " / ".join(x for x in [f"块 {bid}" if bid else "", f"第 {page} 页" if page else ""] if x)
    nq = norm_for_match(quote)
    if len(nq) < 2:
        return SourceReference(doc_id=doc.doc_id, doc_name=doc.original_name, quote=quote, status="insufficient",
                               verify_note="摘录为空或过短，无法核对", claimed_location=claimed)
    by_id = {b.block_id: b for b in blocks}
    note_extra = ""
    if page is not None and doc.ext == ".docx":
        note_extra = "；DOCX 无固定页码，模型给出的页码已忽略"
    # 1) 声称的文本块
    b = by_id.get(bid)
    if b and nq in norm_for_match(b.text):
        return _ref_from_block(b, doc, quote, "verified", "摘录与原文一致" + note_extra, claimed)
    # 2) 声称的页面（PDF）
    if page is not None and doc.ext == ".pdf":
        for b in blocks:
            if b.page == page and nq in norm_for_match(b.text):
                return _ref_from_block(b, doc, quote, "verified", "摘录位于声称页面（文本块编号已按解析结果修正）", claimed)
    # 3) 同一文件其他位置
    for b in blocks:
        if nq in norm_for_match(b.text):
            return _ref_from_block(b, doc, quote, "corrected",
                                   f"声称位置（{claimed or '未给出'}）中找不到摘录；实际位于{b.location_label()}，已按原文更正" + note_extra, claimed)
    # 4) 跨相邻文本块（PDF 换页/断块）
    for a, c in zip(blocks, blocks[1:]):
        if nq in norm_for_match(a.text + c.text):
            return _ref_from_block(a, doc, quote, "corrected", f"摘录跨越 {a.block_id}–{c.block_id} 两个文本块", claimed)
    return SourceReference(doc_id=doc.doc_id, doc_name=doc.original_name, quote=quote, status="insufficient",
                           verify_note="原文中找不到该摘录（可能为模型生成内容）", claimed_location=claimed)


def value_supported(fact: dict, quote: str) -> tuple[bool, str]:
    """数值型事实必须能在摘录中找到对应数值。"""
    q = nfkc(quote)
    if fact.get("field") == "date" and fact.get("date"):
        if fact["date"] not in {d[0].isoformat() for d in find_dates(q)}:
            return False, f"摘录中没有日期 {fact['date']}"
    if fact.get("field") == "amount" and fact.get("amount") is not None:
        vals = [a["amount"] for a in find_amounts(q)]
        if not vals:  # 表格单元格可能只有数字
            try:
                vals = [float(q.replace(",", "").strip())]
            except ValueError:
                vals = []
        if not any(abs(v - float(fact["amount"])) <= max(0.5, abs(float(fact["amount"])) * 0.001) for v in vals):
            return False, f"摘录中没有金额 {fact['amount']:,.0f}"
    if fact.get("field") == "equity" and fact.get("percent") is not None:
        if f"{float(fact['percent']):g}" not in q.replace(" ", ""):
            return False, f"摘录中没有持股比例 {fact['percent']:g}%"
    if fact.get("field") == "entity_id" and fact.get("reg_no"):
        if fact["reg_no"] not in q:
            return False, f"摘录中没有编号 {fact['reg_no']}"
    return True, ""


def verify_fact_sources(fact: dict, blocks: list[TextBlock], doc: Document) -> tuple[list[SourceReference], str]:
    refs = [verify_source(s, blocks, doc) for s in (fact.get("sources") or [])]
    if not refs:
        return [], "insufficient"
    for r in refs:
        if r.status != "insufficient":
            ok, why = value_supported(fact, r.quote)
            if not ok:
                r.status = "insufficient"
                r.verify_note = f"摘录存在但不支持该数值：{why}"
    good = [r for r in refs if r.status != "insufficient"]
    if not good:
        return refs, "insufficient"
    return refs, "corrected" if any(r.status == "corrected" for r in good) else "verified"
