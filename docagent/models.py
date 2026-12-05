"""统一数据结构。

界面、图表、报告都读取这里定义的同一份经过校验的数据（见 caseview.build_case_view），
避免不同页面各自生成互相矛盾的结论。
"""
from __future__ import annotations

import re
from datetime import datetime, date
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# ---------------------------------------------------------------- 枚举
Category = Literal["contract", "entity_cert", "financial", "correspondence", "litigation", "compliance", "client_request", "other", "pending_manual"]
CATEGORY_LABELS: dict[str, str] = {
    "contract": "合同",
    "entity_cert": "主体证明",
    "financial": "财务资料",
    "correspondence": "函件·说明",
    "litigation": "诉讼文书",
    "compliance": "行政·合规文件",
    "client_request": "客户调查需求",
    "other": "其他",
    "pending_manual": "待人工确认",
}
Lang = Literal["zh", "en", "ko", "mixed", "unknown"]
LANG_LABELS = {"zh": "中文", "en": "英文", "ko": "韩文", "mixed": "中英混合", "unknown": "未识别"}

ParseStatus = Literal["pending", "ocr_pending", "parsed", "partial", "failed", "needs_manual", "duplicate", "unsupported"]
EvidenceStatus = Literal["verified", "corrected", "insufficient"]
FactType = Literal["document_fact", "rule_result", "model_inference"]
FACT_TYPE_LABELS = {"document_fact": "文档事实", "rule_result": "规则检查结果", "model_inference": "模型推测"}
Severity = Literal["high", "medium", "low", "info"]
SEVERITY_LABELS = {"high": "高", "medium": "中", "low": "低", "info": "提示"}
ReviewStatus = Literal["pending", "confirmed", "dismissed", "invalidated"]
REVIEW_LABELS = {"pending": "待审核", "confirmed": "已确认", "dismissed": "已驳回", "invalidated": "审核已失效"}
ChecklistStatus = Literal["provided", "missing", "pending_confirmation", "not_applicable", "optional_missing", "expired"]
CHECKLIST_LABELS = {
    "provided": "已提供",
    "missing": "缺失",
    "pending_confirmation": "待确认",
    "not_applicable": "不适用",
    "optional_missing": "可选·未提供",
    "expired": "已过期",
}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 文本块（解析结果）
class TextBlock(BaseModel):
    """文档中的最小可引用单元：PDF/图片的一个文本块、DOCX 的一个段落或表格单元格。"""

    block_id: str
    order: int
    text: str
    kind: Literal["paragraph", "table_cell", "ocr_block"] = "paragraph"
    page: Optional[int] = None  # PDF 实际页码（1 起）；图片固定为 1；DOCX/TXT 为空，绝不编造
    paragraph_index: Optional[int] = None  # DOCX/TXT 段落序号（1 起，仅计非空段落）
    table_pos: Optional[str] = None  # DOCX 表格位置，如 "表1 第2行 第3列"
    source: Literal["text_layer", "ocr", "docx", "txt"] = "text_layer"
    ocr_confidence: Optional[float] = None
    lang: Lang = "unknown"

    def location_label(self) -> str:
        if self.table_pos:
            return self.table_pos
        if self.source == "ocr" and self.page is not None:
            return f"第 {self.page} 页（OCR 文本块 {self.block_id}）"
        if self.page is not None:
            return f"第 {self.page} 页"
        if self.paragraph_index is not None:
            return f"第 {self.paragraph_index} 段"
        return self.block_id


# ---------------------------------------------------------------- 来源引用
class SourceReference(BaseModel):
    doc_id: str
    doc_name: str = ""
    block_id: Optional[str] = None
    page: Optional[int] = None  # 仅 PDF/图片
    paragraph_index: Optional[int] = None  # 仅 DOCX/TXT
    table_pos: Optional[str] = None
    location_label: str = ""
    quote: str = ""
    parse_method: str = ""  # pdf_text_layer / ocr_tesseract / docx / txt
    from_ocr: bool = False
    status: EvidenceStatus = "insufficient"
    verify_note: str = ""
    claimed_location: str = ""  # 模型/抽取器最初声称的位置（用于展示更正过程）


# ---------------------------------------------------------------- 文档
class TranslationInfo(BaseModel):
    target_lang: str = ""
    status: Literal["pending", "skipped_same_language", "done", "partial", "failed", "not_available_demo", "not_needed"] = "pending"
    translated_blocks: int = 0
    total_blocks: int = 0
    chunks: int = 0
    flags: int = 0
    note: str = ""


