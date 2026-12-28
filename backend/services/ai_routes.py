"""AI 路由、设置、统计看板、同步/导入导出与备份。"""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..config import (
    AI_DEFAULT_BASE_URL,
    AI_DEFAULT_MAX_TOKENS,
    AI_DEFAULT_MODEL,
    AI_DEFAULT_TEMPERATURE,
    APP_NAME,
    APP_VERSION,
    DB_PATH,
)
from ..db import connect, json_dumps, json_loads, now_ts, today_str

from .core import AI_RETRIEVAL_MODES, AI_THINKING_MODES, ApiError, _parse_date, _today, transaction


def _ai_env_key() -> str:
    return str(os.environ.get("STUDY_AI_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "").strip()


def _ai_host(base_url: str) -> str:
    try:
        return (urlsplit(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _ai_host_is_local(base_url: str) -> bool:
    # 本机 OpenAI 兼容服务（如 Ollama / vLLM）允许不配置 API Key。
    return _ai_host(base_url) in {"localhost", "127.0.0.1", "::1"}


def _derive_ai_route_name(base_url: str, model: str) -> str:
    model = str(model or "").strip() or AI_DEFAULT_MODEL
    host = _ai_host(base_url)
    if host in {"localhost", "127.0.0.1", "::1"}:
        name = f"本机 · {model}"
    elif host:
        name = f"{host} · {model}"
    else:
        name = model
    return name[:80]


def _ai_routes_table_sql() -> str:
    return """
    CREATE TABLE IF NOT EXISTS ai_routes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        api_key TEXT NOT NULL DEFAULT '',
        temperature REAL NOT NULL DEFAULT 0.3,
        max_tokens INTEGER NOT NULL DEFAULT 2000,
        retrieval_mode TEXT NOT NULL DEFAULT 'auto',
        thinking_mode TEXT NOT NULL DEFAULT 'auto',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """


def _mirror_ai_route(conn: sqlite3.Connection, route: Any) -> None:
    """把当前生效路由同步回 settings 旧字段，兼容导出与旧客户端读取。密钥只存 ai_routes。"""
    row = dict(route)
    values = {
        "ai_base_url": str(row.get("base_url") or AI_DEFAULT_BASE_URL),
        "ai_model": str(row.get("model") or AI_DEFAULT_MODEL),
        "ai_temperature": str(row.get("temperature", AI_DEFAULT_TEMPERATURE)),
        "ai_max_tokens": str(row.get("max_tokens", AI_DEFAULT_MAX_TOKENS)),
        "ai_retrieval_mode": str(row.get("retrieval_mode") or "auto"),
        "ai_thinking_mode": str(row.get("thinking_mode") or "auto"),
        "ai_active_route_id": str(row.get("id") or ""),
    }
    for key, value in values.items():
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    # 密钥只保存在 ai_routes.api_key，不再写入公共 settings。
    conn.execute("DELETE FROM settings WHERE key='ai_api_key'")


def _ai_routes_ready(conn: sqlite3.Connection) -> None:
    """确保多路由表存在，并把旧版单份 settings 配置自动迁移成默认路由。"""
    # 高频读路径（如首页设置、AI 路由列表）只做无锁检查；表结构迁移和
    # 修复只在实际缺失、字段落后或当前路由失效时进入写事务。
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_routes'"
    ).fetchone()
    if table:
        columns = {
            r["name"] for r in conn.execute("PRAGMA table_info(ai_routes)").fetchall()
        }
        active = conn.execute(
            "SELECT value FROM settings WHERE key='ai_active_route_id'"
        ).fetchone()
        if "thinking_mode" in columns and active is not None:
            try:
                active_id = int(active["value"])
            except (TypeError, ValueError):
                active_id = 0
            if active_id > 0 and conn.execute(
                "SELECT 1 FROM ai_routes WHERE id=?", (active_id,)
            ).fetchone():
                return
    with transaction(conn, immediate=True):
        _ai_routes_ready_body(conn)


def _ai_routes_ready_body(conn: sqlite3.Connection) -> None:
    conn.execute(_ai_routes_table_sql())
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_routes_name ON ai_routes(name)")
    route_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ai_routes)").fetchall()}
    if "thinking_mode" not in route_cols:
        conn.execute("ALTER TABLE ai_routes ADD COLUMN thinking_mode TEXT NOT NULL DEFAULT 'auto'")
    first = conn.execute("SELECT id FROM ai_routes ORDER BY id LIMIT 1").fetchone()
    if first is None:
        stored = {
            r["key"]: r["value"]
            for r in conn.execute("SELECT key,value FROM settings WHERE key LIKE 'ai_%'").fetchall()
        }
        base = str(stored.get("ai_base_url") or AI_DEFAULT_BASE_URL).strip().rstrip("/")
        if not base.lower().startswith(("http://", "https://")):
            base = AI_DEFAULT_BASE_URL
        model = str(stored.get("ai_model") or AI_DEFAULT_MODEL).strip() or AI_DEFAULT_MODEL
        key = str(stored.get("ai_api_key") or "").strip()
        try:
            temperature = float(stored.get("ai_temperature", AI_DEFAULT_TEMPERATURE))
        except (TypeError, ValueError):
            temperature = AI_DEFAULT_TEMPERATURE
        if not (0 <= temperature <= 1.5):
            temperature = AI_DEFAULT_TEMPERATURE
        try:
            max_tokens = int(stored.get("ai_max_tokens", AI_DEFAULT_MAX_TOKENS))
        except (TypeError, ValueError):
            max_tokens = AI_DEFAULT_MAX_TOKENS
        if not (64 <= max_tokens <= 8192):
            max_tokens = AI_DEFAULT_MAX_TOKENS
        mode = str(stored.get("ai_retrieval_mode") or "auto").strip()
        if mode not in AI_RETRIEVAL_MODES:
            mode = "auto"
        thinking_mode = str(stored.get("ai_thinking_mode") or "auto").strip()
        if thinking_mode not in AI_THINKING_MODES:
            thinking_mode = "auto"
        ts = now_ts()
        cur = conn.execute(
            "INSERT INTO ai_routes(name,base_url,model,api_key,temperature,max_tokens,retrieval_mode,thinking_mode,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (_derive_ai_route_name(base, model), base, model, key, temperature, max_tokens, mode, thinking_mode, ts, ts),
        )
        rid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(rid),),
        )
        _mirror_ai_route(conn, conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone())
        return
    active_raw = conn.execute("SELECT value FROM settings WHERE key='ai_active_route_id'").fetchone()
    active_row = None
    if active_raw is not None:
        try:
            active_row = conn.execute("SELECT id FROM ai_routes WHERE id=?", (int(active_raw["value"]),)).fetchone()
        except (TypeError, ValueError):
            active_row = None
    if active_row is None:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(first["id"]),),
        )


