"""HTTP API 与静态文件服务（仅依赖 Python 标准库）。"""
from __future__ import annotations

import json
import mimetypes
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import ai as ai_svc
from . import evaluation as evaluation_svc
from . import retrieval as retrieval_svc
from . import services as svc
from .config import APP_NAME, APP_VERSION, DEFAULT_HOST, DEFAULT_PORT, WEB_DIR
from .db import connect

MAX_BODY = 20 * 1024 * 1024


def _int(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_json(body: bytes) -> Any:
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise svc.ApiError(f"请求体不是有效 JSON：{exc}") from exc


def route_api(method: str, path: str, query: dict[str, str], body: Any, conn) -> tuple[int, Any, str | None]:
    """返回 (status, payload, content_disposition)。"""
    parts = [unquote(p) for p in path.strip("/").split("/") if p]
    if not parts or parts[0] != "api":
        raise svc.ApiError("未知接口", 404)
    parts = parts[1:]
    if not parts:
        return 200, {"name": APP_NAME, "version": APP_VERSION, "status": "ok"}, None

    head = parts[0]
    rest = parts[1:]

    if method == "GET" and head == "health":
        # 与列表页/概览保持同一口径：已删除（active=0）或已归档的记录不计入用户可见总数。
        count_sql = {
            "questions": "SELECT COUNT(*) c FROM questions WHERE active=1",
            "knowledge_points": "SELECT COUNT(*) c FROM knowledge_points WHERE archived=0",
            "documents": "SELECT COUNT(*) c FROM documents WHERE archived=0",
            "papers": "SELECT COUNT(*) c FROM papers",
            "study_plans": "SELECT COUNT(*) c FROM study_plans WHERE status!='archived'",
            "plan_tasks": "SELECT COUNT(*) c FROM plan_tasks",
            "wrong_book": "SELECT COUNT(*) c FROM wrong_book",
            "attempts": "SELECT COUNT(*) c FROM attempts",
        }
        counts = {table: conn.execute(sql).fetchone()["c"] for table, sql in count_sql.items()}
        return 200, {"status": "ok", "app": APP_NAME, "version": APP_VERSION, "counts": counts}, None

    if method == "GET" and head == "dashboard":
        return 200, svc.get_dashboard(conn), None
    if method == "GET" and head == "stats":
        return 200, svc.get_stats(conn), None
    if method == "GET" and head == "chapters":
        return 200, {"items": svc.list_chapters(conn)}, None
    if head == "chapters" and len(rest) == 2 and rest[0].isdigit() and rest[1] == "notes" and method in {"PUT", "PATCH", "POST"}:
        return 200, svc.set_chapter_notes(conn, _int(rest[0]), body if isinstance(body, dict) else {}), None

    if head == "settings":
        if method == "GET":
            return 200, svc.get_settings(conn), None
        if method in {"PUT", "PATCH", "POST"}:
            return 200, svc.update_settings(conn, body if isinstance(body, dict) else {}), None

    # ---------- 章节知识点 / 资料 ----------
    if head == "knowledge":
        if method == "GET" and not rest:
            return 200, svc.list_knowledge(conn, query), None
        if method == "POST" and not rest:
            return 201, svc.create_knowledge(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0].isdigit():
            kid = _int(rest[0])
            if method == "GET":
                return 200, svc.get_knowledge(conn, kid), None
            if method in {"PUT", "PATCH"}:
                return 200, svc.update_knowledge(conn, kid, body if isinstance(body, dict) else {}), None
            if method == "DELETE":
                return 200, svc.delete_knowledge(conn, kid), None

    if head == "documents":
        if method == "GET" and not rest:
            return 200, svc.list_documents(conn, query), None
        if rest and rest[0].isdigit():
            did = _int(rest[0])
            if method == "GET":
                return 200, svc.get_document(conn, did), None
            if method in {"PUT", "PATCH"}:
                return 200, svc.update_document(conn, did, body if isinstance(body, dict) else {}), None

    # ---------- 题库 ----------
    if head == "questions":
        if method == "GET" and not rest:
            return 200, svc.list_questions(conn, query), None
        if method == "POST" and not rest:
            return 201, svc.create_question(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0].isdigit():
            qid = _int(rest[0])
            if len(rest) == 1:
                if method == "GET":
                    return 200, svc.get_question(conn, qid), None
                if method in {"PUT", "PATCH"}:
                    return 200, svc.update_question(conn, qid, body if isinstance(body, dict) else {}), None
                if method == "DELETE":
                    return 200, svc.delete_question(conn, qid, query.get("permanent") in {"1", "true"}), None
            if len(rest) == 2 and rest[1] == "wrong" and method == "POST":
                data = dict(body) if isinstance(body, dict) else {}
                data["question_id"] = qid
                return 200, svc.add_wrong_book(conn, data), None

    # ---------- 套卷 ----------
    if head == "papers":
        if method == "GET" and not rest:
            return 200, svc.list_papers(conn, query), None
        if rest and rest[0].isdigit() and method == "GET":
            return 200, svc.get_paper(conn, _int(rest[0])), None

    # ---------- 答题会话 ----------
    if head == "sessions":
        if method == "GET" and not rest:
            return 200, svc.list_sessions(conn, query), None
        if method == "POST" and not rest:
            return 201, svc.create_session(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0].isdigit():
            sid = _int(rest[0])
            if len(rest) == 1:
                if method == "GET":
                    return 200, svc.get_session(conn, sid), None
                if method == "DELETE":
                    return 200, svc.delete_session(conn, sid), None
            if len(rest) == 2:
                if rest[1] == "answer" and method in {"POST", "PUT"}:
                    return 200, svc.save_answer(conn, sid, body if isinstance(body, dict) else {}), None
                if rest[1] == "grade" and method == "POST":
                    return 200, svc.grade_attempt(conn, sid, body if isinstance(body, dict) else {}), None
                if rest[1] == "submit" and method == "POST":
                    return 200, svc.submit_session(conn, sid), None
                if rest[1] == "evaluate" and method == "POST":
                    # 评价生成可能调用较慢的模型，但交卷本身已经先落库归档；
                    # 这里同步返回生成结果，失败会记录在 archive.evaluation_error 中。
                    return 200, evaluation_svc.generate_evaluation(conn, sid), None

    # ---------- 考试归档查询 ----------
    if head == "archives":
        if method == "GET" and not rest:
            return 200, svc.list_archives(conn, query), None
        if rest and rest[0].isdigit() and method == "GET":
            ar = svc._archive_row(conn, _int(rest[0]))
            if not ar:
                raise svc.ApiError("考试归档不存在", 404)
            return 200, svc._archive_dict(ar), None

    # ---------- 错题本 ----------
    if head == "wrong-book":
        if method == "GET" and not rest:
            return 200, svc.list_wrong_book(conn, query), None
        if method == "POST" and not rest:
            return 200, svc.add_wrong_book(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0] in {"due", "due-set"} and method == "GET":
            return 200, svc.get_due_wrong_set(conn, query), None
        if rest and rest[0] == "stats" and method == "GET":
            return 200, svc.get_wrong_book_stats(conn, query), None
        if rest and rest[0] == "remove-correct" and method == "POST":
            return 200, svc.remove_correct_wrong_book(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0].isdigit():
            qid = _int(rest[0])
            if method in {"PUT", "PATCH"}:
                return 200, svc.update_wrong_book(conn, qid, body if isinstance(body, dict) else {}), None
            if method == "DELETE":
                return 200, svc.delete_wrong_book(conn, qid), None

    # ---------- 计划 ----------
    if head == "plans":
        if method == "GET" and not rest:
            return 200, svc.list_plans(conn, query), None
        if method == "POST" and not rest:
            return 201, svc.create_plan(conn, body if isinstance(body, dict) else {}), None
        if rest and rest[0] == "sync" and method == "POST":
            return 200, {"ok": True, "updated": svc.sync_plan_progress(conn)}, None
        if rest and rest[0].isdigit():
            pid = _int(rest[0])
            if len(rest) == 1:
                if method == "GET":
                    return 200, svc.get_plan(conn, pid), None
                if method in {"PUT", "PATCH"}:
                    return 200, svc.update_plan(conn, pid, body if isinstance(body, dict) else {}), None
                if method == "DELETE":
                    return 200, svc.delete_plan(conn, pid), None
            if len(rest) == 2:
                if rest[1] == "tasks" and method == "POST":
                    return 201, svc.add_task(conn, pid, body if isinstance(body, dict) else {}), None
                if rest[1] == "phases" and method == "POST":
                    return 201, svc.add_phase(conn, pid, body if isinstance(body, dict) else {}), None

    if head == "tasks" and rest and rest[0].isdigit():
        tid = _int(rest[0])
        if len(rest) == 1:
            if method == "GET":
                return 200, svc.get_task(conn, tid), None
            if method in {"PUT", "PATCH"}:
                return 200, svc.update_task(conn, tid, body if isinstance(body, dict) else {}), None
            if method == "DELETE":
                return 200, svc.delete_task(conn, tid), None
        if len(rest) == 2:
            if rest[1] in ("test", "start-test") and method == "POST":
                return 201, svc.start_task_test(conn, tid, body if isinstance(body, dict) else {}), None
            if rest[1] in ("deliverable", "deliverables", "note", "notes"):
                if method == "GET":
                    return 200, svc.get_task(conn, tid), None
                if method in {"PUT", "POST", "PATCH"}:
                    return 200, svc.save_task_deliverable(conn, tid, body if isinstance(body, dict) else {}), None

    if head == "phases" and rest and rest[0].isdigit():
        phid = _int(rest[0])
        if method in {"PUT", "PATCH"}:
            return 200, svc.update_phase(conn, phid, body if isinstance(body, dict) else {}), None
        if method == "DELETE":
            return 200, svc.delete_phase(conn, phid), None

    # ---------- 导入 / 导出 / 备份 ----------
    if head == "import":
        if len(rest) == 1 and rest[0] == "sync" and method == "POST":
            return 200, svc.sync_import(conn), None
        if len(rest) == 1 and rest[0] == "bundle" and method == "POST":
            data = body if isinstance(body, dict) else {}
            bundle = data.get("bundle") if isinstance(data.get("bundle"), dict) else data
            label = str(data.get("label") or "api-bundle")
            return 200, svc.ingest(conn, bundle, label), None

    if method == "GET" and head == "export" and not rest:
        return 200, svc.export_json(conn), "attachment; filename=study_export.json"

    if method == "POST" and head == "backup" and not rest:
        target = svc.backup_database(conn)
        return 200, {"ok": True, "path": str(target), "name": target.name}, None

    # ---------- AI 答疑 ----------
    if head == "ai":
        if rest and rest[0] == "routes":
            if len(rest) == 1:
                if method == "GET":
                    return 200, svc.list_ai_routes(conn), None
                if method == "POST":
                    return 201, svc.create_ai_route(conn, body if isinstance(body, dict) else {}), None
            if len(rest) >= 2 and rest[1].isdigit():
                rid = _int(rest[1])
                if len(rest) == 2:
                    if method in {"PUT", "PATCH"}:
                        return 200, svc.update_ai_route(conn, rid, body if isinstance(body, dict) else {}), None
                    if method == "DELETE":
                        return 200, svc.delete_ai_route(conn, rid), None
                if len(rest) == 3 and rest[2] == "activate" and method == "POST":
                    return 200, svc.activate_ai_route(conn, rid), None
                if len(rest) == 3 and rest[2] == "test" and method == "POST":
                    data = dict(body) if isinstance(body, dict) else {}
                    data["route_id"] = rid
                    return 200, ai_svc.test_connection(conn, data), None
        if rest == ["test"] and method == "POST":
            return 200, ai_svc.test_connection(conn, body if isinstance(body, dict) else {}), None
        if len(rest) == 3 and rest[0] == "sources" and method == "GET":
            source_type = rest[1]
            source = retrieval_svc.get(conn, source_type, _int(rest[2]))
            if source is None:
                raise svc.ApiError("来源不存在或已删除", 404)
            return 200, {"type": source_type, "source": source}, None
        if rest and rest[0] == "conversations":
            if len(rest) == 1:
                if method == "GET":
                    return 200, ai_svc.list_conversations(conn), None
                if method == "POST":
                    return 201, ai_svc.create_conversation(conn, body if isinstance(body, dict) else {}), None
            if len(rest) >= 2 and rest[1].isdigit():
                cid = _int(rest[1])
                if len(rest) == 2:
                    if method == "GET":
                        return 200, ai_svc.get_conversation(conn, cid), None
                    if method == "DELETE":
                        return 200, ai_svc.delete_conversation(conn, cid), None
                if len(rest) == 3 and rest[2] == "messages" and method == "POST":
                    return 200, ai_svc.send_message(conn, cid, body if isinstance(body, dict) else {}), None

    raise svc.ApiError(f"未知接口：{method} {path}", 404)


class Handler(BaseHTTPRequestHandler):
    server_version = f"StudyDesk/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send_bytes(self, status: int, payload: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_json(self, status: int, payload: Any, disposition: str | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        extra = {"Content-Disposition": disposition} if disposition else None
        self._send_bytes(status, data, "application/json; charset=utf-8", extra)

    def _read_body(self) -> bytes:
        length = _int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY:
            raise svc.ApiError("请求体过大（上限 20MB）", 413)
        return self.rfile.read(length) if length > 0 else b""

    def _write_sse(self, event: str, payload: Any) -> None:
        chunk = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
        self.wfile.write(chunk)
        self.wfile.flush()

    def _handle_ai_stream(self, conn, conv_id: int, body: Any) -> None:
        try:
            prepared = ai_svc.prepare_message(conn, conv_id, body if isinstance(body, dict) else {})
        except svc.ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.close_connection = True
        try:
            for event, payload in ai_svc.stream_prepared(conn, prepared):
                try:
                    self._write_sse(event, payload)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
        except svc.ApiError as exc:
            try:
                self._write_sse("error", {"message": exc.message, "status": exc.status})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._write_sse("error", {"message": f"服务器内部错误：{exc}"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        try:
            if path.startswith("/api/") or path == "/api":
                body = _parse_json(self._read_body()) if method in {"POST", "PUT", "PATCH", "DELETE"} else {}
                conn = connect()
                try:
                    stream_match = re.fullmatch(r"/api/ai/conversations/(\d+)/messages/stream", path)
                    if method == "POST" and stream_match:
                        self._handle_ai_stream(conn, int(stream_match.group(1)), body)
                        return
                    status, payload, disposition = route_api(method, path, query, body, conn)
                finally:
                    conn.close()
                self._send_json(status, payload, disposition)
                return
            if method in {"GET", "HEAD"}:
                self._serve_static(path)
                return
            raise svc.ApiError("未知接口", 404)
        except svc.ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_json(500, {"error": f"服务器内部错误：{exc}"})

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_bytes(204, b"", "text/plain", {"Allow": "GET, POST, PUT, PATCH, DELETE, OPTIONS"})

    def _serve_static(self, path: str) -> None:
        rel = "index.html" if path in {"", "/"} else path.lstrip("/")
        if rel == "favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return
        base = WEB_DIR.resolve()
        target = (base / rel).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            raise svc.ApiError("非法路径", 403)
        if not target.is_file():
            raise svc.ApiError("文件不存在", 404)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in {"application/javascript", "application/json"}:
            ctype += "; charset=utf-8"
        self._send_bytes(200, target.read_bytes(), ctype)


def create_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def serve(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    server = create_server(host, port)
    print(f"{APP_NAME} v{APP_VERSION} 已启动： http://{host}:{port}")
    print("按 Ctrl+C 停止服务")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        server.server_close()