class Document(BaseModel):
    doc_id: str
    original_name: str
    stored_name: str  # originals/ 下的副本文件名
    ext: str
    size_bytes: int
    sha256: str
    batch: str = "initial"
    uploaded_at: str = Field(default_factory=now_iso)

    language: Lang = "unknown"
    page_count: Optional[int] = None
    paragraph_count: Optional[int] = None
    char_count: int = 0
    text_sha256: Optional[str] = None
    parse_status: ParseStatus = "pending"
    parse_method: str = ""
    parse_notes: list[str] = Field(default_factory=list)
    ocr_pages: list[int] = Field(default_factory=list)
    ocr_vl_pages: list[int] = Field(default_factory=list)  # 用 Qwen-VL 识图（而非 tesseract）的页
    ocr_pending: list[int] = Field(default_factory=list)
    duplicate_of: Optional[str] = None

    category: Category = "pending_manual"
    category_confidence: float = 0.0
    category_source: Literal["", "llm", "demo_rules", "human", "failed"] = ""
    category_reason: str = ""
    template: str = ""
    suggested_name: str = ""

    translation: TranslationInfo = Field(default_factory=TranslationInfo)
    extraction_status: Literal["pending", "done", "failed", "skipped", "stale", "needs_manual"] = "pending"
    extraction_note: str = ""
    analysis_mode: Literal["", "demo", "ollama", "claude"] = ""
    risk_clues_done: bool = False  # 模型风险线索已检查过（重新抽取该文件后会重置）
    security_flags: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)  # 模型推测，需要核查的问题

    @field_validator("analysis_mode", mode="before")
    @classmethod
    def _old_mode_name(cls, v):  # 旧版本保存的案件里用的是 "real"
        return "claude" if v == "real" else v

    def is_active(self) -> bool:
        return self.duplicate_of is None and self.parse_status in ("parsed", "partial")


# ---------------------------------------------------------------- 提取事实
class ExtractedFact(BaseModel):
    fact_id: str
    doc_id: str
    field: str
    field_label: str
    value: str
    normalized: dict = Field(default_factory=dict)
    fact_type: FactType = "document_fact"
    sources: list[SourceReference] = Field(default_factory=list)
    evidence_status: EvidenceStatus = "insufficient"
    origin: Literal["llm", "demo_rules", "human"] = "demo_rules"
    edited_by_human: bool = False
    note: str = ""
    translations: dict[str, str] = Field(default_factory=dict)  # 目标语言 → value 的译文（客户版报告用；没有译文就不出现该语言）


# ---------------------------------------------------------------- 审核
class ReviewState(BaseModel):
    status: ReviewStatus = "pending"
    reviewer: str = ""
    at: str = ""
    note: str = ""
    reviewed_fingerprint: str = ""


class ReviewRecord(BaseModel):
    record_id: str
    at: str = Field(default_factory=now_iso)
    actor: str = "演示用户"
    target_type: str
    target_id: str
    action: str
    before: str = ""
    after: str = ""
    note: str = ""


# ---------------------------------------------------------------- 风险与清单
RiskDimension = Literal["equity", "finance", "operation", "litigation", "compliance", "general"]


class RiskFinding(BaseModel):
    risk_id: str  # 规则 ID + 关键对象的哈希，重新分析后同一问题 ID 不变
    rule_id: str
    category: str  # missing / expired / inconsistency / litigation / penalty / pledge / audit / change_of_control / related_party / model_clue ...
    dimension: RiskDimension = "general"
    origin: Literal["rule", "model"] = "rule"  # rule=程序按规则从已核实事实得出；model=模型提出的线索（只算低优先级线索）
    title: str
    description: str
    basis: str
    basis_type: Literal["checklist_rule", "consistency_rule", "validation_rule", "model_inference"] = "consistency_rule"
    severity: Severity = "medium"
    sources: list[SourceReference] = Field(default_factory=list)
    recommended_action: str = ""
    fingerprint: str = ""
    review: ReviewState = Field(default_factory=ReviewState)
    translations: dict[str, dict] = Field(default_factory=dict)  # 目标语言 → {"title": …, "description": …}（客户版报告用）


class ChecklistItem(BaseModel):
    item_id: str
    name: str
    description: str = ""
    name_ko: str = ""  # 补件请求函的韩文版用；没有时退回中文名
    description_ko: str = ""
    required: bool = True
    applicability: Literal["applicable", "manual"] = "applicable"
    accepted_categories: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    keywords_all: list[str] = Field(default_factory=list)  # 文件名/标题里必须同时出现的词（如 FY2024 与 FY2025 的区分）
    status: ChecklistStatus = "missing"
    matched_docs: list[str] = Field(default_factory=list)
    note: str = ""
    human_status: Optional[ChecklistStatus] = None
    human_note: str = ""