def _active_ai_route_row(conn: sqlite3.Connection) -> sqlite3.Row:
    _ai_routes_ready(conn)
    raw = conn.execute("SELECT value FROM settings WHERE key='ai_active_route_id'").fetchone()
    row = None
    if raw is not None:
        try:
            row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(raw["value"]),)).fetchone()
        except (TypeError, ValueError):
            row = None
    if row is None:
        row = conn.execute("SELECT * FROM ai_routes ORDER BY id LIMIT 1").fetchone()
        if row is None:
            _ai_routes_ready(conn)
            row = conn.execute("SELECT * FROM ai_routes ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(row["id"]),),
                )
    if row is None:
        raise ApiError("尚未配置 AI 路由")
    return row


def get_ai_route_config(conn: sqlite3.Connection, route_id: Any = None) -> dict[str, Any]:
    """内部使用：返回路由完整配置（包含明文密钥），不要直接把返回值暴露给 HTTP。"""
    if route_id is None:
        return dict(_active_ai_route_row(conn))
    try:
        rid = int(route_id)
    except (TypeError, ValueError) as exc:
        raise ApiError("无效的 AI 路由编号") from exc
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    return dict(row)


def _public_ai_route(row: Any, active_id: int) -> dict[str, Any]:
    route = dict(row)
    env_key = _ai_env_key()
    saved_key = str(route.get("api_key") or "").strip()
    key_set = bool(env_key or saved_key)
    key_source = "env" if env_key else ("db" if saved_key else "")
    base = str(route.get("base_url") or "")
    configured = bool(base and str(route.get("model") or "").strip() and (key_set or _ai_host_is_local(base)))
    return {
        "id": int(route["id"]),
        "name": route.get("name") or "",
        "base_url": base,
        "model": route.get("model") or "",
        "temperature": route.get("temperature", AI_DEFAULT_TEMPERATURE),
        "max_tokens": route.get("max_tokens", AI_DEFAULT_MAX_TOKENS),
        "retrieval_mode": route.get("retrieval_mode") or "auto",
        "thinking_mode": route.get("thinking_mode") or "auto",
        "is_active": int(route["id"]) == int(active_id),
        "api_key_set": key_set,
        "api_key_source": key_source,
        "configured": configured,
        "created_at": route.get("created_at") or "",
        "updated_at": route.get("updated_at") or "",
    }


