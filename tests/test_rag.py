"""RAG 专家匹配：向量检索召回履历记录 → 规则过滤（冲突/语言/负载）→ 加权重排 → 理由必须引用召回的记录。

用 TfidfEmbedder（真实、非语义）和一个会统计调用次数的 FakeEmbedder；不依赖 Ollama。
"""
import json
from pathlib import Path

import numpy as np
import pytest
from helpers import make_case

from docagent.config import get_settings
from docagent.llm.base import LLMResult
from docagent.rag import (MatchCriteria, OllamaEmbedder, TalentStore, TfidfEmbedder, build_case_query, get_embedder,
                          match_experts)
from docagent.textutil import normalize_entity_name

SEED = Path(__file__).resolve().parents[1] / "samples" / "talent"
YQ_ZH, YQ_EN = "杭州远桥投资合伙企业（有限合伙）", "Hangzhou Yuanqiao Investment Partnership (Limited Partnership)"
LIDA = "苏州立达精密机械有限公司"
ALIASES = {normalize_entity_name(YQ_ZH): YQ_ZH, normalize_entity_name(YQ_EN): YQ_ZH}


class FakeEmbedder:
    name = "fake-embed"
    note = ""

    def __init__(self):
        self.calls: list[int] = []

    def prepare(self, corpus):
        pass

    def embed(self, texts):
        self.calls.append(len(texts))
        out = np.zeros((len(texts), 128))
        for i, t in enumerate(texts):
            for a, b in zip(t, t[1:]):
                out[i, (ord(a) * 31 + ord(b)) % 128] += 1
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)


class FakeLLM:
    is_model = True
    mode, model = "ollama", "fake"

    def __init__(self, picker):
        self.picker, self.queries = picker, []

    def expert_reasons(self, query, candidates):
        self.queries.append(candidates)
        return LLMResult(data={"items": self.picker(candidates)}, provider="fake", model="fake")


def view_for(parties=None):
    parties = parties if parties is not None else [{"name": "上海恒远智能科技有限公司", "roles": ["目标公司"]}, {"name": YQ_ZH, "roles": ["转让方"]},
                                                  {"name": LIDA, "roles": ["原告"]}, {"name": "韩光投资株式会社", "roles": ["委托人"]}]
    return {"parties": parties, "risk_counts": {"equity": {"high": 1}, "finance": {"high": 1}, "operation": {"medium": 1}, "litigation": {"high": 1},
                                                   "compliance": {"medium": 1}, "general": {}},
            "risks": [{"title": "需核验：诉讼判决金额", "dimension": "litigation", "severity": "high", "category": "litigation"}], "stats": {}}


@pytest.fixture
def talent(tmp_path):
    s = TalentStore(tmp_path / "talent")
    s.ensure_seeded(SEED)
    return s


def run(talent, embedder=None, criteria=None, llm=None, aliases=None, view=None, case=None):
    return match_experts(case or make_case(title="恒远科技收购尽调"), view or view_for(), talent, embedder or TfidfEmbedder(),
                         criteria or MatchCriteria(), llm, ALIASES if aliases is None else aliases)


# ---------------------------------------------------------------- 人才库
def test_seed_data_meets_the_demo_requirements():
    experts = json.loads((SEED / "experts.json").read_text("utf-8"))
    cases = json.loads((SEED / "case_library.json").read_text("utf-8"))
    assert len(experts) == 30 and len(cases) == 20
    assert {e["title"] for e in experts} == {"Partner", "Director", "Manager", "Analyst"}
    assert set(experts[0]) >= {"employee_id", "name", "title", "office", "languages", "industries", "jurisdictions", "certifications", "load",
                               "profile", "project_ids", "conflicts"}
    assert set(cases[0]) >= {"case_id", "year", "type", "industry", "jurisdiction", "dimensions", "summary", "team"}
    ents = [(c["entity"], e["employee_id"]) for e in experts for c in e["conflicts"]]
    assert sum("Hangzhou Yuanqiao Investment Partnership" in n for n, _ in ents) == 1 and sum(LIDA == n for n, _ in ents) == 1
    assert sum({"ko", "zh"} <= set(e["languages"]) and "中国并购尽调" in e["profile"] for e in experts) >= 4
    assert sum(e["load"] >= 95 for e in experts) == 2
    ids = {e["employee_id"] for e in experts}
    assert all(set(c["team"]) <= ids for c in cases)
    by_case = {c["case_id"]: c for c in cases}
    assert all(set(by_case[p]["team"]) >= {e["employee_id"]} for e in experts for p in e["project_ids"])  # 履历里的项目与案例库团队一致


