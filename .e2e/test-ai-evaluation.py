"""AI 评价与考试归档测试（临时数据库 + 本地 mock OpenAI 服务）。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from backend import db as dbm  # noqa: E402
from backend import evaluation  # noqa: E402
from backend import services as svc  # noqa: E402

REPLY = """### 总体判断
本次作答有薄弱章节需要加强，整体仍有提升空间。
### 知识薄弱点与加强点
- 数据结构：哈希表冲突处理掌握不稳。
### 较上一阶段的进步
与上一阶段相比得分率有所变化（mock 数据）。
### 针对性强化学习建议
先复习教材对应章节，再完成 10 道同类题并复盘。
### 老师评语
批评：不要只刷题不复盘；鼓励：坚持按计划完成每日练习，会有明显进步。"""

fail_mode = {"on": False}
reply_mode = {"mode": "normal"}
requests_log: list[dict] = []


class MockEvalAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(raw)
        requests_log.append({"path": self.path, "payload": payload})
        if fail_mode["on"]:
            self._send(502, {"error": {"message": "mock upstream unavailable"}})
            return
        if reply_mode["mode"] == "reject_kwargs" and "chat_template_kwargs" in payload:
            self._send(400, {"error": {"message": "Unrecognized request argument supplied: chat_template_kwargs"}})
            return
        if reply_mode["mode"] == "reasoning":
            message = {
                "role": "assistant",
                "content": "",
                "reasoning_content": "Thinking Process:\n\n1. Analyze the request...\n2. Draft evaluation...",
            }
        elif reply_mode["mode"] == "dirty":
            message = {
                "role": "assistant",
                "content": "Thinking Process:\n\nAnalyze the request...\n\n"
                + REPLY
                + "\n\n*Word Count Check:* 420\n*Revised Draft:* should not be saved",
            }
        else:
            message = {"role": "assistant", "content": REPLY}
        self._send(200, {
            "id": "mock-eval",
            "model": payload.get("model", "mock-eval"),
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        })

    def _send(self, status: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def ok(cond: bool, msg: str):
    if not cond:
        raise AssertionError(msg)
    print(f"  PASS  {msg}")


def main():
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockEvalAI)
    port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v1"

    tmp_dir = Path(tempfile.mkdtemp(prefix="study-eval-"))
    tmp_db = tmp_dir / "study.db"
    shutil.copy2(ROOT / "data" / "study.db", tmp_db)
    dbm.init_db(tmp_db)
    conn = dbm.connect(tmp_db)
    try:
        # 只清理归档相关表，保留题库等业务表
        conn.execute("DELETE FROM exam_archives")
        conn.execute("DELETE FROM quiz_sessions")
        conn.commit()

        route_res = svc.create_ai_route(conn, {
            "name": "测试评价路由",
            "base_url": base,
            "model": "mock-eval-model",
            "api_key": "test-secret",
            "temperature": 0.2,
            "max_tokens": 900,
            "retrieval_mode": "auto",
            "activate": True,
        })
        ok(bool(route_res.get("ok")), "临时库创建并启用 mock 路由")

        q = conn.execute("SELECT id FROM questions WHERE question_type='single' AND active=1 ORDER BY id LIMIT 1").fetchone()
        q2 = conn.execute("SELECT id FROM questions WHERE question_type IN ('single','judge') AND active=1 AND id!=? ORDER BY id LIMIT 1", (q["id"],)).fetchone()
        qid, qid2 = int(q["id"]), int(q2["id"])
        detail_q = svc.get_question(conn, qid)
        wrong = next((option["key"] for option in detail_q.get("options", []) if option["key"] not in (detail_q.get("answer") or [])), "Z")

        session = svc.create_session(conn, {
            "mode": "custom",
            "question_ids": [qid, qid2],
            "title": "E2E 评价归档测试",
        })
        sid = int(session["id"])
        ok(session["status"] == "in_progress" and len(session["questions"]) == 2, "创建 2 题测试会话")
        svc.save_answer(conn, sid, {"question_id": qid, "answer": wrong})
        submitted = svc.submit_session(conn, sid)
        ok(submitted["status"] == "completed", "交卷后会话完成")
        ok(submitted.get("archive") is not None and submitted["evaluation_status"] == "pending", "交卷即自动归档并标记评价待生成")
        snap = submitted["archive"]["snapshot"]
        ok(snap["stats"]["total_questions"] == 2 and snap["stats"]["unanswered_count"] == 1, "归档快照含题数与未答统计")
        ok(len(snap["weak_items"]) == 2 and len(snap["weak_chapters"]) >= 1, "归档快照记录薄弱题目与章节")
        ok(snap["comparison"]["available"] is False and snap["comparison"]["trend"] == "first", "首次测评的对比标记为 first")

        first = evaluation.generate_evaluation(conn, sid)
        ok(first["evaluation_status"] == "done", "首次测评 AI 评价生成成功")
        ok("### 总体判断" in first["evaluation_md"] and "### 老师评语" in first["evaluation_md"], "评价包含要求的五个部分")
        meta = first["evaluation_meta"]
        ok(meta.get("route_name") == "测试评价路由" and meta.get("model") == "mock-eval-model", "评价元数据记录路由与模型")
        ok(isinstance(meta.get("latency_ms"), int), "评价元数据记录耗时")
        last = requests_log[-1]["payload"]
        user_prompt = last["messages"][-1]["content"]
        system_prompt = last["messages"][0]["content"]
        ok(last.get("chat_template_kwargs", {}).get("enable_thinking") is False, "评价请求关闭深度思考以获得干净正文")
        ok("知识薄弱点与加强点" in system_prompt and "较上一阶段的进步" in system_prompt, "系统提示要求五个评价部分")
        ok("首次测评" in user_prompt and "错题与薄弱条目" in user_prompt and "E2E 评价归档测试" in user_prompt, "评价提示包含首次基线、薄弱条目与试卷标题")
        ok(svc._archive_row(conn, sid)["evaluation_status"] == "done", "评价状态已持久化到 exam_archives")

        # 输出清洗与思考过程兜底
        cleaned = evaluation._clean_model_text(
            "Thinking Process:\n\nAnalyze the request...\n\n" + REPLY + "\n\n*Word Count Check:* 420"
        )
        ok(cleaned.startswith("### 总体判断") and "Thinking Process" not in cleaned and "Word Count Check" not in cleaned,
           "清洗模型思考过程与字数检查")
        reply_mode["mode"] = "reasoning"
        reasoning_only = evaluation.generate_evaluation(conn, sid)
        ok(reasoning_only["evaluation_status"] == "failed" and reasoning_only["archive"]["evaluation_md"] == "",
           "仅返回思考过程时拒绝保存为评价")
        ok("思考过程" in reasoning_only["evaluation_error"], "仅思考过程时给出明确失败原因")
        reply_mode["mode"] = "reject_kwargs"
        fallback = evaluation.generate_evaluation(conn, sid)
        ok(fallback["evaluation_status"] == "done", "不支持关闭思考参数的服务自动回退普通请求")
        reply_mode["mode"] = "dirty"
        dirty = evaluation.generate_evaluation(conn, sid)
        ok(dirty["evaluation_status"] == "done" and "Thinking Process" not in dirty["evaluation_md"]
           and "Word Count Check" not in dirty["evaluation_md"], "不规范的模型输出会被清洗后再保存")
        reply_mode["mode"] = "normal"
        normal = evaluation.generate_evaluation(conn, sid)
        ok(normal["evaluation_status"] == "done", "恢复正常模式后可生成评价")

        # 第二场考试应与第一场对比
        s2 = svc.create_session(conn, {"mode": "custom", "question_ids": [qid2], "title": "E2E 评价对比测试"})
        sid2 = int(s2["id"])
        svc.save_answer(conn, sid2, {"question_id": qid2, "answer": wrong})
        svc.submit_session(conn, sid2)
        res2 = evaluation.generate_evaluation(conn, sid2)
        ok(res2["evaluation_status"] == "done", "第二场评价生成成功")
        cmp2 = res2["archive"]["snapshot"]["comparison"]
        ok(cmp2["available"] is True and cmp2["previous"]["session_id"] == sid, "第二场自动选取上一场作为对比基线")
        ok(cmp2["previous"]["title"] == "E2E 评价归档测试" and cmp2["trend"] in {"improved", "declined", "stable"}, "对比结果含上一场标题与趋势")
        prompt2 = requests_log[-1]["payload"]["messages"][-1]["content"]
        ok("上一阶段对比" in prompt2 and "E2E 评价归档测试" in prompt2 and "个百分点" in prompt2, "第二场提示包含上一阶段数字对比")

        # 列表与筛选
        listed = svc.list_archives(conn, {"q": "E2E 评价", "evaluation_status": "done"})
        ok(listed["total"] == 2 and {it["id"] for it in listed["items"]} == {sid, sid2}, "归档列表支持标题与评价状态查询")
        ok("evaluation_preview" in listed["items"][0] and "weak_chapters" in listed["items"][0], "归档列表返回摘要、薄弱章节与对比信息")
        session_list = svc.list_sessions(conn, {"limit": 10})
        matched = next(it for it in session_list["items"] if it["id"] == sid)
        ok(matched["evaluation_status"] == "done" and matched["evaluation_has_content"] is True, "答题记录列表展示评价状态")

        # 自评分改分 -> stale
        graded = svc.grade_attempt(conn, sid, {"question_id": qid, "self_score": 1, "comment": "改分"})
        ok(graded["session"]["evaluation_status"] == "stale", "已评价会话改自评分后标记 stale")
        ok(graded["session"]["archive"]["evaluation_md"] != "", "标记 stale 时保留旧评价内容以便查看")
        regenerated = evaluation.generate_evaluation(conn, sid)
        ok(regenerated["evaluation_status"] == "done", "stale 评价可重新生成")
        ok(regenerated["archive"]["snapshot"]["stats"]["earned_score"] > first["archive"]["snapshot"]["stats"]["earned_score"], "重新生成后快照反映改分后得分")

        # 失败重试
        fail_mode["on"] = True
        failed = evaluation.generate_evaluation(conn, sid)
        ok(failed["evaluation_status"] == "failed", "AI 上游失败时评价标记 failed")
        ok("mock upstream unavailable" in failed["evaluation_error"], "失败原因被记录")
        ok(failed["archive"]["evaluation_md"] == "", "失败时清空旧评价以免误导")
        fail_mode["on"] = False
        retried = evaluation.generate_evaluation(conn, sid)
        ok(retried["evaluation_status"] == "done" and retried["evaluation_error"] == "", "故障恢复后可重试生成评价")
        ok(retried["archive"]["snapshot"]["comparison"]["available"] is True, "重试后对比快照仍然存在")

        # 未提交会话不能评价
        s3 = svc.create_session(conn, {"mode": "custom", "question_ids": [qid], "title": "未提交测试"})
        try:
            evaluation.generate_evaluation(conn, int(s3["id"]))
            raise AssertionError("未提交会话不应允许评价")
        except svc.ApiError as exc:
            ok(exc.status == 409, "未提交会话评价返回 409")
        # 删除会话级联删除归档
        svc.delete_session(conn, sid2)
        ok(svc._archive_row(conn, sid2) is None, "删除会话后归档记录级联清理")

        print("ALL EVALUATION TESTS PASSED")
    finally:
        conn.close()
        mock.shutdown()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
