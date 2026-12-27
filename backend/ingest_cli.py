"""自动化任务入库入口。

用法：
  python -m backend.ingest_cli --bundle path/to/bundle.json
  python -m backend.ingest_cli --bundle - < bundle.json
  python -m backend.ingest_cli --markdown path/to/new_test.md --sync
  python -m backend.ingest_cli --sync          # 扫描 软件设计师备考/ 全部 Markdown 与 08_自动化计划/*.json
  python -m backend.ingest_cli --bundle-dir path/to/bundles --sync
  python -m backend.ingest_cli --fixtures      # 导入仓库内置演示资料 fixtures/demo_bundle.json（可与 --sync 叠加）

--bundle 的 JSON 结构见 README.md「自动化任务接入」；所有对象使用稳定 uid，
重复入库会更新内容且不会产生重复题/重复计划。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from backend.db import connect, init_db  # noqa: E402
from backend.importer import import_all, import_bundle_dir, import_fixtures, ingest_bundle  # noqa: E402
from backend.seed import seed_database  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="软考学习系统自动化入库")
    parser.add_argument("--bundle", help="JSON 资料包路径，- 表示从标准输入读取")
    parser.add_argument("--label", default="automation", help="资料包来源标签")
    parser.add_argument("--markdown", action="append", default=[], help="额外导入的 Markdown 文件路径（可多次指定）")
    parser.add_argument("--bundle-dir", help="扫描指定目录下的 JSON 资料包（相对路径按当前目录解析）")
    parser.add_argument("--sync", action="store_true", help="扫描并同步 软件设计师备考/ 下全部 Markdown，并自动导入 08_自动化计划/ 中的 JSON 资料包")
    parser.add_argument("--fixtures", action="store_true",
                        help="导入仓库内置演示资料 fixtures/demo_bundle.json（可用 STUDY_FIXTURES_PATH 覆盖路径；按稳定 uid 幂等，可与 --sync 叠加）")
    args = parser.parse_args()
    if not (args.bundle or args.markdown or args.sync or args.bundle_dir or args.fixtures):
        parser.error("请指定 --bundle、--markdown、--bundle-dir、--sync 或 --fixtures 至少一项")
    init_db()
    conn = connect()
    try:
        seed_database(conn)
        out: dict = {}
        if args.sync:
            out["sync"] = import_all(conn)
        if args.sync or args.bundle_dir:
            out["bundles"] = import_bundle_dir(conn, args.bundle_dir, args.label)
        if args.bundle:
            # Windows 上由 PowerShell 等工具写出的 JSON 常带 UTF-8 BOM，读取时必须兼容。
            raw = sys.stdin.read() if args.bundle == "-" else Path(args.bundle).read_text(encoding="utf-8-sig")
            raw = raw.lstrip("\ufeff")
            bundle = json.loads(raw)
            if isinstance(bundle, dict) and isinstance(bundle.get("bundle"), dict):
                bundle = bundle["bundle"]
            out["bundle"] = ingest_bundle(bundle, conn, args.label)
        if args.fixtures:
            try:
                out["fixtures"] = import_fixtures(conn)
            except (FileNotFoundError, ValueError) as exc:
                raise SystemExit(f"导入 fixtures 失败：{exc}")
        if args.markdown:
            extra = []
            for item in args.markdown:
                p = Path(item).resolve()
                if not p.is_file():
                    raise SystemExit(f"文件不存在：{p}")
                extra.append(p)
            out["markdown"] = import_all(conn, extra_files=extra)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
