"""补充资料请求函（草稿）：内容来自统一的资料待办台账（缺失、过期需更新、无法读取需重新提交），与页面和邮件同源。

只是草稿：程序不会发送任何内容，发出前需要项目负责人确认。韩文版的资料名称来自清单配置里的 name_ko（固定文本，不是模型翻译）。
“待确认适用性”是内部事项，不写进给客户的函件。
"""
from __future__ import annotations

from typing import Literal

from .materials import client_request_lines
from .models import Case

T = {
    "zh": {"title": "补充资料请求函（草稿）", "to": "致", "client": "客户", "case": "案件", "date": "核对日期",
           "intro": "为继续推进尽职调查，请贵方补充提供下列资料：", "missing": "尚未收到的资料", "expired": "需要更新的资料（证照有效期已届满）",
           "parse_failed": "无法读取、需要重新提交的文件", "none": "按当前资料清单，目前没有需要补充的资料。",
           "note": "说明：本函由程序依据可配置的演示清单生成，不是权威法律标准；资料名称后的文字是用途说明。",
           "foot": "草稿，未发送。发出前须由项目负责人确认。"},
    "ko": {"title": "자료 보완 요청서（초안）", "to": "수신", "client": "고객", "case": "건명", "date": "기준일",
           "intro": "실사를 계속 진행하기 위해 다음 자료를 추가로 제출해 주시기 바랍니다.", "missing": "아직 접수되지 않은 자료", "expired": "갱신이 필요한 자료（증서 유효기간 만료）",
           "parse_failed": "읽을 수 없어 재제출이 필요한 파일", "none": "현재 자료 목록 기준으로 보완이 필요한 자료가 없습니다.",
           "note": "참고: 이 요청서는 설정 가능한 시연용 목록에 따라 프로그램이 작성한 것이며 법적 기준이 아닙니다. 자료명 뒤의 문구는 용도 설명입니다.",
           "foot": "초안 · 미발송. 발송 전에 프로젝트 책임자의 확인이 필요합니다."},
}


def render_supplement_request(case: Case, view: dict, lang: Literal["zh", "ko"]) -> str:
    t = T[lang]
    to = case.client_alias or t["client"]
    sep = "：" if lang == "zh" else ": "
    lines = [f"# {t['title']}", "", f"- {t['to']}{sep}{to}",
             f"- {t['case']}{sep}{case.title}（{case.case_id}）" if lang == "zh" else f"- {t['case']}: {case.title} ({case.case_id})",
             f"- {t['date']}{sep}{case.check_date.isoformat()}", "", t["intro"], ""]
    requests = client_request_lines(view.get("materials", {}), lang)
    if not requests:
        lines += [t["none"], ""]
    for kind in ("missing", "expired", "parse_failed"):
        rows = [r for r in requests if r["kind"] == kind]
        if rows:
            lines += [f"## {t[kind]}", ""] + [f"{n}. {r['text']}" for n, r in enumerate(rows, 1)] + [""]
    lines += ["---", t["note"], "", f"**{t['foot']}**", ""]
    return "\n".join(lines)


def email_body(case: Case, view: dict) -> str:
    """补件邮件正文（中文）：与补件函使用同一份待办。"""
    requests = client_request_lines(view.get("materials", {}), "zh")
    items = "\n".join(f"• {r['text']}" for r in requests) or "• 按当前资料清单暂无需补充资料；如有更新版本，烦请一并提供。"
    return (f"您好：\n\n我们正在开展{case.title}。为推进尽职调查，烦请协助补充或确认以下事项：\n{items}\n\n"
            "如相关资料暂无法提供，也请告知预计提供时间及原因。资料仅用于本项目尽职调查。\n\n感谢配合。\n\n此致")
