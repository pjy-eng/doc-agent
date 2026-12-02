"""界面与脚本共用的服务函数：创建案件、上传文件、运行 Agent。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
import shutil
import time
from typing import Callable, Optional

from .agent import Agent
from .config import Settings
from .llm import BaseLLM
from .models import AgentRun, AgentStep, Case, Document
from .storage import CaseStore, safe_filename
from .textutil import sha256_bytes


def create_case(store: CaseStore, title: str, scenario: str = "cn_target_acquisition", client_language: str = "ko",
                check_date: date = date(2026, 12, 1), client_alias: str = "", case_id: str | None = None,
                client_type: str = "investment_fund", target_industry: str = "general",
                target_jurisdiction: str = "China", engagement_scope: str = "acquisition_dd",
                as_is_hours: float | None = None, as_is_notes: str = "", target_language: str = "zh") -> Case:
    case = Case(case_id=case_id or store.new_case_id(), title=title, scenario=scenario,
                client_language=client_language, check_date=check_date, client_alias=client_alias,
                client_type=client_type, target_industry=target_industry,
                target_jurisdiction=target_jurisdiction, engagement_scope=engagement_scope,
                as_is_hours=as_is_hours, as_is_notes=as_is_notes, target_language=target_language)
    return store.create_case(case)


def add_files(store: CaseStore, case_id: str, files: list[tuple[str, bytes]], batch: str = "initial",
              max_mb: int = 30) -> tuple[list[Document], list[str]]:
    """保存上传文件的只读副本并登记元数据；不修改、不移动用户原件。返回 (新文件, 拒绝原因)。"""
    added, rejected = [], []
    with store.lock(case_id):
        case = store.load_case(case_id)
        for name, data in files:
            if len(data) > max_mb * 1024 * 1024:
                rejected.append(f"{name}：超过 {max_mb}MB 上限")
                continue
            if not data:
                rejected.append(f"{name}：空文件")
                continue
            doc_id = f"D{len(case.documents) + 1:03d}"
            stored = store.store_original(case_id, doc_id, name, data)
            d = Document(doc_id=doc_id, original_name=safe_filename(name), stored_name=stored,
                         ext=Path(name).suffix.lower(), size_bytes=len(data), sha256=sha256_bytes(data), batch=batch)
            case.documents.append(d)
            added.append(d)
        store.save_case(case)
    return added, rejected


def add_paths(store: CaseStore, case_id: str, paths: list[Path], batch: str = "initial") -> list[Document]:
    added, _ = add_files(store, case_id, [(p.name, p.read_bytes()) for p in sorted(paths)], batch)
    return added


def run_agent(store: CaseStore, case_id: str, settings: Settings, trigger: str = "initial", llm: Optional[BaseLLM] = None,
              on_step: Optional[Callable[[AgentStep], None]] = None) -> AgentRun:
    return Agent(store, case_id, settings, llm=llm, on_step=on_step).run(trigger)


def load_precomputed(store: CaseStore, src_dir: Path) -> str:
    """Load the checked-in CKDEMO01 bundle; retain a timestamped backup if replacing it."""
    src_dir = Path(src_dir)
    source_case = src_dir / "CKDEMO01"
    if not (source_case / "case.json").is_file():
        raise FileNotFoundError(f"预计算演示案卷不存在：{source_case}")
    target = store.case_dir("CKDEMO01")
    if target.exists():
        backup = store.root / "backups" / f"CKDEMO01-{int(time.time())}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(target, backup)
        shutil.rmtree(target)
    shutil.copytree(source_case, target)
    talent_src = src_dir / "talent"
    if talent_src.is_dir():
        talent_dst = store.root / "talent"
        talent_dst.mkdir(parents=True, exist_ok=True)
        for p in talent_src.iterdir():
            if p.is_file():
                shutil.copy2(p, talent_dst / p.name)
    return "CKDEMO01"