def test_store_seeds_without_overwriting_and_records_feedback(tmp_path):
    s = TalentStore(tmp_path / "talent")
    s.ensure_seeded(SEED)
    first = s.experts()
    (tmp_path / "talent" / "experts.json").write_text(json.dumps(first[:2], ensure_ascii=False), "utf-8")
    s.ensure_seeded(SEED)  # 已存在就不覆盖
    assert len(s.experts()) == 2
    s.append_feedback({"case_id": "C1", "employee_id": "E001", "decision": "accepted"})
    s.append_feedback({"case_id": "C1", "employee_id": "E002", "decision": "rejected"})
    lines = (tmp_path / "talent" / "feedback.jsonl").read_text("utf-8").splitlines()
    assert [json.loads(x)["employee_id"] for x in lines] == ["E001", "E002"]


def test_add_case_assigns_next_library_id(talent):
    n = len(talent.cases())
    cid = talent.add_case({"year": 2026, "type": "跨境并购尽调", "industry": "智能制造", "jurisdiction": "中国", "dimensions": ["equity"],
                           "summary": "某韩国投资机构收购中国某智能制造企业", "team": ["E001"]})
    assert cid == f"LIB-{n + 1:03d}" and talent.cases()[-1]["case_id"] == cid and len(talent.cases()) == n + 1


# ---------------------------------------------------------------- 匹配规则
def test_conflict_alias_excluded(talent):
    r = run(talent)
    ex = [e for e in r.excluded if e["kind"] == "conflict" and YQ_EN.split(" (")[0] in e["reason"]]
    assert len(ex) == 1 and "曾代理" in ex[0]["reason"]
    assert ex[0]["employee_id"] not in {x.employee_id for x in r.recommendations}


def test_conflict_with_litigation_counterparty_is_excluded(talent):
    r = run(talent)
    assert any(e["kind"] == "conflict" and LIDA in e["reason"] for e in r.excluded)


def test_without_alias_table_the_english_name_is_not_linked(talent):
    r = run(talent, aliases={})  # 没有别名表就认不出英文名和中文名是同一主体：不会凭空排除，也不会声称已无冲突
    assert not any(e["kind"] == "conflict" and "Yuanqiao" in e["reason"] for e in r.excluded)
    assert all(x.conflict_status != "conflict_excluded" for x in r.recommendations)
    assert all("不等于" in x.conflict_note for x in r.recommendations if x.conflict_status == "no_record_in_demo_db")


def test_client_is_not_a_conflict(tmp_path):
    t = TalentStore(tmp_path / "talent")
    (tmp_path / "talent").mkdir()
    base = {"title": "Director", "office": "Seoul", "languages": ["ko", "zh"], "industries": ["智能制造"], "jurisdictions": ["中国"], "certifications": [],
            "load": 30, "profile": "中国并购尽调经验", "project_ids": []}
    ex = [{**base, "employee_id": f"E{i}", "name": f"专家{i}", "conflicts": [{"entity": "韩光投资株式会社", "role": "曾代理", "year": 2022}] if i == 1 else []}
          for i in range(1, 5)]
    (tmp_path / "talent" / "experts.json").write_text(json.dumps(ex, ensure_ascii=False), "utf-8")
    (tmp_path / "talent" / "case_library.json").write_text("[]", "utf-8")
    r = run(t)
    assert not r.excluded and {x.employee_id for x in r.recommendations} == {"E1", "E2", "E3", "E4"}  # 服务过本案客户不是冲突


