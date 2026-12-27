"""E2E pytest 基础设施。

设计：
- session 级 `fixture_template_db` 只启动一次被测程序（`run.py --sync-only --no-import --fixtures`）
  生成含 seed 基线计划 + fixtures 题库的干净模板库；
- function 级 `e2e_server` 每个用例复制模板库到 `tmp_path`、使用独立空闲端口启动
  `run.py --no-open --no-import`，用例结束强制回收进程。

这样每个脚本（包括会修改设置/AI 路由/错题的 MJS 脚本）都从完全相同的 fixture 基线出发，
不依赖 8765 上的开发服务，也不会污染生产 `data/study.db`。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
E2E_DIR = ROOT / ".e2e"
FIXTURES_PATH = Path(
    os.environ.get("STUDY_FIXTURES_PATH") or (ROOT / "fixtures" / "demo_bundle.json")
).resolve()
PYTHON = os.environ.get("E2E_PYTHON") or sys.executable


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def server_env(db_path: Path, source_dir: Path, base_url: str | None = None) -> dict[str, str]:
    """被测 server / E2E 子进程共享的环境（只指向临时数据库与临时源目录）。"""
    env = os.environ.copy()
    env.update({
        "STUDY_ROOT": str(ROOT),
        "STUDY_DB_PATH": str(db_path),
        "STUDY_SOURCE_DIR": str(source_dir),
        "STUDY_FIXTURES_PATH": str(FIXTURES_PATH),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    })
    if base_url:
        env["STUDY_BASE_URL"] = base_url
    else:
        env.pop("STUDY_BASE_URL", None)
    return env


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Windows 下 run.py 若派生子进程也一并回收；其他平台走 terminate/kill。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False,
            )
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _wait_ready(base_url: str, proc: subprocess.Popen, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"被测服务提前退出（exit={proc.returncode}）")
        try:
            with urllib.request.urlopen(base_url + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("status"):
                        return
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_error = str(exc)
        time.sleep(0.25)
    raise RuntimeError(f"等待 {base_url}/api/health 超时：{last_error}")


def _read_tail(path: Path, limit: int = 4000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


@pytest.fixture(scope="session")
def fixture_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """用被测程序自身的 --fixtures 启动路径构建一次干净模板数据库。"""
    if not FIXTURES_PATH.is_file():
        pytest.fail(f"缺少 fixtures 文件：{FIXTURES_PATH}")
    base = tmp_path_factory.mktemp("e2e-template")
    db_path = base / "study.db"
    source_dir = base / "empty_source"
    source_dir.mkdir()
    env = server_env(db_path, source_dir)
    out_path = base / "template.out.log"
    err_path = base / "template.err.log"
    cmd = [PYTHON, str(ROOT / "run.py"), "--sync-only", "--no-import", "--fixtures"]
    with out_path.open("wb") as out, err_path.open("wb") as err:
        proc = subprocess.run(
            cmd, cwd=ROOT, env=env, stdout=out, stderr=err, timeout=180, check=False,
        )
    if proc.returncode != 0 or not db_path.is_file():
        pytest.fail(
            "构建 fixture 模板库失败："
            f"exit={proc.returncode}\nSTDOUT:\n{_read_tail(out_path)}\nSTDERR:\n{_read_tail(err_path)}"
        )
    return db_path


@pytest.fixture()
def e2e_server(tmp_path: Path, fixture_template_db: Path) -> dict:
    """每个用例一套独立的 临时 DB + 空源目录 + 随机端口 server；结束强制回收。"""
    run_dir = tmp_path / "e2e-server"
    run_dir.mkdir()
    db_path = run_dir / "study.db"
    shutil.copy2(fixture_template_db, db_path)
    source_dir = run_dir / "empty_source"
    source_dir.mkdir()
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = server_env(db_path, source_dir, base_url=base_url)
    out_path = run_dir / "server.out.log"
    err_path = run_dir / "server.err.log"
    stdout = out_path.open("wb")
    stderr = err_path.open("wb")
    cmd = [
        PYTHON, str(ROOT / "run.py"),
        "--host", "127.0.0.1", "--port", str(port),
        "--no-open", "--no-import",
    ]
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=stdout, stderr=stderr)
    try:
        _wait_ready(base_url, proc)
        yield {
            "base_url": base_url,
            "port": port,
            "db_path": db_path,
            "source_dir": source_dir,
            "env": env,
            "proc": proc,
            "out_path": out_path,
            "err_path": err_path,
        }
    finally:
        _kill_process_tree(proc)
        try:
            stdout.close()
            stderr.close()
        except Exception:
            pass


@pytest.fixture()
def e2e_server_logs(e2e_server: dict):
    """测试失败时读取被测服务日志的辅助函数。"""
    def read() -> str:
        return (
            "--- server stdout ---\n" + _read_tail(e2e_server["out_path"])
            + "\n--- server stderr ---\n" + _read_tail(e2e_server["err_path"])
        )
    return read