def list_ai_routes(conn: sqlite3.Connection) -> dict[str, Any]:
    _ai_routes_ready(conn)
    active = _active_ai_route_row(conn)
    active_id = int(active["id"])
    rows = conn.execute("SELECT * FROM ai_routes ORDER BY id").fetchall()
    items = [_public_ai_route(row, active_id) for row in rows]
    return {
        "items": items,
        "total": len(items),
        "active_id": active_id,
        "active_route_id": active_id,
        "active_route_name": active["name"],
    }


def _validate_ai_route_data(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    is_new = existing is None
    ex = existing or {}

    def pick(*keys: str) -> Any:
        for k in keys:
            if k in data:
                return data[k]
        return None

    name_raw = pick("name", "ai_route_name")
    if name_raw is None:
        name = str(ex.get("name") or "").strip()
    else:
        name = str(name_raw or "").strip()
    if len(name) > 80:
        raise ApiError("路由名称过长（最多 80 字）")

    base_raw = pick("base_url", "ai_base_url")
    if base_raw is None:
        base = str(ex.get("base_url") or "").strip()
    else:
        base = str(base_raw or "").strip()
    if not base:
        base = AI_DEFAULT_BASE_URL
    if not base.lower().startswith(("http://", "https://")):
        raise ApiError("AI 服务地址需以 http:// 或 https:// 开头")
    base = base.rstrip("/")

    model_raw = pick("model", "ai_model")
    if model_raw is None:
        model = str(ex.get("model") or "").strip()
        if is_new and not model:
            raise ApiError("AI 模型名称不能为空")
    else:
        model = str(model_raw or "").strip()
        if not model:
            raise ApiError("AI 模型名称不能为空")
    if len(model) > 160:
        raise ApiError("AI 模型名称过长")

    temp_raw = pick("temperature", "ai_temperature")
    if temp_raw is None:
        try:
            temperature = float(ex.get("temperature", AI_DEFAULT_TEMPERATURE))
        except (TypeError, ValueError):
            temperature = AI_DEFAULT_TEMPERATURE
    else:
        try:
            temperature = float(str(temp_raw).strip() or AI_DEFAULT_TEMPERATURE)
        except (TypeError, ValueError) as exc:
            raise ApiError("回答温度应为数字") from exc
    if not (0 <= temperature <= 1.5):
        raise ApiError("回答温度应在 0 到 1.5 之间")

    tokens_raw = pick("max_tokens", "ai_max_tokens")
    if tokens_raw is None:
        try:
            max_tokens = int(ex.get("max_tokens", AI_DEFAULT_MAX_TOKENS))
        except (TypeError, ValueError):
            max_tokens = AI_DEFAULT_MAX_TOKENS
    else:
        text = str(tokens_raw).strip()
        if not text.isdigit():
            raise ApiError("最大输出 tokens 应为 64 到 8192 的整数")
        max_tokens = int(text)
    if not (64 <= max_tokens <= 8192):
        raise ApiError("最大输出 tokens 应为 64 到 8192 的整数")

    mode_raw = pick("retrieval_mode", "ai_retrieval_mode")
    if mode_raw is None:
        mode = str(ex.get("retrieval_mode") or "auto").strip()
    else:
        mode = str(mode_raw or "auto").strip()
    if mode not in AI_RETRIEVAL_MODES:
        raise ApiError("知识库检索模式不支持")

    thinking_raw = pick("thinking_mode", "ai_thinking_mode")
    if thinking_raw is None:
        thinking_mode = str(ex.get("thinking_mode") or "auto").strip()
    else:
        thinking_mode = str(thinking_raw or "auto").strip()
    if thinking_mode not in AI_THINKING_MODES:
        raise ApiError("深度思考模式不支持")

    api_key = str(ex.get("api_key") or "")
    if data.get("clear_api_key") or data.get("ai_api_key_clear"):
        api_key = ""
    key_raw = pick("api_key", "ai_api_key")
    if key_raw is not None:
        key_value = str(key_raw or "").strip()
        if key_value:
            if len(key_value) > 512:
                raise ApiError("API Key 过长")
            api_key = key_value

    if not name:
        name = _derive_ai_route_name(base, model)
    if len(name) > 80:
        name = name[:80]
    return {
        "name": name,
        "base_url": base,
        "model": model,
        "api_key": api_key,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "retrieval_mode": mode,
        "thinking_mode": thinking_mode,
    }


def _check_ai_route_name(conn: sqlite3.Connection, name: str, exclude_id: int | None = None) -> None:
    row = conn.execute(
        "SELECT id FROM ai_routes WHERE lower(name)=lower(?) AND id<>?",
        (name, int(exclude_id or 0)),
    ).fetchone()
    if row is not None:
        raise ApiError("路由名称已存在，请换一个名称")


def create_ai_route(conn: sqlite3.Connection, data: dict[str, Any] | None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    _ai_routes_ready(conn)
    fields = _validate_ai_route_data(data)
    _check_ai_route_name(conn, fields["name"])
    ts = now_ts()
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO ai_routes(name,base_url,model,api_key,temperature,max_tokens,retrieval_mode,thinking_mode,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                fields["name"], fields["base_url"], fields["model"], fields["api_key"],
                fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"], ts, ts,
            ),
        )
        rid = int(cur.lastrowid)
        activate = bool(data.get("activate", data.get("is_active", False)))
        if activate:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(rid),),
            )
            row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
            _mirror_ai_route(conn, row)
    payload = list_ai_routes(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
    return {**payload, "ok": True, "route": _public_ai_route(row, payload["active_id"])}


def update_ai_route(conn: sqlite3.Connection, route_id: int, data: dict[str, Any] | None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    existing = dict(row)
    fields = _validate_ai_route_data(data, existing)
    _check_ai_route_name(conn, fields["name"], int(route_id))
    with transaction(conn):
        conn.execute(
            "UPDATE ai_routes SET name=?,base_url=?,model=?,api_key=?,temperature=?,max_tokens=?,retrieval_mode=?,thinking_mode=?,updated_at=? "
            "WHERE id=?",
            (
                fields["name"], fields["base_url"], fields["model"], fields["api_key"],
                fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"],
                now_ts(), int(route_id),
            ),
        )
        updated = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
        active = _active_ai_route_row(conn)
        if int(active["id"]) == int(route_id):
            _mirror_ai_route(conn, updated)
    payload = list_ai_routes(conn)
    return {**payload, "ok": True, "route": _public_ai_route(updated, payload["active_id"])}


def activate_ai_route(conn: sqlite3.Connection, route_id: int) -> dict[str, Any]:
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    with transaction(conn):
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(int(route_id)),),
        )
        _mirror_ai_route(conn, row)
    payload = list_ai_routes(conn)
    return {**payload, "ok": True}


