# Kroll 尽调 Agent 6 步改造 · 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal：** 把 doc_agent 改成按《Kroll 企业尽调 AI Agent 流程》6 步组织的演示系统。包括：
- 中→韩翻译；
- 默认用本机 Qwen；
- 用 qwen3-embedding 做专家匹配 RAG；
- 两级审批、立项和案例沉淀；
- 打开页面即可看到预计算好的结果。

**Architecture：** 沿用现有的有状态 Agent（`docagent/agent.py`）、引用校验和 caseview 单一数据源。
- **新增模块**：模型接入（Ollama）、分析（缺件 / 风险 / 关系图 / 时间轴）、补件轮次、阅读器 HTML、RAG、审批流。
- **界面**：Streamlit 拆成 `ui/` 下每步一个文件，`app.py` 只负责外壳和步骤条。

**Tech Stack：** Python 3.12、Streamlit 1.68、pydantic 2、PyMuPDF、python-docx、tesseract、numpy、scikit-learn（用于 TF-IDF 后备）、Ollama HTTP API（Python 标准库 `urllib`）、graphviz（`st.graphviz_chart`）、plotly、pytest。

**Spec：** `docs/specs/2026-12-02-kroll-dd-agent-redesign-design.md`

**说明：** 项目目录不是 git 仓库，用户也没有要求提交，所以各任务不含 commit 步骤；每个任务以"测试通过"作为结束。
- 测试命令统一为：`cd doc_agent && .venv/bin/python -m pytest -q`
- `tests/conftest.py` 提供 `tmp_settings` 和 `store` fixture（每个测试用独立的 `DATA_DIR` 临时目录），以及 `make_case()` / `make_fact()` 构造函数，在 Task 1 中创建。

## Global Constraints

- **运行时联网范围**：只访问本机 Ollama（默认 `http://localhost:11434`）和可选的 Claude API；不从 CDN 加载任何脚本。
- **默认模型**：对话 `qwen3-vl:8b-instruct`，向量 `qwen3-embedding:0.6b`。
- **运行模式**：`demo`（演示规则）、`ollama`（本机 Qwen，界面默认）、`claude`（`real` 作为兼容别名）。
- **失败处理**：模型调用失败时，绝不静默改用演示规则；运行记录中写明失败原因。
- **6 步标题**（逐字使用）：
  1. ① 客户上传资料 / 고객 자료 업로드
  2. ② Agent 自动处理 / Agent 자동 처리
  3. ③ 补件与分析 / 자료 보완 및 분석
  4. ④ RAG 专家匹配 / RAG 전문가 매칭
  5. ⑤ 人工审批 / 사람의 승인
  6. ⑥ 执行与沉淀 / 수행 및 지식 축적
- **侧栏声明**（逐字）："Kroll 的调查与尽职调查业务为公开信息；以上 AI Agent 流程是结合其业务特点设计的概念方案，并非声称 Kroll 已实际部署该系统。演示资料中的公司、人员均为虚构。"
- **结果来源标签**：每条结果都要标明由谁生成。`BaseLLM.provider_label` 的取值为：
  - "演示规则（非模型）"
  - "本机 Qwen（{model}）"
  - "Claude API（{model}）"
- **翻译方向**：韩文文件译成 `case.internal_language`（默认 zh）；中文、英文和中英混合文件译成 `case.client_language`（默认 ko）；语言未识别的文件不翻译。
- **报告**：内部版用中文，客户版用韩文。默认是草稿，只有两级审批都有效且合伙人结论为"接案"时，才标为已审核。
- **第 ⑥ 步页面**必须出现这句话（逐字）："案例库变大让检索可以召回更多经验，不是模型训练。"
- **费率**：必须注明"仅为示意的虚构费率"。
- **风险文案**：不写"违法"，不引用法律条文；每条风险都标注"需人工核验"。
- **证据**：只有 verified 或 corrected 的事实，才能进入摘要、风险证据、关系图、时间轴和报告正文。
- **素材**：不用 Kroll 的 logo；公司、人名、案号全部虚构。

## Review Focus

1. **本机 Ollama 没启动，或模型没下载时选了"本机 Qwen"**：运行记录显示 `ollama_unreachable` 或 `model_not_found`，侧栏标红，不产生任何演示结果。由 Task 2 测试 `test_unreachable_is_fatal`、`test_model_missing_is_fatal` 覆盖。
2. **文档正文里含有 `<script>`、HTML 或 Markdown**：阅读器按纯文本显示，不执行。由 Task 6 测试 `test_reader_escapes_html` 覆盖。
3. **新建的空白案件（没有文件、没有事实）**：6 个步骤页面都显示空状态，不报错。由 Task 10 测试 `test_steps_render_on_empty_case` 覆盖。
4. **审批之后又补件、重跑了 Agent**：两级审批显示"审批已失效"，报告退回草稿，未重新审批前不能立项。由 Task 8 测试 `test_rerun_invalidates_approvals` 覆盖。
5. **利益冲突记录用英文名写卖方，而案件里是中文名**：通过术语表别名仍能识别并排除。由 Task 7 测试 `test_conflict_alias_excluded` 覆盖。

---

### Task 1: 韩文支持、翻译方向、中韩术语表

**Files:**
- Modify:
  - `docagent/textutil.py`（语言识别、韩文金额/日期/否定）
  - `docagent/models.py`（`Lang` 加 `"ko"`，`Case` 的语言字段）
  - `docagent/translation.py`（`translation_target`，`check_translation` 通用化）
  - `docagent/templates.py`（术语表加 `ko` 列，加 `glossary_pairs`）
  - `config/glossary_default.csv`（重写为 `zh,en,ko,type,note`）
- Create: `tests/conftest.py`，`tests/test_lang_ko.py`

**Interfaces:**
- Produces：
  - `detect_lang(text) -> "zh"|"en"|"ko"|"mixed"|"unknown"`
  - `detect_doc_lang(...)` 增加 `"ko"`
  - `translation_target(doc_lang: str, case: Case) -> Optional[str]`
  - `glossary_pairs(glossary: list[dict], src: str, tgt: str) -> list[tuple[str, str]]`
  - `Case.client_language: Literal["ko","zh","en"] = "ko"`，`Case.internal_language: Literal["zh","ko","en"] = "zh"`
  - 删除 `Case.target_language`。旧的 case.json 中多出的字段由 pydantic 忽略。`agent._act_translate`、`caseview`、`reports` 改用 `translation_target`。
  - `LANG_LABELS["ko"] = "韩文"`

