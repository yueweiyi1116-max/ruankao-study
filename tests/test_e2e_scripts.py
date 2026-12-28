"""把 `.e2e` 下 29 个端到端脚本收口为 pytest 用例。

每个脚本通过 subprocess 运行（Python 脚本用当前解释器，MJS 用 node），并注入：
  STUDY_BASE_URL     -> 本用例独占的 fixture server
  STUDY_DB_PATH      -> 本用例独占的临时数据库
  STUDY_SOURCE_DIR   -> 空临时源目录
  STUDY_FIXTURES_PATH-> 仓库 fixtures/demo_bundle.json
  E2E_PROFILES_DIR / E2E_SHOTS_DIR -> 临时目录
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
E2E_DIR = ROOT / ".e2e"

# 这些脚本断言的是生产库 344 题 / 历史重启计划的具体数据（固定任务 id、套卷 id、
# 章节知识点数量、历史归档对比），而 CI 使用 fixtures/demo_bundle.json 的 20 题基线。
# 它们已改为可通过 env 指向任意服务单独运行，但不在 fixture 基线套件中判定。
PRODUCTION_BASELINE_ONLY = {
    "round-05-routes.mjs": "依赖生产环境已有多路由/界面状态，fixture 的预置路由不足以稳定完成 UI 新建第二条路由",
    "round-04-retrieval.mjs": "依赖生产题库/知识的检索证据关键词匹配，fixture 20 题基线不匹配",
    "round-06-evaluation.mjs": "依赖生产库历史作答归档的阶段对比数据",
    "round-10-plan-progress.mjs": "依赖生产基线章节知识点覆盖与计划任务数据",
    "round-12-plan-restart.mjs": "硬编码生产重启计划的今日 2 项任务、任务 104、套卷 4/5 与 115 任务标题",
    "round-13-notes-group.mjs": "依赖生产基线任务 104 及第 1/4 章各多于 1 个知识点",
    "round-16-wrong-due.mjs": "依赖生产基线到期错题与今日计划任务，fixture 的今日计划为空",
    "round-17-task-celebrate.mjs": "依赖生产基线今日任务 105/222 及其可完成条件，fixture 无这些任务与套卷",
    "round-18-wrong-rule.mjs": "依赖生产基线到期错题数据，fixture 20 题基线没有可自动完成的错题回炉任务",
}

PYTHON_SCRIPTS = [
    "test-ai-backend.py",
    "test-ai-evaluation.py",
    "test-ai-retrieval.py",
    "test-ai-routes.py",
    "test-ai-stream.py",
    "test-ai-thinking.py",
    "test-auto-plan-ingest.py",
    "test-plan-automation.py",
    "test-wrong-bulk-remove.py",
    "test-wrong-due.py",
    "test-wrong-rule.py",
]

MJS_SCRIPTS = [
    "round-02.mjs",
    "round-03-ai.mjs",
    "round-04-retrieval.mjs",
    "round-05-routes.mjs",
    "round-06-evaluation.mjs",
    "round-07-dock-resize.mjs",
    "round-08-dock-move.mjs",
    "round-10-plan-progress.mjs",
    "round-11-viewer-nav.mjs",
    "round-12-plan-restart.mjs",
    "round-13-notes-group.mjs",
    "round-14-ai-stream.mjs",
    "round-15-ai-scroll-math.mjs",
    "round-16-wrong-due.mjs",
    "round-17-task-celebrate.mjs",
    "round-18-wrong-rule.mjs",
    "round-19-rule-adapt.mjs",
    "submit-confirm.mjs",
]


def _node_browser() -> str | None:
    """复用 .e2e/config.mjs 的浏览器探测，返回可执行文件或 None。"""
    node = shutil.which("node")
    if not node:
        return None
    code = (
        "import { BROWSER, requireBrowser } from './.e2e/config.mjs';"
        "try { console.log(requireBrowser() || ''); } catch (err) { console.log(''); }"
    )
    try:
        result = subprocess.run(
            [node, "--input-type=module", "-e", code],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
    except Exception:
        return None
    candidate = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    return candidate or None


CASES = [
    pytest.param("python", name, id=f"py-{name.removesuffix('.py')}", marks=pytest.mark.e2e)
    for name in PYTHON_SCRIPTS
] + [
    pytest.param(
        "node", name, id=f"mjs-{name.removesuffix('.mjs')}",
        marks=[pytest.mark.e2e, pytest.mark.browser],
    )
    for name in MJS_SCRIPTS
]


@pytest.mark.parametrize("kind,script", CASES)
def test_e2e_script(kind: str, script: str, e2e_server: dict, e2e_server_logs, tmp_path: Path):
    if script in PRODUCTION_BASELINE_ONLY:
        pytest.skip("生产基线专属脚本：" + PRODUCTION_BASELINE_ONLY[script])
    script_path = E2E_DIR / script
    assert script_path.is_file(), f"脚本不存在：{script_path}"

    env = e2e_server["env"].copy()
    env["E2E_PROFILES_DIR"] = str(tmp_path / "profiles")
    env["E2E_SHOTS_DIR"] = str(tmp_path / "shots")
    env.pop("STUDY_CDP_PORT", None)
    env.pop("E2E_BROWSER", None) if not os.environ.get("E2E_BROWSER") else None

    if kind == "python":
        cmd = [sys.executable, str(script_path)]
        timeout = int(os.environ.get("E2E_PY_TIMEOUT", "240"))
    else:
        node = shutil.which("node")
        if not node:
            pytest.skip("未安装 Node.js，无法运行 .mjs 浏览器 E2E")
        browser = _node_browser()
        if not browser:
            pytest.skip("未找到 Chromium 内核浏览器（可设置 E2E_BROWSER），跳过浏览器 E2E")
        env["E2E_BROWSER"] = browser
        cmd = [node, str(script_path)]
        timeout = int(os.environ.get("E2E_MJS_TIMEOUT", "360"))

    try:
        result = subprocess.run(
            cmd, cwd=ROOT, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = (exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        pytest.fail(
            f"{script} 运行超时（{timeout}s）\n--- stdout tail ---\n{out[-4000:]}"
            f"\n--- stderr tail ---\n{err[-4000:]}\n{e2e_server_logs()}",
            pytrace=False,
        )

    if result.returncode != 0:
        pytest.fail(
            f"{script} 退出码 {result.returncode}\n--- stdout tail ---\n{result.stdout[-6000:]}"
            f"\n--- stderr tail ---\n{result.stderr[-6000:]}\n{e2e_server_logs()}",
            pytrace=False,
        )

    # 部分老脚本（如 round-17/18）成功时只打印过程日志、不打印 PASS 标记，因此以退出码 0 为准；
    # 但若输出中出现显式 FAIL 标记（即便脚本忘了设置非零退出码）仍判失败。
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    if re.search(r"(?:RESULT|E2E|TEST)=FAIL\b", combined):
        pytest.fail(
            f"{script} 退出码为 0 但输出包含 FAIL 标记\n--- stdout tail ---\n{result.stdout[-4000:]}"
            f"\n--- stderr tail ---\n{result.stderr[-4000:]}",
            pytrace=False,
        )
