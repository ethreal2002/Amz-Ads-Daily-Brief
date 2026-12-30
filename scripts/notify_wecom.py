# -*- coding: utf-8 -*-
"""把每日播报 HTML 静态页面推送到企微群机器人（仅 Python 标准库）。

发送两条消息：
  1) markdown：当日摘要（日期、关键词数、SP/SB/SBV 记录数、本品高亮数）
  2) file    ：上传并发送完整的 HTML 静态看板文件（企微文件上限 20MB）

鉴权（GitHub Secrets）：
  WECHAT_BOT_KEY : 机器人 key（自动拼成 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<key>）
                   兼容直接填完整 webhook URL；另可选 WECHAT_BOT_WEBHOOK
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_MARKDOWN_BYTES = 4096


def resolve_webhook(cfg: dict) -> tuple[str, str]:
    """返回 (send_url, bot_key)。"""
    w = cfg["wecom"]
    key_raw = (os.environ.get(w["key_env"]) or "").strip().strip("\"'")
    url_raw = (os.environ.get(w["url_env"]) or "").strip().strip("\"'")
    if url_raw:
        if not url_raw.startswith("https://qyapi.weixin.qq.com/"):
            raise RuntimeError(f"{w['url_env']} 必须是企微机器人 webhook 地址")
        send_url = url_raw
    elif key_raw:
        send_url = key_raw if key_raw.startswith("https://qyapi.weixin.qq.com/") else f"{w['send_api']}?key={key_raw}"
    else:
        raise RuntimeError(
            f"缺少企微机器人配置：请设置 GitHub Secret {w['key_env']}（机器人 Webhook 中 key= 后的字符串，"
            f"或完整 webhook URL）"
        )
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(send_url).query)
    keys = qs.get("key") or []
    if not keys:
        raise RuntimeError("企微机器人 webhook 地址缺少 key 参数，无法上传文件")
    return send_url, keys[0]


def post_json(url: str, payload: dict) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if result.get("errcode") != 0:
        raise RuntimeError(f"企微机器人推送失败: errcode={result.get('errcode')} errmsg={result.get('errmsg')}")
    return result


def build_markdown(meta: dict) -> str:
    lines = [
        f"## Oclip 广告位每日播报 · {meta['date']}",
        f"> 只看今日（西柚最新可用日）· 按小时查看 · 首页 SP 前 12 名 + SB + SBV",
        "",
        f"**关键词**：{meta['keywords_with_data']}/{meta['keywords']} 个有数据",
        f"**广告位记录**：SP {meta['sp_records']} 条 / SB {meta['sb_records']} 条 / SBV {meta['sbv_records']} 条",
        f"**本品高亮**：SP {meta['own_sp_cells']} 格 / SB+SBV {meta['own_list_records']} 条（按 4 个父 ASIN 分色）",
        f"**涉及 ASIN**：{meta['asin_count']} 个",
        "",
        "完整明细见下方 HTML 附件（可直接在浏览器打开，支持关键词/小时筛选与 1–3 页切换）。",
    ]
    content = "\n".join(lines)
    if len(content.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        raise RuntimeError("企微 markdown 超过 4096 字节上限")
    return content


def upload_file(bot_key: str, file_path: str, upload_api: str) -> str:
    """通过 webhook/upload_media 上传文件，返回 media_id。"""
    with open(file_path, "rb") as fp:
        raw = fp.read()
    if not raw:
        raise RuntimeError(f"HTML 文件为空: {file_path}")
    if len(raw) > MAX_FILE_BYTES:
        raise RuntimeError(f"HTML 文件超过企微 20MB 上限: {len(raw)} bytes")

    boundary = "----WeComBotBoundary7a1b2c3d4e"
    filename = os.path.basename(file_path)
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="media"; filename="{filename}"\r\n'
        f"Content-Type: text/html; charset=utf-8\r\n\r\n"
    ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")

    url = f"{upload_api}?key={bot_key}&type=file"
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if result.get("errcode") != 0 or not result.get("media_id"):
        raise RuntimeError(f"企微文件上传失败: {json.dumps(result, ensure_ascii=False)}")
    return result["media_id"]


def send_from_meta(cfg: dict, meta: dict, html_path: str) -> None:
    send_url, bot_key = resolve_webhook(cfg)
    post_json(send_url, {"msgtype": "markdown", "markdown": {"content": build_markdown(meta)}})
    print("[WECOM] 已推送摘要 markdown", flush=True)
    media_id = upload_file(bot_key, html_path, cfg["wecom"]["upload_api"])
    post_json(send_url, {"msgtype": "file", "file": {"media_id": media_id}})
    print(f"[WECOM] 已推送 HTML 附件 {os.path.basename(html_path)} ({round(os.path.getsize(html_path) / 1024)} KB)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="推送每日播报 HTML 到企微群机器人")
    ap.add_argument("--html", default=os.path.join(ROOT, "output", "Oclip_每日播报_小时级广告位.html"))
    ap.add_argument("--meta", default=os.path.join(ROOT, "output", "brief_meta.json"))
    args = ap.parse_args()
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as fp:
        cfg = json.load(fp)
    with open(args.meta, encoding="utf-8") as fp:
        meta = json.load(fp)
    send_from_meta(cfg, meta, args.html)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{type(exc).__name__}: {exc}", file=sys.stderr)
        raise