def delete_ai_route(conn: sqlite3.Connection, route_id: int) -> dict[str, Any]:
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    active = _active_ai_route_row(conn)
    if int(active["id"]) == int(route_id):
        raise ApiError("当前生效的路由不能删除，请先切换到其他路由", 400)
    with transaction(conn):
        conn.execute("DELETE FROM ai_routes WHERE id=?", (int(route_id),))
    payload = list_ai_routes(conn)
    return {**payload, "ok": True}


def get_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    from .plans import PLAN_INTERNAL_SETTING_KEYS  # lazy import: 避免循环导入
    _ai_routes_ready(conn)
    result = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings").fetchall()}
    result.pop("ai_api_key", None)
    for key in PLAN_INTERNAL_SETTING_KEYS:
        result.pop(key, None)
    route = _active_ai_route_row(conn)
    db_key = str(route["api_key"] or "").strip() if "api_key" in route.keys() else ""
    env_base = str(os.environ.get("STUDY_AI_BASE_URL", "") or "").strip()
    env_model = str(os.environ.get("STUDY_AI_MODEL", "") or "").strip()
    env_key = _ai_env_key()
    result["ai_active_route_id"] = int(route["id"])
    result["ai_active_route_name"] = route["name"]
    result["ai_routes_count"] = conn.execute("SELECT COUNT(*) c FROM ai_routes").fetchone()["c"]
    result["ai_base_url"] = str(route["base_url"] or AI_DEFAULT_BASE_URL)
    result["ai_model"] = str(route["model"] or AI_DEFAULT_MODEL)
    result["ai_temperature"] = str(route["temperature"] if route["temperature"] is not None else AI_DEFAULT_TEMPERATURE)
    result["ai_max_tokens"] = str(route["max_tokens"] if route["max_tokens"] is not None else AI_DEFAULT_MAX_TOKENS)
    result["ai_retrieval_mode"] = str(route["retrieval_mode"] or "auto")
    result["ai_thinking_mode"] = str(route["thinking_mode"] or "auto")
    env_retrieval = str(os.environ.get("STUDY_AI_RETRIEVAL_MODE", "") or "").strip()
    if env_retrieval in AI_RETRIEVAL_MODES:
        result["ai_retrieval_mode"] = env_retrieval
    env_thinking = str(os.environ.get("STUDY_AI_THINKING_MODE", "") or "").strip()
    if env_thinking in AI_THINKING_MODES:
        result["ai_thinking_mode"] = env_thinking
    if not str(result.get("ai_base_url") or "").strip():
        result["ai_base_url"] = AI_DEFAULT_BASE_URL
    if not str(result.get("ai_model") or "").strip():
        result["ai_model"] = AI_DEFAULT_MODEL
    result["ai_base_url_source"] = "env" if env_base else "db"
    if env_base:
        result["ai_base_url"] = env_base
    result["ai_model_source"] = "env" if env_model else "db"
    if env_model:
        result["ai_model"] = env_model
    result["ai_api_key_set"] = bool(env_key or db_key)
    result["ai_api_key_source"] = "env" if env_key else ("db" if db_key else "")
    ai_base = str(result.get("ai_base_url") or "").strip()
    ai_model = str(result.get("ai_model") or "").strip()
    result["ai_configured"] = bool(ai_base and ai_model and (env_key or db_key or _ai_host_is_local(ai_base)))
    result["today"] = _today()
    result["server_time"] = now_ts()
    result["app_name"] = APP_NAME
    result["app_version"] = APP_VERSION
    result["db_path"] = str(DB_PATH)
    return result


