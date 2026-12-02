"""生成虚构的“收购中国目标公司尽调”案卷：客户为韩国投资机构，目标公司为上海恒远智能科技有限公司。

全部公司、人名、法院、行政机关、案号、证书编号均为虚构，仅用于课程作业演示；文书只模仿格式，不引用任何真实法条。
用法：  .venv/bin/python samples/generate_kroll_case.py
输出：
  samples/case_hengyuan/initial/        第一批 12 份（含 1 份重复件、1 份损坏文件）
  samples/case_hengyuan/supplement/     补件批 3 份
  samples/case_hengyuan/expected.json   故意埋入的问题与预期结果（测试和演示用）
  samples/demo_responses/translations_kroll.json  演示模式预置译文（韩文调查需求书 → 中文）
"""
from __future__ import annotations

import json
import random
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from docx import Document  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate  # noqa: E402

from generate_samples import make_docx, make_scanned_pdf, scan_image  # noqa: E402

OUT = HERE / "case_hengyuan"
FICTION_ZH = "【虚构演示资料，仅用于课程作业】"
FICTION_EN = "[Fictional sample document for coursework demonstration only]"
FICTION_KO = "※ 본 문서는 과정 시연용 가상 자료입니다."
CJK_TTC = ["/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Supplemental/Songti.ttc",
           "/System/Library/Fonts/PingFang.ttc"]
KO_FIXTURES: list[dict] = []


def _register_cjk() -> str:
    for p in CJK_TTC:
        if Path(p).exists():
            try:
                pdfmetrics.registerFont(TTFont("CJK", p, subfontIndex=0))
                return "CJK"
            except Exception:  # noqa: BLE001
                continue
    raise SystemExit("未找到可嵌入的中文字体（需要 TrueType 的 .ttc），请修改 CJK_TTC")


def make_text_pdf(path: Path, paras: list[str], title: str, cjk: bool = True):
    """带文本层的 PDF：中文用嵌入的 CJK 字体，英文用 Helvetica。每个自然段一个段落块。"""
    font = _register_cjk() if cjk else "Helvetica"
    body = ParagraphStyle("body", fontName=font, fontSize=11, leading=17, spaceAfter=10, wordWrap="CJK" if cjk else None)
    head = ParagraphStyle("head", parent=body, fontSize=15, leading=22, spaceAfter=14)
    story = [Paragraph(p.replace("&", "&amp;").replace("<", "&lt;"), head if i == 0 else body) for i, p in enumerate(paras)]
    SimpleDocTemplate(str(path), pagesize=A4, title=title, author="fictional-sample",
                      leftMargin=22 * mm, rightMargin=22 * mm, topMargin=25 * mm).build(story)


# ================================================================ 第一批
REQUEST_KO = [
    ("실사 요청서", "尽职调查委托书"),
    ("의뢰인: 한빛인베스트먼트 (한국 사모투자 운용사, 가상의 회사)", "委托人：韩光投资株式会社（韩国私募投资管理公司，虚构公司）"),
    ("수신: 외부 실사 자문팀", "收件：外部尽职调查顾问团队"),
    ("요청일: 2026년 11월 18일", "委托日期：2026年11月18日"),
    ("대상회사: 상하이항위안스마트테크 유한회사 (上海恒远智能科技有限公司)", "目标公司：上海恒远智能科技有限公司"),
    ("거래 개요: 의뢰인은 대상회사 지분 60%를 인수하는 방안을 검토하고 있으며, 인수 전 실사를 요청합니다.",
     "交易概要：委托人正在考虑收购目标公司60%的股权，并委托在收购前进行尽职调查。"),
    ("조사 범위는 다음과 같습니다.", "调查范围如下。"),
    ("(1) 지분: 주주 구성, 지분율 및 지분 담보 설정 여부를 확인해 주십시오.", "(1) 股权：请确认股东构成、持股比例以及股权是否已设定担保（质押）。"),
    ("(2) 재무: 최근 2개 사업연도 감사보고서와 경영진 설명 자료의 매출액이 일치하는지 확인해 주십시오.",
     "(2) 财务：请确认最近两个会计年度的审计报告与管理层说明材料中的营业收入是否一致。"),
    ("(3) 운영: 주요 공급계약과 경영권 변경 관련 조항을 확인해 주십시오.", "(3) 运营：请确认主要供货合同及控制权变更相关条款。"),
    ("(4) 소송: 진행 중이거나 확정된 민사 소송과 판결 금액을 확인해 주십시오.", "(4) 诉讼：请确认正在进行或已生效的民事诉讼及判决金额。"),
    ("(5) 준법: 행정처분 내역과 인허가 및 인증서의 유효기간을 확인해 주십시오.", "(5) 合规：请确认行政处罚情况以及许可和证书的有效期限。"),
    ("회신 기한: 2026년 12월 15일까지 1차 실사 요약을 제출해 주십시오.", "回复期限：请在2026年12月15日之前提交第一轮尽职调查摘要。"),
    (FICTION_KO, "※ 本文件为课程演示用的虚构资料。"),
]

