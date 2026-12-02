"""Small local HTTP API and static server for the standalone six-step frontend."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import stat
import tempfile
import smtplib
import ssl
import threading
import traceback
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from docagent import service
from docagent.caseview import build_case_view, entity_aliases
from docagent.config import PROJECT_ROOT, get_settings
from docagent.llm import get_llm
from docagent.llm.base import LLMError, provider_label_for
from docagent.llm.ollama import ollama_status
from docagent.rag import MatchCriteria, TalentStore, get_embedder, match_experts
from docagent.reports import render_html, render_markdown, report_status
from docagent.letters import render_supplement_request
from docagent.storage import CaseStore
from docagent.templates import load_checklist, load_glossary
from docagent.translation import translation_target
from docagent.reader import build_reader_html, marks_for_doc
from docagent.letters import email_body
from docagent.workflow import (LEAD_CHECKS, PARTNER_CHECKS, approval_inputs, approval_state, archive_case, deidentify, project_state,
                               record_approval, register_project, resolve_material, scan_residuals, select_team, step_status)

WEB = PROJECT_ROOT / "web"
SAMPLE_TALENT = PROJECT_ROOT / "samples" / "talent"
# 公网演示部署（如 Render）时设 PUBLIC_DEMO=1：禁止在网页写入密钥、禁止发信
PUBLIC_DEMO = os.getenv("PUBLIC_DEMO", "").strip().lower() in {"1", "true", "yes"}
RUNS: dict[str, dict] = {}
RUN_LOCK = threading.RLock()


def _jsonable(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


DEMO_SEED_LOCK = threading.Lock()


def _ensure_public_demo_case(store: CaseStore) -> None:
    """公开演示没有持久磁盘，实例休眠、重启或重新部署后案件目录会被清空。
    缺少演示案卷时自动从仓库内的预计算包恢复，避免已打开的页面查看原件全部失败。"""
    if store.exists("CKDEMO01"):
        return
    with DEMO_SEED_LOCK:
        if store.exists("CKDEMO01"):
            return
        try:
            service.load_precomputed(store, PROJECT_ROOT / "samples" / "precomputed")
        except FileNotFoundError:
            traceback.print_exc()


def _context(mode: str = "demo"):
    settings = get_settings(mode=mode)
    store = CaseStore(settings)
    if PUBLIC_DEMO:
        _ensure_public_demo_case(store)
    return settings, store


def _current_case(store: CaseStore, case_id: str):
    if not case_id or not store.exists(case_id):
        return None, None
    case = store.load_case(case_id)
    return case, build_case_view(case, store)


def _claude_config():
    return {
        "base_url": os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        "model": os.getenv("LLM_MODEL", "claude-opus-5-5"),
        "configured": bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")),
    }

def _dotenv_value(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    return f'"{escaped}"'

def _save_claude_config(base_url: str, model: str, api_key: str):
    base_url, model = base_url.strip().rstrip("/"), model.strip()
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("API URL 必须是有效的 http:// 或 https:// 地址")
    if not model:
        raise ValueError("请填写模型名称")
    if not api_key and not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        raise ValueError("请填写 API 密钥")
    values = {"ANTHROPIC_BASE_URL": base_url, "LLM_MODEL": model}
    if api_key:
        values["ANTHROPIC_API_KEY"] = api_key
    env_path = PROJECT_ROOT / ".env"
    previous = env_path.read_text("utf-8") if env_path.exists() else ""
    lines = previous.splitlines()
    for key, value in values.items():
        pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
        replacement = f"{key}={_dotenv_value(value)}"
        for i, line in enumerate(lines):
            if pattern.match(line):
                lines[i] = replacement
                break
        else:
            lines.append(replacement)
        os.environ[key] = value
    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".env.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines).rstrip() + "\n")
        os.chmod(temp_name, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temp_name, env_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return _claude_config()


def _send_email(to: str, subject: str, body: str):
    host = os.getenv("SMTP_HOST", "").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", username).strip()
    if not host or not sender:
        raise ValueError("邮件服务未配置。请在 .env 中设置 SMTP_HOST 和 SMTP_FROM。")
    addr = parseaddr(to)[1]
    if not addr or "@" not in addr or "\n" in subject or "\r" in subject:
        raise ValueError("收件邮箱或邮件主题格式无效")
    if len(body) > 100_000:
        raise ValueError("邮件正文不能超过 100 KB")
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = addr
    msg["Subject"] = subject
    msg.set_content(body)
    port = int(os.getenv("SMTP_PORT", "587"))
    use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() in {"1", "true", "yes"}
    timeout = 20
    if use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context()) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            if username:
                smtp.login(username, password)
            smtp.send_message(msg)


def _reader(ctx_case, view, store, case_id: str, doc_id: str, mode: str) -> str:
    doc = ctx_case.doc(doc_id)
    if not doc:
        raise ValueError("文件不存在")
    target = translation_target(doc.language, ctx_case)
    translations = store.load_translation(case_id, doc_id, target) if target else {}
    return build_reader_html(doc.original_name, store.load_blocks(case_id, doc_id), translations,
                             marks_for_doc(view, doc_id), doc.language, target or doc.language,
                             "演示模式没有该段预置译文" if mode == "demo" else "")


def _match(mode: str, case_id: str, body: dict):
    settings, store = _context(mode)
    case, view = _current_case(store, case_id)
    if not case:
        raise ValueError("案件不存在")
    talent = TalentStore.for_settings(settings)
    talent.ensure_seeded(SAMPLE_TALENT)
    require = ["zh"] + (["ko"] if body.get("require_korean", True) else [])
    criteria = MatchCriteria(weights=body.get("weights") or {"similarity": .5, "experience": .2, "language": .2, "load": .1},
                             require_languages=require, max_load=int(body.get("max_load", 90)), top_k=int(body.get("top_k", 5)))
    result = match_experts(case, view, talent, get_embedder(settings), criteria,
                           get_llm(settings) if mode != "demo" else None,
                           entity_aliases(load_glossary(store.case_dir(case_id))))
    with store.lock(case_id):
        case = store.load_case(case_id)
        keep = case.talent_match.selected_team_ids if case.talent_match else []
        allowed = {r.employee_id for r in result.recommendations}
        result.selected_team_ids = [x for x in keep if x in allowed]  # 重新匹配后保留仍在推荐中的已选成员
        if case.talent_match:
            result.selected_by, result.selected_at = case.talent_match.selected_by, case.talent_match.selected_at
        case.talent_match = result
        store.save_case(case)
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "DocAgentLocal/1.0"

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    def _send(self, status: int, data: bytes, content_type: str = "application/json; charset=utf-8", headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        extra_headers = headers or {}
        if "Cache-Control" not in extra_headers:
            self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _body(self):
        n = int(self.headers.get("Content-Length", "0"))
        if n > 40 * 1024 * 1024:
            raise ValueError("请求超过 40 MB")
        raw = self.rfile.read(n)
        if "application/json" in self.headers.get("Content-Type", ""):
            return json.loads(raw or b"{}")
        return raw

    def _params(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        return u.path, {k: v[-1] for k, v in q.items()}

    def do_GET(self):
        path, q = self._params()
        try:
            if path == "/api/health":
                return self._json(200, {"ok": True})
            if path == "/api/config/claude":
                return self._json(200, _claude_config())
            if path == "/api/state":
                mode = q.get("mode", "demo")
                settings, store = _context(mode)
                cases = store.list_cases()
                cid = q.get("case") or (cases[0].case_id if cases else "")
                case, view = _current_case(store, cid)
                runs = [store.load_run(cid, r) for r in case.run_ids] if case else []
                runs = [r for r in runs if r]
                try:
                    last = runs[-1]
                    provider = provider_label_for(last.mode, last.model)
                except (IndexError, AttributeError):
                    provider = "尚无运行结果"
                payload = {"mode": mode, "provider": provider, "cases": [{"case_id": c.case_id, "title": c.title} for c in cases],
                           "case": case.model_dump(mode="json") if case else None, "view": view,
                           "checklist_basis": load_checklist(case.scenario, case.model_dump(mode="json")).get("knowledge_basis", {}) if case else {},
                           "talent_knowledge": [],
                           "runs": [r.model_dump(mode="json") for r in runs], "ollama": ollama_status(settings) if mode == "ollama" else None,
                           "precomputed_ready": (PROJECT_ROOT / "samples" / "precomputed" / "CKDEMO01" / "case.json").is_file(),
                           "precomputed_manifest": _precomputed_manifest()}
                talent_store = TalentStore.for_settings(settings)
                talent_store.ensure_seeded(SAMPLE_TALENT)
                payload["talent_knowledge"] = [{k: d.get(k, "") for k in ("path", "employee_id", "kind")} for d in talent_store.knowledge_documents()]
                if case and view:
                    payload["checklist_basis"]["applied_to_current_run"] = any(item.item_id.startswith("CTX-") for item in case.checklist)
                    payload["approval_state"] = approval_state(case, view)
                    payload["approval_inputs"] = approval_inputs(case, view)
                    payload["project_state"] = project_state(case, view)
                    payload["email_draft"] = email_body(case, view)
                    if case.project:
                        payload["deidentification"] = deidentify(case, view, load_glossary(store.case_dir(cid)))
                with RUN_LOCK:
                    payload["active_run"] = RUNS.get(cid)
                payload["step_status"] = step_status(case, view, payload["active_run"])
                return self._json(200, payload)
            if path == "/api/reader":
                _, store = _context(q.get("mode", "demo"))
                case, view = _current_case(store, q.get("case", ""))
                if not case:
                    return self._json(404, {"error": "案件不存在"})
                html = _reader(case, view, store, case.case_id, q.get("doc", ""), q.get("mode", "demo"))
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/original":
                _, store = _context(q.get("mode", "demo"))
                case, _ = _current_case(store, q.get("case", ""))
                doc = case.doc(q.get("doc", "")) if case else None
                if not doc:
                    return self._json(404, {"error": "文件不存在"})
                fp = store.original_path(case.case_id, doc.stored_name)
                mime = mimetypes.guess_type(doc.original_name)[0] or "application/octet-stream"
                return self._send(200, fp.read_bytes(), mime)
            if path == "/api/original-preview":
                _, store = _context(q.get("mode", "demo"))
                case, _ = _current_case(store, q.get("case", ""))
                doc = case.doc(q.get("doc", "")) if case else None
                if not doc:
                    return self._json(404, {"error": "文件不存在"})
                fp = store.original_path(case.case_id, doc.stored_name)
                if Path(doc.original_name).suffix.lower() != ".pdf":
                    return self._json(415, {"error": "仅支持 PDF 页面预览"})
                try:
                    import fitz
                    with fitz.open(fp) as pdf:
                        if not len(pdf):
                            raise ValueError("PDF 不包含页面")
                        page_index = min(max(int(q.get("page", "1")) - 1, 0), len(pdf) - 1)
                        pix = pdf[page_index].get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
                        data = pix.tobytes("png")
                        headers = {"X-PDF-Pages": str(len(pdf))}
                        return self._send(200, data, "image/png", headers)
                except Exception as exc:
                    return self._send(422, f"PDF 无法预览：{exc}".encode("utf-8"), "text/plain; charset=utf-8")
            if path == "/api/report":
                mode = q.get("mode", "demo")
                _, store = _context(mode)
                case, view = _current_case(store, q.get("case", ""))
                if not case:
                    return self._json(404, {"error": "案件不存在"})
                kind = q.get("kind", "internal")
                status, note = report_status(case, kind, view)
                runs = [store.load_run(case.case_id, rid) for rid in case.run_ids]
                run = next((r for r in reversed(runs) if r), None)
                label = provider_label_for(run.mode, run.model) if run else "尚无 Agent 运行结果"
                return self._json(200, {"html": render_html(case, view, kind, provider_label=label, mode=mode),
                                        "markdown": render_markdown(case, view, kind, provider_label=label, mode=mode),
                                        "status": status, "note": note})
            if path == "/api/letter":
                mode = q.get("mode", "demo")
                _, store = _context(mode)
                case, view = _current_case(store, q.get("case", ""))
                if not case:
                    return self._json(404, {"error": "案件不存在"})
                return self._json(200, {"markdown": render_supplement_request(case, view, q.get("lang", "zh"))})
            if path == "/api/deidentify":
                _, store = _context(q.get("mode", "demo"))
                case, view = _current_case(store, q.get("case", ""))
                if not case:
                    return self._json(404, {"error": "案件不存在"})
                return self._json(200, deidentify(case, view, load_glossary(store.case_dir(case.case_id))))
            if path.startswith("/assets/"):
                rel = Path(path.removeprefix("/assets/"))
                fp = (WEB / rel).resolve()
                if WEB.resolve() not in fp.parents or not fp.is_file():
                    return self._json(404, {"error": "资源不存在"})
                return self._send(200, fp.read_bytes(), mimetypes.guess_type(fp.name)[0] or "application/octet-stream")
            if path in ("/", "/index.html"):
                return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path in ("/workflow", "/workflow.html"):
                return self._send(200, (WEB / "workflow.html").read_bytes(), "text/html; charset=utf-8")
            return self._json(404, {"error": "Not found"})
        except Exception as exc:
            traceback.print_exc()
            return self._json(500, {"error": str(exc)})

    def do_POST(self):
        path, q = self._params()
        try:
            if path == "/api/config/claude":
                if PUBLIC_DEMO:
                    raise ValueError("公开演示环境不允许在网页保存 API 密钥；请在本机运行时配置。")
                body = self._body()
                result = _save_claude_config(str(body.get("base_url", "")), str(body.get("model", "")), str(body.get("api_key", "")))
                return self._json(200, result)
            if path == "/api/email/send":
                if PUBLIC_DEMO:
                    raise ValueError("公开演示环境不发送邮件；请复制邮件草稿，或在本机配置 SMTP 后发送。")
                body = self._body()
                to = str(body.get("to", "")).strip()
                subject = str(body.get("subject", "")).strip()
                content = str(body.get("body", ""))
                if not subject or not content.strip():
                    raise ValueError("邮件主题和正文不能为空")
                _send_email(to, subject, content)
                return self._json(200, {"sent": True})
            if path == "/api/cases":
                body = self._body()
                settings, store = _context(body.get("mode", "demo"))
                case = service.create_case(store, body.get("title") or "新案件", client_language=body.get("client_language", "ko"),
                                           client_alias=body.get("client_alias", ""),
                                           client_type=body.get("client_type", "investment_fund"),
                                           target_industry=body.get("target_industry", "general"),
                                           target_jurisdiction=body.get("target_jurisdiction", "China"),
                                           engagement_scope=body.get("engagement_scope", "acquisition_dd"),
                                           as_is_hours=body.get("as_is_hours"), as_is_notes=body.get("as_is_notes", ""),
                                           target_language=body.get("target_language", "zh"))
                return self._json(201, {"case_id": case.case_id})
            if path == "/api/precomputed":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                if store.exists("CKDEMO01") and not body.get("replace"):
                    return self._json(409, {"error": "替换 CKDEMO01 前需要明确确认。"})
                cid = service.load_precomputed(store, PROJECT_ROOT / "samples" / "precomputed")
                return self._json(200, {"case_id": cid})
            if path == "/api/upload":
                case_id, mode = q.get("case", ""), q.get("mode", "demo")
                content_type = self.headers.get("Content-Type", "")
                if "multipart/form-data" not in content_type:
                    return self._json(400, {"error": "上传格式错误"})
                n = int(self.headers.get("Content-Length", "0"))
                if n > 40 * 1024 * 1024:
                    return self._json(413, {"error": "上传总量超过 40 MB"})
                raw = self.rfile.read(n)
                msg = BytesParser(policy=policy.default).parsebytes((f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n").encode() + raw)
                files = []
                for part in msg.iter_parts():
                    name = part.get_filename()
                    if name:
                        files.append((name, part.get_payload(decode=True) or b""))
                _, store = _context(mode)
                added, rejected = service.add_files(store, case_id, files, q.get("batch", "initial"))
                return self._json(200, {"added": [d.original_name for d in added], "rejected": rejected})
            if path == "/api/run":
                body = self._body()
                case_id, mode = body["case_id"], body.get("mode", "demo")
                with RUN_LOCK:
                    if RUNS.get(case_id, {}).get("running"):
                        return self._json(409, {"error": "该案件正在运行 Agent"})
                    RUNS[case_id] = {"running": True, "steps": [], "status": "running", "error": ""}
                def work():
                    try:
                        settings, store = _context(mode)
                        run = service.run_agent(store, case_id, settings, trigger="manual",
                            on_step=lambda s: _append_step(case_id, s.model_dump(mode="json")))
                        with RUN_LOCK:
                            RUNS[case_id].update(running=False, status=run.status, error=run.error, run_id=run.run_id)
                    except Exception as exc:
                        with RUN_LOCK:
                            RUNS[case_id].update(running=False, status="failed", error=str(exc))
                threading.Thread(target=work, daemon=True).start()
                return self._json(202, {"started": True})
            if path == "/api/match":
                body = self._body()
                result = _match(body.get("mode", "demo"), body["case_id"], body)
                return self._json(200, result.model_dump(mode="json"))
            if path == "/api/team":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                select_team(store, body["case_id"], body.get("selected", []), str(body.get("by", "")), str(body.get("note", "")))
                return self._json(200, {"saved": True})
            if path == "/api/material":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                resolve_material(store, body["case_id"], str(body.get("key", "")), str(body.get("status", "")),
                                 str(body.get("note", "")), str(body.get("by", "")))
                return self._json(200, {"saved": True})
            if path == "/api/deid-check":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                case, view = _current_case(store, body.get("case_id", ""))
                if not case:
                    raise ValueError("案件不存在")
                return self._json(200, scan_residuals(str(body.get("text", "")), case, view, load_glossary(store.case_dir(case.case_id))))
            if path == "/api/approval":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                record_approval(store, body["case_id"], body["role"], body["decision"], body.get("checks", {}),
                                body.get("note", ""), body.get("by", ""), body.get("value_note", ""))
                return self._json(200, {"saved": True})
            if path == "/api/project":
                body = self._body()
                _, store = _context(body.get("mode", "demo"))
                project = register_project(store, body["case_id"], body.get("team_ids", []), body.get("by", ""))
                return self._json(200, project.model_dump(mode="json"))
            if path == "/api/archive":
                body = self._body()
                settings, store = _context(body.get("mode", "demo"))
                talent = TalentStore.for_settings(settings)
                talent.ensure_seeded(SAMPLE_TALENT)
                lib_id = archive_case(store, talent, body["case_id"], body.get("authorized", False), body.get("by", ""),
                                      body.get("summary"), body.get("confirmed_suspected") or [])
                return self._json(200, {"library_id": lib_id})
            return self._json(404, {"error": "Not found"})
        except Exception as exc:
            return self._json(400, {"error": str(exc)})


def _append_step(case_id: str, step: dict):
    with RUN_LOCK:
        RUNS.setdefault(case_id, {"running": True, "steps": [], "status": "running", "error": ""})["steps"].append(step)


def _precomputed_manifest():
    path = PROJECT_ROOT / "samples" / "precomputed" / "manifest.json"
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"mode": "unknown", "provider": "预计算演示案卷"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8502")))
    args = parser.parse_args()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"DocAgent web app: http://{args.host}:{args.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