def update_settings(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    with transaction(conn):
        non_ai_allowed = {
            "exam_name", "exam_date", "exam_date_note", "weekday_minutes", "weekend_minutes", "daily_question_goal",
        }
        ai_map = {
            "ai_base_url": "base_url",
            "ai_model": "model",
            "ai_api_key": "api_key",
            "ai_temperature": "temperature",
            "ai_max_tokens": "max_tokens",
            "ai_retrieval_mode": "retrieval_mode",
            "ai_thinking_mode": "thinking_mode",
        }
        for key in non_ai_allowed:
            if key not in data:
                continue
            value = str(data[key] if data[key] is not None else "").strip()
            if key == "exam_date" and not _parse_date(value):
                raise ApiError("考试日期格式应为 YYYY-MM-DD")
            if key in {"weekday_minutes", "weekend_minutes", "daily_question_goal"}:
                if not value.isdigit() or int(value) < 0:
                    raise ApiError("时间目标应为非负整数")
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
            )
        has_ai = any(key in data for key in ai_map) or bool(data.get("ai_api_key_clear"))
        if has_ai:
            existing = get_ai_route_config(conn)
            route_data: dict[str, Any] = {}
            old_auto_name = _derive_ai_route_name(str(existing.get("base_url") or ""), str(existing.get("model") or ""))
            for old_key, new_key in ai_map.items():
                if old_key not in data:
                    continue
                value = data[old_key]
                if old_key == "ai_base_url" and not str(value or "").strip():
                    value = AI_DEFAULT_BASE_URL
                route_data[new_key] = value
            if data.get("ai_api_key_clear"):
                route_data["clear_api_key"] = True
            fields = _validate_ai_route_data(route_data, existing)
            if str(existing.get("name") or "").strip() == old_auto_name and not route_data.get("name"):
                fields["name"] = _derive_ai_route_name(fields["base_url"], fields["model"])
            conn.execute(
                "UPDATE ai_routes SET name=?,base_url=?,model=?,api_key=?,temperature=?,max_tokens=?,retrieval_mode=?,thinking_mode=?,updated_at=? "
                "WHERE id=?",
                (
                    fields["name"], fields["base_url"], fields["model"], fields["api_key"],
                    fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"],
                    now_ts(), int(existing["id"]),
                ),
            )
            row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(existing["id"]),)).fetchone()
            _mirror_ai_route(conn, row)
    return get_settings(conn)


