# -*- coding: utf-8 -*-
"""每日播报主流程：西柚拉数 → 广告活动名匹配 → 图片落地为静态文件 → 生成轻量 HTML 看板。

用法：
  python scripts/build_brief.py                 # 自动探测西柚最新可用日期
  python scripts/build_brief.py --date 2026-12-29
  python scripts/build_brief.py --no-notify     # 仅生成文件，不推送企微

环境变量：
  XYDC_MCP_KEY        (必需) 西柚洞察 MCP Bearer Token
  WECHAT_BOT_KEY      (推送时必需) 企微机器人 key 或完整 webhook URL
  LINGXING_MCP_KEY    (可选) 领星 ERP MCP X-Mcp-Key
  WECHAT_BOT_WEBHOOK  (可选) 企微机器人完整 webhook URL
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import lingxing_client
import xydc_client


def load_json(path: str, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def parse_slots(raw: dict[str, dict | None], cfg: dict, campaign_map: dict[str, str]):
    """把西柚放映机原始响应整理成看板所需的按 页 / 类型 / 小时 / 位次 结构。"""
    keywords = cfg["keywords"]
    pages_tuple = tuple(cfg["pages"])
    types = tuple(cfg["ad_types"])
    sp_ranks = cfg["sp_ranks"]
    hours = cfg["hours"]

    products: dict[str, dict] = {}
    slots: dict[str, dict | None] = {}
    missing = []
    for kw in keywords:
        d = raw.get(kw)
        if not d or not d.get("positions"):
            slots[kw] = None
            missing.append(kw)
            continue
        for p in d.get("products", []):
            a = p.get("asin")
            if a:
                products[a] = {"i": p.get("imageUrl"), "t": p.get("title")}
        pages = {}
        for pg in pages_tuple:
            pages[str(pg)] = {
                "sp": {str(h): {str(r): [] for r in range(1, sp_ranks + 1)} for h in range(hours)},
                "sb": {str(h): [] for h in range(hours)},
                "sbv": {str(h): [] for h in range(hours)},
            }
        for pos in d.get("positions", []):
            typ = pos.get("position")
            if typ not in types:
                continue
            for hd in pos.get("distribution", []):
                try:
                    hi = int(hd["hour"])
                except (TypeError, ValueError):
                    continue
                if not (0 <= hi < hours):
                    continue
                h = str(hi)
                for ent in hd.get("entities", []):
                    pg = ent.get("page")
                    if pg not in pages_tuple:
                        continue
                    if typ == "sp":
                        r = ent.get("pageRank")
                        if not isinstance(r, int) or not (1 <= r <= sp_ranks):
                            continue
                        target = pages[str(pg)]["sp"][h][str(r)]
                    else:
                        target = pages[str(pg)][typ][h]
                    for a in ent.get("asins", []):
                        cid = a.get("campaignId")
                        asin = a.get("asin")
                        # 与既有口径一致：两份 Excel 找不到广告活动名则置空，不回退西柚匿名活动名
                        target.append({"a": asin, "c": cid, "n": campaign_map.get(str(cid), "") if cid else ""})
        slots[kw] = {"date": d.get("reportDate"), "pages": pages}

    used = set()
    for s in slots.values():
        if not s:
            continue
        for pg in s["pages"].values():
            for typ in types:
                for bucket in pg[typ].values():
                    if typ == "sp":
                        for lst in bucket.values():
                            used.update(x["a"] for x in lst if x["a"])
                    else:
                        used.update(x["a"] for x in bucket if x["a"])
    print(f"[PARSE] 有数据关键词 {len(keywords) - len(missing)}/{len(keywords)}，涉及 ASIN {len(used)}", flush=True)
    if missing:
        print(f"[PARSE] 无数据关键词: {', '.join(missing)}", flush=True)
    return slots, products, used


def embed_images(used: set[str], products: dict[str, dict], cfg: dict) -> dict[str, str]:
    """商品图落地为 output/images/<ASIN>.<ext>，HTML 仅存相对路径，避免单文件过大导致在线加载慢。"""
    cache_dir = os.path.join(ROOT, cfg["image_cache_dir"])
    out_img_dir = os.path.join(ROOT, "output", "images")
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_img_dir, exist_ok=True)

    def fetch(asin: str) -> tuple[str, str]:
        cached = None
        for ext in (".jpg", ".png", ".webp"):
            p = os.path.join(cache_dir, asin + ext)
            if os.path.exists(p) and os.path.getsize(p) > 100:
                cached = (ext, p)
                break
        if cached is None:
            url = products.get(asin, {}).get("i")
            if not url:
                return asin, ""
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read()
                if len(raw) < 100:
                    return asin, url
                ext = ".png" if raw[:4] == b"\x89PNG" else ".jpg"
                p = os.path.join(cache_dir, asin + ext)
                with open(p, "wb") as fp:
                    fp.write(raw)
                cached = (ext, p)
            except Exception as exc:
                print(f"[IMG] {asin} 下载失败({type(exc).__name__})，回退外链", flush=True)
                return asin, url
        ext, p = cached
        dst = os.path.join(out_img_dir, asin + ext)
        if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(p):
            with open(p, "rb") as src, open(dst, "wb") as tgt:
                tgt.write(src.read())
        return asin, "images/" + asin + ext

    imgs: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for asin, val in ex.map(fetch, sorted(used)):
            imgs[asin] = val
    local = sum(1 for v in imgs.values() if v.startswith("images/"))
    print(f"[IMG] 落地 {local}/{len(used)} 张商品图到 output/images/", flush=True)
    return imgs


def build_legend(parents: list[dict]) -> str:
    return '<span>本品高亮（仅 Oclip 系列）：</span>' + "".join(
        f'<span><i style="background:{p["bg"]};border-left:3px solid {p["bar"]}"></i>'
        f'{p["label"]}（{p["asin"]}）</span>'
        for p in parents
    )


def summary_stats(data: dict, used: set[str]) -> dict:
    own = data["own"]
    own_sp = 0
    own_list = 0
    sp_records = 0
    sb_records = 0
    sbv_records = 0
    for kw, s in data["slots"].items():
        if not s:
            continue
        for pg in s["pages"].values():
            for h, ranks in pg["sp"].items():
                for lst in ranks.values():
                    sp_records += len(lst)
                    own_sp += sum(1 for x in lst if x["a"] in own)
            for typ, key in (("sb", "sb_records"), ("sbv", "sbv_records")):
                arr = [x for lst in pg[typ].values() for x in lst]
                if typ == "sb":
                    sb_records += len(arr)
                else:
                    sbv_records += len(arr)
                own_list += sum(1 for x in arr if x["a"] in own)
    return {
        "date": data["date"],
        "keywords": len(data["keywords"]),
        "keywords_with_data": sum(1 for v in data["slots"].values() if v),
        "asin_count": len(used),
        "sp_records": sp_records,
        "sb_records": sb_records,
        "sbv_records": sbv_records,
        "own_sp_cells": own_sp,
        "own_list_records": own_list,
        "html_name": f"Oclip_每日播报_{data['date']}.html",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="生成亚马逊 Oclip 广告位每日播报 HTML")
    ap.add_argument("--date", help="指定报告日期 YYYY-MM-DD；默认自动探测西柚最新可用日")
    ap.add_argument("--no-lingxing", action="store_true", help="跳过可选领星拉取")
    ap.add_argument("--no-notify", action="store_true", help="仅生成文件，不推送企微")
    args = ap.parse_args()

    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as fp:
        cfg = json.load(fp)
    own = load_json(os.path.join(ROOT, "data/own_asins.json"), {})
    campaign_map = load_json(os.path.join(ROOT, "data/campaign_names.json"), {})
    assert len(own) == 23, f"本品 ASIN 映射应为 23 条，实际 {len(own)}"

    client = xydc_client.build_client(cfg)
    if args.date:
        date = args.date
        first = xydc_client._call_replay(client, cfg, cfg["keywords"][0], date)
        if not xydc_client._valid_snapshot(first):
            raise RuntimeError(f"指定日期 {date} 无可用放映机数据")
    else:
        date, first = xydc_client.latest_available_date(client, cfg)
    raw = xydc_client.fetch_replay(client, cfg, date, first)

    slots, products, used = parse_slots(raw, cfg, campaign_map)
    imgs = embed_images(used, products, cfg)

    data = {"date": date, "keywords": cfg["keywords"], "slots": slots, "imgs": imgs, "own": own}
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(ROOT, "templates/dashboard.html"), encoding="utf-8") as fp:
        tpl = fp.read()
    html = (tpl.replace("__DATE__", date)
               .replace("__LEGEND__", build_legend(cfg["parents"]))
               .replace("__PAYLOAD__", payload))

    out_dir = os.path.join(ROOT, "output")
    os.makedirs(out_dir, exist_ok=True)
    html_path = os.path.join(out_dir, f"Oclip_每日播报_{date}.html")
    with open(html_path, "w", encoding="utf-8") as fp:
        fp.write(html)
    # 固定别名，便于企微附件与 Actions artifact 使用
    latest_path = os.path.join(out_dir, "Oclip_每日播报_小时级广告位.html")
    with open(latest_path, "w", encoding="utf-8") as fp:
        fp.write(html)

    meta = summary_stats(data, used)
    with open(os.path.join(out_dir, "brief_meta.json"), "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=2)
    print(f"[BUILD] 已生成 {html_path} ({round(len(html.encode('utf-8')) / 1024)} KB)", flush=True)
    print(f"[BUILD] 摘要: {json.dumps(meta, ensure_ascii=False)}", flush=True)

    if not args.no_lingxing:
        lingxing_client.optional_snapshot(cfg, date, os.path.join(out_dir, "lingxing_campaigns.json"))

    if not args.no_notify:
        import notify_wecom
        notify_wecom.send_from_meta(cfg, meta, html_path)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{type(exc).__name__}: {exc}", file=sys.stderr)
        raise
