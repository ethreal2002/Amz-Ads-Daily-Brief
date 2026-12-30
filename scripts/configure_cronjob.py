# -*- coding: utf-8 -*-
"""用 cron-job.org REST API 配置每日定时触发 GitHub Actions（仅 Python 标准库）。

链路：cron-job.org → POST GitHub workflow_dispatch API → .github/workflows/daily_brief.yml

所需环境变量（均为密钥，不要写入仓库）：
  CRONJOB_API_KEY : cron-job.org Console → Settings → API Keys 生成的 API key
  GITHUB_PAT      : GitHub Fine-grained PAT，仅授权本仓库 Actions: Read and write

用法：
  python scripts/configure_cronjob.py --dry-run                  # 预览将创建的任务配置（密钥打码）
  python scripts/configure_cronjob.py --time 10:00               # 按北京时间每天 10:00 创建/更新任务
  python scripts/configure_cronjob.py --test-dispatch            # 仅测试 GitHub PAT 能否触发 workflow
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CJO_API = "https://api.cron-job.org"


def load_cfg() -> dict:
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as fp:
        return json.load(fp)


def api(method: str, path: str, api_key: str, body: dict | None = None) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Authorization": "Bearer " + api_key}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(CJO_API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"cron-job.org API {method} {path} 失败: HTTP {exc.code} {detail}") from exc


def dispatch_url(cfg: dict) -> str:
    w = cfg["github_workflow"]
    return f"https://api.github.com/repos/{w['owner']}/{w['repo']}/actions/workflows/{w['file']}/dispatches"


def build_job(cfg: dict, pat: str, hour: int, minute: int) -> dict:
    """构造 cron-job.org Job 对象；requestMethod=1 表示 POST。"""
    c = cfg["cronjob"]
    return {
        "enabled": True,
        "title": c["title"],
        "saveResponses": True,
        "url": dispatch_url(cfg),
        "requestMethod": 1,
        "extendedData": {
            "headers": {
                "Authorization": "Bearer " + pat,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
            "body": json.dumps({"ref": cfg["github_workflow"]["ref"]}, separators=(",", ":")),
        },
        "schedule": {
            "timezone": c["timezone"],
            "expiresAt": 0,
            "hours": [hour],
            "minutes": [minute],
            "mdays": [-1],
            "months": [-1],
            "wdays": [-1],
        },
    }


def mask_secrets(obj):
    if isinstance(obj, dict):
        return {k: ("Bearer ***" if k == "Authorization" and isinstance(v, str) and v.startswith("Bearer ") else mask_secrets(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_secrets(x) for x in obj]
    return obj


def test_dispatch(cfg: dict, pat: str) -> None:
    req = urllib.request.Request(
        dispatch_url(cfg),
        data=json.dumps({"ref": cfg["github_workflow"]["ref"]}).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + pat,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"[TEST] GitHub workflow_dispatch 触发成功: HTTP {resp.status}（204 表示已入队）", flush=True)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub workflow_dispatch 触发失败: HTTP {exc.code} {detail}") from exc


def main() -> None:
    ap = argparse.ArgumentParser(description="配置 cron-job.org 定时触发 GitHub Actions")
    ap.add_argument("--time", help="北京时间每日执行时刻 HH:MM，默认取 config.json 中 cronjob.hour/minute")
    ap.add_argument("--dry-run", action="store_true", help="仅打印将提交的任务配置，密钥打码")
    ap.add_argument("--test-dispatch", action="store_true", help="仅测试 GitHub PAT 能否触发 workflow")
    args = ap.parse_args()

    cfg = load_cfg()
    c = cfg["cronjob"]
    hour, minute = c["hour"], c["minute"]
    if args.time:
        parts = args.time.split(":")
        if len(parts) != 2:
            raise RuntimeError("--time 格式应为 HH:MM")
        hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RuntimeError(f"无效执行时刻 {hour}:{minute}")

    pat = (os.environ.get("GITHUB_PAT") or "").strip().strip("\"'")
    if args.test_dispatch:
        if not pat:
            raise RuntimeError("缺少环境变量 GITHUB_PAT")
        test_dispatch(cfg, pat)
        return

    api_key = (os.environ.get("CRONJOB_API_KEY") or "").strip().strip("\"'")
    if not api_key or not pat:
        raise RuntimeError("缺少环境变量 CRONJOB_API_KEY 或 GITHUB_PAT（不要写入仓库文件）")

    job = build_job(cfg, pat, hour, minute)
    if args.dry_run:
        print(json.dumps({"job": mask_secrets(job)}, ensure_ascii=False, indent=2))
        return

    existing = api("GET", "/jobs", api_key)
    matches = [j for j in existing.get("jobs", []) if j.get("title") == c["title"]]
    if matches:
        job_id = matches[0]["jobId"]
        api("PATCH", f"/jobs/{job_id}", api_key, {"job": job})
        print(f"[CJO] 已更新任务 {job_id}「{c['title']}」，每日 {c['timezone']} {hour:02d}:{minute:02d}", flush=True)
    else:
        res = api("PUT", "/jobs", api_key, {"job": job})
        print(f"[CJO] 已创建任务 {res.get('jobId')}「{c['title']}」，每日 {c['timezone']} {hour:02d}:{minute:02d}", flush=True)
    print(f"[CJO] 目标 URL: {dispatch_url(cfg)}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{type(exc).__name__}: {exc}", file=sys.stderr)
        raise
