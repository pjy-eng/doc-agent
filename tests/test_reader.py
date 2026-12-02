import json
import re

from docagent.models import TextBlock
from docagent.reader import Mark, build_reader_html, marks_for_doc


def blk(bid, text, order=1, **kw):
    return TextBlock(block_id=bid, order=order, text=text, paragraph_index=order, source="docx", kind="paragraph", **kw)


def mark(bid="b1", quote="x", kind="amount", fid="F1", label="金额", value="v", status="verified", loc="第 1 段"):
    return Mark(block_id=bid, quote=quote, kind=kind, fact_id=fid, label=label, value=value, status=status, location=loc)


def tr(**entries):
    return {"target_lang": "ko", "blocks": {k: v for k, v in entries.items()}}


def done(text, flags=()):
    return {"status": "done", "text": text, "flags": list(flags)}


def test_reader_escapes_html():
    html = build_reader_html("x", [blk("b1", "<script>alert(1)</script>")], {}, [], "zh", "ko")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "<script>alert(1)" not in html


def test_doc_name_translation_flags_and_mark_data_are_escaped():
    b = [blk("b1", "金额1,280万元")]
    t = tr(b1=done("<img src=x onerror=alert(1)>", flags=["关键字段不一致：<b>1,280</b>"]))
    m = [mark(quote="1,280万元", value="</script><b>x</b>")]
    html = build_reader_html("<i>名称</i>.pdf", b, t, m, "zh", "ko")
    for bad in ("<img src=x", "<b>1,280</b>", "</script><b>x", "<i>名称</i>"):
        assert bad not in html, bad
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;i&gt;名称&lt;/i&gt;.pdf" in html


def test_mark_wraps_quote_and_carries_fact_id():
    html = build_reader_html("x", [blk("b1", "被告应支付货款人民币1,280万元，于判决生效之日起十日内履行。")], {}, [mark(quote="人民币1,280万元")], "zh", "ko")
    assert re.search(r'<mark class="k-amount"[^>]*data-fid="F1"[^>]*>人民币1,280万元</mark>', html)


def test_mark_quote_with_html_characters_is_found_after_escaping():
    html = build_reader_html("x", [blk("b1", "Smith & Sons <Ltd> 为买方")], {}, [mark(quote="Smith & Sons <Ltd>", kind="party")], "en", "zh")
    assert re.search(r'<mark class="k-party"[^>]*>Smith &amp; Sons &lt;Ltd&gt;</mark>', html)


def test_overlapping_marks_are_skipped_and_other_blocks_untouched():
    b = [blk("b1", "判决金额人民币1,280万元", order=1), blk("b2", "人民币1,280万元", order=2)]
    ms = [mark(bid="b1", quote="人民币1,280万元", fid="F1"), mark(bid="b1", quote="1,280万元", fid="F2"), mark(bid="b2", quote="人民币1,280万元", fid="F3")]
    html = build_reader_html("x", b, {}, ms, "zh", "ko")
    assert 'data-fid="F1"' in html and 'data-fid="F2"' not in html and 'data-fid="F3"' in html


def test_risk_mark_wins_over_ordinary_mark_on_same_text():
    ms = [mark(quote="人民币1,280万元", fid="F1", kind="amount"), mark(quote="人民币1,280万元", fid="R-LIT-1", kind="risk", label="诉讼")]
    html = build_reader_html("x", [blk("b1", "人民币1,280万元")], {}, ms, "zh", "ko")
    assert 'class="k-risk"' in html and 'data-fid="R-LIT-1"' in html and 'data-fid="F1"' not in html


def test_missing_translation_shown_with_reason():
    html = build_reader_html("x", [blk("b1", "原文")], {}, [], "zh", "ko", missing_reason="演示模式没有预置译文")
    assert "未翻译" in html and "演示模式没有预置译文" in html
    failed = build_reader_html("x", [blk("b1", "原文")], tr(b1={"status": "failed", "text": None, "flags": [], "error": "timeout"}), [], "zh", "ko")
    assert "未翻译" in failed and "翻译失败" in failed


def test_table_cells_render_as_table():
    cells = [blk("b1", "项目", order=1, table_pos="表1 第1行 第1列"), blk("b2", "金额", order=2, table_pos="表1 第1行 第2列"),
             blk("b3", "货款", order=3, table_pos="表1 第2行 第1列"), blk("b4", "1,280万", order=4, table_pos="表1 第2行 第2列"),
             blk("b5", "表后的正文", order=5)]
    t = tr(b1=done("항목"), b2=done("금액"), b3=done("대금"), b4=done("1,280만"))
    html = build_reader_html("x", cells, t, [], "zh", "ko")
    assert html.count("<table") == 2  # 左右各一张，结构相同
    assert html.count("<tr>") == 4 and html.count("<td") == 8
    assert "表后的正文" in html and html.index("<table") < html.index("表后的正文")


def test_flag_rows_marked_for_filter():
    b = [blk("b1", "正常段落", order=1), blk("b2", "金额不一致的段落", order=2), blk("b3", "有风险标注的段落", order=3)]
    t = tr(b1=done("정상"), b2=done("불일치", flags=["关键字段不一致：缺少 1,280"]), b3=done("위험"))
    html = build_reader_html("x", b, t, [mark(bid="b3", quote="风险标注", kind="risk")], "zh", "ko")
    rows = {m.group(1): m.group(2) for m in re.finditer(r'<div class="row"[^>]*data-block="(b\d)"[^>]*data-flagged="(\d)"', html)}
    assert rows == {"b1": "0", "b2": "1", "b3": "1"}
    assert "关键字段不一致：缺少 1,280" in html


