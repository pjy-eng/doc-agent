"""预计算 CKDEMO01 演示案卷。所有内容均为虚构；输出到 samples/precomputed。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docagent import service  # noqa: E402
from docagent.caseview import build_case_view, entity_aliases  # noqa: E402
from docagent.config import get_settings  # noqa: E402
from docagent.llm import get_llm  # noqa: E402
from docagent.llm.ollama import ollama_status  # noqa: E402
from docagent.rag import MatchCriteria, TalentStore, get_embedder, match_experts  # noqa: E402
from docagent.templates import load_glossary  # noqa: E402
from docagent.workflow import LEAD_CHECKS, PARTNER_CHECKS, record_approval, register_project  # noqa: E402
from docagent.storage import CaseStore  # noqa: E402

SAMPLES = ROOT / "samples" / "case_hengyuan"
DEFAULT_OUT = ROOT / "samples" / "precomputed"


def timed(label: str, fn):
    start = time.monotonic()
    value = fn()
    print(f"{label}: {time.monotonic() - start:.1f}s")
    return value


def generate(mode: str, output: Path = DEFAULT_OUT, data_dir: Path | None = None) -> Path:
    settings = get_settings(mode=mode, data_dir=data_dir or Path(tempfile.mkdtemp(prefix="ckdemo-data-")))
    if mode == "ollama":
        status = ollama_status(settings)
        if not status["reachable"]:
            raise RuntimeError(f"无法连接本机 Ollama：{status['error']}")
        if not status["chat_model_ok"] or not status["embed_model_ok"]:
            raise RuntimeError(f"缺少模型：chat={settings.ollama_model} ({status['chat_model_ok']}), embed={settings.ollama_embed_model} ({status['embed_model_ok']})")
    store = CaseStore(settings)
    case = service.create_case(store, "恒远科技收购尽调 · 预计算演示案卷（虚构）", client_alias="한빛인베스트먼트（虚构）", case_id="CKDEMO01")
    expected = __import__("json").loads((SAMPLES / "expected.json").read_text("utf-8"))
    timed("准备第一批资料", lambda: service.add_paths(store, case.case_id, [SAMPLES / "initial" / n for n in expected["initial"]]))
    run1 = timed("第一批 Agent 分析", lambda: service.run_agent(store, case.case_id, settings, trigger="precompute-initial"))
    if run1.status != "awaiting_review":
        raise RuntimeError(f"第一批 Agent 未完成：{run1.status} · {run1.error}")

    talent = TalentStore.for_settings(settings)
    talent.ensure_seeded(ROOT / "samples" / "talent")
    llm = get_llm(settings) if mode != "demo" else None

    def do_match():
        current = store.load_case(case.case_id)
        view = build_case_view(current, store)
        embedder = get_embedder(settings)
        if mode == "ollama" and embedder.note:
            raise RuntimeError(f"专家匹配没有使用本机语义向量：{embedder.note}")
        result = match_experts(current, view, talent, embedder, MatchCriteria(), llm,
                               entity_aliases(load_glossary(store.case_dir(case.case_id))))
        current.talent_match = result
        store.save_case(current)
        return result

    timed("第一批专家匹配", do_match)
    timed("添加补件", lambda: service.add_paths(store, case.case_id, [SAMPLES / "supplement" / n for n in expected["supplement"]], "supplement-1"))
    run2 = timed("补件后 Agent 分析", lambda: service.run_agent(store, case.case_id, settings, trigger="precompute-supplement"))
    if run2.status != "awaiting_review":
        raise RuntimeError(f"补件后 Agent 未完成：{run2.status} · {run2.error}")
    result = timed("补件后专家匹配", do_match)
    selected = [r.employee_id for r in result.recommendations[:3]]
    with store.lock(case.case_id):
        current = store.load_case(case.case_id)
        current.talent_match.review.note = ",".join(selected)
        store.save_case(current)
    record_approval(store, case.case_id, "lead", "可行", {x: True for x in LEAD_CHECKS}, "演示预填：请现场复核", "项目负责人（演示预填）")
    record_approval(store, case.case_id, "partner", "接案", {x: True for x in PARTNER_CHECKS}, "演示预填：请现场复核", "合伙人（演示预填）", "虚构演示项目")
    register_project(store, case.case_id, selected, "项目负责人（演示预填）")
    print("审批与立项：已预填（演示用预填，非真实人员决定）")

    out = Path(output)
    staging = out.with_name(out.name + ".next")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    shutil.copytree(store.case_dir(case.case_id), staging / "CKDEMO01")
    talent_dir = Path(settings.data_dir) / "talent"
    shutil.copytree(talent_dir, staging / "talent", dirs_exist_ok=True)
    (staging / "manifest.json").write_text(json.dumps({
        "case_id": "CKDEMO01",
        "mode": mode,
        "provider": "本机 Qwen（Ollama）" if mode == "ollama" else "演示规则（非模型）",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }, ensure_ascii=False, indent=2) + "\n", "utf-8")
    if out.exists():
        backup = out.with_name(out.name + ".previous-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
        out.rename(backup)
        staging.rename(out)
    else:
        staging.rename(out)
    loaded = CaseStore(settings).load_case("CKDEMO01")
    print(f"完成：{out} · 文件 {len(loaded.documents)} · 事实 {len(loaded.facts)} · 风险 {len(loaded.risks)} · 运行 {len(loaded.rounds)} 轮 · 推荐 {len(loaded.talent_match.recommendations) if loaded.talent_match else 0} 人")
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["ollama", "demo"], default="demo")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--data-dir", type=Path, default=None)
    args = parser.parse_args()
    try:
        generate(args.mode, args.output, args.data_dir)
        return 0
    except Exception as exc:
        print(f"预计算失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
