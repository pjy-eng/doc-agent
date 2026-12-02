"""Agent 动作 translate_facts：把已核实事实和风险条目的文字译成客户语言，带缓存；演示模式如实说明没有预置译文。"""
from docagent import service
from docagent.agent import Agent
from docagent.llm.base import LLMResult
from docagent.llm.demo import DemoLLM
from docagent.storage import CaseStore

TEXT = ("股权转让协议\n甲方：杭州远桥投资合伙企业（有限合伙）\n乙方：韩光投资株式会社\n转让价款为人民币5,000万元。\n"
        "协议签署日期：2025年3月1日。\n")


class KoLLM(DemoLLM):
    """假模型：把每段文字译成“번역:原文”（含韩文字符，保留数字），并记录每次调用。"""
    mode = "ollama"
    is_model = True
    model = "stub-model"

    def __init__(self, settings):
        super().__init__(settings)
        self.calls: list[list[str]] = []

    def translate(self, items, src_lang, tgt_lang, glossary):
        self.calls.append([i["text"] for i in items])
        return LLMResult(data={"items": [{"id": i["id"], "translation": "번역:" + i["text"]} for i in items]}, provider="stub", model=self.model)

    def risk_clues(self, doc_meta, blocks):
        return LLMResult(data={"clues": []}, provider="stub", model=self.model)


def _case(tmp_settings, tmp_path, **kw):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "事实翻译测试")
    for k, v in kw.items():
        setattr(c, k, v)
    store.save_case(c)
    f = tmp_path / "股权转让协议.txt"
    f.write_text(TEXT, "utf-8")
    service.add_paths(store, c.case_id, [f])
    return store, c.case_id


def test_facts_and_risks_get_client_language_translations(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    llm = KoLLM(tmp_settings)
    run = Agent(store, cid, tmp_settings, llm=llm).run()
    assert run.status == "awaiting_review", run.error
    case = store.load_case(cid)
    valid = [f for f in case.facts if f.evidence_status != "insufficient"]
    assert valid and all(f.translations["ko"] == "번역:" + f.value for f in valid)
    assert case.risks and all(r.translations["ko"]["title"] == "번역:" + r.title and r.translations["ko"]["description"] for r in case.risks)
    view = store.read_json(cid, "caseview.json")
    items = [it for d in view["doc_summaries"] for s in d["sections"] for it in s["items"]]
    assert items and all(it["value_tr"].startswith("번역:") for it in items)
    assert all(r["title_tr"].startswith("번역:") for r in view["risks"])
    step = next(s for s in run.steps if s.action == "翻译事实与风险")
    assert step.tool == "llm.translate[ollama]" and step.phase == "translate" and "完成" in step.decision


def test_fact_translations_are_cached_across_runs(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    llm = KoLLM(tmp_settings)
    Agent(store, cid, tmp_settings, llm=llm).run()
    n = len(llm.calls)
    second = Agent(store, cid, tmp_settings, llm=llm).run("manual")
    assert len(llm.calls) == n  # 文件译文和事实/风险译文都命中缓存
    assert all(f.translations.get("ko") for f in store.load_case(cid).facts if f.evidence_status != "insufficient")
    assert "缓存命中" in next(s for s in second.steps if s.action == "翻译事实与风险").decision


def test_only_new_strings_are_sent_after_glossary_unchanged(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    llm = KoLLM(tmp_settings)
    Agent(store, cid, tmp_settings, llm=llm).run()
    n_before = len(llm.calls)
    c = store.load_case(cid)
    f = next(x for x in c.facts if x.evidence_status != "insufficient")
    f.value = f.value + "（人工补充）"  # 人工改了一条
    f.edited_by_human = True
    store.save_case(c)
    Agent(store, cid, tmp_settings, llm=llm).run("manual")
    sent = [t for call in llm.calls[n_before:] for t in call]
    assert sent == [f.value]
    assert store.load_case(cid).facts[[x.fact_id for x in c.facts].index(f.fact_id)].translations["ko"] == "번역:" + f.value


def test_demo_mode_says_there_are_no_preset_translations(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path)
    run = service.run_agent(store, cid, tmp_settings)
    step = next(s for s in run.steps if s.action == "翻译事实与风险")
    assert "演示模式无预置译文" in step.decision and step.status in ("skipped", "partial")
    case = store.load_case(cid)
    assert not any(f.translations for f in case.facts) and not any(r.translations for r in case.risks)
    view = store.read_json(cid, "caseview.json")
    assert all(it["value_tr"] is None for d in view["doc_summaries"] for s in d["sections"] for it in s["items"])


def test_chinese_clients_need_no_fact_translation(tmp_settings, tmp_path):
    store, cid = _case(tmp_settings, tmp_path, client_language="zh")
    llm = KoLLM(tmp_settings)
    run = Agent(store, cid, tmp_settings, llm=llm).run()
    step = next(s for s in run.steps if s.action == "翻译事实与风险")
    assert step.status == "skipped" and "无需翻译" in step.decision
    assert not any(f.translations for f in store.load_case(cid).facts)