LICENSE = [
    ("营业执照", 64),
    ("统一社会信用代码：91310115MA1H8K2X6P", 38),
    ("名称：上海恒远智能科技有限公司", 38),
    ("类型：有限责任公司", 38),
    ("法定代表人：张伟明", 38),
    ("注册资本：人民币5,000万元整", 38),
    ("成立日期：2019年05月20日", 38),
    ("营业期限：2019年05月20日至2049年05月19日", 38),
    ("住所：上海市浦东新区示例路88号", 38),
    ("登记机关：示例市场监督管理局（虚构）", 38),
    ("发证日期：2026年01月10日", 38),
    ("虚构演示资料 仅用于课程作业", 30),
]

ARTICLES = [
    "上海恒远智能科技有限公司章程",
    "第一条 公司名称：上海恒远智能科技有限公司。",
    "第二条 公司注册资本为人民币6,000万元。",
    "第三条 股东及出资：杭州远桥投资合伙企业（有限合伙）认缴出资人民币3,600万元，持股60%；"
    "宁波恒信企业管理有限公司认缴出资人民币1,500万元，持股25%；"
    "上海恒远同心企业管理合伙企业（有限合伙）认缴出资人民币900万元，持股15%。",
    "第四条 法定代表人：张维明。",
    "第五条 股东向股东以外的人转让股权，应当经其他股东过半数同意；其他股东在同等条件下享有优先购买权。",
    "第六条 本章程自2019年5月10日起生效。",
    FICTION_ZH,
]

REGISTER = [
    ("上海恒远智能科技有限公司股东名册", 52),
    ("截至2026年10月31日", 40),
    ("序号  股东名称  认缴出资额（万元）  持股比例", 38),
    ("1  杭州远桥投资合伙企业（有限合伙）  3,600  60%", 38),
    ("2  宁波恒信企业管理有限公司  1,500  25%", 38),
    ("3  上海恒远同心企业管理合伙企业（有限合伙）  900  15%", 38),
    ("合计  6,000  100%", 38),
    ("虚构演示资料 仅用于课程作业", 30),
]