- [ ] **Step 1：写失败的测试** `tests/test_lang_ko.py`

```python
def test_detect_korean():
    assert detect_lang("중국 제조기업 인수 실사 요청") == "ko"
    assert detect_lang("上海恒远智能科技有限公司") == "zh"
    assert detect_doc_lang(["조사 범위는 지분, 재무, 소송입니다", "회사명 상하이 항위안"]) == "ko"

def test_translation_direction():
    c = make_case()
    assert translation_target("ko", c) == "zh"
    assert translation_target("zh", c) == "ko" and translation_target("en", c) == "ko"
    assert translation_target("mixed", c) == "ko" and translation_target("unknown", c) is None

def test_korean_numbers_match_chinese():
    amt = lambda s: {x for x in numbers_in(s) if x.startswith("AMT:")}
    assert amt("人民币5,000万元") == amt("5,000만 위안") == {"AMT:50000000.00"}
    assert amt("1억 2,800만 위안") == {"AMT:128000000.00"}
    assert "DATE:2026-04-30" in numbers_in("2026년 4월 30일까지")

def test_korean_negation_and_glossary_flags():
    assert "否定表达可能丢失" in check_translation("乙方未支付价款", "을은 대금을 지급하였다", "zh", "ko", [])
    assert not any("否定" in f for f in check_translation("乙方未支付价款", "을은 대금을 지급하지 않았다", "zh", "ko", []))
    g = [{"zh": "先决条件", "en": "conditions precedent", "ko": "선행조건", "type": "term", "note": ""}]
    assert any("선행조건" in f for f in check_translation("先决条件已满足", "전제조건이 충족되었다", "zh", "ko", g))
```

- [ ] **Step 2：运行**，预期全部失败（缺少 `"ko"` / `translation_target`）。
- [ ] **Step 3：实现**
  - **语言识别**：新增 `HANGUL_RE = [가-힣]`。韩文字数 ≥ 2 且 ≥ 2×(汉字数 + 拉丁字母数/5) 时判为 `ko`；`detect_doc_lang` 按字数加权，任一语言占比 ≥ 0.8 即判为该语言。
  - **币种和数量单位**：`CURRENCY_ALIASES` 增加 `위안/인민폐→CNY`、`원→KRW`、`달러→USD`；`SCALE_MULT` 增加 `만→1e4`、`억→1e8`。新增金额模式：数字 + 可选单位 + `위안|원|달러`，以及"억 + 만"的组合写法。
  - **日期**：`DATE_PATTERNS` 增加 `(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일`。
  - **否定**：`has_negation(text, "ko")` 使用 `NEG_KO = 않|없|못|아니|미지급|미제출|미이행|불가`。
  - **术语核对**：`check_translation` 改为通过 `glossary_pairs` 取术语对；术语表中目标语言那一列为空的行跳过。
  - **术语表**：重写 `glossary_default.csv`，至少包含以下行：甲方/갑、乙方/을、人民币/위안(CNY)、注册资本/등록자본、法定代表人/법정대표자、股权质押/지분 질권、营业执照/영업집조(사업자등록증)、判决书/판결문、行政处罚/행정처분、审计报告/감사보고서、保留意见/한정의견、先决条件/선행조건、关联交易/특수관계자 거래，以及样例中各家公司的中、英、韩名称（type=company）。
- [ ] **Step 4：运行** `pytest tests/test_lang_ko.py -q`，预期 PASS；`scripts/run_demo_pipeline.py` 暂时允许失败，Task 3 会替换它。

---

### Task 2: 模型接入层（Ollama Qwen + 统一提示词）

**Files:**
- Create:
  - `docagent/llm/prompts.py`（`PromptedLLM`、SYSTEM、`render_blocks`、`LANG_NAME`）
  - `docagent/llm/ollama.py`
  - `scripts/check_ollama.py`
  - `tests/test_ollama_llm.py`
- Modify:
  - `docagent/llm/real.py`（`AnthropicLLM(PromptedLLM)`，只保留 `_call`）
  - `docagent/llm/base.py`
  - `docagent/llm/schemas.py`
  - `docagent/config.py`
  - `docagent/agent.py`：所有 `mode == "real"` 改为 `self.llm.is_model`
  - `docagent/models.py`：`AgentRun.mode` 和 `Document.analysis_mode` 的取值改为 `demo / ollama / claude`
  - `docagent/llm/demo.py`（新增的两个任务方法）

**Interfaces:**
- Produces：
  - `BaseLLM.is_model: bool`
  - `BaseLLM.provider_label: str`
  - `BaseLLM.risk_clues(doc_meta: dict, blocks: list[TextBlock]) -> LLMResult`，其 `data={"clues":[{"dimension","title","block_id","quote","follow_up"}]}`
  - `BaseLLM.expert_reasons(query: str, candidates: list[dict]) -> LLMResult`，其 `data={"items":[{"employee_id","reasons":[{"text","record_id"}]}]}`
  - `PromptedLLM._call(user: str, out_model: type[BaseModel], max_tokens: int | None = None) -> LLMResult`（抽象方法）
  - `OllamaLLM(settings)`，`mode = "ollama"`
  - `ollama_status(settings) -> dict(reachable: bool, models: list[str], chat_model_ok: bool, embed_model_ok: bool, error: str)`
  - `get_llm(settings, mode)` 支持 `demo / ollama / claude / real`
  - `Settings` 新增：
    - `ollama_url = "http://localhost:11434"`
    - `ollama_model = "qwen3-vl:8b-instruct"`
    - `ollama_embed_model = "qwen3-embedding:0.6b"`
    - `ollama_num_ctx = 16384`
    - `ollama_timeout_s = 600`
    - `translate_chunk_chars` 默认值改为 1500，`extract_chunk_chars` 默认值改为 6000
  - `FATAL_LLM` 增加 `"ollama_unreachable"`
  - `schemas.py` 新增 `RiskClueOut`、`ExpertReasonsOut`、`OcrOut(lines: list[str])`
  - `LANG_NAME` 增加 `"ko": "한국어（韩文）"`
  - `BaseLLM.ocr_image(png: bytes) -> LLMResult`，其 `data={"lines": [...]}`
    - `OllamaLLM` 通过 `/api/chat` 的 `images`（base64）调用 qwen3-vl 实现
    - `DemoLLM` 和 `AnthropicLLM` 抛 `LLMError("not_supported")`
  - Agent 的 OCR 后备：满足以下任一条件，且 `llm.is_model` 时，改用 `llm.ocr_image` 识别：
    - `_act_ocr_pdf_page` 或图片解析遇到 `OCRUnavailable`；
    - tesseract 识别出的文字少于 20 个字符。
    - 识别结果存为文本块：`source="ocr"`、`parse_method` 后缀 `+ocr_qwen_vl`；日志写明"tesseract 不可用/文字过少 → 改用 qwen3-vl 识图"。

