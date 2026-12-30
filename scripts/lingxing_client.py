# -*- coding: utf-8 -*-
"""领星 ERP MCP 拉取逻辑（仅 Python 标准库，可选启用）。

领星远程 MCP 采用「元工具」架构：
    tools/call(name="action", arguments={"toolId": "...", "params": {...}})
鉴权：请求头 X-Mcp-Key，值来自环境变量 LINGXING_MCP_KEY。

说明：
  - 看板中展示的广告活动名，依据西柚放映机 campaignId（亚马逊 A0... 格式）匹配
    仓库内 data/campaign_names.json（由两份「广告活动名_*.xlsx」导出）；匹配不到置空。
  - 领星 ad_campaign_report 返回的是领星侧数字 campaign_id，与西柚 A0... ID 不同域，
    因此领星模块用于独立拉取广告活动报告快照，作为可选数据补充，不覆盖西柚活动名口径。
  - 未配置 LINGXING_MCP_KEY 时本模块自动跳过，不影响每日播报主流程。
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any

from mcp_client import MCPClient, unwrap_text

OK_CODES = (None, 0, 1, "0", "1", 200, "200")


def _unwrap_business(result: Any) -> Any:
    payload = result
    if isinstance(payload, dict) and "result" in payload and "content" in payload["result"]:
        payload = unwrap_text(payload["result"])
    if not isinstance(payload, dict):
        return payload
    code = payload.get("code")
    if payload.get("success") is False or code not in OK_CODES:
        raise RuntimeError(f"领星接口业务错误 code={code} msg={payload.get('msg')}")
    inner = payload.get("data")
    if isinstance(inner, dict):
        if inner.get("success") is False or inner.get("code") not in OK_CODES:
            raise RuntimeError(f"领星业务数据错误 code={inner.get('code')} msg={inner.get('msg')}")
        if inner.get("approval_ref"):
            raise RuntimeError(f"领星接口触发人工审批 approval_ref={inner['approval_ref']}")
        return inner.get("data", inner)
    return inner


def build_client(cfg: dict[str, Any]) -> MCPClient:
    lx = cfg["lingxing"]
    key = (os.environ.get(lx["key_env"]) or "").strip().strip("\"'")
    if not key:
        raise RuntimeError(f"缺少环境变量 / GitHub Secret {lx['key_env']}")
    return MCPClient(lx["endpoint"], {"X-Mcp-Key": key}, timeout=60, retries=3)


def call_action(client: MCPClient, tool_id: str, params: dict[str, Any]) -> Any:
    payload, _ = client.call_tool("action", {"toolId": tool_id, "params": params}, timeout=90)
    return _unwrap_business(payload)


def fetch_campaign_report(client: MCPClient, cfg: dict[str, Any], date: str, max_pages: int = 10) -> list[dict[str, Any]]:
    """按日拉取领星广告活动报告（自动分页，每页最多 1000 条）。"""
    lx = cfg["lingxing"]
    params = {
        "report_date": f"{date} - {date}",
        "profile_ids": lx["profile_ids"],
        "page": 1,
        "length": 1000,
        "sort_field": "impressions",
        "sort_type": "desc",
    }
    rows: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        params["page"] = page
        data = call_action(client, lx["campaign_tool"], params)
        if not isinstance(data, dict):
            break
        batch = data.get("data") or []
        if not isinstance(batch, list) or not batch:
            break
        rows.extend(x for x in batch if isinstance(x, dict))
        total = int(data.get("recordsFiltered") or len(rows))
        if len(rows) >= total or len(batch) < 1000:
            break
    print(f"[LINGXING] {date} 广告活动报告 {len(rows)} 条", flush=True)
    return rows


def campaign_name_map(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {
        str(r["campaign_id"]).strip(): str(r["name"]).strip()
        for r in rows
        if r.get("campaign_id") and r.get("name")
    }


def optional_snapshot(cfg: dict[str, Any], date: str, out_path: str) -> dict[str, Any]:
    """未配置 LINGXING_MCP_KEY 时跳过；配置则拉取并落盘领星快照。"""
    if not cfg.get("lingxing", {}).get("enabled", False):
        return {}
    if not (os.environ.get(cfg["lingxing"]["key_env"]) or "").strip():
        print(f"[LINGXING] 未配置 {cfg['lingxing']['key_env']}，跳过领星拉取（使用仓库内置活动名映射）", flush=True)
        return {}
    client = build_client(cfg)
    rows = fetch_campaign_report(client, cfg, date)
    result = {"date": date, "count": len(rows), "campaigns": [
        {"campaign_id": r.get("campaign_id"), "name": r.get("name"),
         "ads_type": r.get("ads_type"), "spends": r.get("spends"), "sales": r.get("sales")}
        for r in rows
    ]}
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, separators=(",", ":"))
    print(f"[LINGXING] 已写入 {out_path}", flush=True)
    return result
