"""AI 多路由管理测试：旧配置迁移、CRUD、切换、密钥隔离、连接测试与设置兼容。

全部使用临时数据库与本地 mock，不触碰生产数据库。
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import ai as ai_svc  # noqa: E402
from backend import db as db_mod  # noqa: E402
from backend import services as svc  # noqa: E402
from backend.db import connect  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
passed = 0


def check(condition: bool, label: str) -> None:
    global passed
    if not condition:
        raise AssertionError(f"FAIL: {label}")
    passed += 1
    print(f"  PASS  {label}")


def expect_error(fn, status: int, label: str) -> None:
    try:
        fn()
    except svc.ApiError as exc:
        check(exc.status == status, f"{label}（{exc.status}）")
        return
    raise AssertionError(f"FAIL: {label}（未抛出 ApiError）")


class MockChat(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    calls: list[dict] = []

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        MockChat.calls.append({
            "path": self.path,
            "auth": self.headers.get("Authorization", ""),
            "payload": payload,
        })
        body = json.dumps({
            "id": "mock-route-chat",
            "model": payload.get("model", "mock"),
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "pong from mock route"},
                "finish_reason": "stop",
            }],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockChat)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock.server_address[1]}/v1"
    print(f"mock server: {mock_base}")

    try:
        with tempfile.TemporaryDirectory(prefix="study-routes-") as td:
            path = Path(td) / "routes-test.db"
            db_mod.init_db(path)
            conn = connect(path)

            print("1) 旧版单配置迁移")
            conn.execute("DROP TABLE ai_routes")
            for key, value in {
                "ai_base_url": "http://127.0.0.1:9988/v1",
                "ai_model": "legacy-moe",
                "ai_api_key": "sk-legacy-secret",
                "ai_temperature": "0.6",
                "ai_max_tokens": "1024",
                "ai_retrieval_mode": "tools",
            }.items():
                conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
            conn.commit()
            settings = svc.get_settings(conn)
            check(settings["ai_model"] == "legacy-moe", "迁移保留模型")
            check(settings["ai_base_url"] == "http://127.0.0.1:9988/v1", "迁移保留地址")
            check(settings["ai_retrieval_mode"] == "tools", "迁移保留检索方式")
            check(settings["ai_temperature"] == "0.6" and settings["ai_max_tokens"] == "1024", "迁移保留温度与 token 上限")
            check(settings["ai_routes_count"] == 1 and settings["ai_active_route_name"] == "本机 · legacy-moe", "自动生成默认路由并成为当前路由")
            check(settings["ai_api_key_set"] is True and settings["ai_api_key_source"] == "db", "旧密钥迁移后状态正确")
            check("ai_api_key" not in settings, "settings 不回显密钥")
            check("sk-legacy-secret" not in json.dumps(settings, ensure_ascii=False), "settings 序列化不含密钥")
            stored = conn.execute("SELECT COUNT(*) c FROM settings WHERE key='ai_api_key'").fetchone()["c"]
            check(stored == 0, "旧 settings.ai_api_key 已清理")
            raw = svc.get_ai_route_config(conn)
            check(raw["api_key"] == "sk-legacy-secret", "内部路由配置保留明文密钥供调用")
            routes = svc.list_ai_routes(conn)
            check(routes["total"] == 1 and routes["items"][0]["api_key_set"] is True, "列表显示密钥已保存")
            check("api_key" not in routes["items"][0], "公开路由不含 api_key 字段")
            check("sk-legacy-secret" not in json.dumps(routes, ensure_ascii=False), "公开路由序列化不含密钥")

            print("2) 创建 / 校验 / 切换 / 更新")
            created = svc.create_ai_route(conn, {
                "name": "远程测试", "base_url": "https://api.example.com/v1", "model": "remote-model",
                "api_key": "sk-remote-secret", "temperature": 0.4, "max_tokens": 512, "retrieval_mode": "auto",
                "activate": True,
            })
            remote_id = int(created["route"]["id"])
            check(created["active_id"] == remote_id and created["route"]["is_active"] is True, "创建并激活远程路由")
            check(created["route"]["configured"] is True and created["route"]["api_key_set"] is True, "远程带密钥可用")
            check("sk-remote-secret" not in json.dumps(created, ensure_ascii=False), "创建响应不含密钥")
            check(created["items"][0]["is_active"] is False and created["items"][1]["is_active"] is True, "同一时间只有一个生效路由")
            expect_error(lambda: svc.create_ai_route(conn, {
                "name": "远程测试", "base_url": "https://api.example.com/v1", "model": "x",
            }), 400, "重名路由被拒绝")
            expect_error(lambda: svc.create_ai_route(conn, {
                "name": "坏地址", "base_url": "ftp://example.com/v1", "model": "x",
            }), 400, "非法 Base URL 被拒绝")
            expect_error(lambda: svc.create_ai_route(conn, {
                "name": "坏检索", "base_url": "https://api.example.com/v1", "model": "x", "retrieval_mode": "magic",
            }), 400, "非法检索模式被拒绝")
            expect_error(lambda: svc.create_ai_route(conn, {
                "name": "坏 token", "base_url": "https://api.example.com/v1", "model": "x", "max_tokens": 1,
            }), 400, "越界 max_tokens 被拒绝")

            local = svc.create_ai_route(conn, {
                "base_url": mock_base, "model": "mock-local-model",
            })
            local_id = int(local["route"]["id"])
            check(local["route"]["name"] == "本机 · mock-local-model", "未填名称时自动生成路由名")
            check(local["route"]["configured"] is True and local["route"]["api_key_set"] is False, "本机路由无密钥也视为已配置")
            check(local["active_id"] == remote_id, "新建未勾选激活时不切换当前路由")
            activated = svc.activate_ai_route(conn, local_id)
            check(activated["active_id"] == local_id, "激活路由成功")
            check(svc.get_settings(conn)["ai_model"] == "mock-local-model", "settings 兼容字段跟随当前路由")
            check(svc.get_settings(conn)["ai_base_url"] == mock_base, "settings 兼容地址跟随当前路由")
            check(len(svc.list_ai_routes(conn)["items"]) == 3, "路由列表完整")
            updated = svc.update_ai_route(conn, remote_id, {"model": "remote-model-v2"})
            check(updated["route"]["model"] == "remote-model-v2", "更新非当前路由模型")
            check(svc.get_ai_route_config(conn, remote_id)["api_key"] == "sk-remote-secret", "更新未传密钥时保留原密钥")
            check(svc.get_ai_route_config(conn, local_id)["base_url"] == mock_base, "其他路由不受影响")
            expect_error(lambda: svc.activate_ai_route(conn, 999999), 404, "不存在的路由切换返回 404")
            expect_error(lambda: svc.delete_ai_route(conn, local_id), 400, "禁止删除当前生效路由")

            print("3) 旧 /api/settings 接口兼容")
            s2 = svc.update_settings(conn, {"ai_temperature": 0.2, "ai_max_tokens": 777})
            check(s2["ai_temperature"] == "0.2" and s2["ai_max_tokens"] == "777", "settings 更新写到当前路由")
            raw_local = svc.get_ai_route_config(conn, local_id)
            check(float(raw_local["temperature"]) == 0.2 and int(raw_local["max_tokens"]) == 777, "当前路由底层配置同步")
            check("ai_api_key" not in s2 and "ai_api_key" not in svc.get_ai_route_config(conn, remote_id), "响应不泄露明文")
            s3 = svc.update_settings(conn, {"ai_model": "mock-local-v2", "ai_api_key": "sk-local-secret"})
            check(s3["ai_model"] == "mock-local-v2" and s3["ai_api_key_set"] is True, "settings 可更新当前路由模型与密钥")
            check(s3["ai_active_route_name"] == "本机 · mock-local-v2", "自动命名路由随模型更新")
            check("sk-local-secret" not in json.dumps(s3, ensure_ascii=False), "更新响应不含密钥")
            expect_error(lambda: svc.update_settings(conn, {"ai_base_url": "not-a-url"}), 400, "settings 校验非法地址")
            cleared = svc.update_settings(conn, {"ai_api_key_clear": True})
            check(cleared["ai_api_key_set"] is False, "settings 清除当前路由密钥")
            check(svc.get_ai_route_config(conn, remote_id)["api_key"] == "sk-remote-secret", "清除当前密钥不影响其他路由")

            print("4) 保存路由连接测试与按路由调用")
            s4 = svc.update_settings(conn, {"ai_api_key": "sk-local-secret", "ai_temperature": 0.3})
            check(s4["ai_api_key_set"] is True, "重新保存当前路由密钥")
            MockChat.calls.clear()
            tested = ai_svc.test_connection(conn, {"route_id": local_id})
            check(tested["ok"] is True and "pong from mock route" in tested["reply"], "测试已保存路由连接成功")
            check(tested["route_id"] == local_id and tested["model"] == "mock-local-v2", "测试结果带路由信息")
            check(len(MockChat.calls) == 1 and MockChat.calls[0]["path"] == "/v1/chat/completions", "请求发往路由 Base URL + /chat/completions")
            check(MockChat.calls[0]["auth"] == "Bearer sk-local-secret", "按该路由保存的密钥发起请求")
            cfg = ai_svc._effective_config(conn)
            check(cfg["route_id"] == local_id and cfg["model"] == "mock-local-v2", "默认对话使用当前路由配置")
            cfg_remote = ai_svc._effective_config(conn, {"route_id": remote_id})
            check(cfg_remote["model"] == "remote-model-v2" and cfg_remote["api_key"] == "sk-remote-secret", "显式指定路由配置")
            test_remote = ai_svc.test_connection(conn, {"route_id": remote_id, "ai_base_url": mock_base})
            check(test_remote["ok"] is True, "可临时覆盖地址测试指定路由")
            check(svc.list_ai_routes(conn)["active_id"] == local_id, "测试连接不改变当前路由")

            print("5) 删除 / 清理")
            deleted = svc.delete_ai_route(conn, remote_id)
            check(deleted["total"] == 2 and all(int(r["id"]) != remote_id for r in deleted["items"]), "删除非当前路由")
            check(svc.list_ai_routes(conn)["active_id"] == local_id, "删除后当前路由不变")
            conn.close()
            mock.shutdown()
    finally:
        mock.server_close()
    print(f"\nAI 路由后端测试全部通过：{passed} 项断言")
    print("临时数据库已清理，未修改生产数据库")


if __name__ == "__main__":
    main()