- [ ] **Step 1：写失败的测试** `tests/test_ollama_llm.py`。用 `http.server.ThreadingHTTPServer(("127.0.0.1", 0))` 起一个桩服务，按队列返回响应并记录收到的请求。

```python
def test_classify_sends_schema_and_parses(ollama_stub):
    ollama_stub.queue(200, {"message": {"content": json.dumps({"category": "contract", "confidence": 0.9,
        "template": "contract", "reason": "协议", "language": "zh"})}, "prompt_eval_count": 50, "eval_count": 20, "done_reason": "stop"})
    r = OllamaLLM(settings_for(ollama_stub)).classify("a.docx", ".docx", "股权转让协议")
    body = ollama_stub.requests[-1]
    assert ollama_stub.paths[-1] == "/api/chat" and body["stream"] is False
    assert body["format"]["type"] == "object" and body["options"]["temperature"] == 0
    assert r.data["category"] == "contract" and r.input_tokens == 50 and r.output_tokens == 20

def test_invalid_json_retries_with_correction(ollama_stub): ...
    # 第一次 content="不是JSON"，第二次合法 → r.attempts == 2
    # 第二次请求的 messages 角色依次为 ["system","user","assistant","user"]
def test_model_missing_is_fatal(ollama_stub):  # 桩返回 404 {"error":"model 'x' not found"} → LLMError.kind == "model_not_found"
def test_unreachable_is_fatal():  # ollama_url="http://127.0.0.1:1" → LLMError.kind == "ollama_unreachable"
def test_get_llm_modes(tmp_settings):
    assert get_llm(tmp_settings, "demo").is_model is False
    assert isinstance(get_llm(tmp_settings, "ollama"), OllamaLLM)
    # 没有密钥时 get_llm(…, "real") 抛出 LLMError，kind == "no_api_key"
def test_ocr_image_sends_base64_image(ollama_stub):
    # 桩返回 {"lines": ["营业执照", "注册资本 人民币5,000万元"]}
    # → 请求的 messages[-1]["images"] 长度为 1，r.data["lines"][1] 含 "5,000万"
def test_agent_ocr_falls_back_to_vl_when_tesseract_missing(store, ollama_stub):
    # tesseract_cmd="no-such-binary"，案件里有 1 张 png
    # → 文件 parse_method 含 "ocr_qwen_vl"，且有文本块
def test_agent_stops_on_ollama_unreachable(store, tmp_settings):
    # 案件有 1 份 txt，mode=ollama，地址指向不可达端口
    # → run.status == "failed"，且事实里不出现 origin == "demo_rules"
```

- [ ] **Step 2：运行**，预期 FAIL（`OllamaLLM` 未定义）。
- [ ] **Step 3：实现**
  - **`OllamaLLM._call`**：
    - 请求：POST `/api/chat`，参数 `{"model","messages":[system,user,…],"stream":false,"format":strict_schema(out_model),"options":{"temperature":0,"num_ctx":N}}`。
    - Token 统计：`prompt_eval_count` 和 `eval_count` 计入 token。
    - 截断：`done_reason == "length"` 时抛 `LLMError("truncated", retryable=True)`。
    - 校验失败：追加 assistant 原文和一条纠正消息后重试，最多重试 `llm_max_retries` 次。
    - 错误映射：`URLError` / 连接被拒 → `ollama_unreachable`；HTTP 404 或错误文本含 "not found" → `model_not_found`；`socket.timeout` 可重试，用尽后抛 `exhausted`。
  - **`PromptedLLM`**：把 real.py 中各任务的提示词搬过来；`translate` 使用 `glossary_pairs`。
  - **`DemoLLM` 的两个新方法**：`risk_clues` 返回 `{"clues": []}`，并附说明"演示模式不提出模型风险线索"；`expert_reasons` 返回 `{"items": []}`。
  - **`scripts/check_ollama.py`**：真实冒烟检查，依次做 `ollama_status`、分类一段短文、把一句中文译成韩文、对两段文本做 embed，分别打印 PASS/FAIL 和耗时。
- [ ] **Step 4：运行** `pytest tests/test_ollama_llm.py -q`，预期 PASS。再运行 `.venv/bin/python scripts/check_ollama.py`，预期 4 项都是 PASS（需要本机 Ollama 在运行）。

---

### Task 3: 新场景——类别、模板、尽调清单、样例案卷、演示规则

**Files:**
- Modify:
  - `docagent/models.py`：`Category` 增加 `litigation / compliance / client_request`，中文标签依次为"诉讼文书 / 行政·合规文件 / 客户调查需求"
  - `docagent/templates.py`
  - `docagent/llm/schemas.py`：`FactOut` 增加 `dimension`、`opinion`、`case_ref`
  - `docagent/agent.py`：`_store_facts` 的 normalized 字段加入这三个
  - `docagent/llm/demo.py`
- Create:
  - `config/checklist_cn_target_acquisition.json`
  - `samples/generate_kroll_case.py`（可复用 `generate_samples.py` 中的 PDF/DOCX/扫描件生成函数；需要的话先抽到 `samples/_gen_utils.py`）
  - `samples/case_hengyuan/expected.json`（由生成脚本写出）
  - `tests/test_pipeline_demo.py`
- Modify：`scripts/run_demo_pipeline.py`，改用新案卷，检查项来自 expected.json

**Interfaces:**
- Produces：
  - `FIELD_LABELS` 增加：`case_ref`=案号/文号，`outcome`=判决/处罚结果，`scope`=调查范围/要求，`risk_clue`=风险线索
  - `DATE_TYPES` 增加：`judgment`=判决日期，`penalty`=处罚日期，`equity_change`=股权变更，`pledge`=质押登记
  - `AMOUNT_TYPES` 增加：`judgment_amount`=判决金额，`fine`=罚款，`guarantee`=担保金额，`contract_value`=合同金额，`related_party`=关联交易金额
  - normalized 新增字段：
    - `dimension ∈ {equity, finance, operation, litigation, compliance}`
    - `opinion ∈ {unqualified, qualified, adverse, disclaimer}`
  - `TEMPLATES` 新增 `litigation`、`compliance`、`client_request`；`contract`、`financial`、`entity_cert` 的字段里加上 `risk_clue`
  - `SCENARIOS["cn_target_acquisition"]` 作为默认场景（`Case.scenario` 的默认值）
  - `ChecklistItem` 增加 `keywords_all: list[str]`；`ChecklistStatus` 增加 `"expired"`，标签为"已过期"
  - `generate(out_dir: Path) -> dict`：生成 `initial/`、`supplement/` 和 `expected.json`，返回 expected 的内容

