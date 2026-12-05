"""风险规则：只从“已核实”的事实和清单状态得出，口径是“需核验”，不认定违法，不引用法条。

规则、阈值、严重程度和文案放在 config/risk_rules_demo.json（演示配置，不是法律标准）。
每条风险带来源（原文摘录 + 位置）；清单缺失类风险以清单规则为依据。模型线索（R-MODEL）只是低优先级提示，
且必须有程序核对过的原文摘录，否则在 Agent 里就被丢弃。
风险 ID = 规则 ID + 关键对象的哈希，重新分析后同一问题 ID 不变，人工审核结论才能延续。
"""
from __future__ import annotations

from datetime import date

from .checklist import effective_status
from .materials import valid_successor
from .models import Case, ChecklistItem, ExtractedFact, ReviewState, RiskFinding, SourceReference
from .textutil import fmt_amount, normalize_entity_name, short_hash

OPINION_LABEL = {"qualified": "保留意见", "adverse": "否定意见", "disclaimer": "无法表示意见", "unqualified": "无保留意见"}


def _sources(*facts: ExtractedFact) -> list[SourceReference]:
    out: list[SourceReference] = []
    for f in facts:
        for s in f.sources:
            if s.status != "insufficient":
                out.append(s)
                break
    return out


def _fingerprint(r: RiskFinding) -> str:
    parts = [r.rule_id, r.severity, r.title] + sorted(f"{s.doc_id}|{s.block_id}|{s.quote}" for s in r.sources)
    return short_hash("||".join(parts), 12)


def _mk(rules: dict, rule_id: str, key: str, title: str, description: str, sources: list[SourceReference], *,
        severity: str | None = None, basis_type: str = "consistency_rule", origin: str = "rule", action: str | None = None,
        dimension: str | None = None) -> RiskFinding:
    spec = rules[rule_id]
    r = RiskFinding(risk_id=f"{rule_id}-{short_hash(key, 8)}", rule_id=rule_id, category=spec["category"],
                    dimension=dimension or spec["dimension"], origin=origin, title=title, description=description,
                    basis=f"{rule_id}：{spec['basis']}（演示规则，非法律标准）", basis_type=basis_type,
                    severity=severity or spec["severity"], sources=sources, recommended_action=action or spec["action"])
    r.fingerprint = _fingerprint(r)
    return r


def _usable(case: Case, facts: list[ExtractedFact]) -> list[ExtractedFact]:
    """证据不足的事实不参与规则；重复文件和无法解析的文件不参与（文件不在案件里时按有效处理，便于单元测试）。"""
    docs = {d.doc_id: d for d in case.documents}
    out = []
    for f in facts:
        if f.evidence_status == "insufficient":
            continue
        d = docs.get(f.doc_id)
        if d is not None and not d.is_active():
            continue
        out.append(f)
    return sorted(out, key=lambda f: (f.doc_id, f.fact_id))


def _num(f: ExtractedFact) -> float | None:
    v = f.normalized.get("amount")
    return float(v) if v is not None else None


def _amt(f: ExtractedFact) -> str:
    return fmt_amount(_num(f) or 0, f.normalized.get("currency") or "CNY")


def _is_cny(f: ExtractedFact) -> bool:
    return (f.normalized.get("currency") or "CNY") == "CNY"


