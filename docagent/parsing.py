"""文件解析与 OCR 工具。

每个工具只做一件事、返回结构化结果；“用哪个工具、失败后怎么办”由 agent.py 中的策略决定：
- pdf_text_layer (PyMuPDF)  主解析器；失败时 → pdf_text_pypdf 替代解析器
- 页面文本层为空（扫描页）  → ocr_pdf_page（渲染为图片后调用 Tesseract）
- 图片                      → ocr_image
- docx_parse (python-docx)  主解析器；失败时 → docx_parse_xml 直接读取 XML 的替代解析器
- txt_parse / eml_parse
OCR 通过固定参数调用本机 tesseract 可执行文件（不经过 shell、不拼接用户输入的命令）。
"""
from __future__ import annotations

import csv
import email
import email.policy
import io
import re
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .config import Settings
from .models import TextBlock
from .textutil import clean_ocr_text, detect_lang

SUPPORTED_EXTS = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".eml"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
MIN_PAGE_CHARS = 15  # 少于该字符数的 PDF 页视为“无文本层”，需要 OCR


class ToolError(Exception):
    """工具执行失败（可由策略决定重试/替代/人工处理）。"""

    def __init__(self, message: str, kind: str = "error", retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


class OCRUnavailable(ToolError):
    def __init__(self, message: str):
        super().__init__(message, kind="ocr_unavailable", retryable=False)


@dataclass
class ParseOutput:
    blocks: list[TextBlock] = field(default_factory=list)
    page_count: Optional[int] = None
    paragraph_count: Optional[int] = None
    pages_needing_ocr: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    method: str = ""


def _join_lines(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out = ""
    for ln in lines:
        if not out:
            out = ln
        elif re.match(r"[一-鿿（），。：；]", out[-1]) or re.match(r"[一-鿿（），。：；]", ln[0]):
            out += ln
        else:
            out += " " + ln
    return out


LIST_MARKER = re.compile(r"^(?:[一二三四五六七八九十]+、|[（(]?\d+[)）.、]\s*|第[一二三四五六七八九十\d]+[条章节]|[•·\-–]\s)")


def merge_wrapped_lines(raw: list[tuple[float, float, float, float, str]]) -> list[str]:
    """把 PDF 里“一行一个块”的换行文本拼回自然段。

    相邻两块满足：垂直间距小于行高的 0.8 倍、上一块写到了版心右缘附近（说明是被迫换行）、
    下一块不是以“一、/1./第X条”开头的新条目，才合并；否则保持分段。
    """
    if not raw:
        return []
    right = max(r[2] for r in raw)
    out: list[list] = []  # [x1, last_y1, last_h, text]
    for x0, y0, x1, y1, text in raw:
        h = max(y1 - y0, 1.0)
        if out:
            px1, py1, ph, ptext = out[-1]
            wrapped = (0 <= y0 - py1 < 0.8 * ph) and px1 >= right - 2.5 * ph and not LIST_MARKER.match(text)
            if wrapped:
                out[-1] = [x1, y1, h, _join_lines(ptext + "\n" + text)]
                continue
        out.append([x1, y1, h, text])
    return [o[3] for o in out]


def _mk(blocks: list[TextBlock], **kw) -> TextBlock:
    text = kw["text"]
    b = TextBlock(block_id=f"b{len(blocks) + 1:04d}", order=len(blocks) + 1, lang=detect_lang(text), **kw)
    blocks.append(b)
    return b


# ================================================================ PDF
def pdf_text_layer(path: Path) -> ParseOutput:
    """主解析器：PyMuPDF 读取文本层，按页、按文本块切分，记录实际页码。"""
    try:
        import pymupdf as fitz  # PyMuPDF
    except ImportError as e:  # pragma: no cover
        raise ToolError(f"PyMuPDF 未安装: {e}", kind="dependency")
    fitz.TOOLS.mupdf_display_errors(False); fitz.TOOLS.mupdf_display_warnings(False)  # 解析失败通过 ToolError 记录到执行日志，不直接打印到终端
    try:
        doc = fitz.open(str(path))
    except Exception as e:
        raise ToolError(f"PyMuPDF 无法打开 PDF（可能已损坏）: {type(e).__name__}", kind="corrupt")
    out = ParseOutput(method="pdf_text_layer", page_count=doc.page_count)
    try:
        if doc.page_count == 0:
            raise ToolError("PDF 没有页面", kind="corrupt")
        for pno in range(doc.page_count):
            page = doc.load_page(pno)
            raw_blocks = page.get_text("blocks", sort=True)
            texts = merge_wrapped_lines([(b[0], b[1], b[2], b[3], _join_lines(b[4])) for b in raw_blocks
                                         if len(b) >= 7 and b[6] == 0 and b[4].strip()])
            chars = sum(len(t.replace(" ", "")) for t in texts)
            if chars < MIN_PAGE_CHARS:
                out.pages_needing_ocr.append(pno + 1)
                continue
            for t in texts:
                _mk(out.blocks, text=t, page=pno + 1, source="text_layer", kind="paragraph")
    finally:
        doc.close()
    return out


def pdf_text_pypdf(path: Path) -> ParseOutput:
    """替代解析器：pypdf。只在主解析器失败时使用。"""
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover
        raise ToolError(f"pypdf 未安装: {e}", kind="dependency")
    try:
        reader = PdfReader(str(path), strict=False)
        n = len(reader.pages)
    except Exception as e:
        raise ToolError(f"pypdf 也无法读取该 PDF: {type(e).__name__}", kind="corrupt")
    out = ParseOutput(method="pdf_text_pypdf", page_count=n)
    for i, page in enumerate(reader.pages, 1):
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        paras = [p for p in re.split(r"\n\s*\n", txt) if p.strip()]
        if sum(len(p.strip()) for p in paras) < MIN_PAGE_CHARS:
            out.pages_needing_ocr.append(i)
            continue
        for p in paras:
            _mk(out.blocks, text=_join_lines(p), page=i, source="text_layer")
    return out


def render_pdf_page(path: Path, page: int, dpi: int = 300) -> bytes:
    import pymupdf as fitz

    with fitz.open(str(path)) as doc:
        pix = doc.load_page(page - 1).get_pixmap(dpi=dpi)
        return pix.tobytes("png")


def render_pdf_page_highlight(path: Path, page: int, quote: str = "", dpi: int = 110) -> tuple[bytes, bool]:
    """引用预览：渲染页面，若文本层中能找到摘录则高亮。返回 (png, 是否高亮成功)。"""
    import pymupdf as fitz

    with fitz.open(str(path)) as doc:
        p = doc.load_page(page - 1)
        hit = False
        if quote:
            q = quote.strip()
            rects = p.search_for(q) or (p.search_for(q[:30]) if len(q) > 30 else [])
            for r in rects:
                annot = p.add_highlight_annot(r)
                annot.update()
                hit = True
        pix = p.get_pixmap(dpi=dpi)
        return pix.tobytes("png"), hit


# ================================================================ OCR
def tesseract_langs(settings: Settings) -> list[str]:
    exe = settings.tesseract_path()
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20)
        return [ln.strip() for ln in r.stdout.splitlines()[1:] if ln.strip()]
    except Exception:
        return []


def ocr_status(settings: Settings) -> dict:
    exe = settings.tesseract_path()
    langs = tesseract_langs(settings) if exe else []
    wanted = settings.ocr_langs.split("+")
    missing = [l for l in wanted if l not in langs]
    return {"available": bool(exe) and not missing, "exe": exe, "langs": langs, "missing_langs": missing if exe else wanted}


def _run_tesseract(img_png: bytes, settings: Settings, timeout: float, psm: int = 3) -> list[dict]:
    exe = settings.tesseract_path()
    if not exe:
        raise OCRUnavailable("未找到 tesseract 可执行文件。macOS: brew install tesseract tesseract-lang；"
                             "Ubuntu: apt install tesseract-ocr tesseract-ocr-chi-sim")
    status = ocr_status(settings)
    if status["missing_langs"]:
        raise OCRUnavailable(f"Tesseract 缺少语言包 {status['missing_langs']}（需要 {settings.ocr_langs}）")
    with tempfile.TemporaryDirectory() as td:
        ip = Path(td) / "page.png"
        ip.write_bytes(img_png)
        cmd = [exe, str(ip), "stdout", "-l", settings.ocr_langs, "--psm", str(psm), "tsv"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ToolError(f"OCR 超时（>{timeout:.0f}s）", kind="timeout", retryable=True)
        if r.returncode != 0:
            raise ToolError(f"tesseract 返回错误码 {r.returncode}", kind="ocr_error", retryable=True)
    rows = list(csv.DictReader(io.StringIO(r.stdout), delimiter="\t", quoting=csv.QUOTE_NONE))
    groups: dict[tuple, dict] = {}
    for row in rows:
        try:
            if row.get("level") != "5" or not (row.get("text") or "").strip():
                continue
            key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))  # 每一行一个文本块，便于精确引用
            line = int(row["line_num"])
            conf = float(row["conf"])
        except (KeyError, ValueError, TypeError):
            continue
        g = groups.setdefault(key, {"lines": {}, "confs": []})
        g["lines"].setdefault(line, []).append(row["text"])
        if conf >= 0:
            g["confs"].append(conf)
    out = []
    for key in sorted(groups):
        g = groups[key]
        text = _join_lines("\n".join(" ".join(ws) for _, ws in sorted(g["lines"].items())))
        text = clean_ocr_text(text)
        if len(text.replace(" ", "")) < 2:
            continue
        conf = sum(g["confs"]) / len(g["confs"]) / 100 if g["confs"] else None
        out.append({"text": text, "conf": conf})
    return out