**样例内容**（spec §5，全部虚构）：

| 批次 | 文件 | 要点 |
|---|---|---|
| initial | `조사요청서_한빛인베스트먼트.docx` | 韩文；调查范围覆盖 5 个维度 |
| initial | `营业执照_恒远科技_扫描件.pdf` | 扫描件；注册资本 5,000 万元；法定代表人 张伟明 |
| initial | `公司章程_恒远科技.docx` | 注册资本 6,000 万元；法定代表人写作"张维明" |
| initial | `公司章程_恒远科技(副本).docx` | 重复件 |
| initial | `股东名册_恒远科技.png` | 远桥 60%、恒信 25%、员工持股平台 15% |
| initial | `审计报告_FY2024_恒远科技.pdf` | 营业收入 3.2 亿元；保留意见 |
| initial | `管理层情况说明_2025.docx` | 写的 2024 营业收入为 3.5 亿元 |
| initial | `高新技术企业证书.pdf` | 有效期至 2026-10-31 |
| initial | `Supply_Agreement_Hengyuan_Nordic.pdf` | 英文；USD 合同金额；控制权变更条款 |
| initial | `民事判决书_(2025)沪0115民初12345号.pdf` | 判决支付人民币 1,280 万元 |
| initial | `行政处罚决定书_沪环罚〔2025〕88号.pdf` | 罚款 45 万元 |
| initial | `董事会决议_扫描.pdf` | 损坏文件 |
| supplement | `审计报告_FY2025_恒远科技.pdf` | — |
| supplement | `对外担保及股权质押说明.docx` | 远桥持有的 60% 已质押给某银行 |
| supplement | `关联交易说明.docx` | 关联采购占比 35% |

**清单**：K01–K11 依次为营业执照、章程、股东名册、FY2024 审计报告、FY2025 审计报告、重大合同、诉讼情况、行政处罚/合规、担保与质押说明、关联交易说明、客户调查需求书。FY2024 和 FY2025 两项用 `keywords_all` 区分。

**expected.json**：
- `missing_after_initial = ["K05","K09","K10"]`
- `missing_after_supplement = []`
- `inconsistencies = ["registered_capital","legal_rep","revenue_2024"]`
- `expired = ["高新技术企业证书"]`
- `risks_after_supplement` 包含 `R-PLEDGE`、`R-LIT`、`R-PEN`、`R-AUD`、`R-COC`、`R-RPT`

- [ ] **Step 1：写失败的测试** `tests/test_pipeline_demo.py`。用 module 级 fixture 调用 `generate(tmp)`，再用 DemoLLM 跑第一批。

```python
def test_demo_rules_classify_new_categories(demo_initial_case):
    cats = {d.original_name: d.category for d in demo_initial_case.documents}
    assert cats["民事判决书_(2025)沪0115民初12345号.pdf"] == "litigation"
    assert cats["行政处罚决定书_沪环罚〔2025〕88号.pdf"] == "compliance"
    assert cats["조사요청서_한빛인베스트먼트.docx"] == "client_request"

def test_demo_rules_extract_key_facts(demo_initial_case):
    norm = [(f.field, f.normalized) for f in demo_initial_case.facts if f.evidence_status != "insufficient"]
    assert any(n.get("amount_type") == "registered_capital" and n.get("amount") == 60_000_000 for _, n in norm)   # 章程
    assert any(n.get("amount_type") == "judgment_amount" and n.get("amount") == 12_800_000 for _, n in norm)
    assert any(n.get("amount_type") == "fine" and n.get("amount") == 450_000 for _, n in norm)
    assert any(f == "case_ref" for f, _ in norm)
    assert any(n.get("opinion") == "qualified" for _, n in norm)
    assert any(n.get("dimension") == "operation" for f, n in norm if f == "risk_clue")  # 控制权变更条款

def test_korean_request_doc_detected_as_ko(demo_initial_case):
    d = next(d for d in demo_initial_case.documents if d.original_name.startswith("조사요청서"))
    assert d.language == "ko" and d.translation.target_lang == "zh"
```

- [ ] **Step 2：运行**，预期 FAIL。
- [ ] **Step 3：实现**
  - 生成器和清单。
  - DemoLLM 的分类规则：判决书 → litigation；行政处罚决定书 → compliance；含 조사/요청 → client_request；审计报告 → financial；证书 → entity_cert。
  - DemoLLM 的正则抽取：注册资本、法定代表人、案号/文号、判决金额（"支付…元"）、罚款、保留意见、质押（risk_clue / equity）、change of control（risk_clue / operation）、关联采购占比（risk_clue / finance，`percent`）、营业收入（含期间）、"有效期至"。
  - 旧的 Aurora 规则保留，避免已有行为退化；Aurora 样例本身不再作为默认。
- [ ] **Step 4：运行** `pytest tests/test_pipeline_demo.py -q`，预期 PASS。

---

### Task 4: 分析——缺件、风险规则（含跨文件一致性）、关系图、时间轴事件

**Files:**
- Create:
  - `docagent/checklist.py`
  - `docagent/risks.py`
  - `docagent/graph.py`
  - `config/risk_rules_demo.json`
  - `tests/test_checklist.py`、`tests/test_risks.py`、`tests/test_graph.py`
- Modify:
  - `docagent/models.py`：`RiskFinding` 增加 `dimension: Literal["equity","finance","operation","litigation","compliance","general"] = "general"` 和 `origin: Literal["rule","model"] = "rule"`；`category` 改为 `str`
  - `docagent/agent.py`（新动作）
  - `docagent/caseview.py`（新数据段）