def detect_risks(case: Case, valid_facts: list[ExtractedFact], checklist: list[ChecklistItem], cfg: dict) -> list[RiskFinding]:
    rules, th = cfg["rules"], cfg["thresholds"]
    facts = _usable(case, valid_facts)
    docs = {d.doc_id: d for d in case.documents}
    rule_facts = [f for f in facts if f.fact_type != "model_inference"]
    out: list[RiskFinding] = []

    # ---- R-EXP：证照有效期已届满（只检查证照类文件；当天仍有效）
    for f in rule_facts:
        n = f.normalized
        d = docs.get(f.doc_id)
        if f.field == "date" and n.get("date_type") == "expiry" and n.get("date") and d is not None \
                and d.category in cfg.get("expiry_categories", []):
            try:
                exp = date.fromisoformat(n["date"])
            except ValueError:
                continue
            if exp < case.check_date:
                succ = valid_successor(case, f.doc_id)
                if succ:  # 已有同类、名称相近且仍在有效期内的新文件：降为低优先级，待人工确认是同一资质的续期版本
                    out.append(_mk(rules, "R-EXP", f"{f.doc_id}|{n['date']}",
                                   f"已提供新证书，待确认：{d.original_name} 已过期（{n['date']}），新文件 {succ['doc_name']} 有效期至 {succ['expiry']}",
                                   f"旧文件载明有效期届满日为 {n['date']}，早于核查日期 {case.check_date.isoformat()}；"
                                   f"案件里另有 {succ['doc_id']} {succ['doc_name']}，载明有效期至 {succ['expiry']}，按名称和类别判断为续期版本。",
                                   _sources(f), basis_type="validation_rule", severity="low",
                                   action="核对新证书与旧证书是否为同一资质（编号、范围、获证主体），确认后关闭此项"))
                    continue
                out.append(_mk(rules, "R-EXP", f"{f.doc_id}|{n['date']}", f"需核验：{d.original_name} 有效期已届满（{n['date']}）",
                               f"该文件载明有效期届满日为 {n['date']}，早于核查日期 {case.check_date.isoformat()}。", _sources(f),
                               basis_type="validation_rule"))

    # ---- R-INC-*：不同文件之间的不一致（必须来自至少两份文件）
    def groups(pred, keyfn):
        g: dict = {}
        for f in rule_facts:
            if pred(f):
                g.setdefault(keyfn(f), []).append(f)
        return g

    cap = groups(lambda f: f.field == "amount" and f.normalized.get("amount_type") == "registered_capital" and _num(f) is not None,
                 lambda f: f.normalized.get("currency") or "CNY")
    for cur, fs in sorted(cap.items()):
        by_val: dict[float, ExtractedFact] = {}
        for f in fs:
            by_val.setdefault(_num(f), f)
        if len(by_val) > 1 and len({f.doc_id for f in by_val.values()}) > 1:
            vals = sorted(by_val)
            lst = "、".join(f"{docs[f.doc_id].original_name if f.doc_id in docs else f.doc_id}：{_amt(f)}" for f in (by_val[v] for v in vals))
            out.append(_mk(rules, "R-INC-CAP", f"registered_capital|{cur}", f"需核验：注册资本在不同文件中不一致（{' vs '.join(_amt(by_val[v]) for v in vals)}）",
                           f"不同文件载明的注册资本不同：{lst}。", _sources(*(by_val[v] for v in vals))))

    reps = groups(lambda f: f.field == "legal_rep", lambda f: normalize_entity_name(str(f.normalized.get("entity") or "")))
    for ent, fs in sorted(reps.items()):
        by_person: dict[str, ExtractedFact] = {}
        for f in fs:
            person = "".join(f.value.split("：")[-1].split())
            by_person.setdefault(person, f)
        if len(by_person) > 1 and len({f.doc_id for f in by_person.values()}) > 1:
            names = sorted(by_person)
            lst = "、".join(f"{docs[by_person[p].doc_id].original_name if by_person[p].doc_id in docs else by_person[p].doc_id}：{p}" for p in names)
            out.append(_mk(rules, "R-INC-REP", f"legal_rep|{ent}", f"需核验：法定代表人在不同文件中不一致（{' / '.join(names)}）",
                           f"不同文件载明的法定代表人不同：{lst}。", _sources(*(by_person[p] for p in names))))

    rev = groups(lambda f: f.field == "amount" and f.normalized.get("amount_type") == "revenue" and f.normalized.get("period") and _num(f) is not None,
                 lambda f: (f.normalized["period"], f.normalized.get("currency") or "CNY"))
    for (period, cur), fs in sorted(rev.items()):
        lo, hi = min(fs, key=_num), max(fs, key=_num)
        if lo.doc_id != hi.doc_id and (_num(hi) - _num(lo)) / _num(hi) * 100 > th["revenue_tolerance_pct"]:
            out.append(_mk(rules, "R-INC-REV", f"revenue|{period}|{cur}", f"需核验：{period} 营业收入在不同文件中不一致（{_amt(lo)} vs {_amt(hi)}）",
                           f"同一期间（{period}）的营业收入在不同文件中相差 {(_num(hi) - _num(lo)) / _num(hi) * 100:.1f}%，超过容差 {th['revenue_tolerance_pct']}%。",
                           _sources(lo, hi)))

    # ---- R-LIT / R-PEN：诉讼与处罚金额
    for f in rule_facts:
        if f.field != "amount" or _num(f) is None:
            continue
        at = f.normalized.get("amount_type")
        ref = next((x.normalized.get("case_ref") for x in rule_facts if x.doc_id == f.doc_id and x.normalized.get("case_ref")), "")
        ref_s = f"（{ref}）" if ref else ""
        if at == "judgment_amount":
            high = _is_cny(f) and _num(f) >= th["litigation_high_cny"]
            out.append(_mk(rules, "R-LIT", f"{f.doc_id}|{_num(f)}", f"需核验：诉讼判决金额 {_amt(f)}{ref_s}",
                           f"诉讼文书载明判决金额 {_amt(f)}。" + (f"不低于阈值 {th['litigation_high_cny']:,} CNY，按高优先级提示。" if high else ""),
                           _sources(f), severity=rules["R-LIT"]["severity_high"] if high else None, basis_type="validation_rule"))
        elif at == "fine":
            high = _is_cny(f) and _num(f) >= th["penalty_high_cny"]
            out.append(_mk(rules, "R-PEN", f"{f.doc_id}|{_num(f)}", f"需核验：行政处罚罚款 {_amt(f)}{ref_s}",
                           f"行政处罚文书载明罚款 {_amt(f)}。" + (f"不低于阈值 {th['penalty_high_cny']:,} CNY，按高优先级提示。" if high else ""),
                           _sources(f), severity=rules["R-PEN"]["severity_high"] if high else None, basis_type="validation_rule"))

    # ---- R-AUD：审计意见（每份文件一条）
    seen: set[str] = set()
    for f in rule_facts:
        op = f.normalized.get("opinion")
        if f.field == "audit_status" and op and op != "unqualified" and f.doc_id not in seen:
            seen.add(f.doc_id)
            lab = OPINION_LABEL.get(op, op)
            out.append(_mk(rules, "R-AUD", f.doc_id, f"需核验：审计意见为“{lab}”（{docs[f.doc_id].original_name if f.doc_id in docs else f.doc_id}）",
                           f"审计报告的意见类型为“{lab}”，不是无保留意见。", _sources(f)))

    # ---- 风险线索类事实：质押 / 控制权变更 / 关联交易
    seen_coc: set[str] = set()
    seen_rpt: set[str] = set()
    for f in rule_facts:
        if f.field != "risk_clue":
            continue
        n = f.normalized
        if f.value.startswith("股权质押"):
            holder, pledgee = n.get("holder") or "", n.get("entity") or ""
            pct = f" {n['percent']:g}%" if n.get("percent") else ""
            who = holder or "目标公司股东"
            out.append(_mk(rules, "R-PLEDGE", f"{normalize_entity_name(holder)}|{normalize_entity_name(pledgee)}|{n.get('percent')}|{'' if holder else f.doc_id}",
                           f"需核验：{who} 所持{pct}股权已质押" + (f"给 {pledgee}" if pledgee else ""),
                           f.value, _sources(f)))
        elif f.value.startswith("控制权变更") and f.doc_id not in seen_coc:
            seen_coc.add(f.doc_id)
            out.append(_mk(rules, "R-COC", f.doc_id, f"需核验：{docs[f.doc_id].original_name if f.doc_id in docs else f.doc_id} 含控制权变更条款",
                           f.value, _sources(f)))
        elif f.value.startswith("关联交易占比") and n.get("percent") is not None and n["percent"] >= th["related_party_pct"] and f.doc_id not in seen_rpt:
            seen_rpt.add(f.doc_id)
            out.append(_mk(rules, "R-RPT", f.doc_id, f"需核验：关联交易占比 {n['percent']:g}%（不低于 {th['related_party_pct']:g}% 的提示线）",
                           f.value, _sources(f)))

    # ---- R-MISS：清单必需项缺失（人工确认“已提供/不适用”后不再提示）
    for it in checklist:
        if it.required and effective_status(it) == "missing":
            out.append(_mk(rules, "R-MISS", it.item_id, f"需核验：缺少 {it.name}",
                           f"清单项 {it.item_id}“{it.name}”尚未收到。{it.description}".strip(), [], basis_type="checklist_rule"))

    # ---- R-MODEL：模型线索（低优先级，必须带程序核对过的原文摘录）
    for f in facts:
        if f.fact_type == "model_inference" and f.field == "risk_clue":
            srcs = _sources(f)
            if not srcs:
                continue
            dim = f.normalized.get("dimension") or "general"
            out.append(_mk(rules, "R-MODEL", f"{f.doc_id}|{f.value}", f"需核验：{f.value}", "模型从原文摘出的线索：" + f.value, srcs,
                           basis_type="model_inference", origin="model", action=f.note or None, dimension=dim))

    uniq: dict[str, RiskFinding] = {}
    for r in out:  # 同一规则对同一对象只留一条
        uniq.setdefault(r.risk_id, r)
    return sorted(uniq.values(), key=lambda r: ({"high": 0, "medium": 1, "low": 2, "info": 3}[r.severity], r.rule_id, r.risk_id))


def carry_over_reviews(old: list[RiskFinding], new: list[RiskFinding]) -> list[RiskFinding]:
    """重新分析后沿用人工审核结论：同一风险且依据没变 → 保留；依据变了 → 标记“审核已失效”，提示重新审核。"""
    prev = {r.risk_id: r for r in old}
    out = []
    for r in new:
        o = prev.get(r.risk_id)
        if o is not None and o.review.status in ("confirmed", "dismissed", "invalidated"):
            base = o.review.reviewed_fingerprint or o.fingerprint
            if o.review.status != "invalidated" and base == r.fingerprint:
                r = r.model_copy(update={"review": o.review})
            else:
                r = r.model_copy(update={"review": ReviewState(status="invalidated", reviewer=o.review.reviewer, at=o.review.at,
                                                                  note=o.review.note, reviewed_fingerprint=base)})
        out.append(r)
    return out
