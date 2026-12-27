"""启动脚本：初始化数据库、同步资料并启动本地 Web 服务。"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.config import APP_NAME, DATA_DIR, DEFAULT_HOST, DEFAULT_PORT  # noqa: E402
from backend.db import connect, init_db  # noqa: E402
from backend.importer import import_all  # noqa: E402
from backend.seed import seed_database  # noqa: E402
from backend.server import serve  # noqa: E402


def bootstrap(sync: bool = True) -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    conn = connect()
    try:
        seed_database(conn)
        stats = import_all(conn) if sync else {}
    finally:
        conn.close()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} 本地服务")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-import", action="store_true", help="启动时不扫描 Markdown 资料")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--sync-only", action="store_true", help="只同步资料后退出")
    args = parser.parse_args()
    stats = bootstrap(sync=not args.no_import)
    print(f"题库 {stats.get('questions', 0)} 题，知识点 {stats.get('knowledge_points', 0)} 条，"
          f"文档 {stats.get('documents', 0)} 篇，套卷 {stats.get('papers', 0)} 套。")
    if stats.get("errors"):
        print(f"导入警告 {len(stats['errors'])} 条（详见数据库 import_logs）。")
    if args.sync_only:
        return
    if not args.no_open:
        url = f"http://{args.host}:{args.port}"
        threading.Thread(target=lambda: (time.sleep(0.8), webbrowser.open(url)), daemon=True).start()
    serve(args.host, args.port)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    main()

