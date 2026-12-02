from helpers import make_case, make_doc, make_fact

from docagent.caseview import build_case_view
from docagent.graph import build_graph, to_dot
from docagent.textutil import normalize_entity_name

TARGET = "上海恒远智能科技有限公司"
YQ = "杭州远桥投资合伙企业（有限合伙）"


def _case(facts, docs=()):
    c = make_case()
    c.documents, c.facts = list(docs), list(facts)
    return c


def _equity(holder, pct, doc="D001"):
    return make_fact(doc, "equity", f"{holder} 持有 {TARGET} {pct}%", holder=holder, target=TARGET, percent=pct)


def test_graph_equity_and_pledge_edge():
    pledge = make_fact("D002", "risk_clue", "股权质押：…", dimension="equity", holder=YQ, percent=60.0, entity="上海浦江商业银行")
    facts = [_equity(YQ, 60.0), pledge]
    g = build_graph(_case(facts), facts, {})
    eq = [e for e in g["edges"] if e["src"] == YQ and e["dst"] == TARGET]
    assert eq and "60" in eq[0]["label"] and not eq[0]["risk"]
    assert any(e["risk"] and "质押" in e["label"] and e["dst"] == "上海浦江商业银行" for e in g["edges"])
    assert {"id": YQ, "label": YQ, "kind": "company"} in g["nodes"]
    assert to_dot(g).startswith("digraph")


def test_partnership_suffix_and_aliases_merge_into_one_node():
    assert normalize_entity_name("杭州远桥投资合伙企业（有限合伙）") == normalize_entity_name("杭州远桥投资合伙企业")
    facts = [_equity("杭州远桥投资合伙企业", 60.0), _equity("Hangzhou Yuanqiao Investment Partnership (Limited Partnership)", 60.0, "D002")]
    aliases = {normalize_entity_name("杭州远桥投资合伙企业"): YQ,
               normalize_entity_name("Hangzhou Yuanqiao Investment Partnership (Limited Partnership)"): YQ}
    g = build_graph(_case(facts), facts, aliases)
    assert [n["id"] for n in g["nodes"] if "远桥" in n["label"]] == [YQ]
    assert len([e for e in g["edges"] if e["dst"] == TARGET]) == 1  # 同一持股关系只画一条


def test_legal_rep_conflict_is_marked_as_risk_edge():
    f1 = make_fact("D001", "legal_rep", f"{TARGET}：张伟明", entity=TARGET)
    f2 = make_fact("D002", "legal_rep", f"{TARGET}：张维明", entity=TARGET)
    g = build_graph(_case([f1, f2]), [f1, f2], {})
    reps = [e for e in g["edges"] if e["label"].startswith("法定代表人")]
    assert len(reps) == 2 and all(e["risk"] for e in reps)
    assert {n["kind"] for n in g["nodes"] if n["label"] in ("张伟明", "张维明")} == {"person"}
    single = build_graph(_case([f1]), [f1], {})
    assert [e["risk"] for e in single["edges"] if e["label"].startswith("法定代表人")] == [False]


def test_litigation_and_penalty_edges_and_authority_nodes():
    facts = [make_fact("D005", "party", "苏州立达精密机械有限公司（原告）", role="原告", entity="苏州立达精密机械有限公司"),
             make_fact("D005", "party", f"{TARGET}（被告）", role="被告", entity=TARGET),
             make_fact("D005", "party", "上海市恒川区人民法院（审理法院）", role="审理法院", entity="上海市恒川区人民法院"),
             make_fact("D005", "amount", "判决金额", amount=12_800_000.0, currency="CNY", amount_type="judgment_amount"),
             make_fact("D010", "party", f"{TARGET}（当事人）", role="当事人", entity=TARGET),
             make_fact("D010", "party", "恒川区生态环境局（处罚机关）", role="处罚机关", entity="恒川区生态环境局"),
             make_fact("D010", "amount", "罚款", amount=450_000.0, currency="CNY", amount_type="fine")]
    g = build_graph(_case(facts), facts, {})
    kinds = {n["label"]: n["kind"] for n in g["nodes"]}
    assert kinds["上海市恒川区人民法院"] == "court" and kinds["恒川区生态环境局"] == "authority"
    lit = [e for e in g["edges"] if e["src"] == "苏州立达精密机械有限公司" and e["dst"] == TARGET]
    assert lit and lit[0]["risk"] and "12,800,000" in lit[0]["label"]
    pen = [e for e in g["edges"] if e["src"] == "恒川区生态环境局" and e["dst"] == TARGET]
    assert pen and pen[0]["risk"] and "罚款" in pen[0]["label"]


def test_dot_escapes_quotes_and_marks_risk_edges():
    facts = [make_fact("D001", "equity", "x", holder='A "Quoted" Co., Ltd.', target=TARGET, percent=10.0)]
    dot = to_dot(build_graph(_case(facts), facts, {}))
    assert '\\"Quoted\\"' in dot and dot.rstrip().endswith("}")
    risky = [make_fact("D001", "legal_rep", f"{TARGET}：甲", entity=TARGET), make_fact("D002", "legal_rep", f"{TARGET}：乙", entity=TARGET)]
    assert "color=\"#c0392b\"" in to_dot(build_graph(_case(risky), risky, {}))


def test_events_mark_risk_dates(store):
    docs = [make_doc("D001", "民事判决书.pdf", "litigation"), make_doc("D002", "处罚决定.pdf", "compliance"),
            make_doc("D003", "证书.pdf", "entity_cert"), make_doc("D004", "执照.pdf", "entity_cert"), make_doc("D005", "x.pdf", "other")]
    facts = [make_fact("D001", "date", "判决日期：2025-09-18", date="2025-09-18", date_type="judgment"),
             make_fact("D002", "date", "处罚日期：2025-11-06", date="2025-11-06", date_type="penalty"),
             make_fact("D003", "date", "有效期届满：2026-10-31", date="2026-10-31", date_type="expiry"),
             make_fact("D004", "date", "有效期届满：2049-05-19", date="2049-05-19", date_type="expiry"),
             make_fact("D004", "date", "成立日期：2019-05-20", date="2019-05-20", date_type="incorporation"),
             make_fact("D005", "date", "其他日期：2025-03-12", date="2025-03-12", date_type="other"),
             make_fact("D005", "date", "报告期末：2024-12-31", date="2024-12-31", date_type="period_end"),
             make_fact("D005", "date", "函件日期：2026-11-26", date="2026-11-26", date_type="letter"),
             make_fact("D004", "date", "期限起始：2019-05-20", date="2019-05-20", date_type="term_start")]
    c = _case(facts, docs)
    ev = build_case_view(c, store)["events"]
    by = {(e["doc_id"], e["kind"]): e for e in ev}
    assert by[("D001", "judgment")]["risk"] and by[("D002", "penalty")]["risk"] and by[("D003", "expiry")]["risk"]
    assert not by[("D004", "expiry")]["risk"] and not by[("D004", "incorporation")]["risk"]
    assert ("D005", "other") not in by and ("D005", "period_end") not in by  # 只保留有业务含义的事件
    assert ("D005", "letter") not in by and ("D004", "term_start") not in by  # 函件日期、营业期限起始是噪声
    assert by[("D001", "judgment")]["detail"] == "判决日期：2025-09-18"  # detail = 原文摘录，界面上展开可见
    assert [e["date"] for e in ev] == sorted(e["date"] for e in ev)
    assert set(by[("D003", "expiry")]) >= {"date", "kind", "icon", "title", "doc_id", "doc_name", "fact_id", "risk", "sources"}
    assert "已过期" in by[("D003", "expiry")]["title"]