# ---------------------------------------------------------------- Agent 运行记录
class AgentStep(BaseModel):
    step_no: int
    phase: str
    action: str
    tool: str
    target: str = ""
    decision: str = ""  # 可公开的决策说明（不是模型思维链）
    status: Literal["ok", "partial", "skipped", "retry", "fallback", "failed", "needs_manual", "info"] = "ok"
    error: str = ""
    started_at: str = Field(default_factory=now_iso)
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    mode: str = ""


class AgentRun(BaseModel):
    run_id: str
    case_id: str
    trigger: str = "initial"
    mode: Literal["demo", "ollama", "claude"] = "demo"
    model: str = ""
    status: Literal["running", "completed", "awaiting_review", "stopped_max_steps", "failed", "interrupted"] = "running"
    current_phase: str = ""
    started_at: str = Field(default_factory=now_iso)
    finished_at: str = ""
    heartbeat: str = Field(default_factory=now_iso)
    steps: list[AgentStep] = Field(default_factory=list)
    limits: dict = Field(default_factory=dict)
    usage: dict = Field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0})
    changes: list[str] = Field(default_factory=list)  # 补件/修改后的影响说明
    error: str = ""

    @field_validator("mode", mode="before")
    @classmethod
    def _old_mode_name(cls, v):
        return "claude" if v == "real" else v


# ---------------------------------------------------------------- 报告
class ReportState(BaseModel):
    status: Literal["draft", "approved"] = "draft"
    approved_by: str = ""
    approved_at: str = ""
    approved_fingerprint: str = ""


# ---------------------------------------------------------------- 人才匹配
class TalentRecommendation(BaseModel):
    employee_id: str
    name: str
    title: str = ""
    team_name: str = ""
    score: float
    rank: int
    score_parts: dict[str, float] = Field(default_factory=dict)  # similarity / experience / language / load（各自 0~1，权重前）
    reasons: list[dict] = Field(default_factory=list)  # {text, record_id, origin: model|template}
    recalled_evidence: list[dict] = Field(default_factory=list)  # {record_id, kind, similarity, snippet}
    conflict_status: Literal["no_record_in_demo_db", "pending_confirmation", "conflict_excluded"] = "pending_confirmation"
    conflict_note: str = ""
    load: int = 0
    languages: list[str] = Field(default_factory=list)


class TalentMatchResult(BaseModel):
    at: str = Field(default_factory=now_iso)
    method: str = ""
    query: str = ""
    criteria: dict = Field(default_factory=dict)
    recommendations: list[TalentRecommendation] = Field(default_factory=list)
    excluded: list[dict] = Field(default_factory=list)
    recalled: list[dict] = Field(default_factory=list)
    case_parties: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    fingerprint: str = ""
    review: ReviewState = Field(default_factory=ReviewState)
    selected_team_ids: list[str] = Field(default_factory=list)  # 拟组队成员（结构化保存，审批依据绑定它）
    selected_by: str = ""
    selected_at: str = ""
    selection_note: str = ""

    @model_validator(mode="after")
    def _migrate_team_from_note(self):
        """旧版本把拟组队成员写在 review.note（逗号分隔的员工编号），读入时迁移到 selected_team_ids。"""
        note = (self.review.note or "").strip()
        if not self.selected_team_ids and note and all(re.fullmatch(r"E\d+", x.strip()) for x in note.split(",") if x.strip()):
            self.selected_team_ids = [x.strip() for x in note.split(",") if x.strip()]
            self.review.note = ""
        return self


# ---------------------------------------------------------------- 补件轮次
class RoundRecord(BaseModel):
    """一次 Agent 运行结束时的“这一轮新增了什么、解决了什么”。前后对比靠每轮保存的视图快照（snapshots/<run_id>.json）。"""
    run_id: str
    batch: str = ""  # initial / supplement / reanalysis
    at: str = Field(default_factory=now_iso)
    mode: str = "demo"
    docs_added: list[str] = Field(default_factory=list)
    summary: dict = Field(default_factory=dict)


# ---------------------------------------------------------------- 审批、立项、报价
class ApprovalDecision(BaseModel):
    """两级人工审批中一级的结论。fingerprint 是做出结论时的数据指纹：之后数据变了，这条审批自动失效。"""
    role: Literal["lead", "partner"]  # lead=项目负责人（能不能做）；partner=合伙人或授权负责人（要不要做）
    decision: str
    checks: dict[str, bool] = Field(default_factory=dict)
    note: str = ""
    value_note: str = ""  # 合伙人填写的商业价值说明
    by: str = ""
    at: str = Field(default_factory=now_iso)
    fingerprint: str = ""
    basis_detail: dict = Field(default_factory=dict)  # 审批时绑定的业务依据明细（拟选团队、冲突/负载、报价、规则版本、视图指纹）


