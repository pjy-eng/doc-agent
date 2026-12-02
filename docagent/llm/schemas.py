"""模型结构化输出的 Schema（Pydantic），程序会在收到输出后再次校验。"""
from __future__ import annotations

import copy
from typing import Literal, Optional

from pydantic import BaseModel

from ..templates import AMOUNT_TYPES, DATE_TYPES, FIELD_LABELS

FieldKey = Literal[tuple(FIELD_LABELS.keys())]  # type: ignore[valid-type]
DateType = Literal[tuple(DATE_TYPES.keys())]  # type: ignore[valid-type]
AmountType = Literal[tuple(AMOUNT_TYPES.keys())]  # type: ignore[valid-type]


class ClassificationOut(BaseModel):
    category: Literal["contract", "entity_cert", "financial", "correspondence", "litigation", "compliance", "client_request", "other"]
    confidence: float
    template: Literal["contract", "entity_cert", "financial", "correspondence", "litigation", "compliance", "client_request", "generic"]
    reason: str
    language: Literal["zh", "en", "ko", "mixed", "unknown"]


class TranslationItem(BaseModel):
    id: str
    translation: str


class TranslationOut(BaseModel):
    items: list[TranslationItem]


class SourceOut(BaseModel):
    block_id: str
    page: Optional[int] = None
    quote: str


class FactOut(BaseModel):
    field: FieldKey
    value: str
    role: Optional[str] = None
    date: Optional[str] = None
    date_type: Optional[DateType] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    amount_type: Optional[AmountType] = None
    period: Optional[str] = None
    holder: Optional[str] = None
    target: Optional[str] = None
    percent: Optional[float] = None
    entity: Optional[str] = None
    reg_no: Optional[str] = None
    dimension: Optional[Literal["equity", "finance", "operation", "litigation", "compliance"]] = None
    opinion: Optional[Literal["unqualified", "qualified", "adverse", "disclaimer"]] = None
    case_ref: Optional[str] = None
    sources: list[SourceOut]


class ExtractionOut(BaseModel):
    facts: list[FactOut]
    open_questions: list[str]


class RepairItem(BaseModel):
    fact_ref: str
    status: Literal["fixed", "not_found"]
    block_id: Optional[str] = None
    quote: Optional[str] = None


class RepairOut(BaseModel):
    items: list[RepairItem]


class RiskClueItem(BaseModel):
    dimension: Literal["equity", "finance", "operation", "litigation", "compliance"]
    title: str
    block_id: str
    quote: str
    follow_up: str


class RiskClueOut(BaseModel):
    clues: list[RiskClueItem]


class ExpertReason(BaseModel):
    text: str
    record_id: str


class ExpertReasonItem(BaseModel):
    employee_id: str
    reasons: list[ExpertReason]


class ExpertReasonsOut(BaseModel):
    items: list[ExpertReasonItem]


class OcrOut(BaseModel):
    lines: list[str]


_UNSUPPORTED = ("title", "default", "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
                "exclusiveMaximum", "multipleOf", "minItems", "maxItems", "pattern", "description")


def strict_schema(model: type[BaseModel]) -> dict:
    """转换为结构化输出支持的 JSON Schema：所有对象 additionalProperties=false、全部字段 required，
    去掉不支持的约束（这些约束由程序侧 Pydantic 校验保证）。"""
    schema = copy.deepcopy(model.model_json_schema())

    def fix(node, is_props: bool = False):
        if isinstance(node, dict):
            if not is_props:  # properties 映射里的键是字段名（如 title），不是 Schema 关键字，不能删
                for k in _UNSUPPORTED:
                    node.pop(k, None)
                if node.get("type") == "object" and "properties" in node:
                    node["additionalProperties"] = False
                    node["required"] = list(node["properties"].keys())
            for k, v in node.items():
                fix(v, is_props=(k == "properties" and not is_props))
        elif isinstance(node, list):
            for v in node:
                fix(v)

    fix(schema)
    return schema


def inline_schema(model: type[BaseModel]) -> dict:
    """strict_schema 的展开版：把 $defs/$ref 内联，供不一定支持 $ref 的本地推理服务（Ollama）使用。"""
    schema = strict_schema(model)
    defs = schema.pop("$defs", {})

    def walk(n):
        if isinstance(n, dict):
            if "$ref" in n:
                return walk(copy.deepcopy(defs[n["$ref"].split("/")[-1]]))
            return {k: walk(v) for k, v in n.items()}
        if isinstance(n, list):
            return [walk(x) for x in n]
        return n

    return walk(schema)