**Interfaces:**
- Produces：
  - `evaluate_checklist(case: Case, cfg: dict, doc_text: dict[str, str]) -> list[ChecklistItem]`
    - `doc_text` 的内容是：doc_id → 文件名加正文前 2000 字
  - `detect_risks(case: Case, valid_facts: list[ExtractedFact], checklist: list[ChecklistItem], cfg: dict) -> list[RiskFinding]`
    - `risk_id = f"{rule_id}-{short_hash(key, 8)}"`，同一问题重跑后 ID 不变
  - `build_graph(case: Case, valid_facts: list[ExtractedFact], aliases: dict[str, str]) -> dict`
    - 返回结构：`{"nodes":[{"id","label","kind"}], "edges":[{"src","dst","label","risk":bool}]}`
    - `kind` 取值：company / person / authority / court
  - `to_dot(graph: dict) -> str`
  - caseview 新增键：
    - `checklist`
    - `risks`（字典列表，含 sources）
    - `risk_counts`（形如 `{dimension: {severity: n}}`）
    - `graph`
    - `events`：每项含 `date`、`kind`、`icon`、`title`、`doc_id`、`doc_name`、`fact_id`、`risk: bool`、`sources`
    - `stats.missing_required`
  - Agent 动作顺序：抽取 → repair_citations → `check_missing` → `risk_clues`（逐文件，仅当 `llm.is_model`）→ `detect_risks` → `translate_facts`（Task 9）→ `build_view`。每个动作都有日志，并用 `self.done_actions: set[str]` 防止重复执行。
  - `risk_clues` 产出的线索：经 `citations.verify_source` 核实后，存为 `field="risk_clue"`、`fact_type="model_inference"` 的事实；核实不了的丢弃，并在日志里写明数量。

**规则**（阈值写在 `config/risk_rules_demo.json`，文件中注明"演示配置"）：

| 规则 | 维度 | 等级 / 说明 |
|---|---|---|
| R-EXP | compliance | 证照到期日早于核对日期：高 |
| R-INC-CAP | equity | 不同文件中的注册资本不一致：中 |
| R-INC-REP | equity | 法定代表人姓名规范化后仍不同：中 |
| R-INC-REV | finance | 同一期间的营业收入差异超过 1%：中 |
| R-LIT | litigation | 判决金额 ≥ 10,000,000 CNY 为高，否则为中 |
| R-PEN | compliance | 有罚款：≥ 1,000,000 为高，否则为中 |
| R-PLEDGE | equity | 质押：高 |
| R-AUD | finance | 审计意见不是 unqualified：高 |
| R-COC | operation | 控制权变更条款：中 |
| R-RPT | finance | 关联交易占比 ≥ 30%：中 |
| R-MISS | general | 每个必需但缺失的清单项：中 |
| R-MODEL | 按线索的维度 | 模型线索，必须有核实过的出处：低 |

- 所有风险标题都用"需核验…"的句式，`recommended_action` 写具体的跟进事项。

- [ ] **Step 1：写失败的测试**（用 `make_case` / `make_fact` 直接构造事实，不依赖抽取）

```python
def test_checklist_missing_and_expired():  # 有 K01 营业执照；没有 FY2025 → K05 missing；证照过期 → 对应项 status "expired"
def test_checklist_keywords_all_distinguishes_years():  # 只有 "审计报告_FY2024" → K04 provided，K05 missing
def test_registered_capital_inconsistency():  # 5000万 vs 6000万 → 有一条 R-INC-CAP，两条 sources 来自两份文件
def test_litigation_severity_threshold():  # 12,800,000 → high；3,000,000 → medium
def test_insufficient_facts_never_create_risks():  # evidence_status="insufficient" 的质押事实 → 没有 R-PLEDGE
def test_risk_ids_stable_across_runs():  # 同样输入调用两次 detect_risks → risk_id 集合相同
def test_graph_equity_and_pledge_edge():
    g = build_graph(case, facts, {})
    assert {"src": "杭州远桥投资合伙企业（有限合伙）", "dst": "上海恒远智能科技有限公司"} .items() <= ...  # 存在 60% 的边
    assert any(e["risk"] and "质押" in e["label"] for e in g["edges"])
    assert to_dot(g).startswith("digraph")
def test_events_mark_risk_dates():  # judgment / penalty / 已过期的 expiry 事件 → risk=True；成立日期 → risk=False
```

- [ ] **Step 2：运行**，预期 FAIL。
- [ ] **Step 3：实现**上面的接口。在 `tests/test_pipeline_demo.py` 追加一条：在初批 demo 案件上，view 的 checklist 中缺失项等于 `expected.missing_after_initial`，且风险中包含 R-INC-CAP、R-INC-REP、R-INC-REV、R-EXP、R-LIT、R-PEN、R-AUD、R-COC。
- [ ] **Step 4：运行** `pytest -q`，预期 PASS。

---

### Task 5: 补件轮次、前后对比、补件请求函

**Files:**
- Create：`docagent/rounds.py`、`docagent/letters.py`、`tests/test_rounds.py`
- Modify:
  - `docagent/storage.py`：增加 `save_snapshot(case_id, run_id, view)`、`load_snapshot(case_id, run_id) -> dict | None`
  - `docagent/models.py`：增加 `RoundRecord(run_id, batch, at, mode, docs_added: list[str], summary: dict)`，`Case.rounds: list[RoundRecord]`
  - `docagent/agent.py`：`build_view` 之后保存快照，并追加一条 RoundRecord

**Interfaces:**
- Produces：
  - `diff_views(old: dict | None, new: dict) -> dict`，键为：
    - `resolved_missing` / `new_missing`：清单项名称列表
    - `new_risks` / `resolved_risks`：风险标题列表
    - `facts_added`：int
    - `docs_added`：list[str]
  - `render_supplement_request(case: Case, view: dict, lang: Literal["zh","ko"]) -> str`
    - 输出 Markdown，列出缺失项和过期项（名称加说明）
    - 中文标题"补充资料请求函（草稿）"；韩文标题"자료 보완 요청서（초안）"
    - 结尾注明"草稿，未发送" / "초안 · 미발송"

- [ ] **Step 1：写失败的测试**

```python
def test_diff_views_resolved_and_new():  # 构造的旧/新 view：K09 从 missing 变成 provided，新增 R-PLEDGE → 两者分别出现在 resolved_missing 和 new_risks
def test_first_round_diff_against_none():  # old=None → resolved_missing == []，facts_added 等于新的事实数
def test_letter_lists_missing_items_both_languages():  # zh 版含"对外担保与股权质押说明"；ko 版含"자료 보완 요청서"和"초안"
```

追加到 `tests/test_pipeline_demo.py`：