def test_require_language_filters(talent):
    r = run(talent)
    by = {e["employee_id"]: e for e in talent.experts()}
    assert r.recommendations and all({"ko", "zh"} <= set(by[x.employee_id]["languages"]) for x in r.recommendations)
    assert any(e["kind"] == "language" for e in r.excluded)
    zh_not_ko = {e["employee_id"] for e in talent.experts() if "zh" in e["languages"] and "ko" not in e["languages"] and e["load"] <= 90}
    assert zh_not_ko and zh_not_ko <= {e["employee_id"] for e in r.excluded}  # 默认要求 ko+zh：会中文不会韩语的被排除
    relaxed = run(talent, criteria=MatchCriteria(require_languages=["zh"]))
    assert not zh_not_ko & {e["employee_id"] for e in relaxed.excluded if e["kind"] == "language"}  # 只要求 zh：不再因语言被排除


def test_load_cap_excludes_overloaded_experts(talent):
    r = run(talent)
    heavy = {e["employee_id"] for e in talent.experts() if e["load"] >= 95}
    assert heavy and heavy <= {e["employee_id"] for e in r.excluded if e["kind"] == "load"}
    assert all(x.load <= 90 for x in r.recommendations)
    assert all("负载" in e["reason"] for e in r.excluded if e["kind"] == "load")


def test_weights_change_ranking(talent):
    base = run(talent, criteria=MatchCriteria(top_k=5))
    heavy = run(talent, criteria=MatchCriteria(weights={"similarity": .05, "experience": .025, "language": .025, "load": .9}, top_k=5))
    pool = [e for e in talent.experts() if {"ko", "zh"} <= set(e["languages"]) and e["load"] <= 90
            and e["employee_id"] not in {x["employee_id"] for x in base.excluded}]
    lightest = min(pool, key=lambda e: e["load"])["employee_id"]
    assert heavy.recommendations[0].employee_id == lightest
    assert [x.employee_id for x in base.recommendations] != [x.employee_id for x in heavy.recommendations]
    assert all(set(x.score_parts) == {"similarity", "experience", "language", "load"} for x in heavy.recommendations)


def test_top_k_clamped(talent):
    assert len(run(talent, criteria=MatchCriteria(top_k=9)).recommendations) == 5
    assert len(run(talent, criteria=MatchCriteria(top_k=1)).recommendations) == 3
    assert [x.rank for x in run(talent).recommendations] == [1, 2, 3, 4, 5]


# ---------------------------------------------------------------- 理由必须有出处
def test_reasons_must_cite_recalled_records(talent):
    def picker(cands):
        c = cands[0]
        good = c["records"][0]["record_id"]
        return [{"employee_id": c["employee_id"], "reasons": [{"text": "有中国并购尽调经验", "record_id": good}, {"text": "编造的经历", "record_id": "LIB-999"}]}]
    llm = FakeLLM(picker)
    r = run(talent, llm=llm)
    first = r.recommendations[0]
    assert [x["text"] for x in first.reasons if x["origin"] == "model"] == ["有中国并购尽调经验"]
    assert not any(x["record_id"] == "LIB-999" for rec in r.recommendations for x in rec.reasons)
    assert any("不存在" in n for n in r.notes)  # 丢弃了引用不存在记录的理由，并说明
    assert all(rec.reasons for rec in r.recommendations)  # 模型没给理由的候选人退回模板理由
    assert all(set(c["records"][0]) >= {"record_id", "kind", "text"} for c in llm.queries[0])


def test_template_reasons_without_model(talent):
    r = run(talent, llm=None)
    for rec in r.recommendations:
        assert rec.reasons and all(x["origin"] == "template" for x in rec.reasons)
        recalled = {e["record_id"] for e in rec.recalled_evidence}
        assert recalled and all(x["record_id"] in recalled for x in rec.reasons)
    assert any("模板" in n or "没有调用模型" in n for n in r.notes)


def test_model_failure_is_reported_and_template_used(talent):
    class Boom:
        is_model = True
        mode, model = "ollama", "x"

        def expert_reasons(self, q, c):
            from docagent.llm.base import LLMError
            raise LLMError("exhausted", "boom")
    r = run(talent, llm=Boom())
    assert any("模型生成理由失败" in n for n in r.notes) and all(x["origin"] == "template" for rec in r.recommendations for x in rec.reasons)


