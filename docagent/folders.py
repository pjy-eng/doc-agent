"""公司资料库：新建案例时按公司名称找到已整理好的公司文件夹，读取其中全部文件。

前提是有人已经把客户资料整理进“资料库根目录/<公司名称>/”。根目录由环境变量 COMPANY_FILES_DIR 指定，
默认是项目里的 company_files/。Agent 只读取文件夹里的文件、保存只读副本，不修改、不移动原件。

- 文件夹匹配：名称规范化（去掉空格、括号注记、城市前缀、“有限公司”等后缀）后比较，返回按相似度排序的候选。
- 读取规则：递归读取支持的格式；跳过隐藏文件和以“_”开头的说明文件；按内容哈希去重，重新扫描时只读取新增文件。
- 联系人：文件夹里的“_联系人.txt”（键: 值）。没有时从已解析的文件正文里找邮箱。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .config import PROJECT_ROOT
from .models import Case
from .storage import CaseStore
from .textutil import sha256_bytes

SUPPORTED = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".eml"}
CONTACT_FILES = ("_联系人.txt", "_contact.txt", "联系人.txt", "contact.txt")
_NOTE_RE = re.compile(r"[（(][^）)]{0,12}[）)]")
_CITIES = ("上海市", "北京市", "上海", "北京", "杭州", "苏州", "深圳", "广州", "宁波", "南京", "天津", "重庆", "成都", "武汉", "无锡", "香港")
_SUFFIXES = ("股份有限公司", "有限责任公司", "有限公司", "集团", "公司", "co.,ltd.", "co.,ltd", "co.ltd", "ltd.", "ltd", "inc.", "inc", "주식회사")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def files_root() -> Path:
    return Path(os.getenv("COMPANY_FILES_DIR") or PROJECT_ROOT / "company_files")


def normalize_company(name: str) -> str:
    n = _NOTE_RE.sub("", name or "").lower()
    n = re.sub(r"[\s·・,，.。\-_/]", "", n)
    for c in _CITIES:
        if n.startswith(c):
            n = n[len(c):]
            break
    changed = True
    while changed:
        changed = False
        for suf in _SUFFIXES:
            key = re.sub(r"[\s,.]", "", suf)
            if n.endswith(key) and len(n) > len(key) + 1:
                n, changed = n[: -len(key)], True
    return n


def _score(query: str, folder: str) -> float:
    raw_q, raw_f = re.sub(r"\s", "", query).lower(), re.sub(r"\s", "", folder).lower()
    q, f = normalize_company(query), normalize_company(folder)
    if not q or not f:  # 只输入了城市名或后缀（如“上海”“有限公司”）：按原文包含关系给出候选
        return 0.6 if raw_q and raw_q in raw_f else 0.0
    if q == f:
        return 1.0
    if q in f or f in q:
        return 0.9 if min(len(q), len(f)) >= 2 else 0.5
    overlap = len(set(q) & set(f)) / max(1, len(set(q) | set(f)))
    return round(overlap * 0.8, 3)


def _is_case_file(p: Path, folder: Path) -> bool:
    rel = p.relative_to(folder).parts
    if any(part.startswith((".", "_")) for part in rel):
        return False
    # 不跟随符号链接：链接可能指向资料库以外的任意文件
    if p.is_symlink() or not p.resolve().is_relative_to(folder.resolve()):
        return False
    return p.is_file() and p.suffix.lower() in SUPPORTED and p.name not in CONTACT_FILES


def folder_files(folder: Path) -> list[Path]:
    return sorted((p for p in folder.rglob("*") if _is_case_file(p, folder)), key=lambda p: str(p.relative_to(folder)))


def resolve_folder(rel: str) -> Path:
    """资料库内的文件夹路径；不允许越出根目录。"""
    root = files_root().resolve()
    p = (root / rel).resolve()
    if root not in p.parents or not p.is_dir():
        raise ValueError("资料库里没有这个文件夹")
    return p


def read_contact_file(folder: Path) -> dict:
    for name in CONTACT_FILES:
        fp = folder / name
        if fp.is_file():
            out = {"source": f"文件夹说明 {name}"}
            for line in fp.read_text("utf-8", errors="ignore").splitlines():
                m = re.match(r"\s*([^:：]+)[:：]\s*(.+)", line)
                if not m:
                    continue
                k, v = m.group(1).strip().lower(), m.group(2).strip()
                if k in ("邮箱", "email", "e-mail", "邮件", "이메일"):
                    out["email"] = v
                elif k in ("联系人", "name", "contact", "담당자"):
                    out["name"] = v
                elif k in ("公司", "company", "회사"):
                    out["company"] = v
            if out.get("email"):
                return out
    return {}


def find_folders(query: str, limit: int = 5) -> list[dict]:
    root = files_root()
    if not query.strip() or not root.is_dir():
        return []
    out = []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
        score = _score(query, d.name)
        if score >= 0.4:
            files = folder_files(d)
            out.append({"folder": d.name, "score": score, "file_count": len(files),
                        "files": [str(p.relative_to(d)) for p in files][:40], "contact": read_contact_file(d)})
    out.sort(key=lambda x: (-x["score"], x["folder"]))
    return out[:limit]


def create_company_folder(name: str) -> Path:
    """在资料库里按公司名称新建文件夹（已存在则直接返回）。"""
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", name).strip().strip(".")
    if not clean or clean.startswith("_") or len(clean) > 80:
        raise ValueError("公司名称不能作为文件夹名")
    root = files_root()
    p = (root / clean).resolve()
    if root.resolve() != p.parent:
        raise ValueError("公司名称不能作为文件夹名")
    p.mkdir(parents=True, exist_ok=True)
    return p


def import_folder(store: CaseStore, case_id: str, rel: str) -> dict:
    """读取文件夹里尚未读取过的文件（按内容哈希判断）。首次读取为首批资料，之后的新文件记为补件批次。"""
    from .service import add_files
    folder = resolve_folder(rel)
    case = store.load_case(case_id)
    known = {d.sha256 for d in case.documents}
    batch = "initial" if not case.documents else f"supplement-{len({d.batch for d in case.documents if d.batch.startswith('supplement')}) + 1}"
    new, skipped = [], 0
    for p in folder_files(folder):
        data = p.read_bytes()
        if sha256_bytes(data) in known:  # 只跳过案例里已有的文件；同一批里的重复件照常读取，由 Agent 标为重复
            skipped += 1
            continue
        new.append((p.name, data))
    added, rejected = add_files(store, case_id, new, batch) if new else ([], [])
    with store.lock(case_id):
        case = store.load_case(case_id)
        case.source_folder = rel
        contact = read_contact_file(folder)
        if contact:
            case.contact = contact
        store.save_case(case)
    return {"added": [d.original_name for d in added], "skipped": skipped, "rejected": rejected, "batch": batch if added else ""}


def contact_from_documents(case: Case, store: CaseStore) -> dict:
    """文件夹没有联系人说明时，从已解析的正文里找邮箱；优先“联系人 / 邮箱 / E-mail”附近的地址。"""
    best = None
    for d in case.documents:
        try:
            blocks = store.load_blocks(case.case_id, d.doc_id)
        except Exception:
            continue
        for b in blocks:
            text = getattr(b, "text", "") or ""
            for m in EMAIL_RE.finditer(text):
                near = text[max(0, m.start() - 20): m.start()]
                rank = 0 if re.search(r"联系|邮箱|e-?mail|담당|연락", near, re.I) else 1
                cand = {"email": m.group(0), "name": "", "company": case.target_company,
                        "source": f"{d.doc_id} {d.original_name}", "rank": rank}
                if best is None or rank < best["rank"]:
                    best = cand
    if best:
        best.pop("rank", None)
        return best
    return {}


def resolve_contact(case: Case, store: CaseStore) -> dict:
    if case.contact.get("email"):
        return case.contact
    if case.source_folder:
        try:
            c = read_contact_file(resolve_folder(case.source_folder))
            if c:
                return c
        except ValueError:
            pass
    return contact_from_documents(case, store)
