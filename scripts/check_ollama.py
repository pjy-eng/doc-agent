"""本机 Ollama 冒烟检查（需要 Ollama 正在运行，且已安装对话模型和向量模型）。

依次检查：1) Ollama 状态与模型；2) 分类一段短文；3) 一句中文译成韩文；4) 两段文本做向量并比较相似度；
5)（可选）把一行文字画成图片，让识图模型读出来。每项打印 PASS/FAIL 和耗时；只要有一项 FAIL，退出码为 1。
这是对真实本机模型的检查，不是离线模拟：结果取决于你机器上的模型，不能代表其他模型的表现。
"""
from __future__ import annotations

import io
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docagent.config import get_settings  # noqa: E402
from docagent.llm import LLMError  # noqa: E402
from docagent.llm.ollama import OllamaLLM, ollama_embed, ollama_status  # noqa: E402
from docagent.textutil import HANGUL_RE  # noqa: E402

SAMPLE = "股权转让协议\n转让方：杭州远桥投资合伙企业（有限合伙）\n受让方：韩光投资株式会社\n转让价款为人民币5,000万元，先决条件满足后交割。"
FONTS = ["/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc", "/Library/Fonts/Arial Unicode.ttf"]


def run(name: str, fn):
    t0 = time.time()
    try:
        ok, detail = fn()
    except LLMError as e:
        ok, detail = False, f"{e.kind}: {e}"
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"{type(e).__name__}: {e}"
    print(f"{'PASS' if ok else 'FAIL'}  {name:<28} {time.time() - t0:6.1f}s  {detail}")
    return ok


def cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def main() -> int:
    s = get_settings(mode="ollama")
    llm = OllamaLLM(s)
    results = []

    def status():
        st = ollama_status(s)
        return st["reachable"] and st["chat_model_ok"] and st["embed_model_ok"], \
            f"reachable={st['reachable']} chat({s.ollama_model})={st['chat_model_ok']} embed({s.ollama_embed_model})={st['embed_model_ok']} {st['error']}"

    results.append(run("1 ollama 状态与模型", status))

    def classify():
        r = llm.classify("协议.docx", ".docx", SAMPLE)
        return r.data["category"] == "contract", f"category={r.data['category']} conf={r.data['confidence']} tokens={r.input_tokens}/{r.output_tokens}"

    results.append(run("2 分类（JSON Schema 输出）", classify))

    def translate():
        r = llm.translate([{"id": "b1", "text": "乙方未支付第一期转让价款人民币5,000万元。"}], "zh", "ko", [])
        ko = r.data["items"][0]["translation"]
        return bool(HANGUL_RE.search(ko)) and "5,000" in ko.replace(" ", ""), f"{ko}  tokens={r.input_tokens}/{r.output_tokens}"

    results.append(run("3 中→韩翻译", translate))

    def embed():
        a, b, c = ollama_embed(s, ["股权转让协议的先决条件", "지분 양수도 계약의 선행조건", "今天天气很好，适合散步"])
        same, diff = cos(a, b), cos(a, c)
        return same > diff, f"dim={len(a)} 中-韩同义={same:.3f} 中-无关={diff:.3f}"

    results.append(run("4 向量（跨语言）", embed))

    def ocr():
        from PIL import Image, ImageDraw, ImageFont

        font_path = next((f for f in FONTS if Path(f).exists()), None)
        if not font_path:
            return True, "跳过：找不到支持中文的系统字体"
        img = Image.new("RGB", (900, 120), "white")
        ImageDraw.Draw(img).text((20, 30), "注册资本：人民币5,000万元", fill="black", font=ImageFont.truetype(font_path, 44))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        r = llm.ocr_image(buf.getvalue())
        text = "".join(r.data["lines"]).replace(" ", "")
        return "5,000" in text and "万" in text, f"lines={r.data['lines']}"

    results.append(run("5 识图后备（可选）", ocr))
    print("\n说明：这是对本机真实模型的一次冒烟检查，不代表准确率评估。")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
