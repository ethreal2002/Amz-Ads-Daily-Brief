# -*- coding: utf-8 -*-
"""西柚洞察 MCP 广告放映机拉取逻辑（仅 Python 标准库）。

环境变量：
  XYDC_MCP_KEY : GitHub Secret，mcp_xxx 形式的 Bearer Token（也兼容 "Bearer mcp_xxx"）

接口：get_keyword_advertising_replay(keyword, country, report_date)
返回每个关键词指定日期 0–23 时的 SP / SB / SBV / SOR 广告位快照，
包含商品图片、标题、价格以及广告活动 ID / 名称。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from mcp_client import MCPClient

DATE_RANGE_RE = re.compile(r"至\s*(\d{4}-\d{2}-\d{2})")


def build_client(cfg: dict[str, Any]) -> MCPClient:
    x = cfg["xydc"]
    key = (os.environ.get(x["key_env"]) or "").strip().strip("\"'")
    if not key:
        raise RuntimeError(f"缺少环境变量 / GitHub Secret {x['key_env']}")
    auth = key if key.lower().startswith("bearer ") else f"Bearer {key}"
    return MCPClient(x["endpoint"], {"Authorization": auth}, timeout=120, retries=3)


def _valid_snapshot(payload: Any) -> bool:
    return isinstance(payload, dict) and not payload.get("error") and isinstance(payload.get("positions"), list) and bool(payload["positions"])


def _latest_from_notice(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for field in ("dateRangeNotice", "message", "actionable_next_step"):
        text = payload.get(field) or (payload.get("data") or {}).get(field) if isinstance(payload.get("data"), dict) else payload.get(field)
        if isinstance(text, str):
            m = DATE_RANGE_RE.search(text)
            if m:
                return m.group(1)
    return None


def _call_replay(client: MCPClient, cfg: dict[str, Any], keyword: str, date: str) -> Any:
    x = cfg["xydc"]
    arguments = {
        "keyword": keyword,
        "country": cfg["country"],
        "report_date": date,
        "intent_summary": "获取该词当日各小时 SP/SB/SBV 广告位快照",
        "user_task": x["user_task"],
    }
    payload, _is_error = client.call_tool(x["tool"], arguments, timeout=150)
    # 西柚工具返回 {"cost_credits":..., "status":200, "data":{...}}，统一取 data 层
    if isinstance(payload, dict):
        inner = payload.get("data")
        if isinstance(inner, dict) and ("positions" in inner or inner.get("error")):
            return inner
    return payload


def latest_available_date(client: MCPClient, cfg: dict[str, Any], start: str | None = None) -> tuple[str, dict[str, Any]]:
    """探测最新有放映机数据的日期；优先用接口 dateRangeNotice 给出的截止日跳转。"""
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date() if not start else dt.date.fromisoformat(start)
    first_kw = cfg["keywords"][0]
    tried: set[str] = set()
    cur = today
    for _ in range(8):
        if cur.isoformat() in tried:
            break
        tried.add(cur.isoformat())
        print(f"[XYDC] 探测日期 {cur.isoformat()} ({first_kw}) ...", flush=True)
        payload = _call_replay(client, cfg, first_kw, cur.isoformat())
        if _valid_snapshot(payload):
            return cur.isoformat(), payload
        notice_date = _latest_from_notice(payload)
        if notice_date:
            print(f"[XYDC] 接口提示最新可用日 {notice_date}", flush=True)
            nd = dt.date.fromisoformat(notice_date)
            if nd.isoformat() not in tried and nd <= today:
                cur = nd
                continue
        cur -= dt.timedelta(days=1)
    raise RuntimeError("西柚广告放映机最近 8 天均无可用数据，请检查 XYDC_MCP_KEY 与接口状态")


def fetch_replay(client: MCPClient, cfg: dict[str, Any], date: str, first_payload: dict[str, Any] | None = None) -> dict[str, dict[str, Any] | None]:
    """拉取全部关键词指定日期的放映机数据；个别词不可用时置 None，不中断整体播报。"""
    keywords = cfg["keywords"]
    todo = [k for k in keywords if not (k == keywords[0] and first_payload and _valid_snapshot(first_payload))]
    out: dict[str, dict[str, Any] | None] = {}
    if keywords[0] and first_payload and _valid_snapshot(first_payload):
        out[keywords[0]] = first_payload

    def worker(k: str) -> tuple[str, dict[str, Any] | None]:
        try:
            payload = _call_replay(client, cfg, k, date)
            if _valid_snapshot(payload):
                return k, payload
            msg = (payload or {}).get("data", {}).get("message") or (payload or {}).get("message")
            print(f"[XYDC] {k} 无可用数据: {msg}", flush=True)
        except Exception as exc:
            print(f"[XYDC] {k} 拉取失败: {type(exc).__name__}: {exc}", flush=True)
        return k, None

    # 低并发避免下游 504
    with ThreadPoolExecutor(max_workers=3) as ex:
        for k, payload in ex.map(worker, todo):
            out[k] = payload

    ok = [k for k, v in out.items() if v]
    print(f"[XYDC] {date} 成功 {len(ok)}/{len(keywords)} 词: {', '.join(ok)}", flush=True)
    if not ok:
        raise RuntimeError("全部关键词均无放映机数据，已终止")
    return out
