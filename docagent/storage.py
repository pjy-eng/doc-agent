"""按案件隔离的本地持久化。

data/
  cases/<case_id>/
    case.json            案件状态（Case 模型）
    originals/           上传文件的只读副本（不覆盖、不移动用户原件）
    parsed/<doc_id>.json 解析得到的文本块
    translations/        翻译缓存（刷新界面不会重复调用模型）
    pages/               PDF 页面渲染图（引用预览）
    organized/           按类别整理后的副本（单独输出目录）
    runs/<run_id>.json   Agent 执行记录
    reports/             导出的报告
  talent/                共享的演示人才库（与案件数据分开管理）
  logs/agent.log         仅记录元数据，不记录完整原文

注意：这是单机原型，目录隔离 ≠ 生产级权限隔离（未实现认证授权）。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Optional

from .config import Settings, get_settings
from .models import AgentRun, Case, TextBlock

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
CASE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")


def _lock_for(case_id: str) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(case_id, threading.RLock())


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def safe_filename(name: str, max_len: int = 120) -> str:
    name = os.path.basename(name).replace("\x00", "")
    name = re.sub(r"[\\/:*?\"<>|\r\n\t]", "_", name).strip(" .")
    return (name or "file")[:max_len]


class CaseStore:
    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.root = Path(self.settings.data_dir)
        self.cases_dir = self.root / "cases"
        self.cases_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ 路径
    def case_dir(self, case_id: str) -> Path:
        if not CASE_ID_RE.match(case_id):
            raise ValueError(f"非法案件编号: {case_id!r}")
        p = (self.cases_dir / case_id).resolve()
        if self.cases_dir.resolve() not in p.parents:
            raise ValueError("案件路径越界")
        return p

    def sub(self, case_id: str, *parts: str) -> Path:
        p = self.case_dir(case_id).joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    # ------------------------------------------------------------ 案件
    def new_case_id(self) -> str:
        return "C" + uuid.uuid4().hex[:8].upper()

    def create_case(self, case: Case) -> Case:
        d = self.case_dir(case.case_id)
        for s in ("originals", "parsed", "translations", "pages", "organized", "runs", "reports"):
            (d / s).mkdir(parents=True, exist_ok=True)
        self.save_case(case)
        return case

    def list_cases(self) -> list[Case]:
        out = []
        for p in sorted(self.cases_dir.glob("*/case.json")):
            try:
                out.append(Case.model_validate_json(p.read_text("utf-8")))
            except Exception:
                continue
        out.sort(key=lambda c: c.created_at, reverse=True)
        return out

    def exists(self, case_id: str) -> bool:
        try:
            return (self.case_dir(case_id) / "case.json").exists()
        except ValueError:
            return False

    def load_case(self, case_id: str) -> Case:
        with _lock_for(case_id):
            return Case.model_validate_json((self.case_dir(case_id) / "case.json").read_text("utf-8"))

    def save_case(self, case: Case) -> None:
        with _lock_for(case.case_id):
            case.version += 1
            atomic_write_text(self.case_dir(case.case_id) / "case.json", case.model_dump_json(indent=1))

    def lock(self, case_id: str) -> threading.RLock:
        return _lock_for(case_id)

    # ------------------------------------------------------------ 原始文件
    def store_original(self, case_id: str, doc_id: str, original_name: str, data: bytes) -> str:
        stored = f"{doc_id}__{safe_filename(original_name)}"
        p = self.case_dir(case_id) / "originals" / stored
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            raise FileExistsError(f"拒绝覆盖已有原件副本: {stored}")
        with open(p, "xb") as f:  # x 模式：绝不覆盖
            f.write(data)
        os.chmod(p, 0o444)  # 只读副本
        return stored

    def original_path(self, case_id: str, stored_name: str) -> Path:
        return self.case_dir(case_id) / "originals" / stored_name

    # ------------------------------------------------------------ 解析结果
    def save_blocks(self, case_id: str, doc_id: str, blocks: list[TextBlock]) -> None:
        atomic_write_text(self.sub(case_id, "parsed", f"{doc_id}.json"),
                          json.dumps([b.model_dump() for b in blocks], ensure_ascii=False, indent=0))

    def load_blocks(self, case_id: str, doc_id: str) -> list[TextBlock]:
        p = self.case_dir(case_id) / "parsed" / f"{doc_id}.json"
        if not p.exists():
            return []
        return [TextBlock.model_validate(x) for x in json.loads(p.read_text("utf-8"))]

    # ------------------------------------------------------------ 翻译缓存
    def translation_path(self, case_id: str, doc_id: str, lang: str) -> Path:
        return self.sub(case_id, "translations", f"{doc_id}.{lang}.json")

    def load_translation(self, case_id: str, doc_id: str, lang: str) -> dict:
        p = self.translation_path(case_id, doc_id, lang)
        return json.loads(p.read_text("utf-8")) if p.exists() else {}

    def save_translation(self, case_id: str, doc_id: str, lang: str, data: dict) -> None:
        atomic_write_text(self.translation_path(case_id, doc_id, lang), json.dumps(data, ensure_ascii=False, indent=1))

    # ------------------------------------------------------------ 运行记录
    def save_run(self, run: AgentRun) -> None:
        atomic_write_text(self.sub(run.case_id, "runs", f"{run.run_id}.json"), run.model_dump_json(indent=1))

    def load_run(self, case_id: str, run_id: str) -> Optional[AgentRun]:
        p = self.case_dir(case_id) / "runs" / f"{run_id}.json"
        if not p.exists():
            return None
        return AgentRun.model_validate_json(p.read_text("utf-8"))

    def list_runs(self, case_id: str) -> list[AgentRun]:
        runs = []
        for p in (self.case_dir(case_id) / "runs").glob("*.json"):
            try:
                runs.append(AgentRun.model_validate_json(p.read_text("utf-8")))
            except Exception:
                continue
        runs.sort(key=lambda r: r.started_at)
        return runs

    # ------------------------------------------------------------ 每轮视图快照（补件前后对比用）
    def save_snapshot(self, case_id: str, run_id: str, view: dict) -> Path:
        return self.write_json(case_id, f"snapshots/{run_id}.json", view)

    def load_snapshot(self, case_id: str, run_id: str) -> Optional[dict]:
        return self.read_json(case_id, f"snapshots/{run_id}.json")

    # ------------------------------------------------------------ 其他
    def json_path(self, case_id: str, name: str) -> Path:
        return self.sub(case_id, name)

    def write_json(self, case_id: str, name: str, data) -> Path:
        p = self.sub(case_id, name)
        atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=1, default=str))
        return p

    def read_json(self, case_id: str, name: str, default=None):
        p = self.case_dir(case_id) / name
        return json.loads(p.read_text("utf-8")) if p.exists() else default
