"""AI 思考模式后端集成测试：auto/on/off、按需检索、提示词与流式思考持久化。"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = r"E:\deepseek-workspace\searcher\软考学习系统"
BASE = "http://127.0.0.1:8765"
requests_log: list[dict] = []

sys.stdout.reconfigure(encoding="utf-8")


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


class MockThinkingAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        payload = json.loads(raw)
        requests_log.append(payload)
        kwargs = payload.get("chat_template_kwargs") or {}
        thinking_disabled = kwargs.get("enable_thinking") is False
        model = payload.get("model", "mock-thinking")
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            def send(obj):
                self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()

            if not thinking_disabled:
                send({"choices": [{"index": 0, "delta": {"reasoning_content": "先分析条件，"}}]})
                send({"choices": [{"index": 0, "delta": {"reasoning_content": "再核对结果。"}}]})
            send({"choices": [{"index": 0, "delta": {"content": "流式回答内容。"}}]})
            send({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        message = {"role": "assistant", "content": f"模拟回答({model})"}
        if not thinking_disabled:
            message["reasoning_content"] = "模拟思考过程"
        self._send(200, {
            "id": "mock-thinking",
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        })

    def _send(self, status: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def stream_call(path: str, payload, timeout: int = 60):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    events = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        name = ""
        data_lines = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if not data_lines:
            continue
        try:
            obj = json.loads("\n".join(data_lines))
        except ValueError:
            continue
        events.append((name or obj.get("type", ""), obj))
    return events


def main():
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockThinkingAI)
    mock_port = mock.server_address[1]
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}/v1"
    created: list[int] = []
    status, routes = call("GET", "/api/ai/routes")
    ok(status == 200 and routes.get("items"), "读取 AI 路由成功")
    original = next((r for r in routes["items"] if r.get("is_active")), None)
    ok(original is not None, "存在当前生效路由")
    rid = original["id"]
    restore_route = {
        "base_url": original["base_url"],
        "model": original["model"],
        "temperature": original["temperature"],
        "max_tokens": original["max_tokens"],
        "retrieval_mode": original["retrieval_mode"],
        "thinking_mode": original.get("thinking_mode", "auto"),
    }
    ok("thinking_mode" in original, "公开路由返回 thinking_mode")
    ok(original.get("thinking_mode") in {"auto", "on", "off"}, "原始路由思考模式合法")

    def set_route(thinking_mode: str):
        status, data = call("PUT", f"/api/ai/routes/{rid}", {
            "base_url": mock_base, "model": "mock-thinking",
            "temperature": 0.2, "max_tokens": 512,
            "retrieval_mode": "auto", "thinking_mode": thinking_mode,
        })
        ok(status == 200 and (data.get("route") or {}).get("thinking_mode") == thinking_mode,
           f"路由 thinking_mode={thinking_mode} 保存并回显")
        return data

    def new_conv(context_type: str = "none", context_ref=None) -> int:
        body = {"context_type": context_type}
        if context_ref is not None:
            body["context_ref"] = context_ref
        status, data = call("POST", "/api/ai/conversations", body)
        ok(status == 201, f"创建 {context_type} 测试会话")
        created.append(data["id"])
        return data["id"]

    def send(cid: int, content: str):
        mark = len(requests_log)
        status, conv = call("POST", f"/api/ai/conversations/{cid}/messages", {"content": content})
        ok(status == 200, f"非流式问答成功：{content}")
        return mark, conv

    try:
        status, backup = call("POST", "/api/backup")
        ok(status == 200 and backup.get("ok"), "测试前备份数据库")

        # 参数校验：非法思考模式不能落库。
        status, bad = call("PUT", "/api/settings", {"ai_thinking_mode": "sometimes"})
        ok(status == 400, "设置非法 thinking_mode 返回 400")
        status, bad_route = call("PUT", f"/api/ai/routes/{rid}", {"thinking_mode": "sometimes"})
        ok(status == 400, "路由非法 thinking_mode 返回 400")

        # auto：简单问题不检索、不思考；明确计算题开启思考。
        set_route("auto")
        cid = new_conv()
        mark, conv = send(cid, "请用通俗的话解释哈希表")
        payload = requests_log[mark]
        ok(conv["messages"][-1].get("sources") == [], "auto 简单问题不返回检索来源")
        ok(not any("以下是系统从本地学习数据库" in str(m.get("content", "")) for m in payload["messages"]),
           "auto 简单问题不注入检索证据")
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is False,
           "auto 简单问题显式关闭模型思考")

        cid2 = new_conv()
        mark, conv = send(cid2, "请计算 CRC 循环冗余校验的校验码")
        payload = requests_log[mark]
        ok(conv["messages"][-1].get("sources") == [], "常规计算题未涉及教材/题目时不自动检索")
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is not False,
           "auto 计算题保留模型思考以保障推导严谨")
        cid2a = new_conv()
        mark, conv = send(cid2a, "已知 p→q 为真，判断 ¬p∨q 的真假并说明理由")
        payload = requests_log[mark]
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is not False,
           "auto 逻辑推理题保留模型思考")
        cid2b = new_conv()
        mark, conv = send(cid2b, "请用动态规划求解最长公共子序列问题")
        payload = requests_log[mark]
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is not False,
           "auto 复杂算法题保留模型思考")
        system_prompt = next((str(m.get("content", "")) for m in payload["messages"] if m.get("role") == "system"), "")
        ok("直接进入答案" in system_prompt and "你好" in system_prompt, "系统提示要求直接进入答案、不寒暄")
        ok("阅卷与辅导专家" in system_prompt and "考试标准" in system_prompt,
           "系统提示要求按考试标准与阅卷口径作答")
        ok("解题步骤" in system_prompt and "校验" in system_prompt and "易错点" in system_prompt,
           "系统提示要求计算/逻辑题给出详细步骤、校验与易错点")
        ok("标准结论" in system_prompt and "适度展开" in system_prompt,
           "系统提示要求概念题标准结论加适度展开")

        # 涉及教材/考点时检索；最多 3 条且标题去重。
        cid3 = new_conv()
        mark, conv = send(cid3, "请结合教材解释哈希表的考点")
        payload = requests_log[mark]
        sources = conv["messages"][-1].get("sources") or []
        ok(0 < len(sources) <= 3, "涉及教材/考点时自动检索且最多 3 条来源")
        titles = [str(s.get("title", "")).replace("错题：", "").replace("错题:", "").strip().casefold() for s in sources]
        ok(len(titles) == len(set(titles)), "自动检索来源按标题去重")
        ok(any("以下是系统从本地学习数据库" in str(m.get("content", "")) for m in payload["messages"]),
           "涉及教材/考点时注入检索证据")

        # 带知识点上下文的追问“继续”也按需检索。
        cid4 = new_conv("knowledge", 1)
        mark, conv = send(cid4, "继续")
        payload = requests_log[mark]
        ok(bool(conv["messages"][-1].get("sources")), "知识点上下文中的“继续”触发按需检索")
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is False,
           "知识点上下文的简单追问不开启深度思考")

        # on：简单问题仍保留思考。
        set_route("on")
        cid5 = new_conv()
        mark, conv = send(cid5, "请用通俗的话解释哈希表")
        payload = requests_log[mark]
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is not False,
           "thinking_mode=on 时简单问题仍启用思考")

        # off：复杂问题也关闭思考。
        set_route("off")
        cid6 = new_conv()
        mark, conv = send(cid6, "请用动态规划求解最长公共子序列问题")
        payload = requests_log[mark]
        ok((payload.get("chat_template_kwargs") or {}).get("enable_thinking") is False,
           "thinking_mode=off 时复杂问题也显式关闭思考")

        # 流式：auto 简单问题无 reasoning 事件、首阶段为 generating；复杂问题透传并持久化思考。
        set_route("auto")
        cid7 = new_conv()
        mark = len(requests_log)
        events = stream_call(f"/api/ai/conversations/{cid7}/messages/stream", {"content": "请用通俗的话解释哈希表"})
        names = [name for name, _ in events]
        ok("generating" in [obj.get("stage") for name, obj in events if name == "stage"],
           "auto 简单问题流式首阶段为生成回答")
        ok("reasoning" not in names, "auto 简单问题流式不发送 reasoning 事件")
        ok((requests_log[mark].get("chat_template_kwargs") or {}).get("enable_thinking") is False,
           "auto 简单问题流式请求显式关闭思考")

        cid8 = new_conv()
        mark = len(requests_log)
        events = stream_call(f"/api/ai/conversations/{cid8}/messages/stream", {"content": "请用动态规划求解最长公共子序列问题"})
        names = [name for name, _ in events]
        ok("thinking" in [obj.get("stage") for name, obj in events if name == "stage"],
           "auto 复杂问题流式先发 thinking 阶段")
        reasoning = "".join(obj.get("content", "") for name, obj in events if name == "reasoning")
        ok(reasoning == "先分析条件，再核对结果。", "复杂问题流式思考内容完整透传")
        ok((requests_log[mark].get("chat_template_kwargs") or {}).get("enable_thinking") is not False,
           "auto 复杂问题流式保留思考")
        done = next(obj for name, obj in events if name == "done")
        ok(done["message"].get("reasoning") == reasoning, "done 事件包含完整思考过程")
        status, conv8 = call("GET", f"/api/ai/conversations/{cid8}")
        ok(status == 200 and conv8["messages"][-1].get("reasoning") == reasoning,
           "思考过程随助手消息持久化")
        ok(conv8["messages"][-1].get("content") == "流式回答内容。", "思考不影响正式回答落库")

        print("AI_THINKING_TESTS_PASS")
    finally:
        for cid in created:
            try:
                call("DELETE", f"/api/ai/conversations/{cid}")
            except Exception:
                pass
        try:
            status, _ = call("PUT", f"/api/ai/routes/{rid}", restore_route)
            if status != 200:
                print(f"  WARN 恢复路由失败（HTTP {status}）", file=sys.stderr)
        except Exception as exc:
            print(f"  WARN 恢复路由失败：{exc}", file=sys.stderr)
        try:
            call("PUT", "/api/settings", {"ai_thinking_mode": original.get("thinking_mode", "auto")})
        except Exception:
            pass
        mock.shutdown()
        print("  CLEANUP 已恢复原路由思考模式与检索模式并清理测试会话")


if __name__ == "__main__":
    main()
