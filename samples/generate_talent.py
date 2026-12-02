"""确定性生成虚构的人才库：30 位专家（履历/语言/负载/冲突记录）+ 20 个已脱敏的案例库卡片。

用法：  .venv/bin/python samples/generate_talent.py
全部是虚构数据：姓名由姓氏和名字随机组合，公司名和案例摘要均为虚构，如有雷同纯属巧合；不含任何真实客户信息。
这是“共享人才库”的种子数据，运行时复制到 <DATA_DIR>/talent/，与各案件目录分开管理。
"""
from __future__ import annotations

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent / "talent"
SURNAME_ZH = ["金", "朴", "李", "张", "王", "陈", "林", "郑", "崔", "赵", "吴", "徐", "尹", "韩", "沈"]
GIVEN_ZH = ["敏哲", "秀妍", "志远", "雅琳", "泰宇", "诗涵", "俊赫", "思彤", "承浩", "嘉怡", "炫宇", "晓薇", "在勋", "子墨", "宥真", "明哲", "海林", "多贤", "浩然", "诗雅",
            "东旭", "语彤", "知恩", "宇轩", "美琳", "建熙", "安然", "世振", "宝拉", "启明"]
OFFICES = ["首尔", "上海", "香港", "新加坡", "北京", "深圳"]
INDUSTRIES = ["智能制造", "汽车零部件", "半导体", "生物医药", "消费零售", "物流", "新能源", "金融科技", "化工", "软件"]
JURIS = ["中国", "中国香港", "韩国", "新加坡", "美国", "欧盟"]
CERTS = ["中国律师资格", "注册会计师（CPA）", "韩国公认会计士", "注册舞弊审查师（CFE）", "国际注册内部审计师（CIA）", "CIPP 隐私专业认证", "特许金融分析师（CFA）"]
FOCUS = {
    "equity": "股权结构与股权质押核查", "finance": "财务尽调与收入真实性核查", "operation": "重大合同与控制权变更条款审阅",
    "litigation": "诉讼与仲裁风险评估", "compliance": "行政处罚与许可合规核查",
}
CASE_TYPES = ["跨境并购尽调", "财务尽调", "诉讼风险评估", "合规调查", "股权结构核查", "资产收购尽调"]
DIM_ORDER = ["equity", "finance", "operation", "litigation", "compliance"]

# 手工设定的“锚点”专家：保证演示里能看到各种情形（合格候选人、语言不符、负载过高、利益冲突）
ANCHORS = {
    1: dict(title="Partner", office="首尔", languages=["ko", "zh", "en"], load=72, focus=["equity", "operation"], years=16, china=True),
    2: dict(title="Director", office="上海", languages=["ko", "zh", "en"], load=55, focus=["litigation", "compliance"], years=12, china=True),
    3: dict(title="Director", office="香港", languages=["ko", "zh"], load=18, focus=["finance"], years=11, china=True),  # 全库最空闲的合格候选人
    4: dict(title="Manager", office="首尔", languages=["ko", "zh"], load=41, focus=["equity", "litigation"], years=8, china=True),
    5: dict(title="Partner", office="首尔", languages=["ko", "zh", "en"], load=96, focus=["equity", "finance", "operation"], years=20, china=True),  # 负载过高
    6: dict(title="Director", office="上海", languages=["ko", "zh"], load=97, focus=["finance", "compliance"], years=13, china=True),  # 负载过高
    7: dict(title="Director", office="北京", languages=["zh", "en"], load=48, focus=["equity", "finance", "litigation"], years=14, china=True),  # 不会韩语
    8: dict(title="Manager", office="香港", languages=["ko", "zh", "en"], load=60, focus=["equity", "finance"], years=9, china=True,
            conflict=("Hangzhou Yuanqiao Investment Partnership (Limited Partnership)", "曾代理（委托人）", 2023)),  # 曾代理本案大股东（英文名）
    9: dict(title="Manager", office="上海", languages=["ko", "zh"], load=50, focus=["litigation", "operation"], years=7, china=True,
            conflict=("苏州立达精密机械有限公司", "曾代理（诉讼，委托人）", 2024)),  # 曾代理本案诉讼对方
}