AUDIT_2024 = [
    "审计报告",
    "恒川会计师事务所（特殊普通合伙）（虚构）　报告编号：恒审字〔2025〕第018号",
    "上海恒远智能科技有限公司全体股东：",
    "一、保留意见",
    "我们审计了上海恒远智能科技有限公司（以下简称“公司”）财务报表，包括2024年12月31日的资产负债表，2024年度的利润表、现金流量表以及财务报表附注。",
    "我们认为，除“形成保留意见的基础”部分所述事项可能产生的影响外，后附的财务报表在所有重大方面按照企业会计准则的规定编制。",
    "二、形成保留意见的基础",
    "截至2024年12月31日，公司应收账款余额为人民币8,600万元，其中账龄超过三年的款项为人民币1,900万元，公司未计提坏账准备。"
    "我们未能获取充分、适当的审计证据以判断该部分应收账款的可收回性。",
    "三、关键财务数据",
    "2024年度营业收入为人民币3.2亿元，净利润为人民币2,850万元；2024年12月31日总资产为人民币4.1亿元，总负债为人民币2.36亿元。",
    "本报告仅供公司股东及拟收购方实施尽职调查使用。",
    "2025年4月20日",
    FICTION_ZH,
]

MGMT_2025 = [
    "管理层情况说明",
    "日期：2026年11月10日",
    "为配合尽职调查，公司管理层就近两年经营情况说明如下：",
    "1. 2024年度公司实现营业收入人民币3.5亿元，较上年增长约12%。",
    "2. 公司目前正在编制2025年度审计报告，预计在2026年12月底前完成。",
    "3. 公司认为2024年度审计报告中关于应收账款的保留意见，主要涉及客户付款进度，不影响公司持续经营。",
    "管理层对以上说明的真实性负责。",
    FICTION_ZH,
]

HNTE = [
    "高新技术企业证书",
    "证书编号：GR202331000123（虚构）",
    "企业名称：上海恒远智能科技有限公司",
    "发证时间：2023年11月1日",
    "有效期：三年",
    "有效期至：2026年10月31日",
    "发证机关：示例省高新技术企业认定管理机构（虚构）",
    FICTION_ZH,
]

SUPPLY = [
    "SUPPLY AGREEMENT",
    "Agreement No. HY-NA-2024-005",
    'This Supply Agreement is made on 12 March 2024 between Shanghai Hengyuan Intelligent Technology Co., Ltd. (the "Supplier") '
    'and Nordic Automation AB (the "Buyer").',
    "1. Term. This Agreement takes effect on 1 April 2024 and continues for three years.",
    "2. Contract Value. The total contract value is USD 18,500,000 over the term of this Agreement.",
    "3. Payment. The Buyer shall pay each invoice within 60 days after receipt of the goods.",
    '4. Change of Control. If the Supplier undergoes a Change of Control, the Buyer may terminate this Agreement by giving 30 days written notice '
    'to the Supplier. "Change of Control" means any transaction by which a person acquires more than 50% of the voting rights of the Supplier.',
    "5. Governing Law. This Agreement is governed by the laws of Sweden.",
    FICTION_EN,
]

JUDGMENT = [
    "上海市恒川区人民法院（虚构）",
    "民事判决书",
    "（2025）沪0199民初12345号",
    "原告：苏州立达精密机械有限公司，住所地苏州市示例区工业路18号。",
    "被告：上海恒远智能科技有限公司，住所地上海市浦东新区示例路88号。",
    "案由：买卖合同纠纷。",
    "原告苏州立达精密机械有限公司诉被告上海恒远智能科技有限公司买卖合同纠纷一案，本院于2025年3月12日立案后，依法适用普通程序，公开开庭进行了审理。",
    "原告诉称：2024年双方签订精密零部件买卖合同，原告已按约交付货物，被告未按约定支付货款，请求判令被告支付货款及逾期付款利息。",
    "被告辩称：部分货物存在质量问题，不同意支付全部货款。",
    "本院认为：原告提供的送货单、验收记录等证据能够证明已交付货物，被告未能提供充分证据证明质量异议成立。",
    "判决如下：",
    "一、被告上海恒远智能科技有限公司于本判决生效之日起十日内向原告苏州立达精密机械有限公司支付货款人民币1,280万元；",
    "二、被告上海恒远智能科技有限公司于本判决生效之日起十日内向原告苏州立达精密机械有限公司支付逾期付款利息，以人民币1,280万元为基数计算；",
    "三、驳回原告苏州立达精密机械有限公司的其他诉讼请求。",
    "案件受理费人民币98,000元，由被告上海恒远智能科技有限公司负担。",
    "如不服本判决，可以在判决书送达之日起十五日内向本院递交上诉状。",
    "2025年9月18日",
    FICTION_ZH,
]

