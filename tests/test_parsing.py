import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "samples"))

from docagent import parsing  # noqa: E402

LONG = ("原告苏州立达精密机械有限公司诉被告上海恒远智能科技有限公司买卖合同纠纷一案，本院于2025年3月12日立案后，"
        "依法适用普通程序，公开开庭进行了审理，现已审理终结。")


def test_wrapped_lines_are_merged_into_one_paragraph_block(tmp_path):
    from generate_kroll_case import make_text_pdf

    p = tmp_path / "wrap.pdf"
    make_text_pdf(p, ["民事判决书", LONG, "一、被告于判决生效之日起十日内支付货款；", "二、驳回原告其他诉讼请求。"], "t")
    texts = [b.text for b in parsing.pdf_text_layer(p).blocks]
    assert texts == ["民事判决书", LONG, "一、被告于判决生效之日起十日内支付货款；", "二、驳回原告其他诉讼请求。"], texts


def test_english_paragraph_stays_one_block(tmp_path):
    from generate_kroll_case import make_text_pdf

    en = ("This Supply Agreement is made on 12 March 2024 between the Supplier and the Buyer, and the Buyer shall pay each "
          "invoice within 60 days after receipt of the goods delivered under this Agreement.")
    p = tmp_path / "en.pdf"
    make_text_pdf(p, ["SUPPLY AGREEMENT", en, "2. Second paragraph."], "t", cjk=False)
    texts = [b.text for b in parsing.pdf_text_layer(p).blocks]
    assert texts == ["SUPPLY AGREEMENT", en, "2. Second paragraph."], texts


def test_category_labels_are_valid_folder_names():
    """类别名会用作“整理后文件夹”的目录名：含 / 的标签会让整理步骤抛 FileNotFoundError（曾因“函件/说明”出过错）。"""
    from docagent.models import CATEGORY_LABELS
    from docagent.storage import safe_filename

    assert all(safe_filename(v) == v for v in CATEGORY_LABELS.values()), CATEGORY_LABELS
    assert safe_filename("函件/说明") != "函件/说明"  # 说明这个检查确实能抓到旧标签的问题