# ---------------------------------------------------------------- 向量索引与方法标注
def test_index_cache_reused(talent):
    emb = FakeEmbedder()
    run(talent, embedder=emb)
    assert len(emb.calls) == 2 and emb.calls[0] > 10  # 第一次：全部记录 + 查询
    run(talent, embedder=emb)
    assert emb.calls[2:] == [1]  # 第二次：只为查询调用一次
    assert (talent.root / "index.npz").exists()


def test_library_growth_invalidates_index(talent):
    emb = FakeEmbedder()
    run(talent, embedder=emb)
    talent.add_case({"year": 2026, "type": "跨境并购尽调", "industry": "智能制造", "jurisdiction": "中国", "dimensions": ["equity"], "summary": "新沉淀的案例", "team": ["E001"]})
    run(talent, embedder=emb)
    assert len(emb.calls) == 4 and emb.calls[2] > 10


def test_method_names_the_embedder_honestly(talent):
    r = run(talent, embedder=FakeEmbedder())
    assert r.method == "fake-embed 向量检索 + 规则重排"
    t = run(talent, embedder=TfidfEmbedder(note="演示模式：没有调用向量模型"))
    assert "TF-IDF" in t.method and "非语义" in t.method and any("演示模式：没有调用向量模型" in n for n in t.notes)
    assert r.criteria["require_languages"] == ["ko", "zh"] and r.case_parties and YQ_ZH in r.case_parties
    assert "韩光投资株式会社" not in r.case_parties  # 客户不进冲突检查名单
    assert r.fingerprint and run(talent, embedder=FakeEmbedder()).fingerprint == r.fingerprint


def test_get_embedder_chooses_ollama_only_when_available(monkeypatch):
    import docagent.rag as rag
    demo = get_embedder(get_settings(mode="demo"))
    assert isinstance(demo, TfidfEmbedder) and "演示模式" in demo.note
    monkeypatch.setattr(rag, "ollama_status", lambda s: {"reachable": False, "models": [], "chat_model_ok": False, "embed_model_ok": False, "error": "x"})
    down = get_embedder(get_settings(mode="ollama"))
    assert isinstance(down, TfidfEmbedder) and "Ollama" in down.note and "非语义" in down.name
    monkeypatch.setattr(rag, "ollama_status", lambda s: {"reachable": True, "models": [], "chat_model_ok": True, "embed_model_ok": False, "error": ""})
    assert isinstance(get_embedder(get_settings(mode="ollama")), TfidfEmbedder)
    monkeypatch.setattr(rag, "ollama_status", lambda s: {"reachable": True, "models": [], "chat_model_ok": True, "embed_model_ok": True, "error": ""})
    ok = get_embedder(get_settings(mode="ollama"))
    assert isinstance(ok, OllamaEmbedder) and ok.name == "qwen3-embedding:0.6b（Ollama 本地向量）" and ok.note == ""


def test_ollama_embedder_normalizes_vectors(monkeypatch):
    import docagent.rag as rag
    monkeypatch.setattr(rag, "ollama_embed", lambda s, texts: [[3.0, 4.0]] * len(texts))
    v = OllamaEmbedder(get_settings(mode="ollama")).embed(["a", "b"])
    assert v.shape == (2, 2) and np.allclose(np.linalg.norm(v, axis=1), 1.0)


def test_tfidf_embedder_is_l2_normalized_and_finds_keyword_overlap():
    e = TfidfEmbedder()
    corpus = ["中国并购尽调 股权质押", "新加坡 税务 筹划", "韩国 诉讼 仲裁"]
    e.prepare(corpus)
    m = e.embed(corpus)
    assert np.allclose(np.linalg.norm(m, axis=1), 1.0)
    q = e.embed(["股权质押尽调"])
    assert int(np.argmax(m @ q[0])) == 0


def test_build_case_query_uses_scenario_dimensions_and_risk_kinds_not_party_names():
    q = build_case_query(make_case(title="恒远科技收购尽调"), view_for())
    assert "收购" in q and "韩" in q and "诉讼" in q and "股权" in q
    assert LIDA not in q and "韩光" not in q  # 查询里写需要的能力，不把当事方名称发给向量模型