PENALTY = [
    "恒川区生态环境局（虚构）",
    "行政处罚决定书",
    "恒环罚〔2025〕88号",
    "当事人：上海恒远智能科技有限公司",
    "住所：上海市浦东新区示例路88号",
    "事实：经查，当事人位于上海市浦东新区示例路88号的生产车间，其废气处理设施在2025年8月检查期间未正常运行，废气排放监测数据超过许可限值。",
    "处罚依据：依据有关环境保护管理规定（本虚构文书不引用具体条文）。",
    "处罚决定：责令当事人立即改正上述行为，并处罚款人民币45万元。",
    "履行方式：当事人应当自收到本决定书之日起十五日内缴纳罚款。逾期不缴纳的，将依法加处罚款。",
    "如不服本处罚决定，可以在收到本决定书之日起六十日内申请行政复议。",
    "2025年11月6日",
    FICTION_ZH,
]

# ================================================================ 补件批
AUDIT_2025 = [
    "审计报告",
    "恒川会计师事务所（特殊普通合伙）（虚构）　报告编号：恒审字〔2026〕第023号",
    "上海恒远智能科技有限公司全体股东：",
    "一、审计意见（无保留意见）",
    "我们审计了上海恒远智能科技有限公司财务报表，包括2025年12月31日的资产负债表，2025年度的利润表、现金流量表以及财务报表附注。",
    "我们认为，后附的财务报表在所有重大方面按照企业会计准则的规定编制，公允反映了公司2025年12月31日的财务状况以及2025年度的经营成果。",
    "二、关键财务数据",
    "2025年度营业收入为人民币3.8亿元，净利润为人民币3,400万元；2025年12月31日总资产为人民币4.5亿元，总负债为人民币2.4亿元。",
    "2026年4月28日",
    FICTION_ZH,
]

PLEDGE = [
    "对外担保及股权质押说明",
    "致：外部尽调顾问团队",
    "日期：2026年11月26日",
    "现就目标公司上海恒远智能科技有限公司的对外担保及股权质押情况说明如下：",
    "一、股权质押：杭州远桥投资合伙企业（有限合伙）持有的目标公司60%股权已质押给上海浦江商业银行，担保的主债权本金为人民币9,000万元。",
    "二、质押登记日期：2026年8月12日。质押期限至2028年8月11日。",
    "三、对外担保：目标公司为关联方宁波恒信企业管理有限公司的银行借款提供连带责任保证，担保金额为人民币3,000万元，担保期限至2027年6月30日。",
    "以上说明由公司管理层提供，未经第三方核实。",
    FICTION_ZH,
]

RELATED = [
    "关联交易说明",
    "致：外部尽调顾问团队",
    "日期：2026年11月26日",
    "2025年度，目标公司向关联方宁波恒信企业管理有限公司及其控制的企业采购原材料和外协加工服务，关联采购金额为人民币5,600万元，占当年采购总额的35%。",
    "关联交易定价参照同类非关联供应商报价确定，未经独立第三方评估。",
    FICTION_ZH,
]

INITIAL_NAMES = [
    "조사요청서_한빛인베스트먼트.docx", "营业执照_恒远科技_扫描件.pdf", "公司章程_恒远科技.docx", "公司章程_恒远科技(副本).docx",
    "股东名册_恒远科技.png", "审计报告_FY2024_恒远科技.pdf", "管理层情况说明_2025.docx", "高新技术企业证书.pdf",
    "Supply_Agreement_Hengyuan_Nordic.pdf", "民事判决书_(2025)沪0199民初12345号.pdf", "行政处罚决定书_恒环罚〔2025〕88号.pdf",
    "董事会决议_扫描.pdf",
]
SUPPLEMENT_NAMES = ["审计报告_FY2025_恒远科技.pdf", "对外担保及股权质押说明.docx", "关联交易说明.docx"]

