"""AI 答疑后端集成测试：本地模拟 OpenAI 兼容服务，验证配置、上下文、落库与错误处理。"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8")

from e2e_config import BASE  # noqa: E402

SECRET = "test-secret-key-123"
requests_log: list[dict] = []


class MockAIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(raw)
        auth = self.headers.get("Authorization", "")
        requests_log.append({"path": self.path, "auth": auth, "payload": payload})
        if self.path.startswith("/bad/"):
            self._send(401, {"error": {"message": "Invalid API key (mock upstream)"}})
            return
        messages = payload.get("messages") or []
        system_indices = [
            i for i, m in enumerate(messages)
            if isinstance(m, dict) and m.get("role") == "system"
        ]
        if len(system_indices) > 1 or (system_indices and system_indices[0] != 0):
            self._send(500, {"error": {"message": "Jinja Exception: System message must be at the beginning."}})
            return
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = str(m.get("content") or "")
                break
        if "触发错误" in user_text:
            self._send(500, {"error": {"message": "mock upstream failure"}})
            return
        if "连接正常" in user_text:
            reply = "连接正常"
        else:
            reply = (
                "### 模拟解答\n\n"
                "这道题的关键是 **先理解概念，再排除干扰项**。\n\n"
                "- 第一步：定位知识点\n"
                "- 第二步：核对参考答案\n"
                "- 第三步：说明易错点\n\n"
                "> 以上由本地模拟 AI 返回。"
            )
        self._send(200, {
            "id": "mock-completion",
            "model": payload.get("model", "mock"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
        })

    def _send(self, status: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def call(method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8")
            return resp.status, json.loads(text) if text else {}
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(text)
        except ValueError:
            return exc.code, {"raw": text}


def ok(cond: bool, message: str):
    if not cond:
        raise AssertionError(message)
    print(f"  PASS  {message}")


def main():
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockAIHandler)
    mock_port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}"
    created: list[int] = []
    created_wrong_qid: int | None = None

    status, health = call("GET", "/api/health")
    ok(status == 200 and health.get("status") == "ok", "服务健康检查正常")
    status, original = call("GET", "/api/settings")
    ok(status == 200, "读取设置成功")
    ok("ai_api_key" not in original, "GET /api/settings 不回显 ai_api_key 字段")
    ok(original.get("ai_api_key_source") != "db", "测试开始前数据库中没有已保存密钥")
    ok(original.get("ai_retrieval_mode") in {"auto", "tools", "off"}, "设置中包含合法的检索模式")
    ok(isinstance(original.get("ai_configured"), bool), "设置中包含 ai_configured 状态")
    status, backup = call("POST", "/api/backup")
    ok(status == 200 and backup.get("ok"), "测试前已生成数据库备份")

    try:
        status, saved = call("PUT", "/api/settings", {
            "ai_base_url": mock_base + "/v1",
            "ai_model": "mock-deepseek",
            "ai_api_key": SECRET,
            "ai_temperature": 0.2,
            "ai_max_tokens": 600,
        })
        ok(status == 200, "保存 AI 配置成功")
        ok(SECRET not in json.dumps(saved, ensure_ascii=False), "保存响应不回显密钥")
        ok(saved.get("ai_api_key_set") is True and saved.get("ai_api_key_source") == "db", "密钥标记为已保存且来源 db")
        ok(saved.get("ai_configured") is True, "本机 mock 服务配置完整后 ai_configured=true")
        ok(saved.get("ai_base_url") == mock_base + "/v1" and saved.get("ai_model") == "mock-deepseek", "地址与模型已保存")

        status, current = call("GET", "/api/settings")
        ok(status == 200 and SECRET not in json.dumps(current, ensure_ascii=False), "GET /api/settings 再次读取仍不回显密钥")

        status, test_res = call("POST", "/api/ai/test", {})
        ok(status == 200 and test_res.get("ok") is True, "AI 连接测试成功")
        ok(test_res.get("reply") == "连接正常" and isinstance(test_res.get("latency_ms"), int), "连接测试返回模型回复与耗时")
        ok(SECRET not in json.dumps(test_res, ensure_ascii=False), "连接测试响应不回显密钥")
        ok(requests_log[-1]["auth"] == f"Bearer {SECRET}", "上游请求携带 Bearer 密钥")
        ok(requests_log[-1]["payload"].get("model") == "mock-deepseek", "上游请求使用配置的模型")
        ok(requests_log[-1]["payload"].get("max_tokens") == 64, "连接测试使用 max_tokens=64")

        status, kp_page = call("GET", "/api/knowledge?page_size=1")
        kp = kp_page["items"][0]
        status, conv = call("POST", "/api/ai/conversations", {"context_type": "knowledge", "context_ref": kp["id"]})
        ok(status == 201 and conv["context_type"] == "knowledge", "可创建知识点上下文会话")
        created.append(conv["id"])
        ok(conv["context_label"].startswith("知识点："), "知识点上下文标签正确")
        ok(kp["title"] in conv["context_snapshot"] and "【正文】" in conv["context_snapshot"], "知识点上下文快照包含标题与正文")
        ok(conv["title"] == "新对话" and conv["messages"] == [], "新会话初始标题与空消息正确")

        question = "请解释这个知识点，并举个例子"
        status, conv_after = call("POST", f"/api/ai/conversations/{conv['id']}/messages", {"content": question})
        ok(status == 200 and len(conv_after["messages"]) == 2, "发送消息后落库 user+assistant 两条")
        ok(conv_after["messages"][0]["role"] == "user" and conv_after["messages"][0]["content"] == question, "用户消息内容正确落库")
        ok(conv_after["messages"][1]["role"] == "assistant" and "模拟解答" in conv_after["messages"][1]["content"], "AI 回复内容正确落库")
        ok(conv_after["title"] == question[:26], "首条用户消息自动成为会话标题")
        upstream = requests_log[-1]["payload"]["messages"]
        ok(upstream[0]["role"] == "system" and "软考" in upstream[0]["content"], "上游请求包含软考答疑系统提示")
        ok(any(m["role"] == "system" and "参考上下文" in m["content"] and kp["title"] in m["content"] for m in upstream), "上游请求携带知识点上下文")
        ok(sum(1 for m in upstream if m.get("role") == "system") == 1, "上游请求仅有一条 system 消息且位于开头")
        ok(upstream[-1]["role"] == "user" and upstream[-1]["content"] == question, "上游请求最后一条为当前问题")
        ok(requests_log[-1]["payload"]["temperature"] == 0.2 and requests_log[-1]["payload"]["max_tokens"] == 600, "上游请求使用保存的温度与 tokens")
        ok(requests_log[-1]["auth"] == f"Bearer {SECRET}", "消息请求携带 Bearer 密钥")

        status, list_res = call("GET", "/api/ai/conversations")
        ok(status == 200 and any(it["id"] == conv["id"] for it in list_res["items"]), "会话出现在历史列表")
        ok(SECRET not in json.dumps(list_res, ensure_ascii=False), "会话列表不泄露密钥")

        status, q_page = call("GET", "/api/questions?page_size=1")
        qid = q_page["items"][0]["id"]
        status, wrong_res = call("GET", "/api/wrong-book?tab=all")
        wrong_items = wrong_res.get("items") or []
        if not wrong_items:
            # fixture-only 基线可能没有错题：通过 API 自建一条错题以验证错题上下文，结束后清理。
            status, added = call("POST", "/api/wrong-book", {
                "question_id": qid, "reason": "E2E 自建错题（AI 上下文测试）",
            })
            ok(status in (200, 201), "错题本为空时可通过 API 自建测试错题")
            created_wrong_qid = qid
            status, wrong_res = call("GET", "/api/wrong-book?tab=all")
            wrong_items = wrong_res.get("items") or []
        if wrong_items:
            qid = wrong_items[0]["question"]["id"]
            status, wrong_conv = call("POST", "/api/ai/conversations", {"context_type": "wrong", "context_ref": qid})
            ok(status == 201 and wrong_conv["context_type"] == "wrong", "可创建错题上下文会话")
            created.append(wrong_conv["id"])
            ok(wrong_conv["context_label"].startswith("错题：") and "【错因】" in wrong_conv["context_snapshot"], "错题上下文包含错因与解析快照")
            status, wrong_after = call("POST", f"/api/ai/conversations/{wrong_conv['id']}/messages", {"content": "请分析我可能错在哪里"})
            ok(status == 200 and len(wrong_after["messages"]) == 2, "错题会话可正常问答并落库")
            upstream_wrong = requests_log[-1]["payload"]["messages"]
            ok(any("参考上下文" in m["content"] and "【错因】" in m["content"] for m in upstream_wrong if m["role"] == "system"), "错题请求携带错题上下文")
        else:
            raise AssertionError("错题本为空，无法验证错题上下文")

        status, q_conv = call("POST", "/api/ai/conversations", {"context_type": "question", "context_ref": qid})
        ok(status == 201 and q_conv["context_type"] == "question" and "【参考答案】" in q_conv["context_snapshot"], "题目上下文包含参考答案与解析")
        created.append(q_conv["id"])

        status, bad_ctx = call("POST", "/api/ai/conversations", {"context_type": "knowledge", "context_ref": 99999999})
        ok(status == 404 and "不存在" in bad_ctx.get("error", ""), "无效知识点编号返回 404")

        status, err = call("POST", f"/api/ai/conversations/{conv['id']}/messages", {"content": "触发错误"})
        ok(status == 502 and "HTTP 500" in err.get("error", "") and "mock upstream failure" in err.get("error", ""), "上游错误转为清晰的 502 反馈")
        ok(SECRET not in json.dumps(err, ensure_ascii=False), "错误响应不泄露密钥")
        status, after_err = call("GET", f"/api/ai/conversations/{conv['id']}")
        ok(len(after_err["messages"]) == 3 and after_err["messages"][-1]["role"] == "user", "AI 调用失败时保留用户提问且不写入空回答")

        status, bad_test = call("POST", "/api/ai/test", {"ai_base_url": mock_base + "/bad/v1"})
        ok(status == 502 and "Invalid API key" in bad_test.get("error", ""), "连接测试错误信息透传上游可读错误")

        for cid in created:
            status, deleted = call("DELETE", f"/api/ai/conversations/{cid}")
            ok(status == 200 and deleted.get("ok"), f"删除测试会话 {cid}")
        status, after_delete = call("GET", f"/api/ai/conversations/{conv['id']}")
        ok(status == 404, "删除后会话不可再读取")
        status, list_after = call("GET", "/api/ai/conversations")
        ok(not any(it["id"] in created for it in list_after.get("items", [])), "历史列表不再包含测试会话")
        print("AI_BACKEND_TESTS_PASS")
    finally:
        restore = {
            "ai_base_url": original.get("ai_base_url", "https://api.deepseek.com/v1"),
            "ai_model": original.get("ai_model", "deepseek-chat"),
            "ai_temperature": float(original.get("ai_temperature", 0.3)),
            "ai_max_tokens": int(original.get("ai_max_tokens", 2000)),
            "ai_retrieval_mode": original.get("ai_retrieval_mode", "auto"),
            "ai_api_key_clear": True,
        }
        call("PUT", "/api/settings", restore)
        for cid in created:
            call("DELETE", f"/api/ai/conversations/{cid}")
        if created_wrong_qid is not None:
            call("DELETE", f"/api/wrong-book/{created_wrong_qid}")
        mock.shutdown()
        print("  CLEANUP 已恢复测试前的 AI 配置并清理测试会话")


if __name__ == "__main__":
    main()