```python
def test_supplement_round_resolves_and_adds_pledge(demo_two_round_case, expected):
    last = demo_two_round_case.rounds[-1].summary
    assert set(last["resolved_missing"]) >= {"FY2025 审计报告", "对外担保与股权质押说明", "关联交易说明"}
    assert any("质押" in t for t in last["new_risks"])
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行** `pytest -q`，预期 PASS。

---

### Task 6: 阅读器（全文左右对照 + 标注）

**Files:**
- Create：`docagent/reader.py`、`tests/test_reader.py`

**Interfaces:**
- Produces：
  - `Mark` 数据类，字段为 `block_id, quote, kind, fact_id, label, value, status, location`
    - `kind ∈ {party, date, amount, equity, risk, other}`
  - `marks_for_doc(view: dict, doc_id: str) -> list[Mark]`：标注来自 `doc_summaries` 的已核实事实，以及该文件的风险证据
  - `build_reader_html(doc_name: str, blocks: list[TextBlock], translation: dict, marks: list[Mark], src_lang: str, tgt_lang: str) -> str`
    - `translation` 就是 `store.load_translation()` 的返回值
    - 输出自包含的 HTML，CSS 和 JS 都是内联的，不引用外部资源

**HTML 要求**：
- **布局**：每个文本块占一行，左边原文、右边译文，用 CSS grid；鼠标悬停时整行高亮。
- **表格**：同一张表（`table_pos` 中的"表N"相同）的单元格，在左右两边都渲染成结构相同的 `<table>`。
- **标注**：先对原文转义，再在转义后的文本里查找转义后的摘录，套上 `<mark class="k-{kind}" data-fid=…>`。与已有标注重叠的跳过。
- **侧边卡片**：点击标注后显示字段名、值、核实状态、位置和摘录。
- **工具条**：
  - 按类型显示/隐藏标注的开关；
  - "只看有问题的段落"：只显示有翻译一致性提示或风险标注的行；
  - 搜索框：过滤出包含该文字的行。
- **缺译文**：没有译文的行，右侧显示"未翻译（原因）"。

- [ ] **Step 1：写失败的测试**

```python
def test_reader_escapes_html():
    html = build_reader_html("x", [blk("b1", "<script>alert(1)</script>")], {}, [], "zh", "ko")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "<script>alert(1)" not in html
def test_mark_wraps_quote_and_carries_fact_id():  # 引文 "人民币1,280万元" → 输出含 data-fid="F1"，且 mark 内文本就是该引文
def test_missing_translation_shown():  # translation={} → 输出含 "未翻译"
def test_table_cells_render_as_table():  # 两个 table_pos 为 "表1 第1行 第1列" / "表1 第1行 第2列" 的文本块 → 输出含 "<table"
def test_flag_rows_marked_for_filter():  # 有一致性提示的段落所在行带 data-flagged="1"
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行**，预期 PASS。

---

### Task 7: RAG 专家匹配

**Files:**
- Create：`docagent/rag.py`、`samples/generate_talent.py`、`samples/talent/experts.json`、`samples/talent/case_library.json`、`tests/test_rag.py`
- Modify：`docagent/models.py`：`TalentRecommendation` 增加 `title: str`、`score_parts: dict[str, float]`

**Interfaces:**
- Consumes：`BaseLLM.expert_reasons`（Task 2）、`entity_aliases`（caseview）、`normalize_entity_name`
- Produces：
  - `TalentStore(root: Path)`：
    - `ensure_seeded(seed_dir: Path)`：把 `samples/talent/*.json` 复制到 `<DATA_DIR>/talent/`，已存在则不覆盖
    - `experts() -> list[dict]`、`cases() -> list[dict]`
    - `add_case(card: dict) -> str`（返回 LIB-id）
    - `append_feedback(rec: dict)`：写入 `feedback.jsonl`
  - `Embedder` 协议：`name: str`，`embed(texts: list[str]) -> np.ndarray`（每行 L2 归一化）
    - `OllamaEmbedder(settings)`：调用 `/api/embed`，`name = "qwen3-embedding:0.6b（Ollama 本地向量）"`
    - `TfidfEmbedder()`：`name = "TF-IDF 字符 n-gram（非语义向量，后备）"`
  - `get_embedder(settings) -> Embedder`：Ollama 可用、且 embed 模型存在时返回 Ollama 版，否则返回 TF-IDF；后者会在结果的 notes 里写明原因
  - `MatchCriteria(BaseModel)`：
    - `weights = {"similarity": .5, "experience": .2, "language": .2, "load": .1}`
    - `require_languages = ["ko", "zh"]`
    - `max_load = 90`
    - `top_k = 5`（限制在 3–5）
  - `build_case_query(case: Case, view: dict) -> str`
  - `match_experts(case, view, store: TalentStore, embedder: Embedder, criteria: MatchCriteria, llm: BaseLLM | None, aliases: dict) -> TalentMatchResult`
    - 向量索引缓存在 `talent/index.npz`，缓存键为 `sha(embedder.name + 全部文本)`
    - `method = f"{embedder.name} 向量检索 + 规则重排"`

**人才数据**（虚构，由 generate_talent.py 确定性生成）：
- 30 位专家：`employee_id, name, title(Partner/Director/Manager/Analyst), office, languages, industries, jurisdictions, certifications, load, profile, project_ids, conflicts:[{entity, role, year}]`
- 至少包含：
  - 1 人曾代理"Hangzhou Yuanqiao Investment Partnership"（英文名）；
  - 1 人曾代理恒远的诉讼对方；
  - 4 位懂韩语、做过中国并购尽调的专家；
  - 2 位负载 ≥ 95 的专家。
- 20 个已脱敏案例：`case_id, year, type, industry, jurisdiction, dimensions, summary, team`

- [ ] **Step 1：写失败的测试**（用 `TfidfEmbedder`，以及一个会统计调用次数的 `FakeEmbedder`）

