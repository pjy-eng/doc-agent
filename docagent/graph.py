"""关系图：只用已核实的事实画“谁持有谁、谁起诉谁、谁处罚谁、股权质押给谁”，不含推测的关系。

节点类别：company（公司/合伙企业）、person（法定代表人等自然人）、authority（行政机关）、court（法院）。
边的 risk=True 表示这条关系本身对应一项需核验的事项（质押、诉讼、行政处罚、法定代表人前后不一致、持股比例前后不一致）。
同一主体的不同写法（有无“（有限合伙）”、中英文名称）按术语表别名和名称规范化合并为一个节点。
"""
from __future__ import annotations

import re
from collections import Counter

from .models import Case, ExtractedFact
from .textutil import fmt_amount, normalize_entity_name

GENERIC_TARGETS = {"目标公司", "本文件所述公司", "公司", "target company", "the company"}
PERSON_RE = re.compile(r"^[一-鿿]{2,4}$")
# (起点角色, 终点角色, 边的文字, 是否为风险关系)
PAIRS = [("原告", "被告", "诉讼", True), ("处罚机关", "当事人", "行政处罚", True), ("审理法院", "被告", "审理", False),
         ("Supplier", "Buyer", "供货合同", False), ("转让方", "受让方", "股权转让", False), ("委托人", "目标公司", "委托调查", False)]


def _usable(facts: list[ExtractedFact]) -> list[ExtractedFact]:
    return sorted((f for f in facts if f.evidence_status != "insufficient"), key=lambda f: (f.doc_id, f.fact_id))


def _num(f: ExtractedFact) -> str:
    return fmt_amount(float(f.normalized["amount"]), f.normalized.get("currency") or "CNY")


