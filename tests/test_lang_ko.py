from helpers import make_case

from docagent.textutil import detect_doc_lang, detect_lang, numbers_in
from docagent.translation import check_translation, translation_target


def test_detect_korean():
    assert detect_lang("중국 제조기업 인수 실사 요청") == "ko"
    assert detect_lang("上海恒远智能科技有限公司") == "zh"
    assert detect_doc_lang(["조사 범위는 지분, 재무, 소송입니다", "회사명 상하이 항위안"]) == "ko"


def test_translation_direction():
    c = make_case()
    assert translation_target("ko", c) == "zh"
    assert translation_target("zh", c) == "ko" and translation_target("en", c) == "ko"
    assert translation_target("mixed", c) == "ko" and translation_target("unknown", c) is None


def test_korean_numbers_match_chinese():
    def amt(s):
        return {x for x in numbers_in(s) if x.startswith("AMT:")}

    assert amt("人民币5,000万元") == amt("5,000만 위안") == {"AMT:50000000.00"}
    assert amt("1억 2,800만 위안") == {"AMT:128000000.00"}
    assert "DATE:2026-04-30" in numbers_in("2026년 4월 30일까지")


def test_korean_negation_and_glossary_flags():
    assert "否定表达可能丢失" in check_translation("乙方未支付价款", "을은 대금을 지급하였다", "zh", "ko", [])
    assert not any("否定" in f for f in check_translation("乙方未支付价款", "을은 대금을 지급하지 않았다", "zh", "ko", []))
    g = [{"zh": "先决条件", "en": "conditions precedent", "ko": "선행조건", "type": "term", "note": ""}]
    assert any("선행조건" in f for f in check_translation("先决条件已满足", "전제조건이 충족되었다", "zh", "ko", g))


def test_default_glossary_columns_align():
    from docagent.templates import load_glossary

    g = {r["zh"]: r for r in load_glossary()}
    t = g["上海恒远智能科技有限公司"]
    assert t["en"] == "Shanghai Hengyuan Intelligent Technology Co., Ltd."
    assert t["ko"] == "상하이항위안스마트테크 유한회사" and t["type"] == "company"
    assert all(r["type"] in ("company", "legal", "finance") for r in g.values())


def test_one_syllable_korean_terms_are_not_checked_as_substrings():
    # 갑/을 是常见助词（“대금을”“을은”），一个字的韩文词无法用子串判断，不检查，否则每一行都会被误报
    g = [{"zh": "乙方", "en": "Party B", "ko": "을", "type": "legal", "note": ""}]
    assert not any("乙方" in f for f in check_translation("대금을 지급한다", "支付价款", "ko", "zh", g))
    assert any("乙方" in f for f in check_translation("乙方支付价款", "대금을 지급한다", "zh", "ko", [{**g[0], "ko": "을 당사자"}]))  # 多字词照常检查


def test_demo_fixture_translations_follow_the_default_glossary():
    import json
    from pathlib import Path

    from docagent.templates import load_glossary

    fx = json.loads((Path(__file__).resolve().parents[1] / "samples" / "demo_responses" / "translations_kroll.json").read_text("utf-8"))
    g = load_glossary()
    flagged = [(i["src"], f) for i in fx["items"] for f in check_translation(i["src"], i["translation"], "ko", i["tgt_lang"], g)]
    assert flagged == []  # 预置译文自己不应触发术语/数字/否定提示，否则演示里的“有问题的段落”全是噪声


def test_korean_line_quoting_a_chinese_company_name_is_still_korean():
    from docagent.textutil import detect_lang
    assert detect_lang("대상회사: 상하이항위안스마트테크 유한회사 (上海恒远智能科技有限公司)") == "ko"  # 韩文句子里括注中文名，不能被判成中文而漏翻
    assert detect_lang("委托人：한빛인베스트먼트（韩国私募投资管理公司，虚构公司）") == "zh"  # 中文句子里夹韩文名仍是中文
    assert detect_lang("서울 본사") == "ko"