def _exam_countdown(conn: sqlite3.Connection) -> dict[str, Any]:
    exam_date = get_settings(conn).get("exam_date", "")
    d = _parse_date(exam_date)
    if not d:
        return {"exam_date": exam_date, "days_left": None}
    days = (d - date.today()).days
    return {"exam_date": exam_date, "days_left": days, "days_text": f"还有 {days} 天" if days >= 0 else f"已过 {abs(days)} 天"}


def _streak(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT DISTINCT substr(answered_at,1,10) d FROM attempts ORDER BY d DESC").fetchall()
    dates = {_parse_date(r["d"]) for r in rows if _parse_date(r["d"])}
    if not dates:
        return 0
    today = date.today()
    if today not in dates and (today - timedelta(days=1)) not in dates:
        return 0
    cur = today if today in dates else today - timedelta(days=1)
    n = 0
    while cur in dates:
        n += 1
        cur -= timedelta(days=1)
    return n


def _activity(conn: sqlite3.Connection, days: int = 14) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT substr(answered_at,1,10) d, COUNT(*) attempts, "
        "COALESCE(SUM(CASE WHEN is_correct=1 THEN 1 ELSE 0 END),0) correct FROM attempts GROUP BY d"
    ).fetchall()
    by_day = {r["d"]: {"attempts": r["attempts"], "correct": r["correct"]} for r in rows}
    out = []
    for i in range(days - 1, -1, -1):
        day = (date.today() - timedelta(days=i)).isoformat()
        v = by_day.get(day, {"attempts": 0, "correct": 0})
        out.append({"date": day, "attempts": v["attempts"], "correct": v["correct"]})
    return out


def get_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    from .chapters import list_chapters  # lazy import: 避免跨域循环导入
    from .plans import sync_plan_progress_if_needed  # lazy import: 避免跨域循环导入
    from .wrongbook import get_wrong_book_stats  # lazy import: 避免跨域循环导入
    sync_plan_progress_if_needed(conn)
    chapters = list_chapters(conn)
    totals = conn.execute(
        "SELECT COUNT(*) attempts, COALESCE(SUM(CASE WHEN is_correct=1 THEN 1 ELSE 0 END),0) correct, "
        "COUNT(DISTINCT question_id) covered FROM attempts"
    ).fetchone()
    question_total = conn.execute("SELECT COUNT(*) c FROM questions WHERE active=1").fetchone()["c"]
    kp = conn.execute(
        "SELECT COUNT(*) total, SUM(CASE WHEN mastery_status='mastered' THEN 1 ELSE 0 END) mastered, "
        "SUM(CASE WHEN mastery_status='learning' THEN 1 ELSE 0 END) learning FROM knowledge_points WHERE archived=0"
    ).fetchone()
    wrong = get_wrong_book_stats(conn)
    plans = conn.execute("SELECT COUNT(*) c FROM study_plans WHERE status='active'").fetchone()["c"]
    active_tasks = conn.execute(
        "SELECT COUNT(*) total, COALESCE(SUM(CASE WHEN t.status='completed' THEN 1 ELSE 0 END),0) done FROM plan_tasks t "
        "JOIN study_plans p ON p.id=t.plan_id WHERE p.status='active'"
    ).fetchone()
    return {
        "questions_total": question_total,
        "attempts_total": totals["attempts"],
        "correct_total": totals["correct"],
        "questions_covered": totals["covered"],
        "overall_accuracy": round(totals["correct"] * 100 / totals["attempts"], 1) if totals["attempts"] else None,
        "knowledge_total": kp["total"] or 0,
        "knowledge_mastered": kp["mastered"] or 0,
        "knowledge_learning": kp["learning"] or 0,
        "wrong": wrong,
        "plans_active": plans,
        "active_plan_tasks_total": active_tasks["total"],
        "active_plan_tasks_done": active_tasks["done"],
        "chapters": chapters,
        "streak_days": _streak(conn),
        "activity": _activity(conn, 14),
    }


