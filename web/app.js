/* 跨境尽调 Agent · 五步工作台
   人只在五个地方操作：输入公司名 → 核实缺件并点发送 → 确认团队 → 确认立项 → 授权写入案例库。
   界面里凡是需要人操作的区块都用 .human-zone（印章红框）标出，其余都是 Agent 的产出。 */
const STEPS = [
  {zh:"新建案例", ko:"사례 생성", desc:"输入目标公司名称，Agent 去资料库找到这家公司的文件夹，读取里面全部文件并自动开始分析。"},
  {zh:"Agent 自动处理", ko:"Agent 자동 처리", desc:"Agent 解析、分类、翻译并核对来源。这一步不需要你操作，所有结论都能点回原文。"},
  {zh:"补件与分析", ko:"자료 보완 및 분석", desc:"你只需核实 Agent 列出的缺件是否属实。收件人和邮件内容由 Agent 写好，确认后点发送。"},
  {zh:"专家匹配", ko:"전문가 매칭", desc:"Agent 按团队知识库检索专家档案和过往案例，并复核语言、负载与利益冲突。你确认团队即可。"},
  {zh:"立项与沉淀", ko:"프로젝트 등록 및 지식 축적", desc:"一键按团队立项并估算报价。Agent 自动脱敏案例，你只需授权写入共享案例库。"}
];
const qs = new URLSearchParams(location.search);
const state = {
  mode: localStorage.getItem("dd.mode") || "demo",
  caseId: qs.get("case") || "",
  step: Math.min(5, Math.max(1, Number(qs.get("step") || 1))),
  creating: qs.get("new") === "1",
  data: null, readerDoc: "", selectedGraphNode: "", toastTimer: null, polling: null, matching: false,
  folderQuery: "", folderResults: null, folderPick: "", folderTimer: null, teamDraft: null,
  engine: localStorage.getItem("dd.engine") || "", engines: null
};
const $ = (s, root=document) => root.querySelector(s);
const esc = x => String(x ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const id = () => state.caseId;
const operator = () => ($("#operatorInput")?.value || "").trim();
const MODE_LABEL = {demo:"演示规则", ollama:"本地模型", claude:"API"};
const ENGINE_ORDER = ["ollama", "claude", "demo"];
const SEV = {high:"高", medium:"中", low:"低", info:"提示"};
const KO = () => window.I18N?.lang === "ko";
const tx = (zh, ko) => KO() && ko ? ko : zh;  // 韩文界面优先用后端给的译文
const CONFLICT = {no_record_in_demo_db:"演示库无冲突记录", pending_confirmation:"冲突待确认", conflict_excluded:"存在利益冲突", not_in_current_recommendations:"不在当前推荐中"};
const clip = (t, n) => { t = String(t || "").replace(/#+\s*/g, "").replace(/\s+/g, " ").trim(); return t.length > n ? t.slice(0, n) + "…" : t; };
const fmtTime = t => String(t || "").slice(0, 16).replace("T", " ");

function toast(message){const el=$("#toast");el.textContent=message;el.classList.remove("hidden");clearTimeout(state.toastTimer);state.toastTimer=setTimeout(()=>el.classList.add("hidden"),3600)}
async function api(path, options={}){const res=await fetch(path,{...options,headers:{...(options.body instanceof FormData?{}:{"Content-Type":"application/json"}),...(options.headers||{})}});let data;const ct=res.headers.get("content-type")||"";data=ct.includes("application/json")?await res.json():await res.text();if(!res.ok)throw new Error(data?.error||`请求失败 (${res.status})`);return data}
const post = (path, body) => api(path, {method:"POST", body:JSON.stringify({mode:state.mode, case_id:id(), by:operator(), ...body})});
const MISSING_ON_SERVER="服务器上找不到这个案件或文件：公开演示服务休眠或重启后数据会重置。请刷新页面；如仍缺失，请重新打开演示案卷。";
async function originalFailureMessage(url){try{const res=await fetch(url);if(res.status===404)return MISSING_ON_SERVER;if(res.status===422)return "该 PDF 原件无法渲染（文件可能损坏或不完整）；可下载原件交由人工检查。";if(!res.ok){const t=await res.text();let m=t;try{m=JSON.parse(t).error||t}catch{}return `原件暂时无法显示：${m}`}return "原件已取到，但浏览器无法显示；可通过下方链接打开或下载原件。"}catch{return "无法连接服务，请稍后刷新页面再试。"}}
function readerFailureHtml(msg){return `<!doctype html><meta charset="utf-8"><body style="font:14px/1.7 system-ui,sans-serif;color:#5f6b77;padding:24px">${esc(msg)}</body>`}

/* ------------------------------------------------------------------ data */
async function refresh(){
  const q=new URLSearchParams({mode:state.mode});if(state.caseId)q.set("case",state.caseId);
  state.data=await api(`/api/state?${q}`);
  if(!state.caseId&&state.data.case)state.caseId=state.data.case.case_id;
  if(state.caseId&&!state.data.case){state.caseId=state.data.cases[0]?.case_id||"";if(state.caseId)state.data=await api(`/api/state?mode=${state.mode}&case=${encodeURIComponent(state.caseId)}`)}
  if(!state.data.case)state.creating=true;
  if(state.data.case_mode)state.mode=state.data.case_mode;  // 案例创建时选定的模型；请求都按它走
  if(state.creating&&!state.engines)loadEngines();
  syncUrl();render();
  if(state.data.active_run?.running)startPolling();
}
function syncUrl(){const p=new URLSearchParams();if(state.creating)p.set("new","1");else{if(state.caseId)p.set("case",state.caseId);p.set("step",state.step)}history.replaceState(null,"",`/?${p}`)}
function startPolling(){if(state.polling)return;state.polling=setInterval(async()=>{try{const wasRunning=state.data?.active_run?.running;await refresh();if(!state.data.active_run?.running){clearInterval(state.polling);state.polling=null;if(wasRunning)toast(state.data.active_run?.status==="failed"?`Agent 运行失败：${state.data.active_run.error}`:"Agent 已完成分析")}}catch(e){clearInterval(state.polling);state.polling=null;toast(e.message)}},1200)}

/* ------------------------------------------------------------------ chrome */
function renderChrome(){
  const d=state.data,c=d.case,ss=state.creating?[]:(d.step_status||[]);
  $("#modeBadge").textContent=state.creating||!c?"模型设置":`模型：${MODE_LABEL[d.case_mode]||"未选择"}`;
  const cs=$("#caseSelect");cs.innerHTML=(d.cases.length?"":`<option value="">还没有案例</option>`)+d.cases.map(x=>`<option value="${esc(x.case_id)}">${esc(x.case_id)} · ${esc(x.title)}</option>`).join("");if(c&&!state.creating)cs.value=c.case_id;
  const v=d.view||{},rs=v.risk_summary||{by_severity:{}},mat=v.materials?.counts||{};
  $("#railCase").innerHTML=state.creating||!c?`<b>新建案例</b><small>输入公司名称后，Agent 自动收件、分析。</small>`:
    `<b>${esc(c.target_company||c.title)}</b><small>${esc(c.case_id)} · ${esc(c.client_alias||"客户未填写")}</small><div class="facts"><span><b>${(c.documents||[]).length}</b> 份文件</span><span><b>${mat.open||0}</b> 项缺件</span><span><b>${rs.by_severity?.high||0}</b> 高风险</span></div>`;
  $("#stepList").innerHTML=STEPS.map((s,i)=>{const x=ss[i]||{status:"not_started",reason:""};const cur=!state.creating&&i+1===state.step;
    return `<li><button type="button" class="step-btn st-${esc(x.status)}" data-step="${i+1}" ${cur?'aria-current="step"':""} ${!c||state.creating?(i?"disabled":""):""}><span class="step-num">${x.status==="done"?"✓":i+1}</span><span><span class="step-name">${s.zh}</span><span class="step-ko">${s.ko}</span><span class="step-state">${esc(x.reason||x.label||"")}</span></span></button></li>`}).join("");
}
function stepHead(n){const s=STEPS[n-1],x=(state.data.step_status||[])[n-1]||{};
  const chips=[];
  if(x.status==="attention")chips.push(`<span class="human">● 需要你：${esc(x.action||x.reason)}</span>`);
  else if(x.status==="waiting")chips.push(`<span class="wait">◷ ${esc(x.reason)}</span>`);
  else if(x.status==="in_progress")chips.push(`<span><i class="spin"></i> ${esc(x.reason)}</span>`);
  else if(x.status==="done")chips.push(`<span>✓ ${esc(x.reason)}</span>`);
  else if(x.status==="blocked")chips.push(`<span class="human">! ${esc(x.reason)}</span>`);
  else if(x.reason)chips.push(`<span class="wait">${esc(x.reason)}</span>`);
  return `<header class="step-head"><div><h1>${s.zh}<small>${s.ko}</small></h1><p>${s.desc}</p></div><div class="step-big" aria-hidden="true">${n}</div></header><div class="who">${chips.join("")}</div>`}
function sourceButton(src){return `<button type="button" class="source-link" data-action="source" data-doc="${esc(src.doc_id)}" data-quote="${esc(src.quote||"")}" data-location="${esc(src.location_label||"")}">↗ ${esc(src.location_label||"出处")}</button>`}
function statusTag(s){const good=["parsed","done","verified","completed","awaiting_review"].includes(s);const bad=["failed","missing","insufficient","needs_manual"].includes(s);return `<span class="tag ${good?"green":bad?"red":"amber"}">${esc(({parsed:"已解析",pending:"待处理",done:"已完成",missing:"缺失",needs_manual:"需人工处理",duplicate:"重复文件",failed:"失败",awaiting_review:"已完成",expired:"已过期",provided:"已提供",pending_confirmation:"待确认"})[s]||s||"—")}</span>`}

/* ------------------------------------------------------------------ new case */
function currentPick(){return (state.folderResults||[]).find(f=>f.folder===state.folderPick)}
function engineOk(){return !!state.engines?.[state.engine]?.available}
function createLabel(){const pick=currentPick(),e=state.engines?.[state.engine];const how=e?.available?`用${e.label}分析`:"";return pick?`创建案例，${how||"读取"} ${pick.file_count} 份文件`:`创建案例${how?"并"+how:""}`}
function engineHtml(){
  const es=state.engines;
  if(!es)return `<p class="sub"><i class="spin"></i> 正在检查本地模型和 API…</p>`;
  return `<div class="engine-pick" role="radiogroup" aria-label="分析模型">${ENGINE_ORDER.filter(k=>es[k]).map((k,i)=>{const e=es[k],on=state.engine===k;
    return `<button type="button" role="radio" aria-checked="${on}" class="engine-card ${on?"selected":""} ${e.available?"":"off"}" data-engine="${k}"><span class="engine-no">${i+1}</span><span><b>${esc(e.label)}</b>${e.model?`<span class="sub"> · ${esc(e.model)}</span>`:""}<small class="${e.available?"ok":"bad"}">${e.available?"● 可用":"● 不可用"} · ${esc(e.detail)}</small></span></button>`}).join("")}</div>
  <div class="toolbar" style="margin-top:6px">${es.claude&&!es.claude.available&&!state.publicDemo?`<button type="button" class="link" data-action="settings">配置 API</button>`:""}<button type="button" class="link" data-action="reload-engines">重新检测</button></div>`}
async function loadEngines(){try{const r=await api("/api/engines");state.engines=r.engines;state.publicDemo=r.public_demo;
  if(!engineOk())state.engine=ENGINE_ORDER.find(k=>r.engines[k]?.available)||state.engine||"ollama";renderNewResultOnly()}catch(e){toast(e.message)}}
function folderResultHtml(){
  const r=state.folderResults,q=state.folderQuery;
  let result="";
  if(r===null&&q)result=`<p class="sub"><i class="spin"></i> Agent 正在资料库中查找…</p>`;
  else if(r&&r.length)result=r.map((f,i)=>`<button type="button" class="folder-card ${f.folder===state.folderPick?"selected":""}" data-folder="${esc(f.folder)}"><span class="folder-icon" aria-hidden="true"></span><span><b>${esc(f.folder)}</b><span class="sub"> · ${f.file_count} 份文件${f.contact?.email?` · 补件联系人 ${esc(f.contact.name||f.contact.email)}`:""}</span><ul class="files">${f.files.slice(0,10).map(x=>`<li>${esc(x)}</li>`).join("")}${f.files.length>10?`<li>等 ${f.files.length} 份</li>`:""}</ul></span><span class="score">${i===0?"最匹配":"相似"} ${Math.round(f.score*100)}%</span></button>`).join("");
  else if(r&&q)result=`<div class="folder-miss"><p style="margin:0 0 8px">资料库里没有名称与“${esc(q)}”相近的文件夹。</p><p class="sub" style="margin:0 0 10px">资料库位置：<code>${esc(state.folderRoot||"company_files")}</code><br>每家公司一个文件夹，用公司全称命名，把资料放进去后回到这里重新输入名称即可。</p>${state.folderCanOpen?`<div class="toolbar" style="margin-top:0"><button type="button" class="btn btn-sm" data-action="create-folder">新建“${esc(q.trim())}”文件夹并打开</button><button type="button" class="btn btn-sm" data-action="open-folder-root">打开资料库</button><button type="button" class="link" data-action="research-folder">放好了，重新查找</button></div>`:`<p class="sub" style="margin:0">公开演示环境不能放入新文件，请用“上海恒远智能科技有限公司”体验。</p>`}</div>`;
  return result;
}
function newCaseView(){
  const q=state.folderQuery,pick=currentPick(),result=folderResultHtml();
  return `<section class="intake">
    <h1>这次要调查哪家公司？</h1>
    <p class="lead">输入目标公司名称。Agent 会在公司资料库里找到同名文件夹，读取里面的全部文件，然后自动开始解析、翻译和核对。</p>
    <div class="company-input"><label for="companyInput" class="sr-only">目标公司名称</label><input id="companyInput" value="${esc(q)}" placeholder="例如：上海恒远智能科技有限公司" autocomplete="off"></div>
    <div class="folder-result" aria-live="polite">${result}</div>
    <details class="more-fields"><summary>补充案例信息（可选，影响资料清单的选择）</summary><div class="grid-2">
      <div class="field"><label for="clientAlias">委托客户</label><input id="clientAlias" placeholder="例如：한빛인베스트먼트"></div>
      <div class="field"><label for="clientType">委托方类型</label><select id="clientType"><option value="investment_fund">投资机构</option><option value="law_firm">律所</option><option value="insurer">保险公司</option></select></div>
      <div class="field"><label for="engagementScope">委托范围</label><select id="engagementScope"><option value="acquisition_dd">收购尽调</option><option value="cross_border_dd">跨境尽调</option><option value="litigation">诉讼 / 仲裁</option><option value="claims">保险理赔</option></select></div>
      <div class="field"><label for="targetLanguage">译文统一语言</label><select id="targetLanguage"><option value="zh">中文</option><option value="ko">韩文</option><option value="en">英文</option></select></div>
      <div class="field"><label for="targetIndustry">目标行业</label><input id="targetIndustry" placeholder="不填则由 Agent 从资料判断"></div>
      <div class="field"><label for="asIsHours">现行流程每案工时（访谈数据）</label><input id="asIsHours" type="number" min="0" step="0.5" placeholder="留空表示尚未测量"></div>
    </div></details>
    <div class="engine-box"><h2 class="engine-title">用哪种模型分析？</h2><div class="engine-result">${engineHtml()}</div></div>
    <div class="intake-actions">
      <button type="button" class="btn btn-seal btn-lg" data-action="create-case" ${q.trim()&&engineOk()?"":"disabled"}>${createLabel()}</button>
      ${state.data.precomputed_ready?`<button type="button" class="link demo-link" data-action="precomputed">或打开预计算演示案卷（${esc(state.data.precomputed_manifest?.provider||"演示")} · 恒远科技）</button>`:""}
      ${state.data.cases.length?`<button type="button" class="link demo-link" data-action="cancel-new">返回当前案例</button>`:""}
    </div>
    <div class="how" aria-label="整个流程中你需要做的事">
      <div><i>1</i><b>新建案例</b><span><em>你：</em>输入公司名<br>Agent：找文件夹、读全部文件</span></div>
      <div><i>2</i><b>自动处理</b><span>Agent：解析、翻译、核对来源</span></div>
      <div><i>3</i><b>补件与分析</b><span><em>你：</em>核实缺件、点发送<br>Agent：写好邮件和收件人</span></div>
      <div><i>4</i><b>专家匹配</b><span><em>你：</em>确认团队<br>Agent：检索并推荐</span></div>
      <div><i>5</i><b>立项与沉淀</b><span><em>你：</em>确认立项、授权入库<br>Agent：报价、脱敏</span></div>
    </div></section>`}
function searchFolders(q){state.folderQuery=q;state.folderPick="";clearTimeout(state.folderTimer);if(!q.trim()){state.folderResults=[];renderNewResultOnly();return}
  state.folderResults=null;renderNewResultOnly();
  state.folderTimer=setTimeout(async()=>{try{const r=await api(`/api/folders?q=${encodeURIComponent(q.trim())}`);if(state.folderQuery!==q)return;state.folderResults=r.candidates;state.folderRoot=r.root;state.folderCanOpen=r.can_open;state.folderPick=r.candidates[0]?.score>=.7?r.candidates[0].folder:"";renderNewResultOnly()}catch(e){toast(e.message)}},260)}
function renderNewResultOnly(){if(!state.creating)return;const box=$(".folder-result"),btn=$('[data-action="create-case"]'),eb=$(".engine-result");if(!box){render();return}box.innerHTML=folderResultHtml();if(eb)eb.innerHTML=engineHtml();if(btn){btn.disabled=!state.folderQuery.trim()||!engineOk();btn.textContent=createLabel()}}

/* ------------------------------------------------------------------ step 1 */
function step1(){const c=state.data.case,docs=c.documents||[],run=state.data.active_run,contact=state.data.email_draft||{};
  const batches={};docs.forEach(d=>(batches[d.batch]??=[]).push(d));
  const runBox=run?.running?`<section class="section"><div class="section-head"><h2><i class="spin"></i> Agent 正在处理</h2><span class="sub">${(run.steps||[]).length} 个步骤</span></div><div class="run-log">${(run.steps||[]).slice(-8).map(s=>`<div>${esc(s.phase)} · ${esc(s.action)} — ${esc(s.decision||s.target)}</div>`).join("")||"准备中…"}</div></section>`:
    run?.error?`<div class="note warn">上次运行失败：${esc(run.error)} <button type="button" class="link" data-action="run">重新运行</button></div>`:"";
  return `${stepHead(1)}${runBox}
  <section class="section"><div class="section-head"><h2>案例信息</h2><span class="sub">创建于 ${esc(fmtTime(c.created_at))} · <button type="button" class="link" data-action="edit-case" data-case="${esc(c.case_id)}">编辑</button> · <button type="button" class="link danger" data-action="manage-cases">删除…</button></span></div><div class="kv">
    <div><label>目标公司</label><b>${esc(c.target_company||"未填写")}</b></div>
    <div><label>委托客户</label><b>${esc(c.client_alias||"未填写")}</b></div>
    <div><label>资料来源</label><b>${c.source_folder?`company_files / ${esc(c.source_folder)}`:"未关联资料库文件夹"}</b></div>
    <div><label>补件联系人（Agent 读取）</label><b>${contact.to?`${esc(contact.to_name||"")} ${esc(contact.to)}`:"尚未找到"}</b>${contact.contact_source?`<span class="sub"> · 来自 ${esc(contact.contact_source)}</span>`:""}</div>
    <div><label>委托范围 / 译文语言</label><b>${esc(({acquisition_dd:"收购尽调",cross_border_dd:"跨境尽调",litigation:"诉讼 / 仲裁",claims:"保险理赔"})[c.engagement_scope]||c.engagement_scope)} · ${esc(({zh:"中文",ko:"韩文",en:"英文"})[c.target_language]||"中文")}</b></div>
    <div><label>核对基准日</label><b>${esc(c.check_date)}</b></div>
  </div></section>
  <section class="section"><div class="section-head"><h2>Agent 从文件夹读取的文件</h2><span class="sub">只读副本保存在本机案例目录，原件不动</span></div>
    ${docs.length?Object.entries(batches).map(([b,list])=>`<p class="sub" style="margin:8px 0 4px">${b==="initial"?"首批资料":`补件（${esc(b)}）`} · ${list.length} 份</p><ul class="file-list">${list.map(d=>`<li><span title="${esc(d.original_name)}">${esc(d.original_name)}</span><span>${d.duplicate_of?'<span class="tag">重复</span>':statusTag(d.parse_status)}</span></li>`).join("")}</ul>`).join(""):`<div class="empty">文件夹里还没有可读取的文件。</div>`}
    ${c.source_folder?`<div class="toolbar"><button type="button" class="btn btn-sm" data-action="rescan" ${run?.running?"disabled":""}>重新扫描文件夹</button><span class="sub">客户回传补件后，把新文件放进同一个文件夹再点这里；Agent 只读取新增文件并重新分析。</span></div>`:""}
    <details style="margin-top:14px"><summary>备用：手动上传文件</summary><div class="toolbar"><input id="fileInput" type="file" multiple accept=".pdf,.docx,.txt,.png,.jpg,.jpeg,.eml"><button type="button" class="btn btn-sm" data-action="upload">上传并分析</button></div></details>
  </section>
  ${!run?.running&&docs.length&&!(c.run_ids||[]).length?`<button type="button" class="btn btn-jade" data-action="run">开始分析</button>`:""}
  ${(c.run_ids||[]).length&&!run?.running?`<div class="toolbar"><button type="button" class="btn btn-jade" data-goto="2">查看分析结果</button></div>`:""}`}

/* ------------------------------------------------------------------ step 2 */
function step2(){const c=state.data.case,v=state.data.view||{},summaries=v.doc_summaries||[],runs=state.data.runs||[],docs=(c.documents||[]).filter(d=>d.active!==false&&!d.duplicate_of);
  if(!runs.length)return `${stepHead(2)}<div class="empty">${state.data.active_run?.running?'<i class="spin"></i> Agent 正在处理，完成后结果会出现在这里。':"还没有分析结果。"}</div>`;
  const selected=docs.find(d=>d.doc_id===state.readerDoc)||docs[0];state.readerDoc=selected?.doc_id||"";
  const stats=v.stats||{};
  return `${stepHead(2)}
  ${state.data.case_mode==="demo"&&!state.data.public_demo?`<div class="note warn">这个案例是用“演示规则”分析的，结果不是模型产出。请选择模型重新分析：${rerunButtons()}</div>`:""}
  <section class="section"><div class="section-head"><h2>处理记录</h2><span class="tag ${state.data.case_mode==="demo"?"amber":"green"}">${esc(state.data.provider)}</span></div>
    <div class="grid-3"><div><span class="sub">文件</span><div class="quote-total" style="font-size:26px">${docs.length}</div></div><div><span class="sub">来源核验通过的事实</span><div class="quote-total" style="font-size:26px">${stats.facts_valid||0}</div></div><div><span class="sub">运行轮次</span><div class="quote-total" style="font-size:26px">${runs.length}</div></div></div>
    ${state.data.case_mode!=="demo"&&!state.data.public_demo?`<details style="margin-top:10px"><summary>换一种模型重新分析</summary><div class="toolbar">${rerunButtons()}<span class="sub">重新分析全部文件；之后补件扫描也会用新选的模型。</span></div></details>`:""}
    <details style="margin-top:10px"><summary>展开 Agent 决策日志</summary><div class="run-log">${runs.flatMap(r=>r.steps||[]).map(s=>`<div>${esc(s.phase)} · ${esc(s.action)} · ${esc(s.target)} — ${esc(s.decision||s.status)}</div>`).join("")}</div></details>
  </section>
  <section class="section"><div class="section-head"><h2>逐文件摘要</h2><span class="sub">只显示来源核验通过的内容，点 ↗ 查看原文出处</span></div>${summaries.length?summaries.map(d=>{const count=(d.sections||[]).reduce((n,sec)=>n+(sec.items||[]).length,0)+(d.topic?1:0);return `<details class="file-accordion"><summary><span class="chev">›</span><span class="grow"><b>${esc(d.name)}</b><small>${esc(d.category_label)} · ${esc(d.language)} · ${count} 条</small></span>${statusTag(d.parse_status)}</summary>${d.topic?`<div class="fact-row"><span><b>概要：</b>${esc(tx(d.topic.value,d.topic.value_tr))}</span><span>${(d.topic.sources||[]).map(sourceButton).join("")}</span></div>`:""}${(d.sections||[]).flatMap(sec=>sec.items.map(item=>`<div class="fact-row"><span><b>${esc(sec.label)}：</b>${esc(tx(item.value,item.value_tr))}</span><span>${(item.sources||[]).map(sourceButton).join("")}</span></div>`)).join("")}</details>`}).join(""):`<div class="empty">暂无已核实摘要</div>`}</section>
  <section class="section" id="reader"><div class="section-head"><h2>原文与译文对照</h2><span class="sub">左右对照，标注可点</span></div>${selected?`<div class="reader-toolbar"><select id="readerSelect" aria-label="选择文件">${docs.map(d=>`<option value="${esc(d.doc_id)}" ${d.doc_id===selected.doc_id?"selected":""}>${esc(d.doc_id)} · ${esc(d.original_name)}</option>`).join("")}</select></div><iframe id="readerFrame" class="reader-frame" title="原文与译文阅读器"></iframe>${originalPreview(selected)}`:`<div class="empty">还没有可阅读的文件</div>`}</section>
  <section class="section"><div class="section-head"><h2>尽调资料清单</h2><span class="sub">Agent 按委托范围选用的清单</span></div>${(v.checklist||[]).length?`<div class="table-wrap"><table class="data-table"><thead><tr><th>资料</th><th>状态</th><th>匹配文件</th></tr></thead><tbody>${v.checklist.map(x=>`<tr><td>${esc(tx(x.name,x.name_ko))}</td><td>${statusTag(x.effective_status)}</td><td>${esc((x.matched_names||[]).join("、")||"—")}</td></tr>`).join("")}</tbody></table></div>`:`<div class="empty">清单将在处理后生成</div>`}</section>`}
function originalPreview(selected){const base=`case=${encodeURIComponent(id())}&doc=${encodeURIComponent(selected.doc_id)}&mode=${encodeURIComponent(state.mode)}`,url=`/api/original?${base}`,ext=String(selected.ext||"").toLowerCase(),isPdf=ext===".pdf",isImage=[".png",".jpg",".jpeg"].includes(ext);
  const body=isPdf?`<img id="original-preview-image" class="original-page" src="/api/original-preview?${base}" alt="${esc(selected.original_name)} 原件首页"><p id="original-preview-status" class="sub">PDF 首页预览</p>`:isImage?`<img id="original-preview-image" class="original-page" src="${url}" alt="${esc(selected.original_name)} 原件"><p id="original-preview-status" class="sub">图片原件</p>`:`<p class="sub">此格式没有页面预览，可直接打开原件。</p>`;
  return `<details class="original-preview"><summary>查看上传原件</summary><div>${body}<a class="btn btn-sm" href="${url}" target="_blank" rel="noopener">在新窗口打开原件</a></div></details>`}

/* ------------------------------------------------------------------ step 3 */
function verifyRow(it){
  const docs=(it.doc_ids||[]).map(d=>`<button type="button" class="link" data-action="open-doc" data-doc="${esc(d)}">看 ${esc(d)}</button>`).join(" ");
  const kindTag=`<span class="tag ${it.kind==="confirm"?"amber":"red"}">${esc(it.kind_label)}</span>`;
  const verdict=it.verdict==="confirmed"?`<span class="verdict-done"><span class="tag red">属实 · 写入邮件</span><button type="button" class="link" data-action="check" data-key="${esc(it.key)}" data-verdict="reset">撤销</button></span>`:
    `<span class="verdict"><button type="button" class="btn btn-sm btn-mark" data-action="check" data-key="${esc(it.key)}" data-verdict="confirmed">${it.kind==="confirm"?"需要，向客户索取":"属实，需要补"}</button><button type="button" class="btn btn-sm" data-action="check" data-key="${esc(it.key)}" data-verdict="not_true">${esc(it.not_true_label)}</button></span>`;
  return `<article class="verify-row ${it.verdict?"v-"+esc(it.verdict):""}"><div class="what">${kindTag} <b>${esc(tx(it.name,it.name_ko))}</b><p>${esc(it.reason)} ${docs}</p></div>${verdict}</article>`}
function outreachPanel(){const o=state.data.outreach||{items:[],pending:0,request_items:[]},m=state.data.view?.materials||{resolved:[],not_applicable:[]},total=o.items.length,done=total-o.pending;
  const history=[...(m.resolved||[]),...(m.not_applicable||[])].filter(r=>!String(r.key).startsWith("round:"));
  return `<section class="section human-zone ${o.pending?"":"done"}" id="materials"><div class="section-head"><h2>① 核实缺件是否属实</h2><span class="sub">Agent 对照资料清单列出</span></div>
    ${total?`<div class="progress-line ${o.pending?"":"complete"}"><span>已核实 ${done} / ${total}</span><span class="bar"><i style="width:${total?done/total*100:100}%"></i></span></div><div class="verify-list">${o.items.map(verifyRow).join("")}</div>`:`<div class="note ok">Agent 没有发现缺件，无需补件。</div>`}
    ${history.length?`<details style="margin-top:12px"><summary>已核实为不属实 / 已补齐（${history.length}）</summary>${history.map(r=>`<div class="fact-row"><span><span class="tag green">${esc(r.kind_label)}</span> ${esc(r.name)} — ${esc(r.resolution_note||r.resolution)}</span><span class="sub">${esc(r.by||"")} ${esc(fmtTime(r.at))}${r.by&&r.by!=="系统比对"?` <button type="button" class="link" data-action="check" data-key="${esc(r.key)}" data-verdict="reset">撤销</button>`:""}</span></div>`).join("")}</details>`:""}
  </section>${emailPanel()}`}
function emailPanel(){const e=state.data.email_draft,o=state.data.outreach||{};if(!e)return "";
  const last=o.last_email,sent=o.sent_current;
  if(!o.request_items?.length&&!o.pending)return last?`<section class="section"><h2>补件邮件</h2>${sentLog()}</section>`:"";
  return `<section class="section human-zone ${sent?"done":""}" id="email"><div class="section-head"><h2>② 发送补件邮件</h2><span class="sub">收件人与正文由 Agent 自动填写</span></div>
    <div class="mail"><div class="mail-head"><label>收件人</label><span>${e.to?`<b>${esc(e.to_name||e.company)}</b> &lt;${esc(e.to)}&gt;<span class="auto">Agent 读取自 ${esc(e.contact_source)}</span>`:`<span class="tag red">未找到</span>`}</span><label>主题</label><span translate="no">${esc(e.subject)}</span></div>
    <pre class="mail-body" translate="no">${esc(e.body)}</pre>
    <div class="mail-foot"><span class="sub">${e.ready?(state.data.smtp_ready?"将通过已配置的邮件服务器发送":"本机未配置邮件服务器：点击后只记录，不实际投递"):esc(e.blockers.join("；"))}</span><button type="button" class="btn btn-seal" data-action="send-email" ${e.ready&&!sent?"":"disabled"}>${sent?"已发送":"发送补件邮件"}</button></div></div>
    ${sentLog()}</section>`}
function sentLog(){const list=state.data.case.emails||[];if(!list.length)return "";return `<div class="sent-log">${list.slice().reverse().map(m=>`<div>${m.delivered?'<span class="tag green">已发送</span>':'<span class="tag amber">已记录·未投递</span>'} ${esc(fmtTime(m.at))} 发至 ${esc(m.to)} · ${m.keys.length} 项 · ${esc(m.by)}${m.note?`<span class="sub"> · ${esc(m.note)}</span>`:""}</div>`).join("")}</div>`}
function step3(){const c=state.data.case,v=state.data.view||{};if(!(c.run_ids||[]).length)return `${stepHead(3)}<div class="empty">分析完成后，Agent 会在这里列出缺件。</div>`;
  const events=v.events||[],risks=v.risks||[],rounds=c.rounds||[],last=rounds.at(-1)?.summary||{},rs=v.risk_summary||{open:0};const grouping={};for(const r of risks)(grouping[r.dimension_label||"综合"]??=[]).push(r);
  return `${stepHead(3)}${outreachPanel()}
  <h2 style="font-family:var(--serif);font-size:22px;margin:34px 0 14px">Agent 的分析结果</h2>
  ${rounds.length>=2?`<section class="section"><div class="section-head"><h2>补件前后对比</h2><span class="sub">最近一轮新增：${(last.docs_added||[]).map(esc).join("、")||"无"}</span></div><div class="grid-2"><div class="change-box"><strong>本轮补齐</strong>${(last.resolved_missing||[]).map(esc).join("、")||"无"}</div><div class="change-box"><strong>新增风险提示</strong>${(last.new_risks||[]).map(t=>{const r=risks.find(x=>x.title===t);return esc(r?tx(r.title,r.title_tr):t)}).join(KO()?" / ":"、")||"无"}</div></div></section>`:""}
  <section class="section"><div class="section-head"><h2>资料构成与风险分布</h2></div>${categoryVisuals(v)}</section>
  <section class="section"><div class="section-head"><h2>主体关系图</h2><span class="sub">点节点看关联与风险线索；红线为风险关联</span></div>${relationshipMap(v.graph||{},risks)}</section>
  <section class="section" id="risks"><div class="section-head"><h2>风险提示 · 未处理 ${rs.open||0} 条</h2><span class="tag red">需人工核验 · 不作违法认定</span></div>${risks.length?Object.entries(grouping).map(([dim,items])=>`<h3 style="font-size:13px;color:var(--slate);margin:14px 0 8px">${esc(dim)}</h3>${items.map(r=>`<article class="risk-card ${esc(r.severity)}"><h3>${esc(tx(r.title,r.title_tr))} <span class="tag ${r.severity==="high"?"red":"amber"}">${esc(SEV[r.severity]||r.severity)}</span></h3><p>${esc(tx(r.description,r.description_tr))}</p><p>${esc(tx(r.recommended_action,r.action_tr)||"请人工核对原始资料")}</p><div class="risk-foot">${r.origin==="model"?"模型推测线索":"规则提示"} · ${esc(r.rule_id)} ${(r.sources||[]).map(sourceButton).join("")}</div></article>`).join("")}`).join(""):`<div class="empty">没有风险线索</div>`}</section>
  <section class="section"><div class="section-head"><h2>关键事件时间轴</h2><span class="sub">方块为核对基准日 · 红点为风险相关事件</span></div>${timelineHtml(events,c.check_date)}</section>
  ${readinessBasis()}`}
function readinessBasis(){const b=state.data.checklist_basis||{};return `<details class="section quiet"><summary>资料清单依据（规则来源、版本与适用范围）</summary><div class="kv" style="margin-top:12px"><div><label>规则来源</label><b>${esc(b.source||"未配置")}</b></div><div><label>适用范围</label><b>${esc(b.scope||"未标注")}</b></div><div><label>维护者 / 版本</label><b>${esc(b.owner||"未指定")} · ${esc(b.version||"未标版本")}</b></div><div><label>更新时间</label><b>${esc(b.updated_at||"未记录")}</b></div></div><p class="sub">${esc(b.method||"")}</p><div class="note">${esc(b.caveat||"清单命中不等于资料全部齐备。")}</div></details>`}
function timelineHtml(events,checkDate){if(!events.length)return `<div class="empty">没有通过来源核验的事件日期</div>`;const items=events.map(e=>({...e,check:false}));if(checkDate)items.push({date:checkDate,title:"案件核对基准日",check:true});items.sort((a,b)=>String(a.date).localeCompare(String(b.date))||(a.check?1:-1));return `<div class="timeline-list">${items.map(e=>`<article class="timeline-row ${e.check?"check":""} ${e.risk||e.expired?"risk":""}"><div class="timeline-date-cell"><b>${esc(e.date)}</b>${e.check?'<span class="timeline-check-tag">核对基准</span>':""}</div><span class="timeline-marker"></span><div><div class="timeline-title">${esc(e.title||tx(e.value,e.value_tr))} ${e.risk||e.expired?'<span class="tag red">风险</span>':""}</div>${e.value&&e.title&&e.value!==e.title?`<div class="timeline-detail">${esc(tx(e.value,e.value_tr))}</div>`:""}<div>${(e.sources||[]).map(sourceButton).join("")}</div></div></article>`).join("")}</div>`}
function relationshipMap(graph,risks){
  const nodes=graph.nodes||[],edges=graph.edges||[];if(!nodes.length)return `<div class="empty">尚无可核实的主体关系</div>`;
  const tc=normalizeName(state.data.case.target_company);
  const target=nodes.find(n=>tc&&normalizeName(n.label).includes(tc))||nodes.find(n=>/恒远智能科技/.test(n.label))||nodes.find(n=>n.kind==="company")||nodes[0];
  const rest=nodes.filter(n=>n.id!==target.id),cx=480,cy=260,rx=360,ry=190,pos=new Map([[target.id,{x:cx,y:cy}]]);
  rest.forEach((n,i)=>{const a=(-Math.PI/2)+(2*Math.PI*i/rest.length);pos.set(n.id,{x:cx+rx*Math.cos(a),y:cy+ry*Math.sin(a)})});
  const edgeSvg=edges.map(e=>{const a=pos.get(e.src),b=pos.get(e.dst);if(!a||!b)return "";const mx=(a.x+b.x)/2,my=(a.y+b.y)/2;return `<path d="M ${a.x} ${a.y} Q ${mx} ${my-14} ${b.x} ${b.y}" class="relation-edge ${e.risk?"risk":""}" marker-end="url(#arrow)"/>`}).join("");
  const nodeSvg=nodes.map(n=>{const p=pos.get(n.id),isT=n.id===target.id;const color=n.kind==="person"?"#7f6aa8":n.kind==="court"||n.kind==="authority"?"#a8741c":"#3f6f8c";const label=n.label.length>17?n.label.slice(0,16)+"…":n.label;return `<g class="relation-node ${state.selectedGraphNode===n.id?"selected":""}" data-graph-node="${esc(n.id)}" tabindex="0" role="button" aria-label="查看主体 ${esc(n.label)}"><circle cx="${p.x}" cy="${p.y}" r="${isT?32:24}" fill="${isT?"#1c2530":color}"/><text x="${p.x}" y="${p.y+4}" text-anchor="middle" class="node-icon">${isT?"目":n.kind==="person"?"人":n.kind==="court"?"法":"企"}</text><text x="${p.x}" y="${p.y+43}" text-anchor="middle" class="node-label">${esc(label)}</text></g>`}).join("");
  const sel=nodes.find(n=>n.id===state.selectedGraphNode)||target,related=edges.filter(e=>e.src===sel.id||e.dst===sel.id),matching=risks.filter(r=>`${r.title} ${r.description}`.includes(sel.label));
  return `<div class="relationship-layout"><div class="relationship-canvas"><svg viewBox="0 0 960 520" role="img" aria-label="案件主体关系图"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L0,6 L7,3 z" fill="#9aa59f"/></marker></defs>${edgeSvg}${nodeSvg}</svg><div class="graph-legend"><span><i class="legend-dot company"></i>公司</span><span><i class="legend-dot person"></i>个人</span><span><i class="legend-line"></i>关系</span><span><i class="legend-line risk"></i>风险关联</span></div></div><aside class="entity-panel"><div class="entity-kind">${esc(sel.kind||"主体")}</div><h3>${esc(sel.label)}</h3><div class="entity-count">${related.length} 条关系 · ${related.filter(e=>e.risk).length} 条风险关联</div>${related.map(e=>`<div class="entity-relation"><span>${e.src===sel.id?"→":"←"} ${esc(e.label)}</span>${e.risk?'<span class="tag red">风险</span>':""}</div>`).join("")||'<p class="sub">没有直接关系记录</p>'}${matching.map(r=>`<div class="entity-risk"><b>${esc(tx(r.title,r.title_tr))}</b>${(r.sources||[]).map(sourceButton).join("")}</div>`).join("")}</aside></div>`}
function normalizeName(s){return String(s||"").replace(/[（(][^）)]*[）)]/g,"").replace(/^(上海市?|北京市?)/,"").replace(/(股份有限公司|有限责任公司|有限公司)$/,"").trim()}
function categoryVisuals(view){
  const cats=Object.entries(view.documents_by_category||{}).filter(([,n])=>n>0).sort((a,b)=>b[1]-a[1]),total=cats.reduce((s,x)=>s+x[1],0);const labels={equity:"股权",finance:"财务",operation:"运营",litigation:"诉讼",compliance:"合规",general:"综合"};
  const bars=Object.entries(view.risk_counts||{}).map(([k,v])=>({name:labels[k]||k,...v,total:Object.values(v||{}).reduce((a,n)=>a+n,0)})).filter(x=>x.total).sort((a,b)=>b.total-a.total),max=Math.max(1,...bars.map(x=>x.total));
  const pal=["#3f6f8c","#5b8c7b","#7f6aa8","#a8741c","#6d8fa8","#8c7a66","#6f9a70"];
  return `<div class="viz-grid"><div class="viz-card"><div class="viz-title">资料构成 <span>${total} 份</span></div><div class="category-stack">${cats.map(([n,k],i)=>`<span title="${esc(n)} ${k} 份" style="width:${k/Math.max(1,total)*100}%;background:${pal[i%pal.length]}"></span>`).join("")}</div><div class="category-legend">${cats.map(([n,k],i)=>`<span><i style="background:${pal[i%pal.length]}"></i>${esc(n)} <b>${k}</b></span>`).join("")}</div></div><div class="viz-card"><div class="viz-title">风险分布 <span>按领域</span></div><div class="risk-bars">${bars.map(x=>`<div class="risk-bar-row"><span>${esc(x.name)}</span><div class="risk-bar-track">${["high","medium","low","info"].map(s=>x[s]?`<i class="${s}" style="width:${x[s]/max*100}%"></i>`:"").join("")}</div><b>${x.total}</b></div>`).join("")||'<span class="sub">暂无</span>'}</div><div class="risk-legend"><span><i class="high"></i>高</span><span><i class="medium"></i>中</span><span><i class="low"></i>低</span></div></div></div>`}

/* ------------------------------------------------------------------ step 4 */
function step4(){const c=state.data.case,tm=c.talent_match;
  if(!(c.run_ids||[]).length)return `${stepHead(4)}<div class="empty">分析完成后才能匹配专家。</div>`;
  if(!tm)return `${stepHead(4)}<div class="empty"><i class="spin"></i> Agent 正在读取团队知识库并匹配专家…</div>`;
  const recs=tm.recommendations||[],saved=tm.selected_team_ids||[];
  if(!state.teamDraft)state.teamDraft=new Set(saved.length?saved:recs.slice(0,3).map(r=>r.employee_id));
  const draft=state.teamDraft,dirty=saved.length!==draft.size||saved.some(x=>!draft.has(x));
  const proj=c.project&&!c.project.archived_as;
  return `${stepHead(4)}
  <section class="section human-zone ${saved.length&&!dirty?"done":""}"><div class="section-head"><h2>确认团队</h2><span class="sub">${saved.length?`已保存 ${saved.length} 人${tm.selected_by?` · ${esc(tm.selected_by)}`:""}`:"Agent 已预选排名前 3 的人选"}</span></div>
    ${recs.map(r=>`<div class="expert"><input type="checkbox" id="team-${esc(r.employee_id)}" data-team="${esc(r.employee_id)}" ${draft.has(r.employee_id)?"checked":""}><span><label for="team-${esc(r.employee_id)}"><b>${esc(r.name)}</b></label> <span class="meta">${esc(r.title)} · ${esc(r.team_name||"综合")} · 负载 ${r.load}% · ${esc((r.languages||[]).join("/"))} · ${esc(CONFLICT[r.conflict_status]||r.conflict_status)}</span>${(r.reasons||[]).slice(0,3).map(x=>`<div class="reason">· ${esc(clip(tx(x.text,x.text_ko),90))}</div>`).join("")}<details><summary class="sub">检索依据</summary>${(r.recalled_evidence||[]).map(ev=>`<div class="knowledge-file">${esc(ev.source_path||ev.record_id)}<p>${esc(clip(ev.snippet,220))}</p></div>`).join("")||'<p class="sub">无命中档案</p>'}</details></span><span class="score"><small>推荐评分</small>${Math.round(r.score*100)}</span></div>`).join("")||'<div class="empty">没有符合条件的人选</div>'}
    ${proj&&dirty?`<div class="note warn">已立项（${esc(c.project.project_code)}）。换人后需要在第 5 步按新团队重新确认立项。</div>`:""}
    <div class="toolbar"><button type="button" class="btn btn-seal" data-action="save-team" ${draft.size&&(dirty||!saved.length)?"":"disabled"}>确认团队（${draft.size} 人）</button>${saved.length&&!dirty?`<button type="button" class="btn btn-jade" data-goto="5">去立项</button>`:""}</div>
    ${tm.excluded?.length?`<details style="margin-top:10px"><summary>已排除 / 待确认人员（${tm.excluded.length}）</summary>${tm.excluded.map(x=>`<div class="fact-row"><span>${esc(x.name)}</span><span class="sub">${esc(x.reason)}</span></div>`).join("")}</details>`:""}
  </section>
  <details class="section quiet"><summary>调整匹配条件并重新匹配</summary><div class="grid-3" style="margin-top:12px"><div class="field"><label for="wSim">相似度权重 <output id="simOut">50%</output></label><input type="range" id="wSim" min="0" max="100" value="50"></div><div class="field"><label for="wExp">经验权重 <output id="expOut">20%</output></label><input type="range" id="wExp" min="0" max="100" value="20"></div><div class="field"><label for="wLang">语言权重 <output id="langOut">20%</output></label><input type="range" id="wLang" min="0" max="100" value="20"></div></div><label><input type="checkbox" id="requireKo" checked> 必须会韩语</label> · <label>负载上限 <input type="number" id="maxLoad" value="90" min="20" max="100" style="width:64px"></label><div class="toolbar"><button type="button" class="btn btn-sm" data-action="match">重新匹配</button><span class="sub">${esc(tm.method)}</span></div>${knowledgeTree()}</details>`}
function knowledgeTree(){const docs=state.data.talent_knowledge||[],teams=[...new Set(docs.filter(x=>x.kind==="team_guide").map(x=>x.path.split("/").slice(1,-1).join("/")))];return `<div style="margin-top:12px"><p class="sub">知识库目录：团队职责说明 → 专家档案 → 案例编号</p>${teams.map(t=>`<div class="knowledge-file">▸ ${esc(t)} <span class="sub">${docs.filter(x=>x.path.startsWith(`teams/${t}/`)&&x.kind==="expert_markdown").length} 份档案</span></div>`).join("")}</div>`}

/* ------------------------------------------------------------------ step 5 */
function step5(){const c=state.data.case,tm=c.talent_match,p=c.project,ps=state.data.project_state||{status:"none"},pv=state.data.project_preview||{},ap=state.data.archive_preview;
  if(!tm?.selected_team_ids?.length)return `${stepHead(5)}<div class="empty">先在第 4 步确认团队。<br><button type="button" class="btn btn-sm" data-goto="4" style="margin-top:10px">去确认团队</button></div>`;
  const needProject=ps.status==="none"||ps.status==="stale";
  const projectBox=`<section class="section human-zone ${needProject?"":"done"}"><div class="section-head"><h2>确认立项</h2><span class="sub">${p?esc(p.project_code):"按第 4 步的团队估算"}</span></div>
    ${ps.status==="stale"?`<div class="note warn">${esc(ps.reasons[0])}</div>`:""}
    ${needProject?`<p class="sub">团队：${(pv.team||[]).map(m=>`${esc(m.name)}（${esc(m.title)}）`).join("、")}</p><div class="quote-total">${Number(pv.total||0).toLocaleString()} <span style="font-size:16px">${esc(pv.currency||"")}</span></div><p class="sub">预计 ${pv.duration?.weeks||"—"} 周 · ${esc(pv.note||"")}</p><div class="toolbar"><button type="button" class="btn btn-seal btn-lg" data-action="project">确认立项</button></div>`:
      `<div class="quote-total">${Number(p.quote_total).toLocaleString()} <span style="font-size:16px">${esc(p.currency)}</span></div><p class="sub">立项人 ${esc(p.created_by)} · ${esc(fmtTime(p.created_at))} · ${esc(p.note)}</p><div class="table-wrap"><table class="data-table quote-table"><tbody>${(p.quote_lines||[]).map(x=>`<tr><td>${esc(x.role)}</td><td>${x.people} 人 × ${x.hours_each} 小时</td><td>${Number(x.amount).toLocaleString()} ${esc(p.currency)}</td></tr>`).join("")}</tbody></table></div><p class="sub">团队：${(p.team||[]).map(m=>esc(m.name)).join("、")}</p>`}
  </section>`;
  let archiveBox;
  if(!p||ps.status==="stale")archiveBox=`<section class="section quiet"><h2>写入案例库</h2><p class="sub">立项后，Agent 会自动生成脱敏案例。</p></section>`;
  else if(p.archived_as)archiveBox=`<section class="section human-zone done"><div class="section-head"><h2>写入案例库</h2></div><div class="stamp">已入库 ${esc(p.archived_as)}</div><p class="sub" style="margin-top:12px">授权人 ${esc(p.archived_by)} · ${esc(fmtTime(p.archived_at))}。下次匹配专家时，这个案例会被检索到。</p><details><summary>查看入库内容</summary><div class="lib-card">${esc(p.deid_review?.final||"")}</div></details></section>`;
  else archiveBox=`<section class="section human-zone"><div class="section-head"><h2>授权写入案例库</h2><span class="sub">你不需要逐句复核</span></div>
    <ul class="check-list"><li>Agent 已去除公司名、人名、统一社会信用代码、案号和文件名，共 ${ap?.replacements||0} 处</li><li>残留检查覆盖 ${ap?.checked_terms||0} 个已知名称与编号：${ap?.clean?"没有命中":"仍有命中"}</li><li>案例标注为接案阶段，发现仅为待核验线索，成员不计入专家业绩</li></ul>
    ${ap?.clean?"":`<div class="note warn">自动脱敏后仍有残留，暂时不能写入。请联系知识管理员。</div>`}
    <div class="toolbar"><button type="button" class="btn btn-seal btn-lg" data-action="archive" ${ap?.clean?"":"disabled"}>授权写入案例库</button></div>
    <details style="margin-top:12px"><summary>查看将写入的内容（只读）</summary><div class="lib-card">${esc(ap?.card?.summary||"")}</div></details>
    <p class="sub">自动检查不能保证绝对匿名；写入责任由授权人承担。</p></section>`;
  return `${stepHead(5)}<div class="grid-2">${projectBox}${archiveBox}</div><p class="sub">费率为示意的虚构费率，不是正式报价。</p>`}

/* ------------------------------------------------------------------ render */
function render(){const d=state.data;if(!d)return;renderChrome();
  if(state.creating){$("#content").innerHTML=newCaseView();return}
  const renderers=[step1,step2,step3,step4,step5];$("#content").innerHTML=renderers[state.step-1]();
  const img=$("#original-preview-image");if(img)img.addEventListener("error",async()=>{const msg=await originalFailureMessage(img.src);const st=$("#original-preview-status");if(st)st.textContent=msg;img.alt="原件无法预览"});
  if(state.step===2&&state.readerDoc&&$("#readerFrame"))loadReader();
  [["wSim","simOut"],["wExp","expOut"],["wLang","langOut"]].forEach(([a,b])=>{const x=$("#"+a),o=$("#"+b);if(x&&o)x.oninput=()=>o.value=x.value+"%"});
  if(state.step===4&&d.case&&(d.case.run_ids||[]).length&&!d.case.talent_match&&!state.matching)autoMatch();
}
function loadReader(){fetch(`/api/reader?case=${encodeURIComponent(id())}&doc=${encodeURIComponent(state.readerDoc)}&mode=${state.mode}`).then(async r=>{if(r.ok)return r.text();let m="";try{m=(await r.json()).error||""}catch{}return readerFailureHtml(r.status===404?MISSING_ON_SERVER:`阅读器暂时无法打开：${m||r.status}`)}).then(html=>{if($("#readerFrame"))$("#readerFrame").srcdoc=html}).catch(()=>{if($("#readerFrame"))$("#readerFrame").srcdoc=readerFailureHtml("无法连接服务，请稍后刷新页面再试。")})}
async function autoMatch(){state.matching=true;try{await post("/api/match",{top_k:5});await refresh()}catch(e){toast(`专家匹配失败：${e.message}`)}finally{state.matching=false}}
function goStep(n,anchor){state.creating=false;state.step=n;state.teamDraft=null;syncUrl();render();if(anchor)setTimeout(()=>document.getElementById(anchor)?.scrollIntoView({behavior:"smooth",block:"start"}),30);else window.scrollTo(0,0)}
/* ------------------------------------------------------------------ case management */
const SCOPE={acquisition_dd:"收购尽调",cross_border_dd:"跨境尽调",litigation:"诉讼 / 仲裁",claims:"保险理赔"};
async function openManage(){state.trash=(await api(`/api/trash?mode=${state.mode}`)).items;openModal(manageHtml())}
function manageHtml(){const cases=state.data.cases||[],trash=state.trash||[],pd=state.pendingDelete,pp=state.pendingPurge;
  const row=c=>`<tr><td><b>${esc(c.title)}</b><br><span class="sub">${esc(c.case_id)} · ${c.documents} 份文件${c.archived_as?` · 已入库 ${esc(c.archived_as)}`:""}</span></td><td class="sub">${esc(fmtTime(c.created_at))}</td><td class="row-actions">${pd===c.case_id?
      `<span class="confirm-inline">移入回收站？<button type="button" class="btn btn-sm btn-seal" data-action="delete-case" data-case="${esc(c.case_id)}">确认删除</button><button type="button" class="btn btn-sm" data-action="cancel-pending">取消</button></span>`:
      `<button type="button" class="btn btn-sm" data-action="open-case" data-case="${esc(c.case_id)}">打开</button><button type="button" class="btn btn-sm" data-action="edit-case" data-case="${esc(c.case_id)}">编辑</button><button type="button" class="btn btn-sm danger" data-action="ask-delete" data-case="${esc(c.case_id)}">删除</button>`}</td></tr>`;
  const trow=t=>`<tr><td><b>${esc(t.title)}</b><br><span class="sub">${esc(t.case_id)} · ${t.documents} 份文件</span></td><td class="sub">删除于 ${esc(t.deleted_at)}</td><td class="row-actions">${pp===t.name?
      `<span class="confirm-inline">永久删除后无法恢复？<button type="button" class="btn btn-sm btn-seal" data-action="purge-case" data-name="${esc(t.name)}">永久删除</button><button type="button" class="btn btn-sm" data-action="cancel-pending">取消</button></span>`:
      `<button type="button" class="btn btn-sm" data-action="restore-case" data-name="${esc(t.name)}">恢复</button><button type="button" class="btn btn-sm danger" data-action="ask-purge" data-name="${esc(t.name)}">永久删除</button>`}</td></tr>`;
  return `<h2>管理案例</h2><p class="sub">删除的案例先进入回收站，可以恢复；在回收站里“永久删除”后才真正删掉。已写入案例库的脱敏案例不会随案例删除。</p>
    ${cases.length?`<div class="table-wrap"><table class="data-table manage-table"><tbody>${cases.map(row).join("")}</tbody></table></div>`:`<div class="empty">没有案例</div>`}
    <h3 class="manage-sub">回收站 · ${trash.length}</h3>${trash.length?`<div class="table-wrap"><table class="data-table manage-table"><tbody>${trash.map(trow).join("")}</tbody></table></div>`:`<p class="sub">回收站是空的。</p>`}`}
function editHtml(c){const opt=(map,v)=>Object.entries(map).map(([k,l])=>`<option value="${k}" ${k===v?"selected":""}>${l}</option>`).join("");
  return `<h2>编辑案例信息</h2><p class="sub">${esc(c.case_id)}。修改委托范围或委托方类型后，下次运行 Agent 时资料清单会按新信息选择。</p><div class="grid-2">
    <div class="field"><label for="ecTitle">案例名称</label><input id="ecTitle" value="${esc(c.title)}"></div>
    <div class="field"><label for="ecCompany">目标公司</label><input id="ecCompany" value="${esc(c.target_company||"")}"></div>
    <div class="field"><label for="ecClient">委托客户</label><input id="ecClient" value="${esc(c.client_alias||"")}"></div>
    <div class="field"><label for="ecType">委托方类型</label><select id="ecType">${opt({investment_fund:"投资机构",law_firm:"律所",insurer:"保险公司"},c.client_type)}</select></div>
    <div class="field"><label for="ecScope">委托范围</label><select id="ecScope">${opt(SCOPE,c.engagement_scope)}</select></div>
    <div class="field"><label for="ecLang">译文统一语言</label><select id="ecLang">${opt({zh:"中文",ko:"韩文",en:"英文"},c.target_language)}</select></div>
  </div><div class="toolbar"><button type="button" class="btn btn-jade" data-action="save-case" data-case="${esc(c.case_id)}">保存修改</button><button type="button" class="btn" data-action="close-modal">取消</button></div>`}
function testRow(k){return `<div class="toolbar" style="margin:4px 0 12px"><button type="button" class="btn btn-sm" data-action="test-engine" data-engine="${k}">测试连接</button><span class="sub" id="test-${k}">用一段虚构的营业执照文字调用一次，确认能返回、格式能通过校验。</span></div>`}
function rerunButtons(){const running=state.data.active_run?.running;return ["ollama","claude"].map((k,i)=>`<button type="button" class="btn btn-sm" data-action="rerun" data-engine="${k}" ${running?"disabled":""}>${i+1} 用${MODE_LABEL[k]}${state.data.case_mode===k?"再次":""}分析</button>`).join(" ")}
function openModal(html){$("#modalBody").innerHTML=html;$("#modal").classList.remove("hidden")}
const closeModal=()=>$("#modal").classList.add("hidden");
function settingsHtml(){const es=state.engines;const row=k=>es?.[k]?`<p class="sub ${es[k].available?"":"warn-text"}">${es[k].available?"● 可用":"● 不可用"} · ${esc(es[k].model)} · ${esc(es[k].detail)}</p>`:`<p class="sub"><i class="spin"></i> 检查中…</p>`;
  return `<h2>模型设置</h2><p class="sub">新建案例时选择用哪种模型分析，一个案例之后的补件扫描都沿用同一种模型。这里检查本地模型状态、配置 API。</p>
  <h3>1 本地模型（Ollama）</h3><div id="ollamaState">${row("ollama")}</div>${testRow("ollama")}
  <h3>2 API</h3><div id="claudeState">${row("claude")}</div>${testRow("claude")}
  <p class="sub">接 DeepSeek 或中转站：地址含 <code>/chat/completions</code> 或只到 <code>/v1</code> 的，用 OpenAI 兼容格式；Claude 官方和 <code>https://api.deepseek.com/anthropic</code> 用 Anthropic 格式。模型名称必须和服务商后台列出的完全一致；测试失败时会列出这个服务提供的模型名。</p>
  <section id="apiConfigPanel"><div class="field"><label for="apiFormat">接口格式</label><select id="apiFormat"><option value="auto">自动判断（按地址）</option><option value="openai">OpenAI 兼容 · /v1/chat/completions（多数中转站、DeepSeek 官方）</option><option value="anthropic">Anthropic 兼容 · /v1/messages（Claude 官方、DeepSeek /anthropic）</option></select></div><div class="field"><label for="apiBaseUrl">API URL</label><input id="apiBaseUrl" type="url" placeholder="https://api.anthropic.com"></div><div class="field"><label for="apiModel">模型名称</label><input id="apiModel" placeholder="claude-opus-5-5"></div><div class="field"><label for="apiKey">API 密钥</label><input id="apiKey" type="password" placeholder="已保存时留空即可" autocomplete="new-password"></div><p class="sub" id="apiConfigState">密钥保存在本机 .env 文件中，不会回显。</p><button type="button" class="btn btn-sm" data-action="save-api-config">保存 API 配置</button></section>`}
async function loadClaudeConfig(){const cfg=await api("/api/config/claude");if($("#apiBaseUrl"))$("#apiBaseUrl").value=cfg.base_url||"";if($("#apiModel"))$("#apiModel").value=cfg.model||"";if($("#apiFormat"))$("#apiFormat").value=cfg.api_format||"auto";if($("#apiConfigState"))$("#apiConfigState").textContent=cfg.configured?"API 密钥已保存，不会回显":"尚未配置 API 密钥"}
function reportHtml(){return `<h2>报告预览与下载</h2><div class="toolbar"><select id="reportKind" class="plain"><option value="internal">中文内部版</option><option value="client">韩文客户版</option></select><button type="button" class="btn btn-sm" data-action="load-report">加载报告</button></div><div id="reportBody" class="sub" style="margin-top:12px">选择版本后加载。</div>`}

/* ------------------------------------------------------------------ events */
document.addEventListener("compositionend",e=>{if(e.target.id==="companyInput")searchFolders(e.target.value)});
document.addEventListener("input",e=>{if(e.target.id==="companyInput"&&!e.isComposing)searchFolders(e.target.value);if(e.target.id==="operatorInput")localStorage.setItem("dd.operator",e.target.value)});
document.addEventListener("change",async e=>{
  if(e.target.matches("[data-team]")){e.target.checked?state.teamDraft.add(e.target.dataset.team):state.teamDraft.delete(e.target.dataset.team);const keep=window.scrollY;render();window.scrollTo(0,keep);return}
  if(e.target.id==="caseSelect"&&e.target.value){state.caseId=e.target.value;state.step=1;state.creating=false;state.teamDraft=null;state.readerDoc="";await refresh();return}
  if(e.target.id==="readerSelect"){state.readerDoc=e.target.value;loadReader();return}
});
document.addEventListener("keydown",e=>{const g=e.target.closest?.("[data-graph-node]");if(g&&(e.key==="Enter"||e.key===" ")){e.preventDefault();state.selectedGraphNode=g.dataset.graphNode;render()}if(e.key==="Escape")closeModal();if(e.target.id==="companyInput"&&e.key==="Enter"&&!e.isComposing&&e.keyCode!==229&&state.folderQuery.trim())document.querySelector('[data-action="create-case"]')?.click()});
document.addEventListener("click",async e=>{
  const step=e.target.closest("[data-step]");if(step&&!step.disabled){goStep(Number(step.dataset.step));return}
  const go=e.target.closest("[data-goto]");if(go){goStep(Number(go.dataset.goto),go.dataset.anchor);return}
  const eng=e.target.closest("[data-engine]:not([data-action])");if(eng){state.engine=eng.dataset.engine;localStorage.setItem("dd.engine",state.engine);renderNewResultOnly();return}
  const folder=e.target.closest("[data-folder]");if(folder){state.folderPick=folder.dataset.folder;renderNewResultOnly();return}
  const node=e.target.closest("[data-graph-node]");if(node){state.selectedGraphNode=node.dataset.graphNode;const keep=window.scrollY;render();window.scrollTo(0,keep);return}
  const el=e.target.closest("[data-action]");if(!el)return;const act=el.dataset.action;
  try{
    if(act==="close-modal")return closeModal();
    if(act==="open-folder-root"){await post("/api/folders/open",{});toast("已在访达中打开资料库");return}
    if(act==="create-folder"){const r=await post("/api/folders/create",{name:state.folderQuery.trim()});toast(`已新建并打开 ${r.path}，放好文件后点“重新查找”`);return}
    if(act==="research-folder"){searchFolders(state.folderQuery);return}
    if(act==="manage-cases"){state.pendingDelete=state.pendingPurge="";await openManage();return}
    if(act==="ask-delete"){state.pendingDelete=el.dataset.case;state.pendingPurge="";$("#modalBody").innerHTML=manageHtml();return}
    if(act==="ask-purge"){state.pendingPurge=el.dataset.name;state.pendingDelete="";$("#modalBody").innerHTML=manageHtml();return}
    if(act==="cancel-pending"){state.pendingDelete=state.pendingPurge="";$("#modalBody").innerHTML=manageHtml();return}
    if(act==="delete-case"){const cid=el.dataset.case;await post("/api/cases/delete",{case_id:cid});state.pendingDelete="";if(cid===state.caseId){state.caseId="";state.step=1;state.teamDraft=null}await refresh();await openManage();toast(`已把 ${cid} 移入回收站`);return}
    if(act==="restore-case"){const r=await post("/api/cases/restore",{name:el.dataset.name});await refresh();await openManage();toast(`已恢复 ${r.case_id}`);return}
    if(act==="purge-case"){await post("/api/cases/purge",{name:el.dataset.name});state.pendingPurge="";await openManage();toast("已永久删除");return}
    if(act==="open-case"){closeModal();state.caseId=el.dataset.case;state.creating=false;state.step=1;state.teamDraft=null;state.readerDoc="";await refresh();return}
    if(act==="edit-case"){const cid=el.dataset.case;const c=cid===state.data.case?.case_id?state.data.case:(await api(`/api/state?mode=${state.mode}&case=${encodeURIComponent(cid)}`)).case;openModal(editHtml(c));return}
    if(act==="save-case"){const cid=el.dataset.case;await post("/api/cases/update",{case_id:cid,fields:{title:$("#ecTitle").value,target_company:$("#ecCompany").value,client_alias:$("#ecClient").value,client_type:$("#ecType").value,engagement_scope:$("#ecScope").value,target_language:$("#ecLang").value}});closeModal();await refresh();toast("案例信息已保存");return}
    if(act==="new-case"){state.creating=true;state.folderQuery="";state.folderResults=[];state.folderPick="";state.engines=null;syncUrl();render();loadEngines();$("#companyInput")?.focus();return}
    if(act==="test-engine"){const k=el.dataset.engine,out=$("#test-"+k);el.disabled=true;out.innerHTML='<i class="spin"></i> 正在调用…（本地模型首次加载可能要一两分钟）';
      try{const r=await post("/api/engines/test",{engine:k});out.innerHTML=`<span style="color:var(--jade)">✓ 可用</span> · ${esc(r.model)} · ${(r.latency_ms/1000).toFixed(1)} 秒 · ${r.tokens} tokens${r.attempts>1?` · 重试 ${r.attempts-1} 次后格式通过`:""}${r.format==="openai"?" · OpenAI 兼容格式":r.compat?" · Anthropic 兼容模式":""} · 测试文本被判为「${esc(r.category)}」`}catch(err){out.innerHTML=`<span class="warn-text">✗ ${esc(err.message)}</span>`}finally{el.disabled=false}return}
    if(act==="reload-engines"){state.engines=null;renderNewResultOnly();await loadEngines();return}
    if(act==="rerun"){const k=el.dataset.engine;await post("/api/run",{engine:k});await refresh();startPolling();toast(`已开始用${MODE_LABEL[k]}重新分析`);return}
    if(act==="cancel-new"){state.creating=false;await refresh();return}
    if(act==="create-case"){el.disabled=true;el.innerHTML='<i class="spin"></i> 正在创建并读取文件…';const hours=$("#asIsHours")?.value;
      const r=await post("/api/cases",{case_id:undefined,target_company:state.folderQuery.trim(),folder:state.folderPick,client_alias:$("#clientAlias")?.value||"",client_type:$("#clientType")?.value,engagement_scope:$("#engagementScope")?.value,engine:state.engine,target_language:$("#targetLanguage")?.value,target_industry:$("#targetIndustry")?.value||"general",as_is_hours:hours?Number(hours):null});
      state.caseId=r.case_id;state.creating=false;state.step=1;await refresh();
      toast(r.folder?`已从“${r.folder}”读取 ${r.imported.added.length} 份文件，Agent 开始分析`:"案例已创建；资料库里没有找到文件夹");return}
    if(act==="precomputed"){if(!confirm("打开预计算演示案卷 CKDEMO01？若已存在会先备份再替换。"))return;const r=await post("/api/precomputed",{replace:true});state.caseId=r.case_id;state.creating=false;state.step=1;await refresh();toast("已打开预计算演示案卷");return}
    if(act==="run"){await post("/api/run",{});await refresh();startPolling();return}
    if(act==="rescan"){const r=await post("/api/rescan",{});await refresh();if(r.run_started)startPolling();toast(r.added.length?`读取到 ${r.added.length} 份新文件（${r.batch}），Agent 正在重新分析`:"文件夹里没有新文件");return}
    if(act==="upload"){const files=$("#fileInput")?.files;if(!files?.length)throw new Error("先选择文件");const form=new FormData();for(const f of files)form.append("files",f);const batch=(state.data.case.documents||[]).length?"supplement-manual":"initial";await api(`/api/upload?case=${encodeURIComponent(id())}&mode=${state.mode}&batch=${batch}`,{method:"POST",body:form});await post("/api/run",{});await refresh();startPolling();toast("文件已保存，Agent 开始分析");return}
    if(act==="open-doc"){state.readerDoc=el.dataset.doc;goStep(2,"reader");return}
    if(act==="check"){const keep=window.scrollY;await post("/api/material-check",{key:el.dataset.key,verdict:el.dataset.verdict});await refresh();window.scrollTo(0,keep);return}
    if(act==="send-email"){el.disabled=true;const r=await post("/api/email/send",{});await refresh();toast(r.delivered?`补件邮件已发送至 ${r.to}`:`已记录补件邮件（${r.note}）`);return}
    if(act==="match"){const w=["wSim","wExp","wLang"].map(x=>Number($("#"+x)?.value||0)/100);state.teamDraft=null;await post("/api/match",{weights:{similarity:w[0],experience:w[1],language:w[2],load:.1},require_korean:$("#requireKo")?.checked,max_load:Number($("#maxLoad")?.value||90),top_k:5});await refresh();toast("已重新匹配");return}
    if(act==="save-team"){await post("/api/team",{selected:[...state.teamDraft]});state.teamDraft=null;await refresh();toast("团队已确认");return}
    if(act==="project"){const p=await post("/api/project",{});await refresh();toast(`已立项 ${p.project_code}`);return}
    if(act==="archive"){if(!confirm("授权把 Agent 脱敏后的案例写入共享案例库？"))return;const r=await post("/api/archive",{});await refresh();toast(`已写入案例库 ${r.library_id}`);return}
    if(act==="source"){openModal(`<h2>来源核验</h2><p class="sub">${esc(el.dataset.location)} · ${esc(el.dataset.doc)}</p><blockquote>${esc(el.dataset.quote)}</blockquote><iframe class="report-frame" title="原件" src="/api/original?case=${encodeURIComponent(id())}&doc=${encodeURIComponent(el.dataset.doc)}&mode=${state.mode}"></iframe>`);return}
    if(act==="settings"){openModal(settingsHtml());await loadClaudeConfig();if(!state.engines){await loadEngines();openModal(settingsHtml());await loadClaudeConfig()}return}
    if(act==="save-api-config"){const cfg=await api("/api/config/claude",{method:"POST",body:JSON.stringify({base_url:$("#apiBaseUrl").value,model:$("#apiModel").value,api_key:$("#apiKey").value,api_format:$("#apiFormat").value})});$("#apiKey").value="";$("#apiConfigState").textContent=cfg.configured?"API 配置已保存，密钥不会回显":"尚未配置 API 密钥";state.engines=null;await loadEngines();const cs=$("#claudeState"),e=state.engines?.claude;if(cs&&e)cs.innerHTML=`<p class="sub">${e.available?"● 可用":"● 不可用"} · ${esc(e.model)} · ${esc(e.detail)}</p>`;toast("API 配置已保存");return}
    if(act==="report"){if(!id())throw new Error("先创建或打开一个案例");openModal(reportHtml());return}
    if(act==="load-report"){const kind=$("#reportKind").value,r=await api(`/api/report?case=${encodeURIComponent(id())}&kind=${kind}&mode=${state.mode}`);const url=URL.createObjectURL(new Blob([r.markdown],{type:"text/markdown;charset=utf-8"}));$("#reportBody").innerHTML=`<p>${r.status==="approved"?'<span class="tag green">已确认</span>':'<span class="tag amber">草稿</span>'} ${esc(r.note)}</p><div class="toolbar"><a class="btn btn-sm" href="${url}" download="${id()}_${kind}.md">下载 Markdown</a><button type="button" class="btn btn-sm" id="htmlDownload">下载 HTML</button></div><iframe class="report-frame" id="reportFrame" title="报告预览"></iframe>`;$("#reportFrame").srcdoc=r.html;$("#htmlDownload").onclick=()=>{const u=URL.createObjectURL(new Blob([r.html],{type:"text/html"}));const a=document.createElement("a");a.href=u;a.download=`${id()}_${kind}.html`;a.click();URL.revokeObjectURL(u)};return}
  }catch(err){toast(err.message||"操作失败");if(el.tagName==="BUTTON")el.disabled=false;render()}
});
$("#operatorInput").value=localStorage.getItem("dd.operator")||"";
async function init(){try{await refresh()}catch(e){$("#content").innerHTML=`<div class="empty">本地服务连接失败：${esc(e.message)}<br>请在项目目录运行 <code>.venv/bin/python server.py</code></div>`}}
init();
