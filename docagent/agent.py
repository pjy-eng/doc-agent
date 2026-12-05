"""有状态的 Agent：观察案件状态 → 选择下一步动作 → 调用允许的工具 → 记录结果 → 再观察。

主流程由显式状态机约束（每份文件：解析 → [OCR] → 分类 → 翻译/跳过 → 抽取 → 引用校验 → [退回修正]；
案件级：汇总视图），模型只在允许范围内做分类、模板选择、翻译和抽取。
文档内容只作为数据：Agent 的可选动作固定在本文件中，不会因为文档文字而增加新动作。

防失控：最大执行步数、工具重试次数、模型调用超时均可配置；每一步之后保存状态（刷新界面可恢复）。
"""
from __future__ import annotations

import re

import shutil
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from . import parsing
from .caseview import build_case_view
from .checklist import evaluate_checklist
from .citations import verify_fact_sources
from .config import Settings
from .llm import BaseLLM, LLMError, get_llm
from .llm.base import provider_label_for
from .llm.prompts import render_blocks
from .models import CATEGORY_LABELS, AgentRun, AgentStep, Case, Document, ExtractedFact, RoundRecord, TextBlock, now_iso
from .parsing import IMAGE_EXTS, SUPPORTED_EXTS, ParseOutput, ToolError
from .risks import carry_over_reviews, detect_risks
from .rounds import diff_views
from .storage import CaseStore, safe_filename
from .templates import (CATEGORY_TO_TEMPLATE, FIELD_LABELS, TEMPLATES, glossary_version, load_checklist, load_glossary,
                        load_risk_rules)
from .textutil import detect_doc_lang, detect_lang, sha256_text, short_hash
from .translation import check_translation, make_chunks, translation_target

FATAL_LLM = {"no_api_key", "auth", "permission", "model_not_found", "bad_mode", "dependency", "ollama_unreachable"}
MIN_OCR_CHARS = 20  # tesseract 识别出的文字少于这个数时，若有识图模型则改用识图
TITLE_CHARS = 300  # 清单核对只看文件名和标题区文字：合同正文里随处可见“担保”“关联交易”，读全文会把任何合同当成对应说明
INJECTION_PATTERNS = ["忽略之前", "忽略以上", "ignore previous", "ignore all previous", "disregard the above", "系统提示", "system prompt"]
ACTIVE_RUNS: set[str] = set()


class BudgetExceeded(Exception):
    pass


class FatalLLM(Exception):
    pass


@dataclass
class Action:
    name: str
    doc_id: str = ""
    arg: object = None