```python
def test_conflict_alias_excluded():  # 案件主体为"杭州远桥投资合伙企业（有限合伙）"，别名表把它和英文名映射到同一个规范名
                                     # → 该专家出现在 excluded 中，原因含"曾代理"，且不在推荐列表里
def test_require_language_filters():  # 推荐的每个人都满足 {"ko","zh"} ⊆ languages
def test_weights_change_ranking():  # 把 load 权重设为 0.9 → 排第一的人变成负载最低的候选
def test_top_k_clamped():  # top_k=9 → 推荐 5 人；top_k=1 → 推荐 3 人
def test_reasons_must_cite_recalled_records():  # FakeLLM 返回一条有效 record_id、一条不存在的 → 只保留有效的那条
def test_template_reasons_without_model():  # llm=None → 每个推荐都有至少 1 条理由，且引用了召回到的记录
def test_index_cache_reused(tmp_path):  # 第二次 match 时，FakeEmbedder 只为查询调用 1 次
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行**，预期 PASS。

---

### Task 8: 两级审批、立项报价、脱敏沉淀

**Files:**
- Create：`docagent/workflow.py`、`config/rates_demo.json`、`tests/test_workflow.py`
- Modify:
  - `docagent/models.py`：`ApprovalDecision`、`QuoteLine`、`ProjectRecord`，以及 `Case.approvals: dict[str, ApprovalDecision]`、`Case.project: Optional[ProjectRecord]`
  - `docagent/reports.py`：`report_status` 改为依据审批结果

**Interfaces:**
- Produces：
  - `LEAD_CHECKS = ["需求范围清楚", "方法可行", "人员可配置", "工期可行"]`
  - `PARTNER_CHECKS = ["客户风险可接受", "无未解决的利益冲突", "预算合理", "商业价值充分"]`
  - `LEAD_DECISIONS = ["可行", "有条件可行", "不可行"]`
  - `PARTNER_DECISIONS = ["接案", "不接", "补充信息后再议"]`
  - `ApprovalDecision(role, decision, checks: dict[str, bool], note, by, at, fingerprint)`
  - `approval_inputs(case, view) -> dict`，键为 `lead`、`partner`；内容是自动汇总的范围、方法、推荐人员、工期、缺件和风险摘要、利益冲突结果、报价合计
  - `record_approval(store, case_id, role, decision, checks, note, by) -> Case`
    - 在负责人没有有效结论时提交合伙人审批，抛 `WorkflowError`
  - `approval_state(case, view) -> dict[role, {"status": "none"|"valid"|"invalidated", "decision": str}]`
  - `estimate_quote(team: list[dict], rates_cfg: dict) -> tuple[list[QuoteLine], float]`
  - `register_project(store, case_id, team_ids: list[str], by: str) -> ProjectRecord`
    - 要求合伙人结论为"接案"且有效，否则抛 `WorkflowError`
    - 项目编号 `project_code = f"DD-{year}-{case_id[-4:]}"`
  - `deidentify(case, view, glossary) -> dict`，返回 `{"card": …, "replacements": [{"from", "to"}]}`
  - `archive_case(store, talent_store, case_id, authorized: bool, by: str) -> str`
    - 返回 LIB-id
    - `authorized` 为 False 或尚未立项时抛 `WorkflowError`
- `rates_demo.json` 内容：
  - `{"currency": "KRW", "note": "仅为示意的虚构费率", "rates": {"Partner": 900000, "Director": 650000, "Manager": 450000, "Analyst": 250000}, "hours": {"Partner": 12, "Director": 40, "Manager": 80, "Analyst": 120}}`

- [ ] **Step 1：写失败的测试**

```python
def test_partner_blocked_before_lead():  # 先提交 partner → 抛 WorkflowError
def test_rerun_invalidates_approvals():  # 两级都通过后修改 view 指纹 → 两级都变为 "invalidated"；report_status 为 draft；register_project 抛错
def test_report_approved_only_with_accept():  # 合伙人结论"补充信息后再议" → report_status 仍为 draft
def test_quote_math():  # 团队 Partner 1 人 + Manager 1 人 → 合计 12*900000 + 80*450000 = 46,800,000
def test_deidentify_removes_names_and_ids():  # 卡片文本中不含目标公司名、"张伟明"、18 位信用代码和案号；replacements 非空
def test_archive_requires_authorization_and_adds_to_library():  # authorized=False 抛错；为 True 时 cases() 数量 +1，且该卡片在 match 中能被召回
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行**，预期 PASS。

---

### Task 9: 事实值翻译与韩文客户版报告

**Files:**
- Modify:
  - `docagent/models.py`：`ExtractedFact.translations: dict[str, str]`
  - `docagent/agent.py`：`_act_translate_facts`
  - `docagent/caseview.py`：每条事实带 `value_tr`
  - `docagent/reports.py`
- Create：`tests/test_reports.py`

**Interfaces:**
- Produces：
  - Agent 动作 `translate_facts`：把已核实事实的 value 按 `translation_target` 分批，交给 `llm.translate` 翻译成 `case.client_language`。DemoLLM 没有译文时，在日志里如实写"演示模式无预置译文"。
  - `render_html(case, view, kind: Literal["internal","client"], provider_label: str) -> str`；`render_markdown(...)` 参数相同。
    - **客户版**：
      - 全部韩文标签：`KO_LABELS` 字典，包括 고객용 실사 요약, 주요 리스크, 타임라인 等；
      - 事实值使用韩文译文；没有译文的，显示原文并加"（원문）"；
      - 不含证据不足项、内部说明、执行日志和审批意见。
    - **内部版**：
      - 中文；
      - 含缺件清单、各维度的风险及证据、补件轮次对比、审批状态和方法说明。

- [ ] **Step 1：写失败的测试**

