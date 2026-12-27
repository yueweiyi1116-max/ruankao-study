"""路径与全局配置。"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = PROJECT_DIR.parent

DATA_DIR = PROJECT_DIR / "data"
DB_PATH = Path(os.environ.get("STUDY_DB_PATH", str(DATA_DIR / "study.db")))
SOURCE_DIR = Path(os.environ.get("STUDY_SOURCE_DIR", str(WORKSPACE_DIR / "软件设计师备考")))
IMPORT_DIR = Path(os.environ.get("STUDY_IMPORT_DIR", str(PROJECT_DIR / "imports")))
WEB_DIR = PROJECT_DIR / "web"
# 仓库自带的离线演示资料目录；默认读取 FIXTURES_DIR / "demo_bundle.json"。
# 资料包路径可用 STUDY_FIXTURES_PATH 单独覆盖（见 backend.importer.fixtures_path）。
FIXTURES_DIR = PROJECT_DIR / "fixtures"

APP_NAME = "软考学习台"
APP_VERSION = "1.0.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# AI 答疑默认使用 OpenAI 兼容的 Chat Completions 接口；可在设置页或环境变量覆盖。
AI_DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
AI_DEFAULT_MODEL = "deepseek-chat"
AI_DEFAULT_TEMPERATURE = 0.3
AI_DEFAULT_MAX_TOKENS = 2000
AI_TIMEOUT_SECONDS = int(os.environ.get("STUDY_AI_TIMEOUT", "240"))