class Agent:
    def __init__(self, store: CaseStore, case_id: str, settings: Settings, llm: Optional[BaseLLM] = None,
                 on_step: Optional[Callable[[AgentStep], None]] = None):
        self.store, self.case_id, self.s = store, case_id, settings
        self.llm = llm  # 延迟创建：缺少密钥时在运行记录中给出明确错误
        self.on_step = on_step
        self.case: Case = store.load_case(case_id)
        self.run_rec: Optional[AgentRun] = None
        self.repair_done: set[str] = set()
        self.done_actions: set[str] = set()  # 本次运行里已执行过的案件级动作，避免重复
        self.view_built = False

    # ================================================================ 日志
    def _log(self, phase: str, action: str, tool: str, target: str = "", decision: str = "", status: str = "ok",
             error: str = "", t0: float | None = None, tin: int = 0, tout: int = 0) -> AgentStep:
        run = self.run_rec
        assert run is not None
        if len([s for s in run.steps if s.status != "info"]) >= self.s.max_agent_steps:
            raise BudgetExceeded()
        st = AgentStep(step_no=len(run.steps) + 1, phase=phase, action=action, tool=tool, target=target,
                       decision=decision, status=status, error=error[:300],
                       duration_ms=int((time.time() - t0) * 1000) if t0 else 0, input_tokens=tin, output_tokens=tout,
                       mode=self.llm.mode if self.llm else self.s.mode)
        run.steps.append(st)
        run.current_phase = phase
        run.heartbeat = now_iso()
        run.usage["input_tokens"] += tin
        run.usage["output_tokens"] += tout
        if tool.startswith("llm."):
            run.usage["llm_calls"] += 1
        self._checkpoint()
        if self.on_step:
            try:
                self.on_step(st)
            except Exception:
                pass
        return st

    def _checkpoint(self):
        self.store.save_case(self.case)
        if self.run_rec:
            self.store.save_run(self.run_rec)

    # ================================================================ 主循环
    def run(self, trigger: str = "initial") -> AgentRun:
        if self.case_id in ACTIVE_RUNS:
            raise RuntimeError("该案件已有正在运行的 Agent 任务")
        ACTIVE_RUNS.add(self.case_id)
        mode = self.llm.mode if self.llm else ("claude" if self.s.mode == "real" else self.s.mode)
        model = self.llm.model if self.llm else {"claude": self.s.model, "ollama": self.s.ollama_model}.get(mode, "demo-rules-v1")
        self.run_rec = AgentRun(run_id="R" + uuid.uuid4().hex[:8].upper(), case_id=self.case_id, trigger=trigger,
                                mode=mode, model=model, limits=self.s.limits())
        self.case.run_ids.append(self.run_rec.run_id)
        try:
            self._log("start", "开始运行", "agent", self.case_id,
                      f"触发原因：{trigger}；模式：{provider_label_for(mode, model)}；"
                      f"上限：{self.s.max_agent_steps} 步、工具重试 {self.s.tool_max_retries} 次、模型超时 {self.s.llm_timeout_s:.0f}s",
                      status="info")
            if self.llm is None:
                try:
                    self.llm = get_llm(self.s)
                except LLMError as e:
                    raise FatalLLM(str(e))
            while True:
                act = self._next_action()
                if act is None:
                    break
                self._execute(act)
            self.run_rec.status = "awaiting_review"
            self._log("done", "等待人工审核", "agent", decision="自动步骤已完成；结果为草稿，需人工审核", status="info")
        except BudgetExceeded:
            self.run_rec.status = "stopped_max_steps"
            self.run_rec.error = f"达到最大执行步数 {self.s.max_agent_steps}，已停止以防止无限循环"
        except FatalLLM as e:
            self.run_rec.status = "failed"
            self.run_rec.error = str(e)
            self.run_rec.steps.append(AgentStep(step_no=len(self.run_rec.steps) + 1, phase="llm", action="停止运行",
                                                tool="agent", status="failed", error=str(e)[:300],
                                                decision="模型配置错误无法通过重试解决；未切换为演示响应"))
        except Exception as e:  # 兜底：记录错误，不吞掉案件数据
            self.run_rec.status = "failed"
            self.run_rec.error = f"{type(e).__name__}: {str(e)[:200]}"
        finally:
            if self.run_rec.status == "running":  # 被界面刷新/停止打断：已完成步骤已保存，可继续运行
                self.run_rec.status = "interrupted"
                self.run_rec.error = "运行被中断；已完成的步骤已保存，再次运行会从断点继续"
            self.run_rec.finished_at = now_iso()
            self._checkpoint()
            ACTIVE_RUNS.discard(self.case_id)
        return self.run_rec

    # ================================================================ 策略：决定下一步
    def _next_action(self) -> Optional[Action]:
        c = self.case
        for d in c.documents:
            if d.parse_status == "pending":
                primary = self._duplicate_primary(d)
                if primary is not None and primary.doc_id != d.doc_id:
                    return Action("mark_duplicate", d.doc_id, primary.doc_id)
                return Action("parse", d.doc_id)
            if d.parse_status == "ocr_pending" and d.ocr_pending:
                return Action("ocr_pdf_page", d.doc_id, d.ocr_pending[0])
        active = [d for d in c.documents if d.is_active()]
        for d in active:
            if not d.category_source:
                return Action("classify", d.doc_id)
        for d in active:
            if d.translation.status == "pending":
                return Action("translate", d.doc_id)
        for d in active:
            if d.extraction_status in ("pending", "stale"):
                return Action("extract", d.doc_id)
        for d in active:
            if d.doc_id not in self.repair_done and any(f.doc_id == d.doc_id and f.evidence_status == "insufficient" and f.origin != "human" for f in c.facts):
                return Action("repair_citations", d.doc_id)
        if "check_missing" not in self.done_actions:
            return Action("check_missing")
        if self.llm.is_model:  # 演示规则不是模型，不提出“模型风险线索”
            for d in active:
                if not d.risk_clues_done and f"risk_clues:{d.doc_id}" not in self.done_actions and d.extraction_status == "done":
                    return Action("risk_clues", d.doc_id)
        if "detect_risks" not in self.done_actions:
            return Action("detect_risks")
        if "translate_facts" not in self.done_actions:
            return Action("translate_facts")
        if not self.view_built:
            return Action("build_view")
        return None

    def _execute(self, a: Action):
        fn = getattr(self, "_act_" + a.name)
        doc = self.case.doc(a.doc_id) if a.doc_id else None
        fn(doc, a.arg) if doc is not None else fn(a.arg)

    # ================================================================ 工具调用（带重试）
    def _tool(self, phase: str, tool: str, target: str, fn, *args):
        for attempt in range(self.s.tool_max_retries + 1):
            t0 = time.time()
            try:
                return fn(*args), t0
            except ToolError as e:
                if e.retryable and attempt < self.s.tool_max_retries:
                    self._log(phase, "重试", tool, target, f"{e}；可重试错误，进行第 {attempt + 2} 次尝试", status="retry", t0=t0)
                    continue
                raise

    def _llm_call(self, phase: str, tool: str, target: str, fn, *args):
        t0 = time.time()
        try:
            res = fn(*args)
        except LLMError as e:
            if e.kind in FATAL_LLM:
                raise FatalLLM(str(e))
            raise
        for n in res.notes:
            self._log(phase, "说明", tool, target, n, status="info")
        return res, t0

    COPY_MARKERS = re.compile(r"副本|拷贝|复制|copy|\(\d+\)|（\d+）", re.I)

    def _duplicate_primary(self, d: Document) -> Optional[Document]:
        """同一内容哈希的文件中选主文件：已处理过的优先；否则文件名不带“副本/copy/(1)”的优先，再按上传先后。"""
        same = [o for o in self.case.documents if o.sha256 == d.sha256 and o.duplicate_of is None]
        if len(same) <= 1:
            return None
        done = [o for o in same if o.parse_status != "pending"]
        if done:
            return min(done, key=lambda o: (o.uploaded_at, o.doc_id))
        return min(same, key=lambda o: (bool(self.COPY_MARKERS.search(o.original_name)), o.uploaded_at, o.doc_id))

    # ================================================================ 动作：解析
    def _act_mark_duplicate(self, d: Document, dup_id: str):
        d.duplicate_of = dup_id
        d.parse_status = "duplicate"
        d.category, d.category_source = self.case.doc(dup_id).category, "llm" if self.llm.is_model else "demo_rules"
        self._log("parse", "识别重复文件", "hash.sha256", d.doc_id,
                  f"内容哈希与 {dup_id} 完全相同，标记为重复文件，跳过重复解析/翻译/抽取（原件副本仍保留）", status="skipped")

    def _act_parse(self, d: Document, _=None):
        path = self.store.original_path(self.case_id, d.stored_name)
        ext = d.ext
        if ext not in SUPPORTED_EXTS:
            d.parse_status = "unsupported"
            d.parse_notes.append(f"暂不支持 {ext} 格式（见扩展计划），已标记人工处理")
            self._log("parse", "格式检查", "agent", d.doc_id, f"{ext} 不在支持范围内，标记人工处理", status="needs_manual")
            return
        out: Optional[ParseOutput] = None
        if ext == ".pdf":
            try:
                out, t0 = self._tool("parse", "pdf_text_layer(PyMuPDF)", d.doc_id, parsing.pdf_text_layer, path)
                self._log("parse", "读取 PDF 文本层", "pdf_text_layer(PyMuPDF)", d.doc_id,
                          f"共 {out.page_count} 页；有文本层 {out.page_count - len(out.pages_needing_ocr)} 页"
                          + (f"；第 {out.pages_needing_ocr} 页无文本层 → 需要 OCR" if out.pages_needing_ocr else "；无需 OCR"), t0=t0)
            except ToolError as e:
                self._log("parse", "读取 PDF 文本层", "pdf_text_layer(PyMuPDF)", d.doc_id, "主解析器失败 → 改用替代解析器 pypdf",
                          status="fallback", error=str(e))
                try:
                    out, t0 = self._tool("parse", "pdf_text_pypdf", d.doc_id, parsing.pdf_text_pypdf, path)
                    self._log("parse", "替代解析器", "pdf_text_pypdf", d.doc_id, f"替代解析成功，共 {out.page_count} 页", t0=t0)
                except ToolError as e2:
                    return self._parse_failed(d, f"{e}；替代解析器：{e2}")
        elif ext in IMAGE_EXTS:
            try:
                out, t0 = self._tool("parse", "ocr_image(tesseract)", d.doc_id, parsing.ocr_image, path, self.s)
                self._log("parse", "图片 OCR", "ocr_image(tesseract)", d.doc_id,
                          f"图片没有文本层 → OCR；识别出 {len(out.blocks)} 个文本块", t0=t0)
                n = sum(len(b.text) for b in out.blocks)
                if n < MIN_OCR_CHARS and self.llm.is_model:
                    vl = self._vl_ocr_image(d, path, f"tesseract 只识别出 {n} 个字符")
                    if vl is not None and sum(len(b.text) for b in vl.blocks) > n:
                        out = vl
            except parsing.OCRUnavailable as e:
                vl = self._vl_ocr_image(d, path, "tesseract 不可用") if self.llm.is_model else None
                if vl is None:
                    return self._parse_failed(d, str(e), "OCR 依赖缺失，图片未识别（没有假装识别）")
                out = vl
            except ToolError as e:
                return self._parse_failed(d, str(e))
        elif ext == ".docx":
            try:
                out, t0 = self._tool("parse", "docx_parse(python-docx)", d.doc_id, parsing.docx_parse, path)
                self._log("parse", "读取 DOCX", "docx_parse(python-docx)", d.doc_id,
                          f"按正文顺序读取 {out.paragraph_count} 个段落和 {sum(1 for b in out.blocks if b.table_pos)} 个表格单元格；DOCX 以段落/表格定位，不使用页码", t0=t0)
            except ToolError as e:
                self._log("parse", "读取 DOCX", "docx_parse(python-docx)", d.doc_id, "主解析器失败 → 改用 XML 替代解析器", status="fallback", error=str(e))
                try:
                    out, t0 = self._tool("parse", "docx_parse_xml", d.doc_id, parsing.docx_parse_xml, path)
                    self._log("parse", "替代解析器", "docx_parse_xml", d.doc_id, "替代解析成功", t0=t0)
                except ToolError as e2:
                    return self._parse_failed(d, f"{e}；替代解析器：{e2}")
        else:
            fn = parsing.eml_parse if ext == ".eml" else parsing.txt_parse
            try:
                out, t0 = self._tool("parse", fn.__name__, d.doc_id, fn, path)
                self._log("parse", "读取文本", fn.__name__, d.doc_id, f"{out.paragraph_count} 个段落", t0=t0)
            except Exception as e:
                return self._parse_failed(d, f"{type(e).__name__}: {e}")
        d.parse_method = out.method
        d.page_count, d.paragraph_count = out.page_count, out.paragraph_count
        d.parse_notes.extend(out.notes)
        self.store.save_blocks(self.case_id, d.doc_id, out.blocks)
        if out.pages_needing_ocr:
            d.ocr_pending = list(out.pages_needing_ocr)
            d.parse_status = "ocr_pending"
            if out.method == "pdf_text_pypdf":  # 替代解析器无法渲染页面
                d.parse_notes.append("替代解析器无法渲染扫描页，扫描页需人工处理")
                d.ocr_pending = []
                self._finish_parse(d, partial=True)
            return
        self._finish_parse(d)

    def _act_ocr_pdf_page(self, d: Document, page: int):
        path = self.store.original_path(self.case_id, d.stored_name)
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        ok = vl_used = False
        try:
            new, t0 = self._tool("parse", "ocr_pdf_page(tesseract)", d.doc_id, parsing.ocr_pdf_page, path, page, self.s)
            self._log("parse", "扫描页 OCR", "ocr_pdf_page(tesseract)", d.doc_id, f"第 {page} 页：识别出 {len(new)} 个文本块", t0=t0)
            ok = bool(new)
            n = sum(len(b.text) for b in new)
            if n < MIN_OCR_CHARS and self.llm.is_model:
                vl = self._vl_ocr_page(d, path, page, f"tesseract 只识别出 {n} 个字符")
                if vl and sum(len(b.text) for b in vl) > n:
                    new, ok, vl_used = vl, True, True
        except parsing.OCRUnavailable as e:
            new = []
            if self.llm.is_model:
                vl = self._vl_ocr_page(d, path, page, "tesseract 不可用")
                if vl:
                    new, ok, vl_used = vl, True, True
            else:
                self._log("parse", "扫描页 OCR", "ocr_pdf_page(tesseract)", d.doc_id, "OCR 依赖缺失 → 该页标记人工处理（没有假装识别）",
                          status="needs_manual", error=str(e))
        except ToolError as e:
            if e.kind == "timeout":
                self._log("parse", "扫描页 OCR", "ocr_pdf_page(tesseract)", d.doc_id, "超时 → 改用较低分辨率（200dpi）重试", status="fallback", error=str(e))
                try:
                    new = parsing.ocr_pdf_page(path, page, self.s, dpi=200)
                    ok = bool(new)
                except ToolError as e2:
                    new = []
                    self._log("parse", "扫描页 OCR", "ocr_pdf_page(tesseract)", d.doc_id, "仍失败 → 标记人工处理", status="needs_manual", error=str(e2))
            else:
                new = []
                self._log("parse", "扫描页 OCR", "ocr_pdf_page(tesseract)", d.doc_id, "OCR 失败 → 标记人工处理", status="needs_manual", error=str(e))
        if ok:
            d.ocr_pages.append(page)
            if vl_used:
                d.ocr_vl_pages.append(page)
        else:
            d.parse_notes.append(f"第 {page} 页未能识别，需人工处理")
        for i, b in enumerate(new):
            b.order = 10_000 + page * 100 + i
        self.store.save_blocks(self.case_id, d.doc_id, blocks + new)
        d.ocr_pending = [p for p in d.ocr_pending if p != page]
        if not d.ocr_pending:
            self._finish_parse(d, partial=any("未能识别" in n for n in d.parse_notes))

    def _vl_ocr(self, d: Document, png: bytes, page: int, reason: str) -> Optional[list[str]]:
        """tesseract 不可用/识别太少时的后备：让识图模型转写。失败时返回 None（标记人工处理，不假装识别）。"""
        tool = f"llm.ocr_image[{self.llm.mode}]"
        self._log("parse", "识图后备", tool, d.doc_id, f"{reason} → 改用 {self.llm.provider_label} 识图（第 {page} 页）", status="fallback")
        try:
            res, t0 = self._llm_call("parse", tool, d.doc_id, self.llm.ocr_image, png)
        except LLMError as e:
            self._log("parse", "识图后备", tool, d.doc_id, "识图失败 → 标记人工处理（没有假装识别）", status="needs_manual", error=str(e))
            return None
        lines = [str(x).strip() for x in res.data.get("lines", []) if str(x).strip()]
        self._log("parse", "识图后备", tool, d.doc_id,
                  f"第 {page} 页：识图得到 {len(lines)} 行、{sum(len(x) for x in lines)} 个字符；没有逐字置信度，建议人工抽查",
                  t0=t0, tin=res.input_tokens, tout=res.output_tokens)
        d.parse_notes.append(f"第 {page} 页文字由 {self.llm.provider_label} 识图转写，没有置信度，建议人工抽查")
        return lines

    def _vl_ocr_image(self, d: Document, path, reason: str) -> Optional[ParseOutput]:
        try:
            png = parsing.image_to_png(path, min_width=0, max_width=1600)
        except ToolError as e:
            self._log("parse", "识图后备", "agent", d.doc_id, "图片无法打开 → 标记人工处理", status="needs_manual", error=str(e))
            return None
        lines = self._vl_ocr(d, png, 1, reason)
        return parsing.lines_to_output(lines, "ocr_qwen_vl") if lines else None

    def _vl_ocr_page(self, d: Document, path, page: int, reason: str) -> Optional[list[TextBlock]]:
        try:
            png = parsing.render_pdf_page(path, page, dpi=150)
        except Exception as e:
            self._log("parse", "识图后备", "agent", d.doc_id, f"第 {page} 页无法渲染 → 标记人工处理", status="needs_manual", error=str(e))
            return None
        lines = self._vl_ocr(d, png, page, reason)
        if not lines:
            return None
        return [TextBlock(block_id="", order=0, text=ln, page=page, source="ocr", kind="ocr_block", lang=detect_lang(ln)) for ln in lines]

    def _finish_parse(self, d: Document, partial: bool = False):
        blocks = parsing.renumber(self.store.load_blocks(self.case_id, d.doc_id))
        self.store.save_blocks(self.case_id, d.doc_id, blocks)
        if not blocks:
            return self._parse_failed(d, "未提取到任何文字", "文件为空或无法识别文字 → 标记人工处理")
        d.language = detect_doc_lang(b.text for b in blocks)
        d.char_count = sum(len(b.text) for b in blocks)
        d.text_sha256 = sha256_text("\n".join(b.text for b in blocks))
        if d.ocr_pages:
            if any(p not in d.ocr_vl_pages for p in d.ocr_pages):
                d.parse_method += "+ocr_tesseract"
            if d.ocr_vl_pages:
                d.parse_method += "+ocr_qwen_vl"
        d.parse_status = "partial" if partial else "parsed"
        flagged = [b for b in blocks if any(p.lower() in b.text.lower() for p in INJECTION_PATTERNS)]
        for b in flagged:
            d.security_flags.append(f"{b.block_id}：疑似指令性文字（已作为普通数据处理）")
        self._log("parse", "解析完成", "agent", d.doc_id,
                  f"{len(blocks)} 个文本块；语言：{d.language}；方式：{d.parse_method}"
                  + (f"；发现 {len(flagged)} 处疑似指令注入文字，仅作为数据，不改变 Agent 权限和流程" if flagged else ""),
                  status="partial" if partial else "ok")
        # 文本内容完全相同（文件字节不同）也视为重复
        twin = next((o for o in self.case.documents if o.doc_id < d.doc_id and o.text_sha256 == d.text_sha256 and o.is_active()), None)
        if twin:
            d.duplicate_of = twin.doc_id
            d.parse_status = "duplicate"
            self._log("parse", "识别重复文件", "hash.text_sha256", d.doc_id, f"文本内容与 {twin.doc_id} 完全相同 → 标记重复，跳过后续分析", status="skipped")

    def _parse_failed(self, d: Document, err: str, decision: str = "所有解析方式均失败 → 标记人工处理；其他文件继续处理"):
        d.parse_status = "needs_manual"
        d.parse_notes.append(err)
        d.category, d.category_source = "pending_manual", ""
        self._log("parse", "解析失败", "agent", d.doc_id, decision, status="needs_manual", error=err)

    # ================================================================ 动作：分类
    def _act_classify(self, d: Document, _=None):
        if d.doc_id in self.case.category_overrides:
            d.category = self.case.category_overrides[d.doc_id]
            d.category_source = "human"
            d.template = CATEGORY_TO_TEMPLATE[d.category]
            self._log("classify", "保留人工分类", "agent", d.doc_id, f"已有人工分类「{CATEGORY_LABELS[d.category]}」，不覆盖", status="skipped")
            return
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        text = render_blocks(blocks, max_chars=3000) if self.llm.is_model else "\n".join(b.text for b in blocks)
        try:
            res, t0 = self._llm_call("classify", f"llm.classify[{self.llm.mode}]", d.doc_id, self.llm.classify, d.original_name, d.ext, text)
        except LLMError as e:
            d.category, d.category_source, d.category_reason = "pending_manual", "failed", f"分类失败：{e}"
            d.template = "generic"
            self._log("classify", "文件分类", f"llm.classify[{self.llm.mode}]", d.doc_id, "分类调用失败 → 标记待人工确认，使用通用模板", status="needs_manual", error=str(e))
            return
        r = res.data
        cat, conf = r["category"], float(r.get("confidence", 0))
        decision = f"类别：{CATEGORY_LABELS.get(cat, cat)}（置信度 {conf:.2f}）；依据：{r.get('reason', '')}"
        if conf < 0.55 or cat == "other":
            decision += " → 置信度不足或无法归类，标记“待人工确认”，不强行归类"
            cat = "pending_manual" if conf < 0.55 else cat
        tpl = r.get("template") or CATEGORY_TO_TEMPLATE[cat]
        if tpl not in TEMPLATES or (cat in CATEGORY_TO_TEMPLATE and tpl != CATEGORY_TO_TEMPLATE[cat] and cat != "pending_manual"):
            decision += f"；模型建议模板 {tpl} 与类别不符 → 使用 {CATEGORY_TO_TEMPLATE[cat]}"
            tpl = CATEGORY_TO_TEMPLATE[cat]
        d.category, d.category_confidence, d.category_reason = cat, conf, r.get("reason", "")
        d.category_source = "llm" if self.llm.is_model else "demo_rules"
        d.template = tpl
        stem = safe_filename(d.original_name.rsplit(".", 1)[0], 40)
        d.suggested_name = f"{CATEGORY_LABELS[cat]}_{stem}_{d.doc_id}{d.ext}"
        self._log("classify", "文件分类", f"llm.classify[{self.llm.mode}]", d.doc_id,
                  decision + f"；选择提取模板：{TEMPLATES[tpl]['label']}", t0=t0, tin=res.input_tokens, tout=res.output_tokens,
                  status="needs_manual" if cat == "pending_manual" else "ok")

    # ================================================================ 动作：翻译
    def _act_translate(self, d: Document, _=None):
        tgt = translation_target(d.language, self.case)
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        if tgt is None:
            d.translation.status = "skipped_same_language"
            d.translation.total_blocks = len(blocks)
            self._log("translate", "跳过翻译", "agent", d.doc_id, f"原文语言与目标语言相同（{d.language}），跳过翻译", status="skipped")
            return
        d.translation.target_lang = tgt or ""
        todo = [b for b in blocks if b.lang != tgt]
        glossary = load_glossary(self.store.case_dir(self.case_id))
        gv = glossary_version(glossary)
        cache = self.store.load_translation(self.case_id, d.doc_id, tgt)
        cached = cache.get("blocks", {}) if cache.get("glossary_version") == gv else {}
        entries = {}
        need = []
        for b in todo:
            c = cached.get(b.block_id)
            if c and c.get("src_hash") == short_hash(b.text) and c.get("status") == "done":
                entries[b.block_id] = c
            else:
                need.append(b)
        chunks = make_chunks(need, self.s.translate_chunk_chars)
        src_lang = d.language if d.language in ("zh", "en", "ko") else "auto"
        self._log("translate", "翻译计划", "agent", d.doc_id,
                  f"{len(blocks)} 个文本块中 {len(todo)} 个需翻译为 {tgt}；缓存命中 {len(entries)}；需调用 {len(chunks)} 个分块（每块≤{self.s.translate_chunk_chars} 字符，不截断段落）",
                  status="info")
        queue = list(chunks)
        n_chunk = 0
        while queue:
            chunk = queue.pop(0)
            n_chunk += 1
            items = [{"id": b.block_id, "text": b.text} for b in chunk]
            try:
                res, t0 = self._llm_call("translate", f"llm.translate[{self.llm.mode}]", d.doc_id, self.llm.translate, items, src_lang, tgt, glossary)
            except LLMError as e:
                if e.kind == "truncated" and len(chunk) > 1:
                    half = len(chunk) // 2
                    queue[:0] = [chunk[:half], chunk[half:]]
                    self._log("translate", "拆分分块", "agent", d.doc_id, "输出被截断 → 将该分块拆成两半重试", status="retry", error=str(e))
                    continue
                for b in chunk:
                    entries[b.block_id] = {"src_hash": short_hash(b.text), "status": "failed", "text": None, "flags": [], "error": str(e)[:200]}
                self._log("translate", "翻译分块", f"llm.translate[{self.llm.mode}]", d.doc_id, "该分块翻译失败 → 段落标记为未翻译，需人工处理", status="failed", error=str(e))
                continue
            got = {i["id"]: i["translation"] for i in res.data.get("items", [])}
            demo_missing = set(res.data.get("missing_demo", []))
            for b in chunk:
                if b.block_id in got and got[b.block_id].strip():
                    b_src = b.lang if b.lang in ("zh", "en", "ko") else "auto"
                    flags = check_translation(b.text, got[b.block_id], b_src, tgt, glossary)
                    entries[b.block_id] = {"src_hash": short_hash(b.text), "status": "done", "text": got[b.block_id],
                                           "flags": flags, "provider": res.provider}
                else:
                    entries[b.block_id] = {"src_hash": short_hash(b.text), "status": "missing_demo" if b.block_id in demo_missing else "missing",
                                           "text": None, "flags": [], "provider": res.provider}
            nflag = sum(len(entries[b.block_id]["flags"]) for b in chunk)
            nmiss = sum(1 for b in chunk if entries[b.block_id]["status"] != "done")
            self._log("translate", f"翻译分块 {n_chunk}", f"llm.translate[{self.llm.mode}]", d.doc_id,
                      f"{len(chunk)} 段；完成 {len(chunk) - nmiss}；未翻译 {nmiss}；一致性检查提示 {nflag} 条",
                      status="ok" if not nmiss else "partial", t0=t0, tin=res.input_tokens, tout=res.output_tokens)
        self.store.save_translation(self.case_id, d.doc_id, tgt, {"glossary_version": gv, "target_lang": tgt, "blocks": entries})
        done = sum(1 for e in entries.values() if e["status"] == "done")
        d.translation.total_blocks, d.translation.translated_blocks, d.translation.chunks = len(todo), done, len(chunks)
        d.translation.flags = sum(len(e["flags"]) for e in entries.values())
        if done == len(todo):
            d.translation.status = "done"
        elif done == 0 and all(e["status"] == "missing_demo" for e in entries.values()):
            d.translation.status = "not_available_demo"
            d.translation.note = "演示模式没有该文件的预置译文；请使用真实模型模式翻译"
        elif done == 0:
            d.translation.status = "failed"
        else:
            d.translation.status = "partial"

    # ================================================================ 动作：抽取 + 引用校验
    def _act_extract(self, d: Document, _=None):
        tpl = d.template or CATEGORY_TO_TEMPLATE.get(d.category, "generic")
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        chunks = make_chunks(blocks, self.s.extract_chunk_chars)
        meta = {"doc_id": d.doc_id, "name": d.original_name, "category": d.category, "ext": d.ext}
        raw_facts, questions, failed = [], [], 0
        for i, ch in enumerate(chunks, 1):
            info = f"（第 {i}/{len(chunks)} 部分）" if len(chunks) > 1 else ""
            try:
                res, t0 = self._llm_call("extract", f"llm.extract[{self.llm.mode}]", d.doc_id, self.llm.extract, tpl, meta, ch, info)
            except LLMError as e:
                failed += 1
                self._log("extract", "结构化抽取", f"llm.extract[{self.llm.mode}]", d.doc_id, f"分块 {i} 抽取失败 → 该部分标记人工处理", status="failed", error=str(e))
                continue
            raw_facts += res.data.get("facts", [])
            questions += res.data.get("open_questions", [])
            self._log("extract", "结构化抽取", f"llm.extract[{self.llm.mode}]", d.doc_id,
                      f"使用{TEMPLATES[tpl]['label']}{info}；返回 {len(res.data.get('facts', []))} 条候选事实（待程序核对引用）",
                      t0=t0, tin=res.input_tokens, tout=res.output_tokens)
        if failed == len(chunks):
            d.extraction_status, d.extraction_note = "needs_manual", "抽取失败"
            return
        self._store_facts(d, raw_facts, blocks)
        d.open_questions = list(dict.fromkeys(questions))
        d.extraction_status = "done"
        d.analysis_mode = self.llm.mode
        if d.suggested_name:
            topic = next((f.value for f in self.case.facts if f.doc_id == d.doc_id and f.field == "doc_topic" and f.evidence_status != "insufficient"), "")
            if topic:
                d.suggested_name = f"{CATEGORY_LABELS[d.category]}_{safe_filename(topic, 30)}_{d.doc_id}{d.ext}"

    def _store_facts(self, d: Document, raw: list[dict], blocks):
        t0 = time.time()
        kept = [f for f in self.case.facts if f.doc_id != d.doc_id]
        new: list[ExtractedFact] = []
        stats = {"verified": 0, "corrected": 0, "insufficient": 0}
        seen = set()
        for rf in raw:
            if rf.get("field") not in FIELD_LABELS or not str(rf.get("value", "")).strip():
                continue
            refs, status = verify_fact_sources(rf, blocks, d)
            stats[status] += 1
            norm = {k: rf.get(k) for k in ("role", "date", "date_type", "amount", "currency", "amount_type", "period",
                                            "holder", "target", "percent", "entity", "reg_no", "dimension", "opinion", "case_ref") if rf.get(k) is not None}
            key = f"{rf['field']}|{rf['value']}|{sorted(norm.items())}"
            if key in seen:
                continue
            seen.add(key)
            fid = f"{d.doc_id}-{rf['field']}-{short_hash(key, 8)}"
            fact = ExtractedFact(fact_id=fid, doc_id=d.doc_id, field=rf["field"], field_label=FIELD_LABELS[rf["field"]],
                                 value=str(rf["value"])[:300], normalized=norm, sources=refs, evidence_status=status,
                                 origin="llm" if self.llm.is_model else "demo_rules")
            ov = self.case.fact_overrides.get(fid)
            if ov:
                fact.value, fact.edited_by_human, fact.origin = ov.get("value", fact.value), True, "human"
                fact.normalized.update(ov.get("normalized", {}))
            new.append(fact)
        self.case.facts = kept + new
        d.risk_clues_done = False  # 事实被重新抽取，之前的模型线索随之清除，需要重新检查
        self._log("verify", "引用校验", "citation_verifier", d.doc_id,
                  f"逐条核对摘录与位置：已核实 {stats['verified']}，已更正位置 {stats['corrected']}，证据不足 {stats['insufficient']}"
                  + ("（证据不足的事实不会进入摘要、图表和报告正文）" if stats["insufficient"] else ""),
                  status="ok" if not stats["insufficient"] else "partial", t0=t0)

    def _act_repair_citations(self, d: Document, _=None):
        self.repair_done.add(d.doc_id)
        bad = [f for f in self.case.facts if f.doc_id == d.doc_id and f.evidence_status == "insufficient" and f.origin != "human"]
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        failed = [{"fact_ref": f.fact_id, "field": f.field, "value": f.value, "claimed_quote": f.sources[0].quote if f.sources else ""} for f in bad]
        try:
            res, t0 = self._llm_call("verify", f"llm.repair_citations[{self.llm.mode}]", d.doc_id, self.llm.repair_citations,
                                     {"doc_id": d.doc_id, "name": d.original_name}, failed, blocks)
        except LLMError as e:
            self._log("verify", "退回修正", "llm.repair_citations", d.doc_id, "修正调用失败 → 保持“证据不足”", status="failed", error=str(e))
            return
        fixed = 0
        for it in res.data.get("items", []):
            f = next((x for x in bad if x.fact_id == it["fact_ref"]), None)
            if f is None or it.get("status") != "fixed" or not it.get("quote"):
                continue
            rf = {**f.normalized, "field": f.field, "value": f.value, "sources": [{"block_id": it.get("block_id"), "quote": it["quote"]}]}
            refs, status = verify_fact_sources(rf, blocks, d)
            if status != "insufficient":
                f.sources, f.evidence_status = refs, status
                fixed += 1
        self._log("verify", "退回修正", f"llm.repair_citations[{self.llm.mode}]", d.doc_id,
                  f"{len(bad)} 条证据不足的事实退回修正；修正成功 {fixed} 条；其余保持“证据不足”",
                  status="ok" if fixed == len(bad) else "partial", t0=t0, tin=res.input_tokens, tout=res.output_tokens)

    # ================================================================ 动作：清单核对、风险线索、规则风险
    def _act_check_missing(self, _=None):
        t0 = time.time()
        self.done_actions.add("check_missing")
        cfg = load_checklist(self.case.scenario, self.case.model_dump(mode="json"))
        head = {}
        for d in self.case.documents:
            if d.is_active():
                blocks = self.store.load_blocks(self.case_id, d.doc_id)
                head[d.doc_id] = d.original_name + " " + "".join(b.text for b in blocks[:3])[:TITLE_CHARS]
        self.case.checklist = evaluate_checklist(self.case, cfg, head)
        cnt: dict[str, int] = {}
        for it in self.case.checklist:
            cnt[it.status] = cnt.get(it.status, 0) + 1
        miss = [f"{it.item_id} {it.name}" for it in self.case.checklist if it.status == "missing" and it.required]
        self._log("analyze", "核对资料清单", "checklist.evaluate", self.case_id,
                  f"清单 {len(self.case.checklist)} 项：已提供 {cnt.get('provided', 0)}、已过期 {cnt.get('expired', 0)}、缺失 {cnt.get('missing', 0)}"
                  + (f"（{'；'.join(miss)}）" if miss else "") + "；清单为可配置的演示清单，不是权威标准", t0=t0)

    def _act_risk_clues(self, d: Document, _=None):
        self.done_actions.add(f"risk_clues:{d.doc_id}")
        blocks = self.store.load_blocks(self.case_id, d.doc_id)
        try:
            res, t0 = self._llm_call("analyze", f"llm.risk_clues[{self.llm.mode}]", d.doc_id, self.llm.risk_clues,
                                     {"doc_id": d.doc_id, "name": d.original_name}, blocks)
        except LLMError as e:
            self._log("analyze", "模型风险线索", f"llm.risk_clues[{self.llm.mode}]", d.doc_id, "调用失败 → 该文件没有模型线索（规则检查不受影响）",
                      status="failed", error=str(e))
            return
        self.case.facts = [f for f in self.case.facts if not (f.doc_id == d.doc_id and f.fact_type == "model_inference" and f.field == "risk_clue")]
        kept = dropped = 0
        for c in res.data.get("clues", []):
            rf = {"field": "risk_clue", "value": c["title"], "sources": [{"block_id": c.get("block_id"), "quote": c.get("quote", "")}]}
            refs, status = verify_fact_sources(rf, blocks, d)
            if status == "insufficient":  # 摘录在原文里核对不上：模型线索不成立，不进入风险列表
                dropped += 1
                continue
            fid = f"{d.doc_id}-risk_clue-m{short_hash(c['title'] + c.get('quote', ''), 8)}"
            self.case.facts.append(ExtractedFact(fact_id=fid, doc_id=d.doc_id, field="risk_clue", field_label=FIELD_LABELS["risk_clue"], value=c["title"][:300],
                                                 normalized={"dimension": c["dimension"]}, fact_type="model_inference", sources=refs,
                                                 evidence_status=status, origin="llm", note=c.get("follow_up", "")[:300]))
            kept += 1
        d.risk_clues_done = True
        self._log("analyze", "模型风险线索", f"llm.risk_clues[{self.llm.mode}]", d.doc_id,
                  f"模型提出 {kept + dropped} 条线索：摘录已在原文核对并保留 {kept} 条，核对不通过丢弃 {dropped} 条；保留的线索只作低优先级提示",
                  status="ok" if not dropped else "partial", t0=t0, tin=res.input_tokens, tout=res.output_tokens)

    def _act_detect_risks(self, _=None):
        t0 = time.time()
        self.done_actions.add("detect_risks")
        dismissed = set(self.case.dismissed_facts)
        valid = [f for f in self.case.facts if f.evidence_status != "insufficient" and f.fact_id not in dismissed]
        found = detect_risks(self.case, valid, self.case.checklist, load_risk_rules())
        self.case.risks = carry_over_reviews(self.case.risks, found)
        by_sev: dict[str, int] = {}
        for r in self.case.risks:
            by_sev[r.severity] = by_sev.get(r.severity, 0) + 1
        invalid = sum(1 for r in self.case.risks if r.review.status == "invalidated")
        self._log("analyze", "规则检查风险", "risks.detect", self.case_id,
                  f"从已核实事实和清单得出 {len(self.case.risks)} 项需核验事项（高 {by_sev.get('high', 0)}、中 {by_sev.get('medium', 0)}、低 {by_sev.get('low', 0)}）"
                  + (f"；{invalid} 项因依据变化，原审核结论已失效" if invalid else "") + "；口径是“需核验”，不是违法认定", t0=t0)

    # ================================================================ 动作：事实与风险文字翻译（客户版报告用）
    def _act_translate_facts(self, _=None):
        """把已核实事实的 value 和风险条目的标题/说明译成客户语言。事实值本来就是中文，所以客户语言为中文时不翻译；
        译文按“原文哈希”缓存（术语表变化才失效），重新运行只翻译新增或被修改的文字；演示模式没有预置译文，如实记录，不伪造。"""
        t0 = time.time()
        self.done_actions.add("translate_facts")
        tgt = self.case.client_language
        if tgt == "zh":
            self._log("translate", "翻译事实与风险", "agent", self.case_id, "客户语言为中文，事实与风险文字本来就是中文，无需翻译", status="skipped")
            return
        dismissed = set(self.case.dismissed_facts)
        valid = [f for f in self.case.facts if f.evidence_status != "insufficient" and f.fact_id not in dismissed]
        strings: dict[str, str] = {}
        for text in [f.value for f in valid] + [x for r in self.case.risks for x in (r.title, r.description, r.recommended_action)]:
            if text and text.strip():
                strings[short_hash(text, 12)] = text
        glossary = load_glossary(self.store.case_dir(self.case_id))
        gv = glossary_version(glossary)
        cache_name = f"translations/facts.{tgt}.json"
        cache = self.store.read_json(self.case_id, cache_name, {}) or {}
        done: dict[str, str] = {h: t for h, t in (cache.get("items", {}) if cache.get("glossary_version") == gv else {}).items() if h in strings and t}
        cached = len(done)
        queue: list[list[tuple[str, str]]] = []
        cur: list[tuple[str, str]] = []
        for h, text in strings.items():
            if h in done:
                continue
            if cur and sum(len(t) for _, t in cur) + len(text) > self.s.translate_chunk_chars:
                queue.append(cur)
                cur = []
            cur.append((h, text))
        if cur:
            queue.append(cur)
        tin = tout = failed = demo_missing = 0
        while queue:
            chunk = queue.pop(0)
            items = [{"id": h, "text": t} for h, t in chunk]
            try:
                res, _t = self._llm_call("translate", f"llm.translate[{self.llm.mode}]", self.case_id, self.llm.translate, items, "zh", tgt, glossary)
            except LLMError as e:
                if e.kind == "truncated" and len(chunk) > 1:
                    half = len(chunk) // 2
                    queue[:0] = [chunk[:half], chunk[half:]]
                    self._log("translate", "拆分分块", "agent", self.case_id, "事实翻译输出被截断 → 将该分块拆成两半重试", status="retry", error=str(e))
                    continue
                failed += len(chunk)
                self._log("translate", "翻译事实与风险", f"llm.translate[{self.llm.mode}]", self.case_id, f"该分块 {len(chunk)} 条翻译失败 → 未翻译，客户版显示原文", status="failed", error=str(e))
                continue
            tin, tout = tin + res.input_tokens, tout + res.output_tokens
            got = {i["id"]: i["translation"] for i in res.data.get("items", []) if i.get("translation", "").strip()}
            demo_missing += len(set(res.data.get("missing_demo", [])))
            for h, text in chunk:
                if h in got:
                    done[h] = got[h]
        flags = sum(1 for h, t in done.items() if check_translation(strings[h], t, "zh", tgt, glossary))
        for f in valid:
            tr = done.get(short_hash(f.value, 12))
            f.translations = {**{k: v for k, v in f.translations.items() if k != tgt}, **({tgt: tr} if tr else {})}
        for r in self.case.risks:
            parts = {k: done[h] for k, text in (("title", r.title), ("description", r.description), ("action", r.recommended_action)) if (h := short_hash(text, 12)) in done}
            r.translations = {**{k: v for k, v in r.translations.items() if k != tgt}, **({tgt: parts} if parts else {})}
        self.store.write_json(self.case_id, cache_name, {"glossary_version": gv, "target_lang": tgt, "items": done})
        total, missing = len(strings), len(strings) - len(done)
        translated = len(done) - cached
        if not self.llm.is_model and missing and not translated:
            msg = (f"演示模式无预置译文：{missing} 条事实/风险文字未翻译，客户版将显示原文并标注（원문）；"
                   "用本机 Qwen 或 Claude 模式运行才会翻译")
            status = "skipped"
        else:
            msg = (f"事实与风险共 {total} 条不同文字：缓存命中 {cached}，翻译完成 {translated}，未翻译 {missing}"
                   + (f"（失败 {failed}）" if failed else "") + (f"；译文一致性检查提示 {flags} 条" if flags else ""))
            status = "ok" if not missing else "partial"
        self._log("translate", "翻译事实与风险", f"llm.translate[{self.llm.mode}]", self.case_id, msg, status=status, t0=t0, tin=tin, tout=tout)

    # ================================================================ 动作：案件级汇总
    def _act_build_view(self, _=None):
        t0 = time.time()
        for d in self.case.documents:  # 重复文件沿用主文件的分类（标记重复时主文件可能尚未分类）
            if d.duplicate_of:
                d.category = self.case.doc(d.duplicate_of).category
        view = build_case_view(self.case, self.store)
        self.store.write_json(self.case_id, "caseview.json", view)
        self._organize_copies()
        self.view_built = True
        self._log("summarize", "生成摘要/时间线数据", "caseview.build", self.case_id,
                  f"有效事实 {view['stats']['facts_valid']} 条（证据不足 {view['stats']['facts_insufficient']} 条已排除）；"
                  f"事件线 {len(view['events'])} 个；图表与报告读取同一份数据", t0=t0)
        self._record_round(view)

    def _record_round(self, view: dict):
        """保存本轮视图快照，并和上一轮比较：补上了哪些缺件、新增了哪些风险（补件前后对比的数据来源）。"""
        t0 = time.time()
        prev = self.case.rounds[-1] if self.case.rounds else None
        old = self.store.load_snapshot(self.case_id, prev.run_id) if prev else None
        diff = diff_views(old, view)
        self.store.save_snapshot(self.case_id, self.run_rec.run_id, view)
        old_ids = {d["doc_id"] for d in (old or {}).get("doc_summaries", [])}
        batches = [d.batch for d in self.case.documents if d.doc_id not in old_ids]
        batch = max(set(batches), key=batches.count) if batches else "reanalysis"
        self.case.rounds.append(RoundRecord(run_id=self.run_rec.run_id, batch=batch, mode=self.run_rec.mode, docs_added=diff["docs_added"], summary=diff))
        self._log("summarize", "对比上一轮", "rounds.diff", self.case_id,
                  f"第 {len(self.case.rounds)} 轮（{batch}）：新增文件 {len(diff['docs_added'])} 个，补上缺件 {len(diff['resolved_missing'])} 项，"
                  f"新增风险 {len(diff['new_risks'])} 项，不再成立的风险 {len(diff['resolved_risks'])} 项，新增事实 {diff['facts_added']} 条", t0=t0)

    def _organize_copies(self):
        """整理后的副本写入单独的 organized/ 目录；原件副本不动。"""
        out = self.store.case_dir(self.case_id) / "organized"
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        for d in self.case.documents:
            src = self.store.original_path(self.case_id, d.stored_name)
            if d.duplicate_of:
                sub, name = "_重复文件", d.stored_name
            elif not d.is_active():
                sub, name = "_待人工处理", d.stored_name
            else:
                sub, name = CATEGORY_LABELS.get(d.category, "其他"), d.suggested_name or d.stored_name
            sub = safe_filename(sub)  # 类别名用作文件夹名，不能含路径分隔符
            (out / sub).mkdir(exist_ok=True)
            shutil.copyfile(src, out / sub / name)
