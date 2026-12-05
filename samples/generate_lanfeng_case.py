"""生成第二个虚构案卷，直接放进公司资料库，用于真实运行（本机 Qwen / Claude），不依赖演示预置结果。

客户：서해파트너스（西海伙伴，韩国私募基金，虚构），拟收购目标公司 51% 股权。
目标公司：苏州澜峰新材料有限公司（虚构，锂电池隔膜材料）。
全部公司、人名、机关、案号、证书编号、邮箱均为虚构；文书只模仿格式，不引用任何真实法条。

用法：  .venv/bin/python samples/generate_lanfeng_case.py
输出：
  company_files/苏州澜峰新材料有限公司/                    首批 11 份 + _联系人.txt
  company_files/苏州澜峰新材料有限公司/_补件_客户回复后拖到上一层/  补件 3 份（“_”开头的文件夹不会被读取）
  samples/case_lanfeng/expected.json                         故意埋入的问题（答案，不放进资料库）
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from docx import Document  # noqa: E402

from generate_kroll_case import make_text_pdf  # noqa: E402
from generate_samples import make_docx, make_scanned_pdf, scan_image  # noqa: E402

COMPANY = "苏州澜峰新材料有限公司"
FOLDER = HERE.parent / "company_files" / COMPANY
SUPP = FOLDER / "_补件_客户回复后拖到上一层"
EXPECTED_DIR = HERE / "case_lanfeng"
FZ = "【虚构演示资料，仅用于课程作业】"
FE = "[Fictional sample document for coursework only]"

REQUEST_KO = [
    "실사 요청서",
    "의뢰인: 서해파트너스 (한국 사모펀드 운용사, 가상의 회사)",
    "수신: 외부 실사 자문팀",
    "요청일: 2026년 11월 25일",
    "대상회사: 쑤저우란펑신소재 유한회사 (苏州澜峰新材料有限公司)",
    "거래 개요: 의뢰인은 대상회사 지분 51%를 인수하여 경영권을 확보하는 방안을 검토하고 있습니다.",
    "조사 범위는 다음과 같습니다.",
    "(1) 지분: 등록자본, 주주 구성과 지분율, 지분 질권 설정 및 대외 보증 여부를 확인해 주십시오.",
    "(2) 재무: 2024년 및 2025년 감사보고서와 경영진 관리 보고서의 매출액 차이를 확인해 주십시오.",
    "(3) 운영: 최대 고객과의 공급계약에 경영권 변경(Change of Control) 조항이 있는지 확인해 주십시오.",
    "(4) 소송·중재: 진행 중이거나 확정된 소송 및 중재 사건과 금액을 확인해 주십시오.",
    "(5) 준법: 안전생산 관련 행정처분과 인증서의 유효기간을 확인해 주십시오.",
    "(6) 특수관계자 거래: 특수관계자 매출 비중과 가격 결정 방식을 확인해 주십시오.",
    "회신 기한: 2027년 1월 15일까지 1차 실사 요약을 제출해 주십시오.",
    "※ 본 문서는 과정 시연용 가상 자료입니다.",
]

LICENSE = [
    ("营业执照", 64),
    ("统一社会信用代码：91320594MA1R7L3Q2W", 38),
    ("名称：苏州澜峰新材料有限公司", 38),
    ("类型：有限责任公司", 38),
    ("法定代表人：周启航", 38),
    ("注册资本：人民币12,000万元整", 38),
    ("成立日期：2017年08月15日", 38),
    ("营业期限：2017年08月15日至长期", 38),
    ("住所：苏州市示例工业园区澜峰路6号", 38),
    ("登记机关：示例市场监督管理局（虚构）", 38),
    ("发证日期：2026年03月02日", 38),
    ("虚构演示资料 仅用于课程作业", 30),
]

ARTICLES = [
    "苏州澜峰新材料有限公司章程",
    "第一条 公司名称：苏州澜峰新材料有限公司。",
    "第二条 公司注册资本为人民币8,000万元。",
    "第三条 股东及出资：苏州澜峰控股有限公司认缴出资人民币5,600万元，持股70%；"
    "无锡清源创业投资合伙企业（有限合伙）认缴出资人民币1,600万元，持股20%；"
    "苏州澜创企业管理合伙企业（有限合伙）认缴出资人民币800万元，持股10%。",
    "第四条 法定代表人：周启航。",
    "第五条 股东向股东以外的人转让股权，应当经其他股东过半数同意；其他股东在同等条件下享有优先购买权。",
    "第六条 公司为他人提供担保，须经股东会决议。",
    "第七条 本章程自2021年6月18日起生效。",
    FZ,
]

REGISTER = [
    ("苏州澜峰新材料有限公司股东名册", 52),
    ("截至2026年10月31日", 40),
    ("序号  股东名称  认缴出资额（万元）  持股比例", 38),
    ("1  苏州澜峰控股有限公司  7,800  65%", 38),
    ("2  无锡清源创业投资合伙企业（有限合伙）  2,400  20%", 38),
    ("3  苏州澜创企业管理合伙企业（有限合伙）  1,800  15%", 38),
    ("合计  12,000  100%", 38),
    ("虚构演示资料 仅用于课程作业", 30),
]

AUDIT_2024 = [
    "审计报告",
    "澄观会计师事务所（特殊普通合伙）（虚构）　报告编号：澄审字〔2025〕第106号",
    "苏州澜峰新材料有限公司全体股东：",
    "一、审计意见",
    "我们审计了苏州澜峰新材料有限公司（以下简称“公司”）财务报表，包括2024年12月31日的资产负债表，2024年度的利润表、现金流量表以及财务报表附注。",
    "我们认为，后附的财务报表在所有重大方面按照企业会计准则的规定编制，公允反映了公司2024年12月31日的财务状况以及2024年度的经营成果和现金流量。",
    "二、关键财务数据",
    "2024年度营业收入为人民币6.2亿元，净利润为人民币4,100万元；2024年12月31日总资产为人民币9.3亿元，总负债为人民币5.1亿元。",
    "2025年4月15日",
    FZ,
]

MGMT_2025 = [
    "2025年度管理报表（未经审计）",
    "编制：苏州澜峰新材料有限公司财务部　日期：2026年11月20日",
    "一、经营概况",
    "2025年度公司实现营业收入人民币7.4亿元（未经审计），较2024年度的营业收入人民币6.8亿元增长约9%。",
    "2025年度净利润约人民币5,200万元（未经审计）。",
    "二、审计进度",
    "2025年度财务报表审计工作仍在进行中，审计报告尚未出具。",
    "三、说明",
    "本报表按管理口径编制，未经会计师审计，仅供尽职调查参考。",
    FZ,
]

SUPPLY = [
    "FRAMEWORK SUPPLY AGREEMENT",
    "Agreement No. LF-HN-2025-012",
    'This Framework Supply Agreement is made on 8 January 2025 between Suzhou Lanfeng New Materials Co., Ltd. (the "Supplier") '
    'and Hanul Energy Solutions Co., Ltd., a company incorporated in the Republic of Korea (the "Buyer").',
    "1. Products. The Supplier shall supply lithium battery separator films to the Buyer according to purchase orders issued under this Agreement.",
    "2. Term. This Agreement takes effect on 1 February 2025 and continues for four years.",
    "3. Contract Value. The estimated total contract value is USD 42,000,000 over the term of this Agreement.",
    "4. Payment. The Buyer shall pay each invoice within 90 days after acceptance of the goods.",
    "5. Change of Control. The Supplier shall notify the Buyer in writing within 10 days after any Change of Control. "
    "Upon a Change of Control, the Buyer may terminate this Agreement with immediate effect and the Supplier shall refund all unearned prepayments. "
    '"Change of Control" means any transaction by which a person or group acquires more than 50% of the equity interest or voting rights of the Supplier.',
    "6. Exclusivity. During the term, the Supplier shall not supply the same products to any competitor of the Buyer in the Republic of Korea.",
    "7. Governing Law. This Agreement is governed by the laws of Singapore.",
    FE,
]

AWARD = [
    "苏州示例仲裁委员会（虚构）",
    "裁决书",
    "（2025）苏示仲裁字第0417号",
    "申请人：常州恒毅设备有限公司，住所地常州市示例区机械路22号。",
    "被申请人：苏州澜峰新材料有限公司，住所地苏州市示例工业园区澜峰路6号。",
    "案由：设备买卖合同纠纷。",
    "申请人与被申请人于2023年签订涂布生产线设备买卖合同。申请人主张已交付并完成调试，被申请人未支付剩余设备款，请求裁决被申请人支付设备款及逾期付款违约金。",
    "被申请人答辩称：设备未达到合同约定的产能指标，不同意支付剩余款项。",
    "仲裁庭认为：申请人提交的验收报告由被申请人签署确认，被申请人未能提供证据证明产能指标未达标系设备原因所致。",
    "裁决如下：",
    "一、被申请人苏州澜峰新材料有限公司向申请人常州恒毅设备有限公司支付设备款人民币760万元；",
    "二、被申请人向申请人支付逾期付款违约金，以人民币760万元为基数计算；",
    "三、本案仲裁费人民币6.8万元，由被申请人承担。",
    "本裁决为终局裁决，自作出之日起发生法律效力。",
    "2025年12月9日",
    FZ,
]

PENALTY = [
    "示例市应急管理局（虚构）",
    "行政处罚决定书",
    "苏示应急罚〔2026〕12号",
    "当事人：苏州澜峰新材料有限公司",
    "住所：苏州市示例工业园区澜峰路6号",
    "事实：经查，当事人在2026年3月检查中被发现，其溶剂仓库内的危险化学品储存数量超过设计限量，且部分储存区域未设置有效的防泄漏设施。",
    "处罚依据：依据有关安全生产管理规定（本虚构文书不引用具体条文）。",
    "处罚决定：责令当事人限期整改，并处罚款人民币32万元。",
    "履行方式：当事人应当自收到本决定书之日起十五日内缴纳罚款。",
    "如不服本处罚决定，可以在收到本决定书之日起六十日内申请行政复议。",
    "2026年4月22日",
    FZ,
]

ISO = [
    "质量管理体系认证证书",
    "证书编号：QMS-2023-SZ-04471（虚构）",
    "获证组织：苏州澜峰新材料有限公司",
    "认证标准：GB/T 19001 / ISO 9001",
    "认证范围：锂电池隔膜材料的研发和生产",
    "发证日期：2023年11月21日",
    "有效期至：2026年11月20日",
    "发证机构：示例质量认证中心（虚构）",
    FZ,
]

RELATED = [
    "关联交易说明",
    "致：外部尽调顾问团队",
    "日期：2026年11月20日",
    "2025年度，目标公司向控股股东苏州澜峰控股有限公司控制的苏州澜峰储能科技有限公司销售隔膜产品，关联销售金额为人民币3.1亿元，占当年营业收入的42%。",
    "关联销售价格由双方参照市场价格协商确定，未经独立第三方评估，平均售价较非关联客户低约8%。",
    "截至2025年12月31日，应收苏州澜峰储能科技有限公司款项余额为人民币1.4亿元。",
    "以上说明由公司管理层提供，未经第三方核实。",
    FZ,
]

MEMO_IMG = [
    ("尽调启动会议记录（手机拍照）", 50),
    ("时间：2026年11月27日 14:00", 36),
    ("参会：公司财务部 沈若溪 / 尽调顾问团队", 36),
    ("1. 2025年度审计报告预计12月20日出具", 36),
    ("2. ISO9001证书正在换证，新证书下发后补交", 36),
    ("3. 控股股东层面的融资安排由集团法务另行说明", 36),
    ("虚构演示资料 仅用于课程作业", 28),
]

# ---------------------------------------------------------------- 补件
AUDIT_2025 = [
    "审计报告",
    "澄观会计师事务所（特殊普通合伙）（虚构）　报告编号：澄审字〔2026〕第131号",
    "苏州澜峰新材料有限公司全体股东：",
    "一、保留意见",
    "我们审计了苏州澜峰新材料有限公司财务报表，包括2025年12月31日的资产负债表，2025年度的利润表、现金流量表以及财务报表附注。",
    "我们认为，除“形成保留意见的基础”部分所述事项可能产生的影响外，后附的财务报表在所有重大方面按照企业会计准则的规定编制。",
    "二、形成保留意见的基础",
    "截至2025年12月31日，公司存货账面余额为人民币2.6亿元，其中库龄超过一年的隔膜产品为人民币7,300万元，公司未计提存货跌价准备。我们未能获取充分、适当的审计证据以判断该部分存货的可变现净值。",
    "三、关键财务数据",
    "2025年度营业收入为人民币7.1亿元，净利润为人民币3,900万元；2025年12月31日总资产为人民币10.2亿元，总负债为人民币5.8亿元。",
    "2026年12月18日",
    FZ,
]

PLEDGE = [
    "对外担保及股权质押说明",
    "致：外部尽调顾问团队",
    "日期：2026年12月3日",
    "现就目标公司苏州澜峰新材料有限公司的对外担保及股权质押情况说明如下：",
    "一、股权质押：控股股东苏州澜峰控股有限公司持有的目标公司65%股权已质押给示例农村商业银行（虚构），担保的主债权本金为人民币1.5亿元。",
    "二、质押登记日期：2026年9月30日，质押期限至2029年9月29日。",
    "三、对外担保：目标公司为关联方苏州澜峰储能科技有限公司的银行借款提供连带责任保证，担保金额为人民币6,000万元，担保期限至2028年3月31日。",
    "以上说明由公司管理层提供，未经第三方核实。",
    FZ,
]

ISO_NEW = [
    "质量管理体系认证证书",
    "证书编号：QMS-2026-SZ-09185（虚构）",
    "获证组织：苏州澜峰新材料有限公司",
    "认证标准：GB/T 19001 / ISO 9001",
    "认证范围：锂电池隔膜材料的研发和生产",
    "发证日期：2026年12月1日",
    "有效期至：2029年11月30日",
    "发证机构：示例质量认证中心（虚构）",
    FZ,
]

CONTACT = """# 资料整理人填写：Agent 发补件邮件时读取这里的联系人（全部虚构）
# 想真的收到补件邮件，可以把“邮箱”改成你自己的地址，并在运行环境里配置 SMTP。
公司: 苏州澜峰新材料有限公司（虚构）
联系人: 沈若溪（证券事务代表）
邮箱: dd-request@lanfeng-materials.example.com
"""

INITIAL = [
    "실사요청서_서해파트너스.docx", "营业执照_澜峰新材料_扫描件.pdf", "公司章程_澜峰新材料.docx", "股东名册_澜峰新材料.png",
    "审计报告_FY2024_澜峰新材料.pdf", "管理报表_2025年度_未经审计.docx", "Framework_Supply_Agreement_Lanfeng_Hanul.pdf",
    "裁决书_(2025)苏示仲裁字第0417号.pdf", "行政处罚决定书_苏示应急罚〔2026〕12号.pdf", "质量管理体系认证证书_ISO9001.pdf",
    "关联交易说明_2025.docx", "IMG_20261127_启动会记录.jpg",
]
SUPPLEMENT = ["审计报告_FY2025_澜峰新材料.pdf", "对外担保及股权质押说明.docx", "质量管理体系认证证书_ISO9001_2026换证.pdf"]

EXPECTED = {
    "note": "苏州澜峰案卷故意埋入的问题（答案）。用于运行后对照 Agent 是否找全，不放进资料库，也不是模型评估基准。",
    "folder": f"company_files/{COMPANY}",
    "initial": INITIAL,
    "supplement_folder": SUPP.name,
    "supplement": SUPPLEMENT,
    "missing_after_initial": {"K05": "FY2025 审计报告（只有未经审计的管理报表）", "K09": "对外担保与股权质押说明"},
    "expired_after_initial": {"质量管理体系认证证书_ISO9001.pdf": "有效期至 2026-11-20"},
    "inconsistencies": {
        "registered_capital": "营业执照 12,000 万元 vs 章程 8,000 万元（增资后章程未更新）",
        "revenue_2024": "审计报告 6.2 亿元 vs 管理报表 6.8 亿元",
        "shareholding": "章程 70/20/10 vs 股东名册 65/20/15（演示规则没有专门的持股比例核对，可能只作为模型线索出现）",
    },
    "risks_after_initial": {
        "R-INC-CAP": "注册资本不一致", "R-INC-REV": "2024 年营业收入不一致",
        "R-COC": "与韩国客户 Hanul 的供货框架协议：控制权变更（>50%）时对方可立即解约并要求退还预付款；本次收购 51% 会触发",
        "R-LIT": "仲裁裁决 760 万元（低于 1,000 万元阈值，中等）",
        "R-PEN": "应急管理局罚款 32 万元（低于 100 万元阈值，中等）",
        "R-EXP": "ISO 9001 证书已过期", "R-RPT": "关联销售占营业收入 42%（阈值 30%）",
        "R-MISS": "K05、K09 缺失",
    },
    "after_supplement": {
        "new_risks": {"R-PLEDGE": "控股股东 65% 股权已质押", "R-AUD": "FY2025 审计报告为保留意见（存货跌价）",
                      "R-INC-REV(2025)": "审计报告 7.1 亿元 vs 管理报表 7.4 亿元"},
        "resolved": ["K05", "K09", "ISO 9001 过期补件项（系统比对发现有效新版本）"],
        "downgraded": {"R-EXP": "高 → 低：“已提供新证书，待确认”，需人工核对新旧证书是同一资质后关闭"},
    },
    "also_expected": "客户类型为投资机构时，清单会附加 CTX-INV-01/02（投资决策记录、利益冲突披露），可在补件核实时标为“不属实/不适用”",
    "contact": {"name": "沈若溪（证券事务代表）", "email": "dd-request@lanfeng-materials.example.com"},
}


def generate() -> None:
    if FOLDER.exists():
        shutil.rmtree(FOLDER)
    SUPP.mkdir(parents=True)
    f = FOLDER

    doc = Document()
    for p in REQUEST_KO:
        doc.add_paragraph(p)
    doc.core_properties.author = "fictional-sample"
    doc.save(f / INITIAL[0])
    make_scanned_pdf(f / INITIAL[1], LICENSE)
    make_docx(f / INITIAL[2], ARTICLES)
    scan_image(REGISTER, size=(1900, 1250), seed=21).save(f / INITIAL[3])
    make_text_pdf(f / INITIAL[4], AUDIT_2024, "审计报告 FY2024")
    make_docx(f / INITIAL[5], MGMT_2025)
    make_text_pdf(f / INITIAL[6], SUPPLY, "Framework Supply Agreement", cjk=False)
    make_text_pdf(f / INITIAL[7], AWARD, "裁决书")
    make_text_pdf(f / INITIAL[8], PENALTY, "行政处罚决定书")
    make_text_pdf(f / INITIAL[9], ISO, "质量管理体系认证证书")
    make_docx(f / INITIAL[10], RELATED)
    scan_image(MEMO_IMG, size=(1600, 1100), seed=5).convert("RGB").save(f / INITIAL[11], "JPEG", quality=82)
    (f / "_联系人.txt").write_text(CONTACT, encoding="utf-8")

    make_text_pdf(SUPP / SUPPLEMENT[0], AUDIT_2025, "审计报告 FY2025")
    make_docx(SUPP / SUPPLEMENT[1], PLEDGE)
    make_text_pdf(SUPP / SUPPLEMENT[2], ISO_NEW, "质量管理体系认证证书")

    EXPECTED_DIR.mkdir(parents=True, exist_ok=True)
    (EXPECTED_DIR / "expected.json").write_text(json.dumps(EXPECTED, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    generate()
    for p in sorted(FOLDER.rglob("*")):
        if p.is_file():
            print(f"{p.relative_to(FOLDER.parent)}  {p.stat().st_size:,} bytes")