def ocr_pdf_page(path: Path, page: int, settings: Settings, dpi: int = 300) -> list[TextBlock]:
    try:
        png = render_pdf_page(path, page, dpi=dpi)
    except Exception as e:
        raise ToolError(f"无法渲染第 {page} 页用于 OCR: {type(e).__name__}", kind="render")
    items = _run_tesseract(png, settings, settings.ocr_timeout_s)
    return [TextBlock(block_id="", order=0, text=i["text"], page=page, source="ocr", kind="ocr_block",
                      ocr_confidence=i["conf"], lang=detect_lang(i["text"])) for i in items]


def image_to_png(path: Path, min_width: int = 1500, max_width: int | None = None) -> bytes:
    """读取图片并转成 PNG 字节：小图放大（tesseract 用），大图缩小（送识图模型用）。"""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as im:
            im.load()
            im = im.convert("RGB")
            if min_width and im.width < min_width:
                scale = min_width / im.width
                im = im.resize((int(im.width * scale), int(im.height * scale)))
            elif max_width and im.width > max_width:
                scale = max_width / im.width
                im = im.resize((int(im.width * scale), int(im.height * scale)))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
    except (UnidentifiedImageError, OSError) as e:
        raise ToolError(f"图片无法打开（可能已损坏）: {type(e).__name__}", kind="corrupt")


