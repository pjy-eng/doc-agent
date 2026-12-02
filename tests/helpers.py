"""测试用构造函数（只在测试中使用）。"""
from __future__ import annotations

from datetime import date

from docagent.models import Case, Document, ExtractedFact, SourceReference
from docagent.templates import FIELD_LABELS


def make_case(case_id: str = "CTEST01", **kw) -> Case:
    kw.setdefault("title", "测试案件")
    kw.setdefault("check_date", date(2026, 12, 1))
    return Case(case_id=case_id, **kw)


def make_doc(doc_id: str, name: str, category: str = "other", **kw) -> Document:
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kw.setdefault("parse_status", "parsed")
    kw.setdefault("category_source", "demo_rules")
    return Document(doc_id=doc_id, original_name=name, stored_name=name, ext=ext, size_bytes=1,
                    sha256=doc_id, category=category, **kw)


_n = [0]


def make_fact(doc_id: str, field: str, value: str, quote: str = "", status: str = "verified",
              doc_name: str = "", block_id: str = "b0001", page: int | None = None, **normalized) -> ExtractedFact:
    _n[0] += 1
    src = SourceReference(doc_id=doc_id, doc_name=doc_name or doc_id, block_id=block_id, page=page,
                          location_label=f"第 {page} 页" if page else "第 1 段", quote=quote or value, status=status)
    return ExtractedFact(fact_id=f"{doc_id}-{field}-{_n[0]:04d}", doc_id=doc_id, field=field,
                         field_label=FIELD_LABELS.get(field, field), value=value, normalized=normalized,
                         sources=[src], evidence_status=status)