def test_toolbar_present_and_html_is_self_contained():
    html = build_reader_html("x", [blk("b1", "原文")], tr(b1=done("译文")), [mark(bid="b1", quote="原文", kind="party")], "zh", "ko")
    for needle in ('data-toggle="party"', 'id="only-flagged"', 'id="q"', "<style>", "<script>"):
        assert needle in html, needle
    assert not re.search(r'(?:src|href)\s*=\s*["\']?(?:https?:)?//', html) and "http://" not in html and "https://" not in html
    data = re.search(r'<script type="application/json" id="marks-data">(.*?)</script>', html, re.S)
    assert data and json.loads(data.group(1))["0"]["fact_id"] == "F1"


def _view():
    src = lambda bid, q, st="verified": {"doc_id": "D1", "block_id": bid, "quote": q, "status": st, "location_label": "第 3 段"}  # noqa: E731
    return {
        "doc_summaries": [{"doc_id": "D1", "sections": [
            {"field": "party", "label": "当事方/主体及角色", "items": [{"fact_id": "F1", "value": "苏州立达（原告）", "evidence_status": "verified", "sources": [src("b1", "原告：苏州立达")]}]},
            {"field": "amount", "label": "金额与币种", "items": [{"fact_id": "F2", "value": "判决金额：CNY 12,800,000", "evidence_status": "corrected", "sources": [src("b2", "1,280万元"), src("b3", "bad", "insufficient")]}]},
            {"field": "legal_rep", "label": "法定代表人", "items": [{"fact_id": "F3", "value": "张伟明", "evidence_status": "verified", "sources": [src("b4", "法定代表人：张伟明")]}]}]},
            {"doc_id": "D2", "sections": [{"field": "date", "label": "关键日期", "items": [{"fact_id": "F9", "value": "x", "evidence_status": "verified", "sources": [src("b1", "q")]}]}]}],
        "risks": [{"risk_id": "R-LIT-1", "title": "需核验：诉讼判决金额", "dimension_label": "诉讼", "severity": "high",
                   "sources": [{"doc_id": "D1", "block_id": "b2", "quote": "1,280万元", "status": "verified", "location_label": "第 3 段"}]},
                  {"risk_id": "R-X", "title": "别的文件", "dimension_label": "合规", "severity": "low",
                   "sources": [{"doc_id": "D2", "block_id": "b1", "quote": "q", "status": "verified", "location_label": "第 1 段"}]}],
    }


def test_marks_for_doc_maps_kinds_and_includes_risk_evidence():
    ms = marks_for_doc(_view(), "D1")
    by = {(m.fact_id): m for m in ms}
    assert by["F1"].kind == "party" and by["F2"].kind == "amount" and by["F3"].kind == "other"
    assert by["F2"].status == "corrected" and by["F2"].location == "第 3 段" and by["F2"].label == "金额与币种" and by["F2"].quote == "1,280万元"
    assert by["R-LIT-1"].kind == "risk" and by["R-LIT-1"].value == "需核验：诉讼判决金额" and "R-X" not in by
    assert len([m for m in ms if m.fact_id == "F2"]) == 1  # 证据不足的来源不标注


def test_mark_found_when_quote_was_normalized_by_the_verifier():
    # 引文校验器按 NFKC 归一化后保存摘录（全角逗号/冒号变半角、去空白），块文本仍是原样；标注必须落在原文的那一段上
    b = [blk("b1", "被告：上海恒远智能科技有限公司，住所地上海市浦东新区。"), blk("b2", "注册资本： 5,000 万元", order=2)]
    ms = [mark(bid="b1", quote="被告:上海恒远智能科技有限公司,住所地", kind="party", fid="F1"), mark(bid="b2", quote="注册资本：5,000万元", fid="F2")]
    html = build_reader_html("x", b, {}, ms, "zh", "ko")
    assert re.search(r'<mark class="k-party"[^>]*>被告：上海恒远智能科技有限公司，住所地</mark>', html)
    assert re.search(r'<mark class="k-amount"[^>]*>注册资本： 5,000 万元</mark>', html)


def test_quote_not_in_block_is_not_marked_and_does_not_crash():
    html = build_reader_html("x", [blk("b1", "正文")], {}, [mark(quote="不存在的摘录"), mark(quote="")], "zh", "ko")
    assert "<mark" not in html


def test_untranslated_block_already_in_target_language_says_so():
    zh = TextBlock(block_id="b1", order=1, text="委托日期：2026年11月18日", paragraph_index=1, source="docx", lang="zh")
    ko = TextBlock(block_id="b2", order=2, text="요청일: 2026년 11월 18일", paragraph_index=2, source="docx", lang="ko")
    html = build_reader_html("x", [zh, ko], {"blocks": {}}, [], "ko", "zh", missing_reason="演示模式没有预置译文")
    assert html.count("原文已是中文，无需翻译") == 1 and html.count("演示模式没有预置译文") == 1


def test_card_shows_the_original_wording_not_the_normalized_quote():
    b = [blk("b1", "被告：上海恒远智能科技有限公司，住所地上海市浦东新区。")]
    html = build_reader_html("x", b, {}, [mark(quote="被告:上海恒远智能科技有限公司,住所地", kind="party")], "zh", "ko")
    data = json.loads(re.search(r'id="marks-data">(.*?)</script>', html, re.S).group(1))
    assert data["0"]["quote"] == "被告：上海恒远智能科技有限公司，住所地"