def ocr_image(path: Path, settings: Settings) -> ParseOutput:
    png = image_to_png(path)
    items = _run_tesseract(png, settings, settings.ocr_timeout_s)
    out = ParseOutput(method="ocr_tesseract", page_count=1)
    for i in items:
        _mk(out.blocks, text=i["text"], page=1, source="ocr", kind="ocr_block", ocr_confidence=i["conf"])
    if not out.blocks:
        out.notes.append("OCR 未识别出文字")
    return out


def lines_to_output(lines: list[str], method: str) -> ParseOutput:
    """识图模型返回的文字行 → 单页的 OCR 文本块（没有逐行置信度）。"""
    out = ParseOutput(method=method, page_count=1)
    for ln in lines:
        _mk(out.blocks, text=ln, page=1, source="ocr", kind="ocr_block")
    return out


# ================================================================ DOCX
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _walk_docx_body(body, out: ParseOutput) -> None:
    para_idx = 0
    table_idx = 0
    for child in list(body):
        tag = child.tag
        if tag == W_NS + "p":
            text = "".join((t.text or "") for t in child.iter(W_NS + "t")).strip()
            if text:
                para_idx += 1
                _mk(out.blocks, text=text, paragraph_index=para_idx, source="docx", kind="paragraph")
        elif tag == W_NS + "tbl":
            table_idx += 1
            for r_i, row in enumerate([r for r in list(child) if r.tag == W_NS + "tr"], 1):
                for c_i, cell in enumerate([c for c in list(row) if c.tag == W_NS + "tc"], 1):
                    text = " ".join(
                        "".join((t.text or "") for t in p.iter(W_NS + "t")) for p in cell.iter(W_NS + "p")
                    ).strip()
                    if text:
                        _mk(out.blocks, text=text, table_pos=f"表{table_idx} 第{r_i}行 第{c_i}列",
                            source="docx", kind="table_cell")
    out.paragraph_count = para_idx


