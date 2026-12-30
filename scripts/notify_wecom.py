# -*- coding: utf-8 -*-
"""把每日播报在线 HTML 链接推送到企微群机器人（仅 Python 标准库）。

只发送一条纯链接文本消息，不含文字说明、不上传可下载文件：
  msgtype: text, text.content = <在线 HTML URL>

在线地址优先级：
  1) 环境变量 ONLINE_HTML_URL（config.json 中 wecom.online_html_url_env）
  2) config.json 中 wecom.online_html_url

鉴权（GitHub Secrets）：
  WECHAT_BOT_KEY : 机器人 key（自动拼成 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<key>）
                   兼容直接填完整 webhook URL；另可选 WECHAT_BOT_WEBHOOK
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def resolve_webhook(cfg: dict) -> str:
    """返回企微机器人 send_url。"""
    w = cfg["wecom"]
    key_raw = (os.environ.get(w["key_env"]) or "").strip().strip("\"'")
    url_raw = (os.environ.get(w["url_env"]) or "").strip().strip("\"'")
    if url_raw:
        if not url_raw.startswith("https://qyapi.weixin.qq.com/"):
            raise RuntimeError(f"{w['url_env']} 必须是企微机器人 webhook 地址")
        return url_raw
    if key_raw:
        return key_raw if key_raw.startswith("https://qyapi.weixin.qq.com/") else f"{w['send_api']}?key={key_raw}"
    raise RuntimeError(
        f"缺少企微机器人配置：请设置 GitHub Secret {w['key_env']}（机器人 Webhook 中 key= 后的字符串，"
        f"或完整 webhook URL）"
    )


def resolve_online_url(cfg: dict) -> str:
    """返回可在线打开的 HTML 页面地址。"""
    w = cfg["wecom"]
    env_name = w.get("online_html_url_env", "ONLINE_HTML_URL")
    url = (os.environ.get(env_name) or "").strip().strip("\"'") or (w.get("online_html_url") or "").strip()
    if not url:
        raise RuntimeError(f"缺少在线 HTML 地址：请设置 {env_name} 或 config.json 中 wecom.online_html_url")
    if not url.startswith(("http://", "https://")):
        raise RuntimeError(f"在线 HTML 地址必须以 http:// 或 https:// 开头: {url}")
    return url


def post_json(url: str, payload: dict) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if result.get("errcode") != 0:
        raise RuntimeError(f"企微机器人推送失败: errcode={result.get('errcode')} errmsg={result.get('errmsg')}")
    return result


def send_from_meta(cfg: dict, meta: dict, html_path: str = "") -> None:
    """向企微群发送一条仅含在线 HTML 链接的消息。"""
    send_url = resolve_webhook(cfg)
    online_url = resolve_online_url(cfg)
    post_json(send_url, {"msgtype": "text", "text": {"content": online_url}})
    print(f"[WECOM] 已推送在线 HTML 链接: {online_url}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="推送在线 HTML 链接到企微群机器人")
    ap.add_argument("--html", default=os.path.join(ROOT, "output", "Oclip_每日播报_小时级广告位.html"))
    ap.add_argument("--meta", default=os.path.join(ROOT, "output", "brief_meta.json"))
    args = ap.parse_args()
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as fp:
        cfg = json.load(fp)
    meta = {}
    if os.path.exists(args.meta):
        with open(args.meta, encoding="utf-8") as fp:
            meta = json.load(fp)
    send_from_meta(cfg, meta, args.html)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{type(exc).__name__}: {exc}", file=sys.stderr)
        raise
