"""AI 答疑流式接口测试：覆盖 SSE、非流式 JSON 兼容、工具调用、工具回退与错误事件。"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8")

from e2e_config import BASE  # noqa: E402

requests_log: list[dict] = []


class MockStreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(raw)
        requests_log.append(payload)
        messages = payload.get("messages") or []
        user_text = ""
        for message in reversed(messages):
            if isinstance(message, dict) and message.get("role") == "user":
                user_text = str(message.get("content") or "")
                break
        tools = payload.get("tools")

        if "触发SSE错误" in user_text:
            self._send_json(500, {"error": {"message": "mock stream failure"}})
            return
        if "非流式JSON测试" in user_text:
            self._send_json(200, {
                "choices": [{"index": 0, "message": {
                    "role": "assistant", "content": "这是非流式JSON兼容回答。",
                }, "finish_reason": "stop"}],
            })
            return
        if "思考测试" in user_text:
            self._send_sse([
                {"choices": [{"index": 0, "delta": {"reasoning_content": "先分析一下"}}]},
                {"choices": [{"index": 0, "delta": {"reasoning_content": "，再核对公式"}}]},
                {"choices": [{"index": 0, "delta": {"content": "思考后的正式回答。"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ])
            return
        if "工具回退测试" in user_text and tools:
            self._send_json(400, {"error": {"message": "tools are not supported by mock"}})
            return
        if "工具调用测试" in user_text and tools:
            if any(isinstance(m, dict) and m.get("role") == "tool" for m in messages):
                self._send_content("工具回答：哈希表通过哈希函数映射到数组下标。")
            else:
                self._send_sse([
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "id": "call_mock_1", "type": "function",
                         "function": {"name": "search_knowledge", "arguments": ""}},
                    ]}}]},
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "function": {"arguments": "{\"query\": \"哈希表\"}"}},
                    ]}}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                ])
            return
        if "工具回退测试" in user_text:
            self._send_content("回退到自动检索回答。")
            return
        self._send_content("流式回答：哈希表使用哈希函数映射数组下标。")

    def _send_json(self, status: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_sse(self, chunks: list[dict]):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        for chunk in chunks:
            data = "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
            self.wfile.write(data.encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _send_content(self, text: str):
        normalized = text.replace("：", "：").split("：")
        chunks = [f"{normalized[0]}：", "：".join(normalized[1:])] if len(normalized) > 1 else [text]
        self._send_sse([
            {"choices": [{"index": 0, "delta": {"content": part}}]} for part in chunks if part
        ] + [{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}])


def call(method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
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


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        event = "message"
        data_lines = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events


def stream_call(path: str, payload: dict) -> tuple[int, list[tuple[str, dict]], str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            content_type = resp.headers.get("Content-Type", "")
            text = resp.read().decode("utf-8")
            return resp.status, parse_sse(text), content_type
    except urllib.error.HTTPError as exc:
        return exc.code, [], exc.headers.get("Content-Type", "")


def ok(cond: bool, message: str):
    if not cond:
        raise AssertionError(message)
    print(f"  PASS  {message}")


def main():
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockStreamHandler)
    mock_port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}/v1"
    created: list[int] = []
    status, routes = call("GET", "/api/ai/routes")
    ok(status == 200, "读取路由列表成功")
    original = next((r for r in routes["items"] if r["is_active"]), None)
    ok(original is not None, "存在当前生效路由")
    rid = original["id"]
    restore_route = {
        "base_url": original["base_url"],
        "model": original["model"],
        "temperature": original["temperature"],
        "max_tokens": original["max_tokens"],
        "retrieval_mode": original["retrieval_mode"],
    }

    def set_route(mode: str):
        status, data = call("PUT", f"/api/ai/routes/{rid}", {
            "base_url": mock_base, "model": "mock-stream",
            "temperature": 0.2, "max_tokens": 512, "retrieval_mode": mode,
        })
        ok(status == 200, f"切换测试路由模式为 {mode}")
        return data

    def new_conv() -> int:
        status, data = call("POST", "/api/ai/conversations", {"context_type": "none"})
        ok(status == 201, "创建测试会话成功")
        created.append(data["id"])
        return data["id"]

    try:
        status, backup = call("POST", "/api/backup")
        ok(status == 200 and backup.get("ok"), "测试前备份数据库成功")
        set_route("auto")

        cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{cid}/messages/stream", {
            "content": "请结合教材解释哈希表的考点",
        })
        ok(status == 200 and ctype.startswith("text/event-stream"), "SSE 接口返回 text/event-stream")
        names = [name for name, _ in events]
        ok(names.count("delta") >= 2, "SSE 将回答拆分为多个 delta 事件")
        ok(names[-1] == "done", "SSE 以 done 事件收尾")
        done = events[-1][1]
        message = done["message"]
        ok(message["role"] == "assistant" and "流式回答" in message["content"], "done 返回完整助手消息")
        ok(len(message["sources"]) > 0, "自动检索在流式模式下仍附带来源")
        ok(len(message["sources"]) <= 3, "自动检索最多附带 3 条来源")
        source_titles = [str(s.get("title", "")).replace("错题：", "").replace("错题:", "").strip().casefold()
                         for s in message["sources"]]
        ok(len(source_titles) == len(set(source_titles)), "自动检索来源按标题去重")
        ok(requests_log[-1].get("stream") is True, "上游请求启用 stream=true")
        upstream = requests_log[-1]["messages"]
        ok(any("以下是系统从本地学习数据库" in str(m.get("content", "")) for m in upstream),
           "自动检索证据作为系统上下文发给模型")
        ok(any("若某条与问题关系较弱或没有覆盖问题，可以忽略" in str(m.get("content", "")) for m in upstream),
           "检索证据允许模型忽略弱相关资料")
        status, conv = call("GET", f"/api/ai/conversations/{cid}")
        ok(status == 200 and len(conv.get("messages", [])) == 2, "流式回答完成后写入用户与助手两条消息")
        ok(conv["messages"][-1]["content"] == message["content"], "落库内容与 done 消息一致")

        simple_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{simple_cid}/messages/stream", {
            "content": "请解释哈希表的概念和特点",
        })
        ok(status == 200, "简单概念问题流式请求成功")
        done = next(data for name, data in events if name == "done")
        ok(done["message"].get("sources") == [], "简单概念问题不返回本地检索来源")
        ok(not any(name == "stage" and data.get("stage") == "retrieving" for name, data in events),
           "简单概念问题不发送检索阶段")
        simple_upstream = requests_log[-1]["messages"]
        ok(not any("以下是系统从本地学习数据库" in str(m.get("content", "")) for m in simple_upstream),
           "简单概念问题不注入检索证据")

        second_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{second_cid}/messages/stream", {
            "content": "非流式JSON测试",
        })
        ok(status == 200, "兼容服务返回整段 JSON 时接口仍返回 200")
        deltas = [data["content"] for name, data in events if name == "delta"]
        ok("".join(deltas) == "这是非流式JSON兼容回答。", "非流式 JSON 响应被转换为 delta 事件")
        ok(events[-1][0] == "done", "非流式 JSON 响应以 done 收尾")

        set_route("tools")
        third_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{third_cid}/messages/stream", {
            "content": "工具调用测试",
        })
        ok(status == 200, "工具模式流式接口返回 200")
        done = next(data for name, data in events if name == "done")
        ok(done["message"]["content"].startswith("工具回答："), "工具调用后的最终回答正确返回")
        ok(len(done["message"]["sources"]) > 0, "工具调用检索到的来源被保留")
        ok(any(name == "stage" and "查" in data.get("text", "") for name, data in events),
           "工具调用期间发送查阅资料状态")
        tool_messages = [m for m in requests_log if any(isinstance(x, dict) and x.get("role") == "tool" for x in m.get("messages", []))]
        ok(bool(tool_messages), "第二轮上游请求包含工具结果消息")
        ok(any(m.get("role") == "tool" and "哈希" in str(m.get("content", "")) for m in tool_messages[0]["messages"]),
           "工具结果包含本地知识库内容")

        fourth_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{fourth_cid}/messages/stream", {
            "content": "工具回退测试：请结合教材解释哈希表",
        })
        ok(status == 200, "工具不受支持时流式接口仍返回 200")
        ok(any(name == "reset" and data.get("reason") == "fallback" for name, data in events),
           "工具模型报错后重置输出并回退")
        done = next(data for name, data in events if name == "done")
        ok(done["message"]["content"] == "回退到自动检索回答。", "回退后的自动检索回答正确")
        ok(len(done["message"]["sources"]) > 0, "回退后的自动检索附带来源")

        set_route("auto")
        fifth_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{fifth_cid}/messages/stream", {
            "content": "思考测试：哈希表",
        })
        ok(status == 200 and any(name == "stage" and data.get("stage") == "thinking" for name, data in events),
           "上游只发送思考内容时先发送 thinking 阶段事件")
        reasoning_text = "".join(data.get("content", "") for name, data in events if name == "reasoning")
        ok(reasoning_text == "先分析一下，再核对公式", "思考内容通过 reasoning 事件实时完整透传")
        done = next(data for name, data in events if name == "done")
        ok(done["message"]["content"] == "思考后的正式回答。", "思考后的正式回答落库")
        ok(done["message"].get("reasoning") == reasoning_text, "done 消息包含完整思考过程")
        status, conv = call("GET", f"/api/ai/conversations/{fifth_cid}")
        ok(status == 200 and conv["messages"][-1].get("reasoning") == reasoning_text,
           "思考过程随助手消息持久化，历史可展开查看")

        sixth_cid = new_conv()
        status, events, ctype = stream_call(f"/api/ai/conversations/{sixth_cid}/messages/stream", {
            "content": "触发SSE错误",
        })
        ok(status == 200, "上游失败时流式接口已返回 200 SSE")
        ok(any(name == "error" and "HTTP 500" in data.get("message", "") for name, data in events),
           "上游错误转换为 error 事件")
        status, conv = call("GET", f"/api/ai/conversations/{sixth_cid}")
        ok(len(conv.get("messages", [])) == 1 and conv["messages"][0]["role"] == "user",
           "流式失败时保留用户消息且不写入空回答")
        print("AI_STREAM_TESTS_PASS")
    finally:
        for cid in created:
            call("DELETE", f"/api/ai/conversations/{cid}")
        status, _ = call("PUT", f"/api/ai/routes/{rid}", restore_route)
        mock.shutdown()
        if status != 200:
            print(f"  WARN 恢复路由失败（HTTP {status}）", file=sys.stderr)
        print("  CLEANUP 已恢复原路由配置并清理测试会话")


if __name__ == "__main__":
    main()
