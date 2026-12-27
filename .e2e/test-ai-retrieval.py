"""AI 按需检索集成测试：只读检索、自动注入、工具调用、降级、模型切换与来源接口。"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from e2e_config import BASE, DB_PATH, ROOT

sys.path.insert(0, str(ROOT))

from backend import retrieval  # noqa: E402
from backend.db import connect  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

requests_log: list[dict] = []


class MockRetrievalAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    kp_id = 1

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def _final(self, payload: dict, content: str):
        self._send(200, {
            "id": "mock-retrieval",
            "model": payload.get("model", "mock"),
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }],
        })

    def _tool_call(self, payload: dict, call_id: str, name: str, arguments: str):
        self._send(200, {
            "id": "mock-tool-call",
            "model": payload.get("model", "mock"),
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arguments},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        })

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(raw)
        requests_log.append({"path": self.path, "payload": payload})
        messages = payload.get("messages") or []
        system_indices = [
            i for i, m in enumerate(messages)
            if isinstance(m, dict) and m.get("role") == "system"
        ]
        if len(system_indices) > 1 or (system_indices and system_indices[0] != 0):
            self._send(500, {"error": {"message": "Jinja Exception: System message must be at the beginning."}})
            return
        tools = payload.get("tools") or []
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = str(m.get("content") or "")
                break

        if "触发工具调用" in user_text:
            if len(tool_messages) == 0:
                if not tools:
                    self._final(payload, "工具模式意外降级")
                    return
                self._tool_call(
                    payload, "call_search", "search_knowledge",
                    json.dumps({"query": "哈希表", "limit": 2}, ensure_ascii=False),
                )
                return
            if len(tool_messages) == 1:
                self._tool_call(
                    payload, "call_get", "get_knowledge",
                    json.dumps({"id": self.kp_id}, ensure_ascii=False),
                )
                return
            self._final(payload, "工具检索回答：已调用 search_knowledge 与 get_knowledge。")
            return

        if "触发工具不支持" in user_text:
            if tools:
                self._send(400, {"error": {"message": "tools are not supported by this model"}})
                return
            self._final(payload, "已自动检索降级回答。")
            return

        if "触发坏工具参数" in user_text:
            if not tools:
                self._final(payload, "参数测试意外退出工具模式")
                return
            if len(tool_messages) == 0:
                self._tool_call(payload, "call_bad", "search_knowledge", "{not-valid-json")
                return
            self._final(payload, "参数错误后继续回答。")
            return

        self._final(payload, f"模拟回答({payload.get('model', 'mock')})")

    def _send(self, status: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def call(method: str, path: str, payload=None, timeout: int = 30):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
    created_wrong_qid = None
    # fixture-only 基线没有历史错题：先通过 API 自建一条，保证错题检索/来源接口有可验证数据。
    status_w, initial_wrong = call("GET", "/api/wrong-book?tab=all")
    if status_w == 200 and not initial_wrong.get("items"):
        status_q, question_page = call("GET", "/api/questions?page_size=1")
        ok(status_q == 200 and bool(question_page.get("items")), "可读取题目以自建错题")
        created_wrong_qid = question_page["items"][0]["id"]
        status_add, _ = call("POST", "/api/wrong-book", {
            "question_id": created_wrong_qid, "reason": "E2E 自建错题（检索测试）",
        })
        ok(status_add in (200, 201), "可通过 API 自建错题以验证错题检索")

    # ---------- 1. 纯检索层：不经过模型，且连接强制只读 ----------
    conn = connect()
    conn.execute("PRAGMA query_only=ON")
    results = retrieval.search(conn, "哈希表", scope="all", limit=5)
    ok(bool(results), "关键词「哈希表」可跨库检索到结果")
    titles = [str(r.get("title", "")).replace("错题：", "").replace("错题:", "").strip().casefold()
              for r in results]
    ok(len(titles) == len(set(titles)), "跨库检索结果按标题去重")
    ok(all(r["source_type"] in retrieval.SCOPES for r in results), "检索结果类型均为允许的学习资料类型")
    ok(all(
        r["source_type"] in retrieval.SCOPES and r["source_id"] > 0 and r["title"]
        for r in results
    ), "检索结果包含类型、编号和标题")
    ok(all(retrieval.get(conn, r["source_type"], r["source_id"]) is not None for r in results),
       "检索结果均可通过只读 get 读取详情")
    knowledge_results = retrieval.search(conn, "哈希表", scope="knowledge", limit=3)
    ok(all(r["source_type"] == "knowledge" for r in knowledge_results), "scope=knowledge 只返回知识点")
    wrong_results = retrieval.search(conn, "", scope="wrong", limit=3)
    ok(bool(wrong_results) and all(r["source_type"] == "wrong" for r in wrong_results),
       "错题 scope 在空查询时返回待复习错题")
    ok(retrieval.search(conn, "zzqxvbnm998877", scope="all", limit=3) == [],
       "无关关键词返回空结果而不是编造来源")
    definitions = retrieval.tool_definitions()
    ok(len(definitions) == 8 and all(d.get("type") == "function" for d in definitions),
       "向模型暴露 8 个只读检索工具定义")
    payload, tool_sources = retrieval.execute_tool(
        conn, "search_knowledge", {"query": "哈希表", "limit": 2}
    )
    ok(payload.get("count", 0) <= 2 and len(tool_sources) <= 2, "search_knowledge 工具遵守 limit")
    wrong_tool_payload, wrong_tool_sources = retrieval.execute_tool(
        conn, "search_wrong", {"limit": 2}
    )
    ok(wrong_tool_payload.get("count", 0) <= 2 and len(wrong_tool_sources) <= 2,
       "search_wrong 工具支持空查询与 limit")
    conn.close()

    # 读取现有记录编号，供来源接口与工具调用测试使用。
    status, kp_page = call("GET", "/api/knowledge?page_size=1")
    status_q, q_page = call("GET", "/api/questions?page_size=1")
    status_d, doc_page = call("GET", "/api/documents?page_size=1")
    status_w, wrong_page = call("GET", "/api/wrong-book?tab=all")
    ok(status == status_q == status_d == status_w == 200, "四类资料列表接口均可读取")
    kp_id = kp_page["items"][0]["id"]
    q_id = q_page["items"][0]["id"]
    doc_id = doc_page["items"][0]["id"]
    wrong_id = wrong_page["items"][0]["question"]["id"]
    MockRetrievalAI.kp_id = kp_id

    for source_type, source_id, expected_key in (
        ("knowledge", kp_id, "content"),
        ("question", q_id, "stem"),
        ("document", doc_id, "content_md"),
        ("wrong", wrong_id, "question"),
    ):
        status, detail = call("GET", f"/api/ai/sources/{source_type}/{source_id}")
        ok(status == 200 and detail.get("type") == source_type
           and isinstance(detail.get("source"), dict) and expected_key in detail["source"],
           f"来源接口可读取 {source_type} #{source_id} 的完整详情")
    status, missing = call("GET", "/api/ai/sources/question/99999999")
    ok(status == 404 and "不存在" in missing.get("error", ""), "不存在的来源返回 404")
    status, bad_type = call("GET", "/api/ai/sources/unknown/1")
    ok(status == 404, "未知来源类型返回 404")

    # ---------- 2. 通过真实后端 + 模拟 OpenAI 兼容服务验证各模式 ----------
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockRetrievalAI)
    mock_port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}"

    status, health = call("GET", "/api/health")
    ok(status == 200 and health.get("status") == "ok", "服务健康检查正常")
    status, original = call("GET", "/api/settings")
    ok(status == 200 and original.get("ai_retrieval_mode") in {"auto", "tools", "off"},
       "读取并记录原始 AI 设置（含检索模式）")
    call("POST", "/api/backup")
    created: list[int] = []

    def set_ai(model: str = "mock-auto", mode: str = "auto"):
        status, saved = call("PUT", "/api/settings", {
            "ai_base_url": mock_base + "/v1",
            "ai_model": model,
            "ai_temperature": 0.2,
            "ai_max_tokens": 500,
            "ai_retrieval_mode": mode,
        })
        ok(status == 200 and saved.get("ai_model") == model
           and saved.get("ai_retrieval_mode") == mode, f"切换到测试模型 {model}（检索模式 {mode}）")

    def new_conv() -> int:
        status, conv = call("POST", "/api/ai/conversations", {"context_type": "none"})
        ok(status == 201, "创建通用测试会话")
        created.append(conv["id"])
        return conv["id"]

    def send(conv_id: int, content: str):
        return call("POST", f"/api/ai/conversations/{conv_id}/messages", {"content": content})

    try:
        # auto：无需上下文，后端自动检索并向模型注入证据。
        set_ai("mock-auto", "auto")
        conv_id = new_conv()
        mark = len(requests_log)
        status, after = send(conv_id, "请结合教材解释哈希表的概念和特点")
        ok(status == 200, "auto 模式消息请求成功")
        assistant = after["messages"][-1]
        ok(assistant["role"] == "assistant" and "模拟回答" in assistant["content"], "模型回答落库")
        sources = assistant.get("sources") or []
        ok(bool(sources), "auto 模式返回数据库检索来源")
        ok(len(sources) <= 3, "auto 模式最多返回 3 条来源")
        source_titles = [str(s.get("title", "")).replace("错题：", "").replace("错题:", "").strip().casefold()
                         for s in sources]
        ok(len(source_titles) == len(set(source_titles)), "auto 模式来源按标题去重")
        ok(all({"index", "type", "id", "title", "chapter", "snippet"} <= set(s) for s in sources),
           "来源字段包含编号、类型、标题、章节和片段")
        auto_payload = requests_log[mark]["payload"]
        ok("tools" not in auto_payload, "auto 模式不向模型发送 tools 参数")
        system_texts = [str(m.get("content") or "") for m in auto_payload["messages"] if m.get("role") == "system"]
        ok(len(system_texts) == 1 and auto_payload["messages"][0].get("role") == "system",
           "auto 模式只发送一条位于开头的 system 消息")
        ok(any("以下是系统从本地学习数据库按当前问题检索到的参考条目" in text and "哈希表" in text
               for text in system_texts),
           "auto 模式将检索证据注入系统消息")
        status, detail = call("GET", f"/api/ai/conversations/{conv_id}")
        ok(status == 200 and detail["messages"][-1].get("sources") == sources, "来源随助手消息持久化")
        status, source_detail = call("GET", f"/api/ai/sources/{sources[0]['type']}/{sources[0]['id']}")
        ok(status == 200 and isinstance(source_detail.get("source"), dict), "回答来源可点击读取详情")

        # auto：简单概念问题不自动检索。
        simple_conv = new_conv()
        mark = len(requests_log)
        status, after = send(simple_conv, "请解释哈希表的概念和特点")
        ok(status == 200 and after["messages"][-1].get("sources") == [],
           "auto 模式对简单概念问题不检索、不返回来源")
        simple_payload = requests_log[mark]["payload"]
        ok(not any("以下是系统从本地学习数据库按当前问题检索到的参考条目" in str(m.get("content") or "")
                   for m in simple_payload["messages"]),
           "auto 模式对简单概念问题不注入检索证据")

        # off：不发检索证据、不返回来源。
        set_ai("mock-auto", "off")
        conv_off = new_conv()
        mark = len(requests_log)
        status, after = send(conv_off, "请解释哈希表的概念和特点")
        ok(status == 200 and after["messages"][-1].get("sources") == [], "off 模式不返回来源")
        off_payload = requests_log[mark]["payload"]
        ok(not any("以下是系统从本地学习数据库按当前问题检索到的参考条目" in str(m.get("content") or "")
                   for m in off_payload["messages"]),
           "off 模式不注入检索证据")

        # tools：模型按需多轮调用 search_knowledge → get_knowledge。
        set_ai("mock-tools", "tools")
        conv_tools = new_conv()
        mark = len(requests_log)
        status, after = send(conv_tools, "触发工具调用：请查哈希表和知识点")
        ok(status == 200, "tools 模式多轮工具调用成功")
        assistant = after["messages"][-1]
        ok("工具检索回答" in assistant["content"], "工具调用后的最终回答落库")
        tool_sources = assistant.get("sources") or []
        ok(any(s["type"] == "knowledge" and s["id"] == kp_id for s in tool_sources),
           "只读工具读取到的知识点出现在回答来源中")
        tool_requests = requests_log[mark:]
        ok(len(tool_requests) == 3, "tools 模式完成两次工具调用后再生成回答")
        ok(all(sum(1 for m in r["payload"]["messages"] if m.get("role") == "system") == 1
               and r["payload"]["messages"][0].get("role") == "system"
               for r in tool_requests), "tools 多轮请求的 system 消息始终只有一条且位于开头")
        ok(all(r["payload"].get("tools") and len(r["payload"]["tools"]) == 8 for r in tool_requests[:2])
           and not tool_requests[2]["payload"].get("tools"),
           "前两轮工具请求携带同一组 8 个工具定义，最终一轮不带工具强制生成回答")
        second_messages = tool_requests[1]["payload"]["messages"]
        ok(any(m.get("role") == "tool" and m.get("tool_call_id") == "call_search"
               and "哈希表" in str(m.get("content")) for m in second_messages),
           "第二轮上游请求包含 search_knowledge 工具结果")
        third_messages = tool_requests[2]["payload"]["messages"]
        ok(any(m.get("role") == "tool" and m.get("tool_call_id") == "call_get"
               for m in third_messages), "第三轮上游请求包含 get_knowledge 工具结果")

        # tools 下游不支持 tools 时，自动降级为 auto 检索。
        conv_fallback = new_conv()
        mark = len(requests_log)
        status, after = send(conv_fallback, "触发工具不支持：请结合教材解释哈希表")
        ok(status == 200 and "已自动检索降级回答" in after["messages"][-1]["content"],
           "tools 不支持时自动降级为 auto 检索")
        ok(bool(after["messages"][-1].get("sources")), "降级后的 auto 回答仍带来源")
        fallback_requests = requests_log[mark:]
        ok(len(fallback_requests) == 2 and bool(fallback_requests[0]["payload"].get("tools"))
           and not fallback_requests[1]["payload"].get("tools"),
           "降级时先尝试 tools，再改发不带 tools 的 auto 请求")
        ok(any("以下是系统从本地学习数据库按当前问题检索到的参考条目" in str(m.get("content") or "")
               for m in fallback_requests[1]["payload"]["messages"]),
           "降级请求已注入 auto 检索证据")

        # 工具参数非法 JSON 时向模型返回错误工具结果并继续，不崩溃。
        conv_bad_args = new_conv()
        mark = len(requests_log)
        status, after = send(conv_bad_args, "触发坏工具参数：请检索哈希表")
        ok(status == 200 and "参数错误后继续回答" in after["messages"][-1]["content"],
           "工具参数非法时返回错误并继续生成回答")
        bad_messages = requests_log[mark + 1]["payload"]["messages"]
        ok(any(m.get("role") == "tool" and "工具参数必须是合法的 JSON 对象" in str(m.get("content"))
               for m in bad_messages), "非法工具参数被作为工具错误反馈给模型")

        # 切换模型后，检索仍工作且上游使用新模型名。
        set_ai("mock-model-b", "auto")
        conv_switch = new_conv()
        mark = len(requests_log)
        status, after = send(conv_switch, "请结合教材解释哈希表的概念")
        ok(status == 200 and "模拟回答(mock-model-b)" in after["messages"][-1]["content"],
           "切换 OpenAI 兼容模型后对话仍正常")
        ok(bool(after["messages"][-1].get("sources")), "切换模型后数据库检索仍返回来源")
        ok(requests_log[mark]["payload"].get("model") == "mock-model-b",
           "上游请求使用切换后的模型名")

        # 非法检索模式被拒绝。
        status, bad_mode = call("PUT", "/api/settings", {"ai_retrieval_mode": "invalid"})
        ok(status == 400 and "检索模式" in bad_mode.get("error", ""), "非法检索模式返回 400")
        status, current = call("GET", "/api/settings")
        ok(current.get("ai_retrieval_mode") == "auto", "非法设置未改变当前检索模式")
        print("AI_RETRIEVAL_TESTS_PASS")
    finally:
        restore = {
            "ai_base_url": original.get("ai_base_url", "https://api.deepseek.com/v1"),
            "ai_model": original.get("ai_model", "deepseek-chat"),
            "ai_temperature": float(original.get("ai_temperature", 0.3)),
            "ai_max_tokens": int(original.get("ai_max_tokens", 2000)),
            "ai_retrieval_mode": original.get("ai_retrieval_mode", "auto"),
        }
        call("PUT", "/api/settings", restore)
        for cid in created:
            call("DELETE", f"/api/ai/conversations/{cid}")
        if created_wrong_qid is not None:
            call("DELETE", f"/api/wrong-book/{created_wrong_qid}")
        mock.shutdown()
        print("  CLEANUP 已恢复原始 AI 设置并清理检索测试会话")


if __name__ == "__main__":
    main()