```python
def test_client_report_is_korean_and_uses_translations():  # 输出含 "주요 리스크"；某条事实的 translations["ko"] 出现在输出中；不含"证据不足"
def test_client_report_marks_untranslated():  # 某条事实没有韩文译文 → 输出含 "（원문）"
def test_internal_report_has_checklist_risks_rounds():  # 含 "缺件清单"、"R-" 风险标题，以及"补件前后"
def test_provider_label_in_reports():  # 传入 provider_label="本机 Qwen（qwen3-vl:8b-instruct）" → 两个版本都显示该标签
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行**，预期 PASS。

---

### Task 10: 界面——6 步步骤条

**Files:**
- Rewrite：`app.py`，只保留外壳：侧栏、步骤条、按步骤分发
- Create:
  - `ui/__init__.py`
  - `ui/common.py`：`STEP_TITLES`、`AppCtx`、`step_header`、`summary_bar`、`show_source`（从旧 app.py 迁来）、`provenance_badge`
  - 每步一个文件：`ui/step1_upload.py`、`ui/step2_process.py`、`ui/step3_analysis.py`、`ui/step4_match.py`、`ui/step5_approval.py`、`ui/step6_execute.py`
  - `ui/report_dialog.py`
  - `tests/test_app.py`
- Modify：`docagent/viz.py`，增加 `events_overview(events, check_date) -> go.Figure | None`，用来画横向总览，风险事件标红

**Interfaces:**
- Consumes：Task 1–9 的全部 Produces
- Produces：
  - `AppCtx(store, settings, case, view, llm_mode)`
  - 每个步骤文件都提供 `render(ctx: AppCtx) -> None`
  - 当前步骤保存在 `st.query_params["step"]`（"1".."6"）

**各页面内容**（spec §6）：

- **侧栏**：
  - 模式单选：演示规则 / 本机 Qwen / Claude API；
  - Ollama 状态，取自 `ollama_status`；
  - 案件选择；
  - "载入演示案卷（本机 Qwen 预处理结果）"按钮（Task 11 提供数据）；
  - 各步骤是否已有产出（✓）；
  - 声明文字（逐字）。
- **步骤条**：`st.segmented_control` 列出 6 个标题，页面底部有上一步/下一步按钮；每页顶部是一句中韩说明，再加 `summary_bar`。
- **①**：
  - 案件信息卡和文件表；
  - 上传框、批次选择（首批 / 补件第 N 批）、保存按钮；
  - "▶ 运行 Agent"：用 `st.status` 加 `on_step` 实时显示日志；
  - "📎 添加演示补件"按钮。
- **②**：
  - 处理过程：按文件分组的决策句子，原始步骤表放在折叠区；
  - 文件卡片：要点加 📎；
  - 阅读器：选择文件后用 `components.html(build_reader_html(...), height=720, scrolling=True)` 显示，下方有"查看原页"的事实选择器，调用 `show_source`；
  - 缺件清单表。
- **③**：
  - 补件区：前后对比，取自 `case.rounds`；请求函中文和韩文两个版本的下载按钮；
  - 风险：按 5 个维度分组，带等级徽章，证据可点 📎；
  - 关系图：`st.graphviz_chart(to_dot(view["graph"]))`；
  - 时间轴：`events_overview` 横向总览，加按年分组的大事记列表；
  - 各部分都有空状态提示。
- **④**：
  - 权重滑块、必须懂韩语开关、top_k 滑块、"重新匹配"按钮；
  - 候选卡片：分项得分、理由和引用的记录；
  - 被排除者列表、方法说明；
  - 勾选团队成员后存入 `case.talent_match`；没被选中的人可以填写原因，写入 feedback。
- **⑤**：
  - 两栏，分别是项目负责人和合伙人；
  - 每栏包括自动汇总、核对项、结论单选、意见、提交按钮；
  - 显示状态徽章；审批失效时显示警告；负责人没有结论时，合伙人栏禁用。
- **⑥**：
  - 立项：团队默认取第 ④ 步的勾选，显示报价表、合计和费率说明；
  - 结案沉淀：脱敏前后对比、授权勾选、写入案例库按钮；
  - 固定文案（逐字）。
- **报告**：侧栏按钮打开 `st.dialog`，可选内部版或客户版，提供预览和 HTML/MD 下载。

- [ ] **Step 1：写失败的测试** `tests/test_app.py`，用 `streamlit.testing.v1.AppTest`。fixture 先在临时 `DATA_DIR` 中用 DemoLLM 跑完两轮演示案卷，并设置环境变量 `DATA_DIR`。

```python
@pytest.mark.parametrize("step", list("123456"))
def test_steps_render_on_demo_case(app_env, step):
    at = AppTest.from_file("app.py", default_timeout=60)
    at.query_params["case"] = app_env.case_id; at.query_params["step"] = step
    at.run()
    assert not at.exception
    assert STEP_TITLES[int(step) - 1] in " ".join(m.value for m in at.markdown) + " ".join(h.value for h in at.header + at.subheader)

@pytest.mark.parametrize("step", list("123456"))
def test_steps_render_on_empty_case(app_env_empty, step):  # 空案件 → 没有异常，且至少有一条 st.info 空状态提示
```

- [ ] **Step 2：运行**，预期 FAIL。
- [ ] **Step 3：实现**。旧 app.py 里的 `show_source` 和 PDF 高亮逻辑迁到 `ui/common.py`。
- [ ] **Step 4：运行** `pytest -q`，预期全部 PASS。再用 `preview_start` 打开 `doc-agent`，在浏览器里用演示规则案件把 6 步点一遍，控制台和服务端日志都没有错误。

---

### Task 11: 用本机 Qwen 预计算演示案卷、一键载入、更新 README

**Files:**
- Create：`scripts/precompute_demo.py`、`samples/precomputed/`（脚本的产出）
- Modify：`docagent/service.py`，增加 `load_precomputed(store, src_dir: Path) -> str`；`README.md`；`ui/common.py`，侧栏按钮接到这里

**Interfaces:**
- Produces：
  - `scripts/precompute_demo.py --mode ollama|demo`，固定案件 ID 为 `CKDEMO01`，按顺序执行：
    1. 第一批文件；
    2. 运行 Agent；
    3. 按默认条件匹配专家；
    4. 补件批；
    5. 再次运行；
    6. 重新匹配；
    7. 预填两级审批和立项，审批人写"项目负责人（演示预填）"和"合伙人（演示预填）"，页面标注"演示用预填，非真实人员决定"；
    8. 复制到 `samples/precomputed/CKDEMO01/`，同时复制人才索引；
    9. 打印每一阶段的耗时和计数。
  - `load_precomputed(store, src_dir) -> case_id`：覆盖 `data/cases/CKDEMO01`，界面上需要先确认

- [ ] **Step 1：写失败的测试**，追加到 `tests/test_pipeline_demo.py`

```python
def test_precompute_demo_mode_and_load(tmp_settings):  # 用 --mode demo 在临时目录跑 precompute → load_precomputed 返回 "CKDEMO01"；
                                                       # 载入的案件 rounds 长度为 2，approvals 有两个角色，project 不为空
```

- [ ] **Step 2：运行**，预期 FAIL。**Step 3：实现。Step 4：运行** `pytest -q`，预期 PASS。
- [ ] **Step 5：真实预计算**：在后台运行 `.venv/bin/python scripts/precompute_demo.py --mode ollama`，预计 10–20 分钟。预期退出码为 0，并打印各阶段计数。如果某份文件的模型调用失败，运行记录里会写明原因，并把失败如实报告给用户。
- [ ] **Step 6：README**：更新为 6 步说明、三种模式、Ollama 准备命令（`ollama pull qwen3-vl:8b-instruct`、`ollama pull qwen3-embedding:0.6b`）、预计算命令、"真实模式发送什么"（本机模式下不出本机）、测试命令、已知限制。
- [ ] **Step 7：浏览器验收**：载入预计算案卷，6 步逐一截图确认，每步都有产出，阅读器左右对照能看到韩文译文；`pytest -q` 全部通过。