EXPECTED = {
    "note": "虚构案卷的预期结果：故意埋入的问题和各批次后应得到的清单/风险。用于测试与演示，不是模型评估基准。",
    "initial": INITIAL_NAMES,
    "supplement": SUPPLEMENT_NAMES,
    "missing_after_initial": ["K05", "K09", "K10"],
    "missing_after_supplement": [],
    "inconsistencies": ["registered_capital", "legal_rep", "revenue_2024"],
    "expired": ["高新技术企业证书"],
    "risks_after_supplement": ["R-PLEDGE", "R-LIT", "R-PEN", "R-AUD", "R-COC", "R-RPT"],
    "risks_new_after_supplement": ["R-PLEDGE", "R-RPT"],
}


def generate(out_dir: Path) -> dict:
    """生成 initial/、supplement/ 和 expected.json，返回 expected 的内容。"""
    out_dir = Path(out_dir)
    ini, sup = out_dir / "initial", out_dir / "supplement"
    for d in (ini, sup):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
    KO_FIXTURES.clear()

    doc = Document()
    for ko, zh in REQUEST_KO:
        doc.add_paragraph(ko)
        KO_FIXTURES.append({"src": ko, "tgt_lang": "zh", "translation": zh})
    doc.core_properties.author = "fictional-sample"
    doc.save(ini / INITIAL_NAMES[0])

    make_scanned_pdf(ini / INITIAL_NAMES[1], LICENSE)
    make_docx(ini / INITIAL_NAMES[2], ARTICLES)
    shutil.copyfile(ini / INITIAL_NAMES[2], ini / INITIAL_NAMES[3])  # 重复件
    scan_image(REGISTER, size=(1900, 1250), seed=11).save(ini / INITIAL_NAMES[4])
    make_text_pdf(ini / INITIAL_NAMES[5], AUDIT_2024, "审计报告 FY2024")
    make_docx(ini / INITIAL_NAMES[6], MGMT_2025)
    make_text_pdf(ini / INITIAL_NAMES[7], HNTE, "高新技术企业证书")
    make_text_pdf(ini / INITIAL_NAMES[8], SUPPLY, "Supply Agreement", cjk=False)
    make_text_pdf(ini / INITIAL_NAMES[9], JUDGMENT, "民事判决书")
    make_text_pdf(ini / INITIAL_NAMES[10], PENALTY, "行政处罚决定书")
    rnd = random.Random(3)  # 损坏文件：PDF 头 + 随机字节
    (ini / INITIAL_NAMES[11]).write_bytes(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R" + bytes(rnd.randrange(256) for _ in range(900)))

    make_text_pdf(sup / SUPPLEMENT_NAMES[0], AUDIT_2025, "审计报告 FY2025")
    make_docx(sup / SUPPLEMENT_NAMES[1], PLEDGE)
    make_docx(sup / SUPPLEMENT_NAMES[2], RELATED)

    (out_dir / "expected.json").write_text(json.dumps(EXPECTED, ensure_ascii=False, indent=1), encoding="utf-8")
    return json.loads(json.dumps(EXPECTED, ensure_ascii=False))


def main():
    generate(OUT)
    fp = HERE / "demo_responses" / "translations_kroll.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps({"note": "演示模式预置译文：韩文调查需求书 → 中文（虚构样例）。其他文件在演示模式下不预置译文。", "items": KO_FIXTURES},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            print(f"{p.relative_to(HERE)}  {p.stat().st_size:,} bytes")
    print(f"预置译文 {len(KO_FIXTURES)} 条 -> {fp.relative_to(HERE)}")


if __name__ == "__main__":
    main()