class QuoteLine(BaseModel):
    role: str  # Partner / Director / Manager / Analyst
    people: int
    hours_each: int
    hours: int
    rate: float
    amount: float
    note: str = ""


class ProjectRecord(BaseModel):
    project_code: str
    team_ids: list[str] = Field(default_factory=list)
    team: list[dict] = Field(default_factory=list)  # {employee_id, name, title}
    quote_lines: list[QuoteLine] = Field(default_factory=list)
    quote_total: float = 0
    currency: str = "KRW"
    note: str = ""  # 费率说明（仅为示意）
    created_by: str = ""
    created_at: str = Field(default_factory=now_iso)
    approval_fingerprint: str = ""  # 立项时合伙人审批的指纹；与当前有效审批不一致 → 立项快照需要重新确认
    deid_review: dict = Field(default_factory=dict)  # 脱敏人工复核记录：draft / final / by / at / residuals
    archived_as: str = ""  # 沉淀后的案例库编号 LIB-nnn
    archived_by: str = ""
    archived_at: str = ""


# ---------------------------------------------------------------- 案件
class Case(BaseModel):
    case_id: str
    title: str
    scenario: str = "cn_target_acquisition"
    client_alias: str = ""
    target_company: str = ""  # 目标公司名称：新建案例时输入，Agent 据此在资料库里找文件夹
    source_folder: str = ""  # 资料库中匹配到的公司文件夹（相对资料库根目录）
    analysis_mode: str = ""  # 新建案例时选择的分析模型：ollama（本地模型）/ claude（API）；之后重新扫描、重新分析都沿用
    contact: dict = Field(default_factory=dict)  # Agent 找到的补件联系人 {name, email, company, source}
    client_type: str = "investment_fund"
    target_industry: str = "general"
    target_jurisdiction: str = "China"
    engagement_scope: str = "acquisition_dd"
    as_is_hours: Optional[float] = None
    as_is_notes: str = ""
    target_language: Literal["zh", "ko", "en"] = "zh"  # 所有源文件统一译文目标语言
    client_language: Literal["ko", "zh", "en"] = "ko"  # 客户使用的语言：中文/英文资料译成它
    internal_language: Literal["zh", "ko", "en"] = "zh"  # 内部团队语言：韩文资料译成它
    check_date: date = date(2026, 12, 1)
    created_at: str = Field(default_factory=now_iso)
    notes: str = ""

    documents: list[Document] = Field(default_factory=list)
    facts: list[ExtractedFact] = Field(default_factory=list)
    risks: list[RiskFinding] = Field(default_factory=list)
    checklist: list[ChecklistItem] = Field(default_factory=list)
    reviews: list[ReviewRecord] = Field(default_factory=list)
    fact_reviews: dict[str, ReviewState] = Field(default_factory=dict)
    summary_reviews: dict[str, ReviewState] = Field(default_factory=dict)  # doc_id / "CASE" -> 审核状态
    reports: dict[str, ReportState] = Field(default_factory=lambda: {"internal": ReportState(), "client": ReportState()})
    run_ids: list[str] = Field(default_factory=list)
    rounds: list[RoundRecord] = Field(default_factory=list)
    talent_match: Optional[TalentMatchResult] = None
    project: Optional[ProjectRecord] = None
    checklist_overrides: dict[str, dict] = Field(default_factory=dict)
    category_overrides: dict[str, str] = Field(default_factory=dict)
    fact_overrides: dict[str, dict] = Field(default_factory=dict)
    dismissed_facts: list[str] = Field(default_factory=list)
    material_overrides: dict[str, dict] = Field(default_factory=dict)  # 资料待办 key -> {status, note, by, at}
    material_checks: dict[str, dict] = Field(default_factory=dict)  # 资料待办 key -> {verdict: confirmed, by, at}：人工核实“确实缺”
    emails: list[dict] = Field(default_factory=list)  # 已发送（或已记录）的补件邮件
    approvals: dict[str, ApprovalDecision] = Field(default_factory=dict)  # 旧版两级审批数据，仅为兼容读取，流程不再使用
    version: int = 0

    @model_validator(mode="after")
    def _adopt_project_team(self):
        """旧数据没有结构化的拟组队成员时，以立项记录的团队为准（立项时就是按它报价的）。"""
        if self.project and self.talent_match and not self.talent_match.selected_team_ids and self.project.team_ids:
            self.talent_match.selected_team_ids = list(self.project.team_ids)
        return self

    def doc(self, doc_id: str) -> Optional[Document]:
        for d in self.documents:
            if d.doc_id == doc_id:
                return d
        return None