def build_graph(case: Case, valid_facts: list[ExtractedFact], aliases: dict[str, str]) -> dict:
    facts = _usable(valid_facts)
    names: list[str] = []
    for f in facts:
        n = f.normalized
        names += [str(n[k]) for k in ("holder", "target", "entity") if n.get(k)]
    # 同一规范化名称下优先用术语表的标准写法，否则取最长的写法（带“（有限合伙）”的更完整）
    best: dict[str, str] = {}
    for raw in sorted(set(names), key=lambda x: (-len(x), x)):
        key = normalize_entity_name(raw)
        best.setdefault(key, aliases.get(key, raw.strip()))

    def canon(raw: str) -> str:
        key = normalize_entity_name(raw)
        return best.get(key) or aliases.get(key, raw.strip())

    # 目标公司：显式写出的持股对象最多的那个，其次是目标公司角色/法定代表人所属公司
    cands = Counter(canon(str(f.normalized["target"])) for f in facts
                    if f.field == "equity" and f.normalized.get("target") and normalize_entity_name(str(f.normalized["target"])) not in
                    {normalize_entity_name(g) for g in GENERIC_TARGETS})
    cands.update(canon(str(f.normalized["entity"])) for f in facts if f.field == "party" and f.normalized.get("role") == "目标公司")
    cands.update(canon(str(f.normalized["entity"])) for f in facts if f.field == "legal_rep" and f.normalized.get("entity"))
    target = cands.most_common(1)[0][0] if cands else ""

    nodes: dict[str, dict] = {}
    edges: dict[tuple, dict] = {}

    def node(name: str, kind: str | None = None) -> str:
        nid = name
        if nid not in nodes:
            k = kind or ("person" if PERSON_RE.match(name) else "company")
            nodes[nid] = {"id": nid, "label": name, "kind": k}
        return nid

    def edge(src: str, dst: str, label: str, risk: bool = False):
        e = edges.setdefault((src, dst, label), {"src": src, "dst": dst, "label": label, "risk": False})
        e["risk"] = e["risk"] or risk

    # ---- 持股关系（同一持有人对同一公司出现不同比例 → 标记风险）
    pcts: dict[tuple, set] = {}
    equity = []
    for f in facts:
        n = f.normalized
        if f.field == "equity" and n.get("holder") and n.get("percent") is not None:
            tgt = canon(str(n["target"])) if n.get("target") and normalize_entity_name(str(n["target"])) not in \
                {normalize_entity_name(g) for g in GENERIC_TARGETS} else target
            if tgt:
                equity.append((canon(str(n["holder"])), tgt, float(n["percent"])))
                pcts.setdefault((equity[-1][0], tgt), set()).add(float(n["percent"]))
    for holder, tgt, pct in equity:
        edge(node(holder), node(tgt), f"持股 {pct:g}%", risk=len(pcts[(holder, tgt)]) > 1)

    # ---- 股权质押
    for f in facts:
        n = f.normalized
        if f.field == "risk_clue" and f.fact_type != "model_inference" and f.value.startswith("股权质押") and n.get("entity"):
            holder = canon(str(n["holder"])) if n.get("holder") else target
            if holder:
                pct = f" {n['percent']:g}%" if n.get("percent") else ""
                edge(node(holder), node(canon(str(n["entity"]))), f"质押{pct}", risk=True)

    # ---- 法定代表人（不同文件写了不同的人 → 都标记风险）
    reps: dict[str, dict[str, None]] = {}
    for f in facts:
        if f.field == "legal_rep" and f.normalized.get("entity"):
            person = "".join(f.value.split("：")[-1].split())
            if person:
                reps.setdefault(canon(str(f.normalized["entity"])), {})[person] = None
    for comp, persons in reps.items():
        for p in persons:
            edge(node(p, "person"), node(comp), "法定代表人", risk=len(persons) > 1)

    # ---- 文书类关系：诉讼、处罚、合同、委托（按文件内的角色配对）
    by_doc: dict[str, list[ExtractedFact]] = {}
    for f in facts:
        by_doc.setdefault(f.doc_id, []).append(f)
    for doc_id, fs in sorted(by_doc.items()):
        roles: dict[str, str] = {}
        for f in fs:
            if f.field == "party" and f.normalized.get("role") and f.normalized.get("entity"):
                roles.setdefault(str(f.normalized["role"]), canon(str(f.normalized["entity"])))
        extra = []
        for f in fs:
            at = f.normalized.get("amount_type")
            if f.field == "amount" and f.normalized.get("amount") is not None and at in ("judgment_amount", "fine", "contract_value"):
                extra.append(({"judgment_amount": "判决", "fine": "罚款", "contract_value": "合同金额"}[at]) + " " + _num(f))
        coc = any(f.field == "risk_clue" and f.value.startswith("控制权变更") for f in fs)
        for a, b, text, risky in PAIRS:
            if a in roles and b in roles and roles[a] != roles[b]:
                kinds = {"审理法院": "court", "处罚机关": "authority"}
                label = " · ".join([text] + extra) if text in ("诉讼", "行政处罚", "供货合同") else text
                edge(node(roles[a], kinds.get(a)), node(roles[b]), label, risk=risky or (text == "供货合同" and coc))

    if target and not nodes:
        node(target)
    return {"nodes": sorted(nodes.values(), key=lambda n: (n["kind"], n["id"])), "edges": sorted(edges.values(), key=lambda e: (e["src"], e["dst"], e["label"]))}


KIND_STYLE = {"company": ("box", "#eef3fb", "#3b5b92"), "person": ("ellipse", "#f3f0e8", "#7a6a3a"),
              "authority": ("box", "#f6ecec", "#8a4a4a"), "court": ("box", "#f6ecec", "#8a4a4a")}
RISK_COLOR = "#c0392b"


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def to_dot(graph: dict) -> str:
    lines = ["digraph G {", '  rankdir=LR; bgcolor="transparent";',
             '  node [fontname="Helvetica,Arial,sans-serif", fontsize=12, style="rounded,filled", margin="0.15,0.08"];',
             '  edge [fontname="Helvetica,Arial,sans-serif", fontsize=10, color="#7f8c9a", fontcolor="#44505e"];']
    for n in graph["nodes"]:
        shape, fill, border = KIND_STYLE.get(n["kind"], KIND_STYLE["company"])
        lines.append(f'  {_q(n["id"])} [label={_q(n["label"])}, shape={shape}, fillcolor="{fill}", color="{border}"];')
    for e in graph["edges"]:
        attrs = f'label={_q(e["label"])}'
        if e["risk"]:
            attrs += f', color="{RISK_COLOR}", fontcolor="{RISK_COLOR}", penwidth=2'
        lines.append(f'  {_q(e["src"])} -> {_q(e["dst"])} [{attrs}];')
    lines.append("}")
    return "\n".join(lines) + "\n"
