"""RAG 专家匹配：向量检索召回履历记录 → 规则过滤（利益冲突 / 语言 / 负载）→ 加权重排 → 理由必须引用召回的记录。

检索对象是“记录”：每位专家的履历（record_id = P-<工号>）和案例库里的已脱敏案例卡片（record_id = LIB-xxx）。
向量由 Embedder 产生：本机 Ollama 的 qwen3-embedding（语义向量，中韩英可跨语言）；不可用时退回 TF-IDF 字符 n-gram，
后者只能匹配相同的字词，**不是语义检索**，方法名和结果 notes 都会写明原因，不会冒充向量 RAG。
推荐理由来自召回的记录：模型（若有）给出的理由必须引用召回到的 record_id，引用不存在的记录会被丢弃；没有模型时用记录原文生成模板理由。
数据去向：演示模式不调用任何模型；ollama / claude 模式下向量都在本机 Ollama 计算（Ollama 不可用时才用 TF-IDF）；
claude 模式下，生成理由时会把入选候选人的履历摘要和召回记录发送给 Claude API。
利益冲突只比对演示库里的记录（经术语表别名统一中英文名），“库中没有记录”不等于通过了真实的利益冲突审查。
人才库是共享的演示数据，存放在 <DATA_DIR>/talent/，与各案件目录分开。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Optional, Protocol

import numpy as np
from pydantic import BaseModel, field_validator

from .config import Settings
from .llm.base import LLMError
from .llm.ollama import ollama_embed, ollama_status
from .models import Case, TalentMatchResult, TalentRecommendation, now_iso
from .storage import atomic_write_text
from .templates import DIMENSION_LABELS
from .textutil import normalize_entity_name, sha256_text, short_hash

DIM_ORDER = ["equity", "finance", "operation", "litigation", "compliance"]
CATEGORY_PHRASE = {"litigation": "诉讼判决", "penalty": "行政处罚", "pledge": "股权质押", "audit": "审计保留意见", "change_of_control": "控制权变更条款",
                   "related_party": "关联交易", "inconsistency": "文件间数据不一致", "expired": "证照过期", "missing": "资料缺失"}
LANG_ZH = {"ko": "韩语", "zh": "中文", "en": "英语"}
CONFLICT_NOTE = "演示库中没有该专家与本案主体的利益冲突记录，不等于已通过利益冲突审查；需由合规部门在真实系统中确认。"


# ================================================================ 人才库（共享，与案件目录分开）
class TalentStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    @classmethod
    def for_settings(cls, settings: Settings) -> "TalentStore":
        return cls(Path(settings.data_dir) / "talent")

    def ensure_seeded(self, seed_dir: Path) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("experts.json", "case_library.json"):
            dst = self.root / name
            if not dst.exists():
                shutil.copyfile(Path(seed_dir) / name, dst)
        # Install the demo folder corpus without overwriting knowledge-admin edits.
        source_tree = Path(seed_dir) / "teams"
        if source_tree.is_dir():
            for src in source_tree.rglob("*.md"):
                dst = self.root / "teams" / src.relative_to(source_tree)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)

    def _load(self, name: str) -> list[dict]:
        p = self.root / name
        return json.loads(p.read_text("utf-8")) if p.exists() else []

    def experts(self) -> list[dict]:
        return self._load("experts.json")

    def cases(self) -> list[dict]:
        return self._load("case_library.json")

    def knowledge_documents(self) -> list[dict]:
        """Read the shared folder hierarchy as Markdown documents; frontmatter is intentionally minimal."""
        out = []
        for path in sorted((self.root / "teams").rglob("*.md")) if (self.root / "teams").is_dir() else []:
            raw = path.read_text("utf-8")
            employee_id = ""
            body = raw
            if raw.startswith("---\n") and "\n---\n" in raw[4:]:
                header, body = raw[4:].split("\n---\n", 1)
                for line in header.splitlines():
                    key, sep, value = line.partition(":")
                    if sep and key.strip() == "employee_id":
                        employee_id = value.strip()
            out.append({"path": str(path.relative_to(self.root)), "employee_id": employee_id,
                        "kind": "team_guide" if path.name == "TEAM.md" else "expert_markdown",
                        "text": body.strip()})
        return out

    def add_case(self, card: dict) -> str:
        """把脱敏后的案例卡片加入案例库；返回新的 LIB 编号。案例库变大后，下次检索能召回更多经验（不是模型训练）。"""
        cases = self.cases()
        n = max([int(c["case_id"].split("-")[1]) for c in cases if c["case_id"].startswith("LIB-") and c["case_id"].split("-")[1].isdigit()] + [0]) + 1
        cid = f"LIB-{n:03d}"
        cases.append({"case_id": cid, **{k: v for k, v in card.items() if k != "case_id"}})
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.root / "case_library.json", json.dumps(cases, ensure_ascii=False, indent=1))
        return cid

    def remove_case(self, lib_id: str) -> None:
        """归档失败回滚用：删除刚写入的案例卡。"""
        cases = [c for c in self.cases() if c.get("case_id") != lib_id]
        atomic_write_text(self.root / "case_library.json", json.dumps(cases, ensure_ascii=False, indent=1))

    def append_feedback(self, rec: dict) -> None:
        """记录人工对推荐的采纳/驳回（只追加，供以后分析；不会自动改变检索或排序）。"""
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / "feedback.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": now_iso(), **rec}, ensure_ascii=False) + "\n")


# ================================================================ 向量
class Embedder(Protocol):
    name: str
    note: str  # 退回后备方法时的原因；正常为空

    def prepare(self, corpus: list[str]) -> None: ...

    def embed(self, texts: list[str]) -> np.ndarray: ...


def _l2(m: np.ndarray) -> np.ndarray:
    return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)


class OllamaEmbedder:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.name = f"{settings.ollama_embed_model}（Ollama 本地向量）"
        self.note = ""

    def prepare(self, corpus: list[str]) -> None:
        pass

    def embed(self, texts: list[str]) -> np.ndarray:
        rows: list[list[float]] = []
        for i in range(0, len(texts), 16):
            rows += ollama_embed(self.settings, texts[i:i + 16])
        return _l2(np.asarray(rows, dtype=np.float32))


class TfidfEmbedder:
    name = "TF-IDF 字符 n-gram（非语义向量，后备）"

    def __init__(self, note: str = ""):
        self.note = note
        self._vec = None

    def prepare(self, corpus: list[str]) -> None:
        from sklearn.feature_extraction.text import TfidfVectorizer
        self._vec = TfidfVectorizer(analyzer="char", ngram_range=(1, 3), sublinear_tf=True).fit(corpus)

    def embed(self, texts: list[str]) -> np.ndarray:
        if self._vec is None:
            self.prepare(texts)
        return _l2(self._vec.transform(texts).toarray().astype(np.float32))


def get_embedder(settings: Settings) -> Embedder:
    """演示模式不调用模型；其他模式在 Ollama 和向量模型都可用时用语义向量，否则退回 TF-IDF 并写明原因。"""
    if settings.mode == "demo":
        return TfidfEmbedder("演示模式：没有调用向量模型，用 TF-IDF 字符 n-gram 检索（非语义，只能匹配相同字词）")
    st = ollama_status(settings)
    if not st["reachable"]:
        return TfidfEmbedder(f"无法连接本机 Ollama（{settings.ollama_url}），改用 TF-IDF 字符 n-gram 检索（非语义，只能匹配相同字词）")
    if not st["embed_model_ok"]:
        return TfidfEmbedder(f"Ollama 里没有向量模型 {settings.ollama_embed_model}（请先 ollama pull），改用 TF-IDF 字符 n-gram 检索（非语义，只能匹配相同字词）")
    return OllamaEmbedder(settings)


# ================================================================ 匹配
class MatchCriteria(BaseModel):
    weights: dict[str, float] = {"similarity": .5, "experience": .2, "language": .2, "load": .1}
    require_languages: list[str] = ["ko", "zh"]
    max_load: int = 90
    top_k: int = 5  # 限制在 3–5

    @field_validator("top_k")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return max(3, min(5, v))


def build_case_query(case: Case, view: dict) -> str:
    """检索查询：写“需要什么能力”（场景、语言、维度、风险类型），不写当事方名称。"""
    counts = view.get("risk_counts", {})
    dims = [DIMENSION_LABELS[d] for d in DIM_ORDER if sum((counts.get(d) or {}).values())] or [DIMENSION_LABELS[d] for d in DIM_ORDER]
    kinds = list(dict.fromkeys(CATEGORY_PHRASE[r["category"]] for r in view.get("risks", []) if r.get("category") in CATEGORY_PHRASE))
    who = "韩国投资机构" if case.client_language == "ko" else "境外投资机构"
    return (f"{who}收购中国目标公司的尽职调查（中国并购尽调）；客户使用{'韩语' if case.client_language == 'ko' else '外语'}，目标公司资料为中文；"
            f"需要的专业方向：{'、'.join(dims)}；风险线索类型：{'、'.join(kinds) or '待定'}。团队需熟悉中国并购尽调，能用韩语和中文工作。")


def _expert_text(e: dict) -> str:
    return (f"{e['name']}（{e['title']}，{e['office']}）语言：{'、'.join(LANG_ZH.get(x, x) for x in e['languages'])}；行业：{'、'.join(e['industries'])}；"
            f"辖区：{'、'.join(e['jurisdictions'])}；资质：{'、'.join(e['certifications'])}。{e['profile']}")


def _case_text(c: dict) -> str:
    return f"{c['type']}｜{c['industry']}｜{c['jurisdiction']}｜{c['year']}｜维度：{'、'.join(DIMENSION_LABELS.get(d, d) for d in c['dimensions'])}｜{c['summary']}"


def _records(experts: list[dict], cases: list[dict], knowledge: list[dict] | None = None) -> list[dict]:
    knowledge = knowledge or []
    by_employee = {d["employee_id"]: d for d in knowledge if d.get("employee_id")}
    by_path = {d["path"]: d for d in knowledge}
    records = []
    for e in experts:
        profile = by_employee.get(e["employee_id"])
        text = profile["text"] if profile else _expert_text(e)
        source_path = profile["path"] if profile else "专家结构化档案"
        team_path = str(Path(source_path).parent.parent / "TEAM.md") if profile else ""
        team_guide = by_path.get(team_path, {})
        full_text = f"{team_guide.get('text', '')}\n\n{text}".strip()
        records.append({"record_id": f"P-{e['employee_id']}", "kind": "expert_profile", "employee_id": e["employee_id"],
                        "text": full_text, "source_path": source_path, "team_path": team_path,
                        "snippet": text[:240]})
    return (records
            + [{"record_id": c["case_id"], "kind": "case", "team": c["team"], "text": _case_text(c), "meta": c} for c in cases])


def _index(talent: TalentStore, embedder: Embedder, records: list[dict]) -> np.ndarray:
    """向量索引缓存在 talent/index.npz；缓存键 = 嵌入方法名 + 全部记录文本，人才库或案例库变化就会重建。"""
    key = sha256_text(embedder.name + "\n" + "\n".join(f"{r['record_id']}\t{r['text']}" for r in records))
    embedder.prepare([r["text"] for r in records])
    path = talent.root / "index.npz"
    if path.exists():
        try:
            z = np.load(path, allow_pickle=False)
            if str(z["key"]) == key:
                return z["vecs"]
        except Exception:
            pass
    vecs = embedder.embed([r["text"] for r in records])
    talent.root.mkdir(parents=True, exist_ok=True)
    tmp = talent.root / f"index.{os.getpid()}.tmp.npz"
    np.savez(tmp, key=np.array(key), vecs=vecs)
    os.replace(tmp, path)
    return vecs


def _case_parties(view: dict, aliases: dict[str, str]) -> dict[str, str]:
    """进入利益冲突检查的案件主体：规范名（按别名表统一中英文）；客户（委托人）不算。"""
    out: dict[str, str] = {}
    for p in view.get("parties", []):
        if any("委托人" in r or "客户" in r for r in p.get("roles", [])):
            continue
        canon = aliases.get(normalize_entity_name(p["name"]), p["name"])
        out.setdefault(normalize_entity_name(canon), canon)
    return out


def _conflict(e: dict, parties: dict[str, str], aliases: dict[str, str]) -> tuple[str, str, str]:
    """返回（状态, 说明, 命中的主体）：exact=同一主体；fuzzy=名称部分重合需人工确认；"" 无记录。"""
    fuzzy = ""
    for c in e.get("conflicts", []):
        key = normalize_entity_name(aliases.get(normalize_entity_name(c["entity"]), c["entity"]))
        if key in parties:
            return "exact", f"曾代理 {c['entity']}（{c['role']}，{c['year']}）——与本案主体「{parties[key]}」为同一主体", parties[key]
        for pk, pname in parties.items():
            if len(key) >= 4 and len(pk) >= 4 and (key in pk or pk in key):
                fuzzy = f"曾代理 {c['entity']}（{c['role']}，{c['year']}）——名称与本案主体「{pname}」部分重合，需人工确认是否同一主体"
    return ("fuzzy", fuzzy, "") if fuzzy else ("", "", "")


def _norm01(vals: list[float]) -> list[float]:
    lo, hi = min(vals), max(vals)
    return [1.0 if hi - lo < 1e-9 else (v - lo) / (hi - lo) for v in vals]


def _template_reasons(evidence: list[dict]) -> list[dict]:
    out = []
    for ev in evidence[:3]:
        text = ev["snippet"] if ev["kind"] == "expert_profile" else f"参与案例库 {ev['record_id']}：{ev['snippet']}"
        out.append({"text": f"{text}（与本案需求相似度 {ev['similarity']:.2f}）", "record_id": ev["record_id"], "origin": "template"})
    return out


def _translate_reasons(llm, model_reasons: dict[str, list[dict]], notes: list[str]) -> None:
    """界面切到韩文时显示的推荐理由译文（text_ko）。翻译失败不影响推荐，只是韩文界面显示原文。"""
    items = [{"id": f"{eid}#{i}", "text": r["text"]} for eid, rs in model_reasons.items() for i, r in enumerate(rs)]
    if not items or not hasattr(llm, "translate"):
        return
    try:
        res = llm.translate(items, "zh", "ko", [])
    except Exception as e:  # 译文只是界面辅助，任何失败都不影响推荐结果
        notes.append(f"推荐理由的韩文译文生成失败（{e}）：韩文界面显示中文原文")
        return
    got = {i["id"]: i["translation"] for i in res.data.get("items", []) if str(i.get("translation", "")).strip()}
    for eid, rs in model_reasons.items():
        for i, r in enumerate(rs):
            if f"{eid}#{i}" in got:
                r["text_ko"] = got[f"{eid}#{i}"]


def match_experts(case: Case, view: dict, store: TalentStore, embedder: Embedder, criteria: MatchCriteria, llm, aliases: dict[str, str]) -> TalentMatchResult:
    notes: list[str] = []
    if embedder.note:
        notes.append(embedder.note)
    experts, cases = store.experts(), store.cases()
    knowledge = store.knowledge_documents()
    team_guides = [d for d in knowledge if d["kind"] == "team_guide"]
    profile_docs = [d for d in knowledge if d["kind"] == "expert_markdown"]
    records = _records(experts, cases, knowledge)
    vecs = _index(store, embedder, records)
    query = build_case_query(case, view)
    sims = vecs @ embedder.embed([query])[0]
    sim_of = {r["record_id"]: float(s) for r, s in zip(records, sims)}
    rec_of = {r["record_id"]: r for r in records}
    parties = _case_parties(view, aliases)

    # ---- 规则过滤（硬条件）
    excluded, pool = [], []
    for e in experts:
        reasons, kind = [], ""
        status, note, _ = _conflict(e, parties, aliases)
        if status == "exact":
            reasons.append(note)
            kind = "conflict"
        if e["load"] > criteria.max_load:
            reasons.append(f"负载 {e['load']} 超过上限 {criteria.max_load}")
            kind = kind or "load"
        missing = [x for x in criteria.require_languages if x not in e["languages"]]
        if missing:
            reasons.append("语言不满足（缺少 " + "、".join(LANG_ZH.get(x, x) for x in missing) + "）")
            kind = kind or "language"
        if reasons:
            excluded.append({"employee_id": e["employee_id"], "name": e["name"], "kind": kind, "reason": "；".join(reasons)})
        else:
            pool.append((e, status, note))

    # ---- 打分：相似度（召回的记录）+ 经验 + 语言 + 负载
    needed = {d for d in DIM_ORDER if sum((view.get("risk_counts", {}).get(d) or {}).values())} or set(DIM_ORDER)
    rows = []
    for e, status, note in pool:
        mine = [c for c in cases if e["employee_id"] in c["team"]]
        case_sims = sorted(((sim_of[c["case_id"]], c["case_id"]) for c in mine), reverse=True)
        own = sim_of[f"P-{e['employee_id']}"]
        sim = own if not case_sims else 0.6 * own + 0.4 * case_sims[0][0]
        profile_record = rec_of[f"P-{e['employee_id']}"]
        evidence = [{"record_id": f"P-{e['employee_id']}", "kind": "expert_profile", "similarity": round(own, 3),
                     "snippet": profile_record.get("snippet", e["profile"][:140]),
                     "source_path": profile_record.get("source_path", ""), "team_path": profile_record.get("team_path", "")}]
        for s, cid in case_sims[:2]:
            c = rec_of[cid]["meta"]
            evidence.append({"record_id": cid, "kind": "case", "similarity": round(s, 3), "snippet": f"{c['type']}，{c['industry']}，{c['jurisdiction']}，{c['year']}年"})
        evidence.sort(key=lambda x: -x["similarity"])
        relevant = sum(1 for c in mine if c["jurisdiction"] == "中国" and needed & set(c["dimensions"]))
        rows.append({"e": e, "status": status, "note": note, "sim": sim, "evidence": evidence, "experience": min(1.0, relevant / 3),
                     "language": len(set(e["languages"]) & {"ko", "zh", "en"}) / 3})
    if rows:
        for r, s, l in zip(rows, _norm01([r["sim"] for r in rows]), _norm01([-r["e"]["load"] for r in rows])):
            r["parts"] = {"similarity": s, "experience": r["experience"], "language": r["language"], "load": l}
    wsum = sum(criteria.weights.values()) or 1.0
    for r in rows:
        r["score"] = sum(criteria.weights.get(k, 0.0) * v for k, v in r["parts"].items()) / wsum
    rows.sort(key=lambda r: (-r["score"], r["e"]["load"], r["e"]["employee_id"]))
    top = rows[:criteria.top_k]

    recs = []
    for rank, r in enumerate(top, 1):
        e = r["e"]
        fuzzy = r["status"] == "fuzzy"
        profile_path = next((ev.get("source_path", "") for ev in r["evidence"] if ev.get("kind") == "expert_profile"), "")
        parts = Path(profile_path).parts
        team_name = parts[1] if len(parts) > 2 and parts[0] == "teams" else "综合候选"
        recs.append(TalentRecommendation(
            employee_id=e["employee_id"], name=e["name"], title=e["title"], team_name=team_name, score=round(r["score"], 4), rank=rank,
            score_parts={k: round(v, 3) for k, v in r["parts"].items()}, recalled_evidence=r["evidence"],
            conflict_status="pending_confirmation" if fuzzy else "no_record_in_demo_db", conflict_note=r["note"] if fuzzy else CONFLICT_NOTE,
            load=e["load"], languages=e["languages"]))

    # ---- 推荐理由：模型的理由必须引用召回到的记录，否则丢弃；没有有效理由的候选人用模板理由
    model_reasons: dict[str, list[dict]] = {}
    if llm is not None and getattr(llm, "is_model", False) and recs:
        payload = [{"employee_id": x.employee_id, "name": x.name, "title": x.title,
                    "records": [{"record_id": ev["record_id"], "kind": ev["kind"], "source_path": ev.get("source_path", ""),
                                 "text": rec_of[ev["record_id"]]["text"][:600]} for ev in x.recalled_evidence]} for x in recs]
        try:
            res = llm.expert_reasons(query, payload)
            dropped = 0
            for it in res.data.get("items", []):
                allowed = {ev["record_id"] for x in recs if x.employee_id == it.get("employee_id") for ev in x.recalled_evidence}
                for rs in it.get("reasons", []):
                    if rs.get("record_id") in allowed and str(rs.get("text", "")).strip():
                        model_reasons.setdefault(it["employee_id"], []).append({"text": rs["text"].strip(), "record_id": rs["record_id"], "origin": "model"})
                    else:
                        dropped += 1
            if dropped:
                notes.append(f"模型给出的理由中有 {dropped} 条引用了不存在或未召回的记录，已丢弃")
            _translate_reasons(llm, model_reasons, notes)
        except LLMError as e:
            notes.append(f"模型生成理由失败（{e}）：改用检索命中记录的模板理由，理由内容不是模型生成")
    else:
        notes.append("没有调用模型：推荐理由由检索命中记录的模板生成，每条都标明引用的记录编号")
    for x in recs:
        x.reasons = model_reasons.get(x.employee_id) or _template_reasons(x.recalled_evidence)
    if model_reasons and any(x.employee_id not in model_reasons for x in recs):
        notes.append("部分候选人没有可用的模型理由，已退回模板理由")
    notes.append("利益冲突只比对演示库中的记录（经术语表别名统一中英文名称）；“无记录”不等于已通过利益冲突审查")

    recalled = sorted(({"record_id": r["record_id"], "kind": r["kind"], "similarity": round(sim_of[r["record_id"]], 3),
                       "source_path": r.get("source_path", ""), "team_path": r.get("team_path", ""), "snippet": r.get("snippet", r["text"][:120])} for r in records),
                      key=lambda x: -x["similarity"])[:8]
    method = f"分层 Markdown 档案检索 + {embedder.name} 候选排序 + 规则复核"
    if team_guides or profile_docs:
        notes.append(f"已按目录层级读取 {len(team_guides)} 份团队说明和 {len(profile_docs)} 份专家 Markdown 档案；推荐理由可回溯到具体文件。")
    else:
        notes.append("人才库中未发现团队 Markdown 档案，暂时退回结构化专家档案。")
    crit = criteria.model_dump()
    return TalentMatchResult(method=method, query=query, criteria=crit, recommendations=recs, excluded=excluded, recalled=recalled,
                             case_parties=list(parties.values()), notes=notes,
                             fingerprint=short_hash(json.dumps([method, query, crit, [(x.rank, x.employee_id) for x in recs]], ensure_ascii=False), 12))
