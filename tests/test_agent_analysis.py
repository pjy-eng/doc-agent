"""Agent 的分析步骤：清单核对 → （仅真实模型）风险线索 → 规则检查风险 → 汇总视图。

用一个“假模型”（继承演示规则，声明自己是模型）验证：模型线索必须带能在原文中核对的摘录，核对不过的被丢弃并记录；
演示规则不会冒充模型提出线索；已做过线索检查的文件重新运行时不会重复调用模型。
"""
from docagent import service
from docagent.agent import Agent
from docagent.llm.base import LLMResult
from docagent.llm.demo import DemoLLM
from docagent.storage import CaseStore

GOOD_QUOTE = "前五大供应商占全部采购额的百分之八十"
TEXT = "采购情况说明\n本公司的采购来源集中：" + GOOD_QUOTE + "，其余由零散供应商提供。\n本说明由公司管理层出具。\n"


class ClueLLM(DemoLLM):
    mode = "ollama"
    is_model = True
    model = "stub-model"

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = 0

    def risk_clues(self, doc_meta, blocks):
        self.calls += 1
        good = next(b for b in blocks if GOOD_QUOTE in b.text)
        clues = [{"dimension": "operation", "title": "采购集中度偏高", "block_id": good.block_id, "quote": GOOD_QUOTE, "follow_up": "请客户提供前五大供应商清单"},
                 {"dimension": "finance", "title": "可能存在隐性债务", "block_id": good.block_id, "quote": "公司存在大量未披露的隐性债务", "follow_up": "核查"}]
        return LLMResult(data={"clues": clues}, provider="stub", model=self.model)


def _case(tmp_settings, tmp_path):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "线索测试")
    f = tmp_path / "采购情况说明.txt"
    f.write_text(TEXT, "utf-8")
    service.add_paths(store, c.case_id, [f])
    return store, c.case_id


def test_model_clues_are_verified_and_unverifiable_ones_dropped(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    llm = ClueLLM(tmp_settings)
    run = Agent(store, cid, tmp_settings, llm=llm).run()
    assert run.status == "awaiting_review", run.error
    case = store.load_case(cid)
    clues = [f for f in case.facts if f.field == "risk_clue" and f.fact_type == "model_inference"]
    assert [f.value for f in clues] == ["采购集中度偏高"] and clues[0].origin == "llm" and clues[0].note == "请客户提供前五大供应商清单"
    assert clues[0].evidence_status in ("verified", "corrected") and clues[0].normalized["dimension"] == "operation"
    r = [x for x in case.risks if x.rule_id == "R-MODEL"]
    assert len(r) == 1 and r[0].severity == "low" and r[0].origin == "model" and r[0].dimension == "operation"
    step = next(s for s in run.steps if s.tool.startswith("llm.risk_clues"))
    assert "丢弃 1" in step.decision and "核对" in step.decision


def test_demo_rules_do_not_propose_model_clues(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    run = service.run_agent(store, cid, tmp_settings)
    assert not any(s.tool.startswith("llm.risk_clues") for s in run.steps)
    assert not any(r.rule_id == "R-MODEL" for r in store.load_case(cid).risks)


def test_clue_check_not_repeated_on_rerun_and_steps_are_logged(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    llm = ClueLLM(tmp_settings)
    first = Agent(store, cid, tmp_settings, llm=llm).run()
    tools = [s.tool for s in first.steps]
    assert "checklist.evaluate" in tools and "risks.detect" in tools and tools.index("risks.detect") < tools.index("caseview.build")
    Agent(store, cid, tmp_settings, llm=llm).run("manual")
    assert llm.calls == 1
    assert sum(1 for f in store.load_case(cid).facts if f.fact_type == "model_inference") == 1


def test_case_view_carries_checklist_risks_and_counts(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    Agent(store, cid, tmp_settings, llm=ClueLLM(tmp_settings)).run()
    view = store.read_json(cid, "caseview.json")
    assert [i["item_id"] for i in view["checklist"]][:2] == ["K01", "K02"] and view["stats"]["missing_required"] == 13
    assert view["risk_counts"]["operation"]["low"] == 1 and set(view["risk_counts"]) == {"equity", "finance", "operation", "litigation", "compliance", "general"}
    assert view["risk_counts"]["general"]["medium"] == 13  # 11 项基础清单 + 2 项机构规则都缺
    assert any(r["rule_id"] == "R-MODEL" and r["sources"] for r in view["risks"])


def test_each_run_records_a_round_with_snapshot_and_diff(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    r1 = service.run_agent(store, cid, tmp_settings)
    f2 = tmp_path / "对外担保及股权质押说明.txt"
    f2.write_text("对外担保及股权质押说明\n一、股权质押：杭州远桥投资合伙企业（有限合伙）持有的目标公司60%股权已质押给上海浦江商业银行。\n", "utf-8")
    service.add_paths(store, cid, [f2], batch="supplement")
    r2 = service.run_agent(store, cid, tmp_settings, trigger="supplement")
    rounds = store.load_case(cid).rounds
    assert [r.run_id for r in rounds] == [r1.run_id, r2.run_id] and [r.batch for r in rounds] == ["initial", "supplement"]
    assert rounds[0].summary["new_missing"] and rounds[0].docs_added == ["采购情况说明.txt"]
    assert rounds[1].docs_added == ["对外担保及股权质押说明.txt"]
    assert "对外担保与股权质押说明" in rounds[1].summary["resolved_missing"]
    assert any("质押" in t for t in rounds[1].summary["new_risks"])
    snap = store.load_snapshot(cid, r2.run_id)
    assert snap and snap["fingerprint"] == store.read_json(cid, "caseview.json")["fingerprint"]
    assert any(s.tool == "rounds.diff" for s in r2.steps)


def test_rerun_without_new_files_is_a_reanalysis_round(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    service.run_agent(store, cid, tmp_settings)
    service.run_agent(store, cid, tmp_settings, trigger="manual")
    last = store.load_case(cid).rounds[-1]
    assert last.batch == "reanalysis" and last.docs_added == [] and last.summary["new_risks"] == [] and last.summary["facts_added"] == 0