def build_experts(rng: random.Random) -> list[dict]:
    names = [f"{s}{g}" for s, g in zip(rng.sample(SURNAME_ZH * 2, 30), rng.sample(GIVEN_ZH, 30))]
    experts = []
    for i in range(1, 31):
        a = ANCHORS.get(i)
        if a:
            title, office, langs, load, focus, years = a["title"], a["office"], a["languages"], a["load"], a["focus"], a["years"]
            china = a["china"]
            conflicts = [{"entity": a["conflict"][0], "role": a["conflict"][1], "year": a["conflict"][2]}] if a.get("conflict") else []
        else:
            title = rng.choice(["Manager", "Manager", "Analyst", "Analyst", "Director", "Partner"] if i % 5 else ["Analyst"])
            office = rng.choice(OFFICES)
            langs = rng.choice([["ko", "zh"], ["ko", "zh", "en"], ["zh", "en"], ["ko", "en"], ["zh"], ["en"]] if i > 14 else [["ko", "zh"], ["ko", "zh", "en"]])
            load = rng.randint(35, 90)
            focus = rng.sample(list(FOCUS), rng.randint(1, 3))
            years = {"Partner": rng.randint(15, 22), "Director": rng.randint(10, 15), "Manager": rng.randint(5, 9), "Analyst": rng.randint(1, 4)}[title]
            china = "zh" in langs and rng.random() < 0.7
            conflicts = [{"entity": rng.choice(["Orion Logistics Co., Ltd.", "Blue Harbor Capital Ltd.", "北辰精工股份有限公司", "Mirae Foods Corp."]),
                          "role": "曾代理（委托人）", "year": rng.randint(2019, 2025)}] if rng.random() < 0.25 else []
        inds = rng.sample(INDUSTRIES, 2)
        if a:
            inds = ["智能制造", rng.choice(["汽车零部件", "半导体", "新能源"])]
        juris = (["中国"] if china else []) + rng.sample([j for j in JURIS if j != "中国"], 1 if china else 2)
        certs = rng.sample(CERTS, 1 if title in ("Analyst", "Manager") else 2)
        lang_zh = {"ko": "韩语", "zh": "中文", "en": "英语"}
        profile = (f"{title}，常驻{office}，工作语言：{'、'.join(lang_zh[l] for l in langs)}。{years}年跨境交易与尽职调查经验，"
                   + ("多次主导韩国投资机构收购中国企业的中国并购尽调，" if a and china and {"ko", "zh"} <= set(langs) else ("参与过中国并购尽调项目，" if china else "主要处理中国以外辖区的项目，"))
                   + "擅长" + "、".join(FOCUS[f] for f in focus) + f"；行业经验：{'、'.join(inds)}。")
        experts.append({"employee_id": f"E{i:03d}", "name": names[i - 1], "title": title, "office": office, "languages": langs, "industries": inds,
                        "jurisdictions": juris, "certifications": certs, "load": load, "profile": profile, "project_ids": [], "conflicts": conflicts,
                        "_focus": focus})
    return experts


def build_cases(rng: random.Random, experts: list[dict]) -> list[dict]:
    china_experts = [e for e in experts if "中国" in e["jurisdictions"]]
    anchors = [e for e in experts if int(e["employee_id"][1:]) in (1, 2, 3, 4)]
    cases = []
    for n in range(1, 21):
        china = n % 4 != 0
        typ = CASE_TYPES[0] if n <= 8 else rng.choice(CASE_TYPES)
        ind = rng.choice(INDUSTRIES)
        dims = sorted(rng.sample(DIM_ORDER, rng.randint(2, 5)), key=DIM_ORDER.index)
        team = [rng.choice(anchors if n % 2 else china_experts)] + rng.sample(china_experts if china else experts, 2)
        ids = sorted({e["employee_id"] for e in team})
        what = "、".join(FOCUS[d] for d in dims[:3])
        summary = (f"某{'韩国' if china else '亚洲'}投资机构拟收购{'中国' if china else '区域内'}某{ind}企业，开展{typ}。重点工作：{what}。"
                   f"发现{rng.choice(['股权已质押给银行', '重大诉讼的判决金额较大', '审计报告为保留意见', '合同含控制权变更条款', '存在较高比例的关联交易', '关键证照已过期'])}，"
                   f"按核验清单跟进后形成了尽调摘要。（已脱敏，不含客户和对方名称）")
        cases.append({"case_id": f"LIB-{n:03d}", "year": rng.randint(2019, 2025), "type": typ, "industry": ind, "jurisdiction": "中国" if china else rng.choice(["新加坡", "中国香港", "韩国"]),
                      "dimensions": dims, "summary": summary, "team": ids})
    return cases


def generate(out_dir: Path = OUT) -> tuple[list[dict], list[dict]]:
    rng = random.Random(20261202)
    experts = build_experts(rng)
    cases = build_cases(rng, experts)
    for e in experts:
        e["project_ids"] = [c["case_id"] for c in cases if e["employee_id"] in c["team"]]
        e.pop("_focus", None)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "experts.json").write_text(json.dumps(experts, ensure_ascii=False, indent=1), "utf-8")
    (out_dir / "case_library.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), "utf-8")
    return experts, cases


if __name__ == "__main__":
    ex, cs = generate()
    print(f"专家 {len(ex)} 位、案例 {len(cs)} 个 -> {OUT}")
    print("负载≥95：", [e["employee_id"] for e in ex if e["load"] >= 95], "；ko+zh 且中国并购尽调：",
          [e["employee_id"] for e in ex if {"ko", "zh"} <= set(e["languages"]) and "中国并购尽调" in e["profile"]])
