"""全文阅读器：左边原文、右边译文逐段对照，原文里用颜色标出已核实的事实和风险证据，点击标注看字段、值、位置和摘录。

输出是一段自包含的 HTML（CSS、JS 全部内联，不引用任何外部资源），可直接放进 Streamlit 的 components.html 或保存为文件。
所有来自文件、译文、事实的文字都先做 HTML 转义；标注数据放在 JSON 里（转义 < > &），由脚本用 textContent 写入页面，不使用 innerHTML。
标注只覆盖程序已核实的事实（证据不足的不标）和风险的原文证据；译文一侧不加标注。
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, replace

from .models import TextBlock
from .textutil import locate_quote

KIND_BY_FIELD = {"party": "party", "date": "date", "amount": "amount", "equity": "equity", "risk_clue": "risk"}
KIND_LABEL = {"party": "主体", "date": "日期", "amount": "金额", "equity": "持股", "risk": "风险", "other": "其他"}
STATUS_TEXT = {"verified": "已核实", "corrected": "已核实（位置已更正）", "high": "高优先级", "medium": "中优先级", "low": "低优先级", "info": "提示"}
LANG_NAME = {"zh": "中文", "ko": "한국어", "en": "English", "unknown": "未识别"}
TABLE_POS = re.compile(r"^表(\d+)\s*第(\d+)行\s*第(\d+)列")


@dataclass
class Mark:
    block_id: str
    quote: str
    kind: str  # party / date / amount / equity / risk / other
    fact_id: str
    label: str
    value: str
    status: str
    location: str


def marks_for_doc(view: dict, doc_id: str) -> list[Mark]:
    """该文件的标注：已核实事实的来源摘录 + 风险的原文证据。证据不足的来源不标注。"""
    out: list[Mark] = []
    doc = next((d for d in view.get("doc_summaries", []) if d["doc_id"] == doc_id), None)
    for sec in (doc or {}).get("sections", []):
        for it in sec["items"]:
            for s in it.get("sources", []):
                if s.get("status") != "insufficient" and s.get("block_id") and s.get("quote"):
                    out.append(Mark(s["block_id"], s["quote"], KIND_BY_FIELD.get(sec["field"], "other"), it["fact_id"], sec["label"],
                                    it["value"], it.get("evidence_status", "verified"), s.get("location_label", "")))
    for r in view.get("risks", []):
        for s in r.get("sources", []):
            if s.get("doc_id") == doc_id and s.get("status") != "insufficient" and s.get("block_id") and s.get("quote"):
                out.append(Mark(s["block_id"], s["quote"], "risk", r["risk_id"], f"风险 · {r.get('dimension_label', '')}", r["title"],
                                r.get("severity", "info"), s.get("location_label", "")))
    return out


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def _apply_marks(text: str, marks: list[Mark], registry: list[Mark]) -> str:
    """在原文上给摘录套标注。摘录是归一化后保存的，所以用 locate_quote 在原文里定位；与已加标注重叠的跳过，
    风险标注优先，其次摘录更长的优先。定位出区间后分段转义，转义前后的文字不会混在一起。"""
    spans: list[tuple[int, int, int]] = []
    for m in sorted(marks, key=lambda m: (m.kind != "risk", -len(m.quote))):
        at = 0
        while (loc := locate_quote(text, m.quote, at)) is not None:
            if not any(loc[0] < e and s < loc[1] for s, e, _ in spans):
                registry.append(replace(m, quote=text[loc[0]:loc[1]]))  # 侧栏显示原文的原样文字，而不是归一化后保存的摘录
                spans.append((loc[0], loc[1], len(registry) - 1))
                break
            at = loc[0] + 1
    out, pos = [], 0
    for s, e, mid in sorted(spans):
        m = registry[mid]
        out += [html.escape(text[pos:s], quote=False),
                f'<mark class="k-{_esc(m.kind)}" data-mid="{mid}" data-fid="{_esc(m.fact_id)}">{html.escape(text[s:e], quote=False)}</mark>']
        pos = e
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out)


def _tr_cell(entry: dict | None, missing_reason: str, block: TextBlock, tgt_lang: str) -> tuple[str, list[str], str]:
    """返回（译文单元的 HTML，一致性提示，用于搜索的译文纯文本）。"""
    if entry and entry.get("text"):
        flags = list(entry.get("flags") or [])
        return f'<div class="t">{_esc(entry["text"])}</div>' + "".join(f'<div class="flag">⚠ {_esc(f)}</div>' for f in flags), flags, entry["text"]
    if not entry and block.lang == tgt_lang:  # 这一段本来就是目标语言，翻译流程不会处理它
        return f'<div class="none">原文已是{_esc(LANG_NAME.get(tgt_lang, tgt_lang))}，无需翻译</div>', [], ""
    st = (entry or {}).get("status")
    why = {"failed": f"翻译失败：{(entry or {}).get('error', '')}".rstrip("：").rstrip(":"), "missing_demo": "演示模式没有该段预置译文",
           "missing": "模型没有返回该段译文"}.get(st) or missing_reason
    return f'<div class="none">未翻译{f"（{_esc(why)}）" if why else ""}</div>', [], ""


CSS = """
body{margin:0;font:14px/1.6 -apple-system,"PingFang SC","Noto Sans CJK SC","Malgun Gothic",sans-serif;color:#1f2933;background:#fff}
.bar{position:sticky;top:0;z-index:5;background:#f6f8fb;border-bottom:1px solid #dde3ea;padding:6px 10px;display:flex;gap:12px;flex-wrap:wrap;align-items:center;font-size:13px}
.bar label{cursor:pointer;white-space:nowrap}.bar input[type=search]{padding:3px 6px;border:1px solid #c6cfd9;border-radius:4px;min-width:140px}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:3px;vertical-align:baseline}
.sw.k-party{background:#dbeafe}.sw.k-date{background:#dcfce7}.sw.k-amount{background:#fde9c8}.sw.k-equity{background:#ede4fb}.sw.k-risk{background:#fde0de;border-bottom:2px solid #c0392b}.sw.k-other{background:#e8ecf0}
.head,.row{display:grid;grid-template-columns:1fr 1fr;gap:0}.head>div{padding:4px 10px;font-weight:600;color:#52606d;border-bottom:1px solid #dde3ea}
.row>div{padding:6px 10px;border-bottom:1px solid #eef1f5;white-space:pre-wrap;word-break:break-word}.row>div+div{border-left:1px solid #eef1f5}
.row:hover>div{background:#f3f7fc}.row[data-flagged="1"]>div:last-child{background:#fffaf0}
.none{color:#9aa5b1;font-style:italic}.flag{margin-top:4px;color:#b45309;font-size:12px}
table{border-collapse:collapse;width:100%}td{border:1px solid #dde3ea;padding:3px 6px;vertical-align:top}
mark{background:none;cursor:pointer;border-radius:2px;padding:0 1px}
mark.k-party{background:#dbeafe}mark.k-date{background:#dcfce7}mark.k-amount{background:#fde9c8}mark.k-equity{background:#ede4fb}
mark.k-risk{background:#fde0de;border-bottom:2px solid #c0392b}mark.k-other{background:#e8ecf0}
.hide-party mark.k-party,.hide-date mark.k-date,.hide-amount mark.k-amount,.hide-equity mark.k-equity,.hide-risk mark.k-risk,.hide-other mark.k-other{background:none;border-bottom:none}
#card{position:sticky;bottom:0;background:#fff;border-top:2px solid #3b5b92;padding:8px 12px;font-size:13px;min-height:20px;box-shadow:0 -2px 6px rgba(0,0,0,.06)}
#card b{color:#3b5b92}#card .q{background:#f3f4f6;padding:1px 4px;border-radius:3px}
"""

JS = """
(function(){
  var root=document.getElementById('reader'),data=JSON.parse(document.getElementById('marks-data').textContent);
  var only=document.getElementById('only-flagged'),q=document.getElementById('q'),card=document.getElementById('card');
  document.querySelectorAll('[data-toggle]').forEach(function(cb){cb.addEventListener('change',function(){root.classList.toggle('hide-'+cb.getAttribute('data-toggle'),!cb.checked);});});
  function apply(){var n=q.value.trim().toLowerCase();root.querySelectorAll('.row').forEach(function(r){
    var ok=true;if(only.checked&&r.getAttribute('data-flagged')!=='1')ok=false;if(n&&r.getAttribute('data-text').indexOf(n)<0)ok=false;r.style.display=ok?'':'none';});}
  only.addEventListener('change',apply);q.addEventListener('input',apply);
  function line(label,text,cls){var s=document.createElement('span');var b=document.createElement('b');b.textContent=label;s.appendChild(b);
    var t=document.createElement('span');if(cls)t.className=cls;t.textContent=text;s.appendChild(t);s.appendChild(document.createTextNode('　'));return s;}
  root.addEventListener('click',function(e){var m=e.target.closest?e.target.closest('mark'):null;if(!m)return;var d=data[m.getAttribute('data-mid')];if(!d)return;
    card.textContent='';card.appendChild(line('字段：',d.label));card.appendChild(line('值：',d.value));card.appendChild(line('核实状态：',d.status));
    card.appendChild(line('位置：',d.location));card.appendChild(line('原文摘录：',d.quote,'q'));});
})();
"""


def build_reader_html(doc_name: str, blocks: list[TextBlock], translation: dict, marks: list[Mark], src_lang: str, tgt_lang: str,
                      missing_reason: str = "") -> str:
    entries = (translation or {}).get("blocks", {})
    by_block: dict[str, list[Mark]] = {}
    for m in marks:
        by_block.setdefault(m.block_id, []).append(m)
    registry: list[Mark] = []

    def row(ids: list[str], left: str, right: str, flagged: bool, text: str) -> str:
        return (f'<div class="row" data-block="{_esc(ids[0])}" data-flagged="{int(flagged)}" data-text="{_esc(text.lower())}">'
                f"<div>{left}</div><div>{right}</div></div>")

    rows: list[str] = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        tp = TABLE_POS.match(b.table_pos or "")
        if tp:  # 同一张表的连续单元格：左右各渲染成结构相同的表格
            j = i
            while j < len(blocks) and (m2 := TABLE_POS.match(blocks[j].table_pos or "")) and m2.group(1) == tp.group(1):
                j += 1
            cells = [(int(TABLE_POS.match(x.table_pos).group(2)), int(TABLE_POS.match(x.table_pos).group(3)), x) for x in blocks[i:j]]
            grid: dict[int, dict[int, TextBlock]] = {}
            for r_, c_, x in cells:
                grid.setdefault(r_, {})[c_] = x
            ncol = max(c_ for _, c_, _ in cells)
            left, right, flagged, texts = ["<table>"], ["<table>"], False, []
            for r_ in sorted(grid):
                left.append("<tr>")
                right.append("<tr>")
                for c_ in range(1, ncol + 1):
                    x = grid[r_].get(c_)
                    if x is None:
                        left.append("<td></td>")
                        right.append("<td></td>")
                        continue
                    cell_html, flags, tt = _tr_cell(entries.get(x.block_id), missing_reason, x, tgt_lang)
                    flagged = flagged or bool(flags) or any(m.kind == "risk" for m in by_block.get(x.block_id, []))
                    texts += [x.text, tt]
                    left.append(f"<td>{_apply_marks(x.text, by_block.get(x.block_id, []), registry)}</td>")
                    right.append(f"<td>{cell_html}</td>")
                left.append("</tr>")
                right.append("</tr>")
            left.append("</table>")
            right.append("</table>")
            rows.append(row([x.block_id for _, _, x in cells], "".join(left), "".join(right), flagged, " ".join(texts)))
            i = j
            continue
        cell_html, flags, tt = _tr_cell(entries.get(b.block_id), missing_reason, b, tgt_lang)
        risky = any(m.kind == "risk" for m in by_block.get(b.block_id, []))
        rows.append(row([b.block_id], _apply_marks(b.text, by_block.get(b.block_id, []), registry), cell_html, bool(flags) or risky, f"{b.text} {tt}"))
        i += 1

    kinds = sorted({m.kind for m in registry}, key=lambda k: list(KIND_LABEL).index(k) if k in KIND_LABEL else 99)
    toggles = "".join(f'<label><input type="checkbox" data-toggle="{_esc(k)}" checked><span class="sw k-{_esc(k)}"></span>{_esc(KIND_LABEL.get(k, k))}</label>'
                      for k in kinds)
    payload = {str(n): {"fact_id": m.fact_id, "label": m.label, "value": m.value, "status": STATUS_TEXT.get(m.status, m.status),
                        "location": m.location, "quote": m.quote, "kind": m.kind} for n, m in enumerate(registry)}
    blob = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (f'<!doctype html><html lang="{_esc(src_lang)}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{_esc(doc_name)}</title><style>{CSS}</style></head><body>"
            f'<div class="bar"><b>{_esc(doc_name)}</b><span>标注：</span>{toggles or "<span>（本文件没有已核实的标注）</span>"}'
            f'<label><input type="checkbox" id="only-flagged">只看有问题的段落</label>'
            f'<input type="search" id="q" placeholder="搜索原文或译文"></div>'
            f'<div id="reader"><div class="head"><div>原文（{_esc(LANG_NAME.get(src_lang, src_lang))}）</div><div>译文（{_esc(LANG_NAME.get(tgt_lang, tgt_lang))}）</div></div>'
            f'{"".join(rows)}</div><div id="card">点击正文里的彩色标注，可查看它对应的字段、值、核实状态和原文位置。</div>'
            f'<script type="application/json" id="marks-data">{blob}</script><script>{JS}</script></body></html>')
