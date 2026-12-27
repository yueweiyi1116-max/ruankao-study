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
from backend.importer import fixtures_path, import_all, import_fixtures  # noqa: E402
from backend.seed import seed_database  # noqa: E402
from backend.server import serve  # noqa: E402


_COUNT_KEYS = ("documents", "knowledge_points", "questions", "papers", "plans", "tasks")


def bootstrap(sync: bool = True, fixtures: bool = False) -> dict:
    """初始化数据库并加载资料，返回导入统计。

    - ``sync=True``：扫描并同步外部 Markdown；若同步后题库仍为空且演示资料包
      存在，则自动导入 fixtures（已有真实题目的数据库不会触发）。
    - ``fixtures=True``：无论题库是否为空都显式导入演示资料包，可与 ``sync`` 叠加。
    - 导入 fixtures 时，返回 stats 附加 ``fixtures`` 子统计，文档/知识点/题/卷等
      计数合并到顶层，保持原有键对调用方兼容。
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    conn = connect()
    try:
        seed_database(conn)
        stats = import_all(conn) if sync else {}
        fixture_file = fixtures_path()
        auto_fixtures = (
            sync
            and fixture_file.is_file()
            and conn.execute("SELECT 1 FROM questions LIMIT 1").fetchone() is None
        )
        fixture_stats = None
        if fixtures or auto_fixtures:
            fixture_stats = import_fixtures(conn, fixture_file)
        if fixture_stats is not None:
            stats["fixtures"] = fixture_stats
            for key in _COUNT_KEYS:
                stats[key] = int(stats.get(key, 0) or 0) + int(fixture_stats.get(key, 0) or 0)
            stats["errors"] = list(stats.get("errors") or []) + list(fixture_stats.get("errors") or [])
    finally:
        conn.close()
    return stats


def _count_questions() -> int:
    """返回当前数据库中的题目总数，仅用于运行结束后的提示信息。"""
    conn = connect()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()
        return int(row["n"] or 0) if row is not None else 0
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} 本地服务")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-import", action="store_true",
                        help="不扫描 Markdown 资料，也不自动导入演示 fixtures（显式 --fixtures 仍导入）")
    parser.add_argument("--fixtures", action="store_true",
                        help="显式导入仓库内置演示资料 fixtures/demo_bundle.json（即使题库非空）")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--sync-only", action="store_true", help="只同步资料后退出")
    args = parser.parse_args()
    try:
        stats = bootstrap(sync=not args.no_import, fixtures=args.fixtures)
    except FileNotFoundError as exc:
        print(f"无法导入演示数据：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"题库 {stats.get('questions', 0)} 题，知识点 {stats.get('knowledge_points', 0)} 条，"
          f"文档 {stats.get('documents', 0)} 篇，套卷 {stats.get('papers', 0)} 套。")
    fixture_stats = stats.get("fixtures")
    if fixture_stats:
        print(f"演示 fixtures：题库 {fixture_stats.get('questions', 0)} 题，"
              f"知识点 {fixture_stats.get('knowledge_points', 0)} 条，"
              f"文档 {fixture_stats.get('documents', 0)} 篇，套卷 {fixture_stats.get('papers', 0)} 套"
              f"（来源 {fixture_stats.get('fixture', 'fixtures/demo_bundle.json')}）。")
    elif stats and not stats.get("questions"):
        existing = _count_questions()
        if existing:
            print(f"当前题库共 {existing} 题；以上为本次运行导入计数，已有题目未重复导入。")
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