def docx_parse(path: Path) -> ParseOutput:
    """主解析器：python-docx（同时校验包结构）。按正文顺序输出段落和表格单元格。"""
    try:
        import docx  # python-docx
    except ImportError as e:  # pragma: no cover
        raise ToolError(f"python-docx 未安装: {e}", kind="dependency")
    try:
        d = docx.Document(str(path))
    except Exception as e:
        raise ToolError(f"python-docx 无法打开: {type(e).__name__}", kind="corrupt")
    out = ParseOutput(method="docx")
    _walk_docx_body(d.element.body, out)
    return out


def docx_parse_xml(path: Path) -> ParseOutput:
    """替代解析器：直接读取 word/document.xml。"""
    from defusedxml import ElementTree as SafeET  # 防 XXE / 实体膨胀

    try:
        with zipfile.ZipFile(path) as z:
            root = SafeET.fromstring(z.read("word/document.xml"))
    except Exception as e:
        raise ToolError(f"DOCX XML 也无法读取: {type(e).__name__}", kind="corrupt")
    body = root.find(W_NS + "body")
    if body is None:
        raise ToolError("DOCX 缺少正文", kind="corrupt")
    out = ParseOutput(method="docx_xml_fallback")
    _walk_docx_body(body, out)
    return out


# ================================================================ TXT / EML
def _decode(data: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace"), "latin-1(可能乱码)"


def txt_parse(path: Path) -> ParseOutput:
    text, enc = _decode(path.read_bytes())
    out = ParseOutput(method="txt")
    if enc.startswith("latin"):
        out.notes.append("文本编码无法识别，已按 latin-1 读取，可能出现乱码")
    para_idx = 0
    for chunk in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = [ln.strip() for ln in chunk.split("\n") if ln.strip()]
        if not lines:
            continue
        # 每一行若较短（如抬头/列表）单独成段，长行合并
        para_idx += 1
        _mk(out.blocks, text=_join_lines("\n".join(lines)) if len(lines) > 1 and all(len(l) > 40 for l in lines[:-1]) else "\n".join(lines),
            paragraph_index=para_idx, source="txt")
    out.paragraph_count = para_idx
    return out


def eml_parse(path: Path) -> ParseOutput:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    out = ParseOutput(method="eml")
    header = "\n".join(f"{h}: {msg.get(h, '')}" for h in ("From", "To", "Date", "Subject") if msg.get(h))
    para_idx = 0
    if header:
        para_idx += 1
        _mk(out.blocks, text=header, paragraph_index=para_idx, source="txt")
    body = msg.get_body(preferencelist=("plain",))
    text = body.get_content() if body else ""
    for chunk in re.split(r"\n\s*\n", text):
        if chunk.strip():
            para_idx += 1
            _mk(out.blocks, text=chunk.strip(), paragraph_index=para_idx, source="txt")
    atts = [a.get_filename() for a in msg.iter_attachments()]
    if atts:
        out.notes.append(f"邮件含 {len(atts)} 个附件，当前版本未自动拆分解析，请单独上传：{', '.join(filter(None, atts))}")
    out.paragraph_count = para_idx
    return out


def renumber(blocks: list[TextBlock]) -> list[TextBlock]:
    """按 (页码, 原顺序) 排序并重新编号，保证 block_id 稳定。"""
    blocks = sorted(blocks, key=lambda b: ((b.page or 0), b.order))
    for i, b in enumerate(blocks, 1):
        b.order = i
        b.block_id = f"b{i:04d}"
    return blocks