def get_dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    from .plans import _task_dict, sync_plan_progress_if_needed  # lazy import: 避免跨域循环导入
    from .wrongbook import _due_wrong_count  # lazy import: 避免跨域循环导入
    settings = get_settings(conn)
    today = _today()
    sync_plan_progress_if_needed(conn)
    stats = get_stats(conn)
    cache: dict[str, Any] = {}
    today_tasks = [
        _task_dict(conn, r, cache=cache) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date=? AND p.status='active' ORDER BY t.status='completed', t.priority, t.sort_order", (today,)
        ).fetchall()
    ]
    overdue_tasks = [
        _task_dict(conn, r, cache=cache) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date<? AND t.status='pending' AND p.status='active' ORDER BY t.task_date DESC LIMIT 8", (today,)
        ).fetchall()
    ]
    upcoming = [
        _task_dict(conn, r, cache=cache) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date>? AND t.status='pending' AND p.status='active' ORDER BY t.task_date, t.sort_order LIMIT 8", (today,)
        ).fetchall()
    ]
    recent_attempts = []
    for r in conn.execute(
        "SELECT a.id,a.question_id,a.is_correct,a.score,a.answered_at,q.stem,c.name AS chapter_name FROM attempts a "
        "JOIN questions q ON q.id=a.question_id LEFT JOIN chapters c ON c.id=q.chapter_id ORDER BY a.answered_at DESC, a.id DESC LIMIT 8"
    ).fetchall():
        d = dict(r)
        d["is_correct"] = None if d["is_correct"] is None else bool(d["is_correct"])
        recent_attempts.append(d)
    due_wrong = _due_wrong_count(conn, today)
    return {
        "today": today,
        "settings": settings,
        "countdown": _exam_countdown(conn),
        "stats": stats,
        "today_tasks": today_tasks,
        "overdue_tasks": overdue_tasks,
        "upcoming_tasks": upcoming,
        "recent_attempts": recent_attempts,
        "due_wrong_count": due_wrong,
    }


def sync_import(conn: sqlite3.Connection) -> dict[str, Any]:
    from .importer import import_all
    stats = import_all(conn)
    return stats


def ingest(conn: sqlite3.Connection, bundle: dict[str, Any], label: str = "api-bundle") -> dict[str, Any]:
    from .importer import ingest_bundle
    return ingest_bundle(bundle, conn, label)


def export_json(conn: sqlite3.Connection) -> dict[str, Any]:
    tables = [
        "settings", "chapters", "documents", "knowledge_points", "questions", "papers", "paper_questions",
        "study_plans", "study_phases", "plan_tasks", "quiz_sessions", "session_questions", "attempts", "wrong_book",
        "task_deliverables",
    ]
    out: dict[str, Any] = {"app": APP_NAME, "version": APP_VERSION, "exported_at": now_ts(), "tables": {}}
    for t in tables:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {t}").fetchall()]
        out["tables"][t] = rows
    return out


def backup_database(conn: sqlite3.Connection) -> Path:
    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"study_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return target


__all__ = [
    '_ai_env_key',
    '_ai_host',
    '_ai_host_is_local',
    '_derive_ai_route_name',
    '_ai_routes_table_sql',
    '_mirror_ai_route',
    '_ai_routes_ready',
    '_active_ai_route_row',
    'get_ai_route_config',
    '_public_ai_route',
    'list_ai_routes',
    '_validate_ai_route_data',
    '_check_ai_route_name',
    'create_ai_route',
    'update_ai_route',
    'activate_ai_route',
    'delete_ai_route',
    'get_settings',
    'update_settings',
    '_exam_countdown',
    '_streak',
    '_activity',
    'get_stats',
    'get_dashboard',
    'sync_import',
    'ingest',
    'export_json',
    'backup_database',
]
