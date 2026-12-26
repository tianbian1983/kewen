#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自建中国大陆 IPTV 源
聚合 GitHub 公开列表 -> 严格过滤纯大陆频道 -> 归一化/去重 -> 实测筛活 ->
输出 china.m3u / china.txt / report.json，并同步 Docker 版 iptv-api 配置。

仅依赖 Python 标准库，Windows / NAS / Linux / Docker 均可直接运行。
仅供个人学习与自用，请勿公开分发或商用。
"""

import argparse
import concurrent.futures
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime

import res_probe

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

CCTV_NAMES = {
    "CCTV1": "CCTV-1 综合", "CCTV2": "CCTV-2 财经", "CCTV3": "CCTV-3 综艺",
    "CCTV4": "CCTV-4 中文国际", "CCTV5": "CCTV-5 体育", "CCTV5+": "CCTV-5+ 体育赛事",
    "CCTV6": "CCTV-6 电影", "CCTV7": "CCTV-7 国防军事", "CCTV8": "CCTV-8 电视剧",
    "CCTV9": "CCTV-9 纪录", "CCTV10": "CCTV-10 科教", "CCTV11": "CCTV-11 戏曲",
    "CCTV12": "CCTV-12 社会与法", "CCTV13": "CCTV-13 新闻", "CCTV14": "CCTV-14 少儿",
    "CCTV15": "CCTV-15 音乐", "CCTV16": "CCTV-16 奥林匹克", "CCTV17": "CCTV-17 农业农村",
    "CCTV4K": "CCTV-4K 超高清",
}
CETV_NAMES = {"CETV1": "CETV-1 综合教育", "CETV2": "CETV-2 早间", "CETV3": "CETV-3 少儿", "CETV4": "CETV-4 职业教育"}

BLOCKED_MARKERS = ("[geo-blocked]", "[not 24/7]", "[expired]", "geo-blocked", "not 24/7", "webview://", "{")
CJK = re.compile(r"[\u4e00-\u9fff]")
ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')


def log(msg):
    print(msg, flush=True)


def load_config(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def http_get(url, timeout=20, referer=None, max_bytes=None):
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if max_bytes is None:
            return resp.read(), resp.status, resp.headers.get("Content-Type", "")
        chunks = []
        total = 0
        deadline = time.monotonic() + min(timeout, 2.0)
        while total < max_bytes and time.monotonic() < deadline:
            try:
                chunk = resp.read(min(4096, max_bytes - total))
            except Exception:
                break
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks), resp.status, resp.headers.get("Content-Type", "")


def fetch_source(src):
    """优先联网拉取（带重试），失败时使用本地缓存；成功则刷新缓存。"""
    local = os.path.join(BASE_DIR, src["local"]) if src.get("local") else None
    last_err = None
    for attempt in range(3):
        try:
            data, _, _ = http_get(src["url"], timeout=30)
            text = data.decode("utf-8-sig", errors="replace")
            if "#EXTINF" not in text:
                raise ValueError("返回内容不是播放列表")
            if local:
                os.makedirs(os.path.dirname(local), exist_ok=True)
                with open(local, "w", encoding="utf-8") as f:
                    f.write(text)
            return text, "online"
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
    if local and os.path.exists(local):
        with open(local, encoding="utf-8-sig", errors="replace") as f:
            return f.read(), "cache"
    log(f"  [跳过] {src['name']}: {last_err}")
    return "", "failed"


def parse_m3u(text, source_name, priority):
    entries = []
    pending = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF:"):
            attr_part, _, display = line.partition(",")
            attrs = dict(ATTR_RE.findall(attr_part))
            pending = {"attrs": attrs, "display": display.strip(), "vlc": [], "source": source_name, "priority": priority}
        elif line.startswith("#EXTVLCOPT:") and pending is not None:
            pending["vlc"].append(line)
        elif line and not line.startswith("#"):
            if pending is not None:
                pending["url"] = line
                entries.append(pending)
                pending = None
    return entries


def parse_response_ms(attrs):
    s = attrs.get("response-time", "")
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return 9999
    val = float(m.group(1))
    return val if "ms" in s else val * 1000


def quality_score(name):
    s = name.upper()
    if "4K" in s or "2160" in s:
        return 0
    if "1080" in s or "高清" in s:
        return 1
    if "720" in s:
        return 2
    return 3


def hint_resolution(entry):
    """上游列表自带的清晰度标注（如 best-fan 的 CCTV1[1080][S] / [720]），作为探测失败时的兜底证据。"""
    s = (entry["attrs"].get("tvg-name", "") + " " + entry["display"] + " " + entry["attrs"].get("group-title", "")).upper()
    if re.search(r"\[(720|576|540|406|404|270)\]|\b720P?\b", s):
        return 720
    if re.search(r"\[1080\]|1080P?\b", s):
        return 1080
    return None


def normalize(raw_name):
    """返回 (规范名, 是否包含清晰度标记)"""
    s = raw_name.strip()
    q = quality_score(s)
    s = re.sub(r"\[[^\]]*\]", "", s)
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"（[^）]*）", "", s)
    s = re.sub(r"\s+", "", s)
    m = re.match(r"^CCTV[-]?(\d{1,2})(\+?)(?:4K|超高清)?", s, re.I)
    if m:
        return "CCTV" + m.group(1) + m.group(2), q
    if re.match(r"^CCTV[-]?4K", s, re.I):
        return "CCTV4K", q
    m = re.match(r"^CETV[-]?(\d)", s, re.I)
    if m:
        return "CETV" + m.group(1), q
    s = re.sub(r"(高清|标清|超清|蓝光|HD|SD)$", "", s, flags=re.I)
    return s, q


PROVINCE_PREFIXES = (
    "黑龙江", "内蒙古", "新疆", "宁夏", "广西", "西藏", "北京", "天津", "河北", "山西",
    "辽宁", "吉林", "上海", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
    "湖北", "湖南", "广东", "海南", "重庆", "四川", "贵州", "云南", "陕西", "甘肃", "青海",
)


def canonical_name(raw_name, cfg=None):
    """归一化并统一市级台命名：去掉冗余省份前缀/末尾「频道」，应用人工别名表。"""
    name, q = normalize(raw_name)
    if not name or name.endswith("卫视") or re.match(r"^(CCTV|CETV)", name, re.I):
        return name, q
    for p in PROVINCE_PREFIXES:
        if name.startswith(p) and len(name) > len(p) + 1:
            name = name[len(p):]
            break
    if name.endswith("频道") and len(name) > 5:
        name = name[:-2]
    for k, v in (cfg or {}).get("channel_aliases", {}).items():
        if name == k:
            name = v
            break
    return name, q


def url_key(url):
    """全局地址指纹：忽略 http/https 与末尾斜杠，防止同一路流被分给两个频道名。"""
    return re.sub(r"^https?://", "", url.strip(), flags=re.I).lower().rstrip("/")


def classify(name):
    if re.match(r"^(CCTV|CETV)", name):
        return "央视频道"
    if name.endswith("卫视"):
        return "省级卫视"
    if CJK.search(name):
        return "地方台"
    return "国内其他"


def display_name(name):
    return CCTV_NAMES.get(name) or CETV_NAMES.get(name) or name


def channel_sort_key(name):
    """频道自然排序：CCTV 按数字 1,2,...,17（5+ 紧跟 5），CETV 排在 CCTV 后，其余按数字分段自然序。"""
    m = re.search(r"(cctv|cetv)[-_\s]?(\d+)", name, re.I)
    if m:
        prefix = 0 if m.group(1).upper() == "CCTV" else 1
        plus = 1 if "+" in name[m.end():m.end() + 2] else 0
        return (0, prefix, int(m.group(2)), plus, name)
    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", name.lower()) if p)
    return (1, parts)


def pass_filter(entry, cfg):
    raw = (entry["display"] or entry["attrs"].get("tvg-name") or "").strip()
    group = entry["attrs"].get("group-title", "")
    url = entry["url"]
    hay = (raw + " " + group).lower()

    for marker in BLOCKED_MARKERS:
        if marker in hay or marker in url.lower():
            return False
    for bad in cfg.get("url_blacklist", []):
        if bad.lower() in url.lower():
            return False
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    if cfg["only_mainland"]:
        for g in cfg.get("exclude_groups", []):
            if g.lower() in group.lower():
                return False
        for kw in cfg.get("exclude_keywords", []):
            if kw.lower() in hay:
                return False
        if not (CJK.search(raw) or re.match(r"^(CCTV|CETV)", raw, re.I)):
            return False
    canonical, _ = canonical_name(raw, cfg)
    if not canonical:
        return False
    blacklist = cfg.get("channel_blacklist", [])
    if any(b in raw or b in canonical for b in blacklist):
        return False
    whitelist = cfg.get("channel_whitelist", [])
    if whitelist and not any(w in raw or w in canonical for w in whitelist):
        return False
    return True


def referer_from_vlc(vlc_lines):
    for line in vlc_lines:
        if line.lower().startswith("#extvlcopt:http-referrer="):
            return line.split("=", 1)[1].strip()
    return None


def is_valid_stream(data, ctype, url):
    if not data or len(data) < 16:
        return False
    head = data.lstrip()[:256].lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml", b"<body", b"error", b"{\"", b"not found")):
        return False
    if head.startswith((b"#extm3u", b"#extinf", b"#ext-x-")):
        return True
    if data[:1] == b"G" and (len(data) < 189 or data[188:189] == b"G"):
        return True
    low_ct = ctype.lower()
    if any(k in low_ct for k in ("mpegurl", "mp2t", "octet-stream", "video/", "application/vnd.apple")):
        return len(data) >= 256
    if ".m3u8" in urllib.parse.urlparse(url).path.lower() and len(data) >= 256:
        return True
    return False


def probe_once(url, referer, timeout):
    t0 = time.monotonic()
    headers = {"User-Agent": UA, "Range": "bytes=0-4095", "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        chunks = []
        total = 0
        deadline = time.monotonic() + min(timeout, 1.8)
        while total < 4096 and time.monotonic() < deadline:
            try:
                chunk = resp.read(min(2048, 4096 - total))
            except Exception:
                break
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        data = b"".join(chunks)
        ctype = resp.headers.get("Content-Type", "")
        status = resp.status
    elapsed = int((time.monotonic() - t0) * 1000)
    return is_valid_stream(data, ctype, url), elapsed, status, len(data)


def probe_one(item):
    """实测线路连通性与真实视频分辨率（纯 Python，云端可运行）。"""
    url, referer = item
    for attempt in range(2):
        r = res_probe.detect_stream(url, referer, timeout=PROBE_TIMEOUT)
        if (r["ok"] and r["height"] is not None) or attempt == 1:
            return (url, referer, r["ok"], r["latency_ms"], r["status"], r["bytes"],
                    r["width"], r["height"], r["final_url"])
        time.sleep(0.2)
    return (url, referer, False, 99999, 0, 0, None, None, url)


def allowed_heights(cfg):
    """按优先级返回允许的分辨率，默认 1080P 优先、720P 兜底。"""
    rcfg = cfg.get("resolution", {})
    hs = rcfg.get("target_heights")
    if isinstance(hs, list) and hs:
        return [int(x) for x in hs]
    heights = [int(rcfg.get("target_height", 1080))]
    fb = rcfg.get("fallback_height")
    if fb:
        heights.append(int(fb))
    return heights


def match_height(h, heights, tol):
    """把实测高度归入允许的标准分辨率；不匹配返回 None。"""
    if h is None:
        return None
    h = int(h)
    for t in heights:
        if abs(h - t) <= tol:
            return t
    return None


def is_hd(item, cfg):
    """优先 1080P，无 1080P 时允许 720P；以实测分辨率为准，探测不到时用上游标注兜底。"""
    rcfg = cfg.get("resolution", {})
    heights = allowed_heights(cfg)
    tol = int(rcfg.get("tolerance", 8))
    h = item.get("height")
    if h is not None:
        matched = match_height(h, heights, tol)
        if not matched:
            return False
        min_width = 1280 if matched >= 1080 else 960
        return int(item.get("width") or 0) >= min_width
    return bool(rcfg.get("allow_hint_fallback", True) and item.get("hint_height") in heights)


def build(cfg, do_probe=True):
    t_start = time.monotonic()
    channels = defaultdict(list)
    url_owner = {}
    pins = {k.lower(): v for k, v in cfg.get("url_owner_pins", {}).items()}
    hints = {k.lower(): v for k, v in cfg.get("url_channel_hints", {}).items()}
    stats = {"sources": {}, "raw_entries": 0, "filtered_out": 0, "unique_candidates": 0}

    for src in cfg["sources"]:
        if src.get("enabled", True) is False:
            continue
        text, mode = fetch_source(src)
        if not text:
            stats["sources"][src["name"]] = {"mode": mode, "entries": 0}
            continue
        entries = parse_m3u(text, src["name"], src["priority"])
        stats["sources"][src["name"]] = {"mode": mode, "entries": len(entries)}
        stats["raw_entries"] += len(entries)
        for e in entries:
            if not pass_filter(e, cfg):
                stats["filtered_out"] += 1
                continue
            referer = referer_from_vlc(e["vlc"])
            if referer:
                # txt 格式无法携带 Referer，电视端会请求被拒，直接剔除需特殊请求头的流
                stats["filtered_out"] += 1
                continue
            canonical, q = canonical_name(e["display"] or e["attrs"].get("tvg-name"), cfg)
            ukey = url_key(e["url"])
            # 先查地址归属钉死表（如 G_SHANXI-HQ 实际是陕西卫视）
            forced = next((v for k, v in pins.items() if k in ukey), None)
            if forced:
                canonical = forced
            else:
                # 地址中的拼音线索与上游频道名冲突时，以上游真实流为准
                expected = next((v for k, v in hints.items() if k in ukey), None)
                if expected and canonical != expected:
                    stats["filtered_out"] += 1
                    continue
            # 全局去重：同一路流只允许归属一个频道，避免山西/陕西这类跨频道串台
            if ukey in url_owner and url_owner[ukey] != canonical:
                stats["filtered_out"] += 1
                continue
            url_owner[ukey] = canonical
            hint_h = hint_resolution(e)
            channels[canonical].append({
                "url": e["url"],
                "referer": referer_from_vlc(e["vlc"]),
                "source": src["name"],
                "priority": src["priority"],
                "max_candidates": src.get("max_candidates", cfg["max_candidates_per_channel"]),
                "delay_hint": parse_response_ms(e["attrs"]),
                "quality": q,
                "hint_height": hint_h,
                "score": src["priority"] * 1000 + parse_response_ms(e["attrs"]) + q * 150
                         - (400 if hint_h == 1080 else 150 if hint_h == 720 else 0)
                         + (0 if e["url"].startswith("https://") else 60),
            })
    # 人工抓帧核验过的正确地址置顶，防止上游再次标错（如山西/陕西、CCTV14）
    for canonical, urls in cfg.get("verified_urls", {}).items():
        by_ukey = {url_key(it["url"]): it for it in channels[canonical]}
        for idx, u in enumerate(urls):
            ukey = url_key(u)
            url_owner[ukey] = canonical
            item = by_ukey.get(ukey)
            if item is not None:
                # 上游已存在该地址：升级为核验源，置顶且免探测失败剔除
                item.update({"source": "verified", "referer": None, "score": -10000 + idx,
                             "hint_height": 1080, "max_candidates": cfg["max_candidates_per_channel"]})
            else:
                item = {
                    "url": u, "referer": None, "source": "verified", "priority": -1,
                    "max_candidates": cfg["max_candidates_per_channel"], "delay_hint": 100,
                    "quality": 0, "hint_height": 1080, "score": -10000 + idx,
                }
                channels[canonical].append(item)
                by_ukey[ukey] = item
    stats["unique_candidates"] = sum(len(v) for v in channels.values())
    log(f"过滤后得到 {len(channels)} 个大陆频道，{stats['unique_candidates']} 条候选线路（全局去重后 {len(url_owner)} 条独立流）")

    # 按来源分别限定候选数量，再合并取前 N 条实测
    to_probe = {}
    for name, items in channels.items():
        by_source = defaultdict(list)
        for it in items:
            by_source[it["source"]].append(it)
        merged = []
        for _, group in by_source.items():
            group.sort(key=lambda x: x["score"])
            merged.extend(group[:group[0]["max_candidates"]])
        merged.sort(key=lambda x: x["score"])
        selected = merged[:cfg["max_candidates_per_channel"]]
        for it in selected:
            to_probe[(it["url"], it["referer"])] = True
        channels[name] = selected
    probe_list = list(to_probe.keys())
    log(f"待实测线路 {len(probe_list)} 条（并发 {cfg['probe']['workers']}，超时 {cfg['probe']['timeout']}s）")

    probe_results = {}
    if do_probe and cfg["probe"]["enabled"]:
        global PROBE_TIMEOUT
        PROBE_TIMEOUT = cfg["probe"]["timeout"]
        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg["probe"]["workers"]) as pool:
            for url, referer, ok, elapsed, status, size, width, height, final_url in pool.map(probe_one, probe_list):
                probe_results[(url, referer)] = (ok, elapsed, status, size, width, height, final_url)
                done += 1
                if done % 200 == 0:
                    log(f"  已测 {done}/{len(probe_list)}")

    heights = allowed_heights(cfg)
    tol = int(cfg.get("resolution", {}).get("tolerance", 8))
    probe_fail = probe_unknown = probe_non_hd = 0
    probe_by_height = defaultdict(int)
    for ok, elapsed, status, size, width, height, final_url in probe_results.values():
        if not ok:
            probe_fail += 1
        elif height is None:
            probe_unknown += 1
        else:
            m = match_height(height, heights, tol)
            if m:
                probe_by_height[m] += 1
            else:
                probe_non_hd += 1
    stats["probe_breakdown"] = {"ok_1080": probe_by_height.get(1080, 0),
                                "ok_720": probe_by_height.get(720, 0),
                                "non_hd": probe_non_hd,
                                "unknown_res": probe_unknown, "failed": probe_fail}

    result = {}
    verified = hint_only = 0
    verified_by_height = defaultdict(int)
    for name, items in channels.items():
        valid = []
        for it in items:
            ok, elapsed, status, size, width, height, final_url = probe_results.get(
                (it["url"], it["referer"]), (True, it["delay_hint"], 200, 0, None, None, it["url"]))
            if ok or not do_probe or it.get("source") == "verified":
                cand = {**it, "latency": elapsed, "status": status, "bytes": size,
                        "width": width, "height": height, "out_url": final_url}
                if it.get("source") == "verified" or is_hd(cand, cfg):
                    valid.append(cand)
                    if height is not None:
                        verified += 1
                        verified_by_height[match_height(height, heights, tol)] += 1
                    else:
                        hint_only += 1

        def rank(x):
            m = match_height(x.get("height"), heights, tol)
            if m is None:
                m = x.get("hint_height")
            tier = heights.index(m) if m in heights else len(heights)
            # 人工抓帧核验过的地址固定置顶，不受上游探测波动影响
            if x.get("source") == "verified":
                return (-1, 0, x["latency"], x["quality"])
            return (tier, 0 if x.get("height") is not None else 1, x["latency"], x["quality"])

        valid.sort(key=rank)
        if valid:
            # 频道内也按去协议指纹去重，避免 http/https 同路流占掉备用位
            seen_ch, dedup = set(), []
            for x in valid:
                k = url_key(x.get("out_url") or x["url"])
                if k in seen_ch:
                    continue
                seen_ch.add(k)
                dedup.append(x)
            result[name] = dedup[:cfg["max_urls_per_channel"]]
    result = dict(sorted(result.items(), key=lambda kv: ({"央视频道": 0, "省级卫视": 1, "地方台": 2, "国内其他": 3}[classify(kv[0])], channel_sort_key(kv[0]))))

    out_dir = os.path.join(BASE_DIR, cfg["output_dir"])
    os.makedirs(out_dir, exist_ok=True)
    write_outputs(result, cfg, out_dir)

    alive = sum(len(v) for v in result.values())
    groups = defaultdict(int)
    for name in result:
        groups[classify(name)] += 1
    stats.update({
        "channels_alive": len(result),
        "urls_alive": alive,
        "groups": dict(groups),
        "resolution_filter": "1080p_prefer_720p_fallback",
        "verified_1080p_urls": verified_by_height.get(1080, 0),
        "verified_720p_urls": verified_by_height.get(720, 0),
        "hint_only_hd_urls": hint_only,
        "merge_sources": bool(cfg.get("merge_sources", True)),
        "elapsed_sec": round(time.monotonic() - t_start, 1),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "probe_enabled": bool(do_probe and cfg["probe"]["enabled"]),
    })
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    log(f"完成：{len(result)} 个高清频道 / {alive} 条可用线路（实测 1080P {verified_by_height.get(1080, 0)}、实测 720P {verified_by_height.get(720, 0)}、标注兜底 {hint_only}），耗时 {stats['elapsed_sec']}s")
    log(f"输出目录：{out_dir}")
    return stats


def write_outputs(result, cfg, out_dir):
    epg_url = cfg["epg_url"]
    logo_base = cfg["logo_base"]
    head = f'#EXTM3U x-tvg-url="{epg_url}" url-tvg="{epg_url}"'
    m3u_lines = [head]
    flat_lines = [head]
    txt_lines = []
    demo_lines = []

    # 顶部「常看频道」：按配置顺序把常看台复制置顶，原分类分组保持不变
    by_display = {display_name(k): k for k in result}
    fav_items = []
    for key in cfg.get("favorite_channels", []):
        k = key if key in result else by_display.get(key)
        if k and k not in [x[0] for x in fav_items]:
            fav_items.append((k, result[k]))

    groups = [("常看频道", fav_items)] + [
        (g, [(k, result[k]) for k in result if classify(k) == g])
        for g in ("央视频道", "省级卫视", "地方台", "国内其他")
    ]

    for group, channels_in_group in groups:
        if not channels_in_group:
            continue
        txt_lines.append(f"{group},#genre#")
        demo_lines.append(f"{group},#genre#")
        for name, items in channels_in_group:
            disp = display_name(name)
            logo = logo_base + urllib.parse.quote(name) + ".png"
            extinf = (f'#EXTINF:-1 tvg-id="{name}" tvg-name="{name}" tvg-logo="{logo}" '
                      f'group-title="{group}",{disp}')
            for it in items:
                u = it.get("out_url") or it["url"]
                # m3u 标准「一条 #EXTINF 对一条地址」，影视仓按同名自动合并备用源
                m3u_lines.append(extinf)
                flat_lines.append(extinf)
                m3u_lines.append(u)
                flat_lines.append(u)
                # txt 同名多行（影视仓标准多备用源格式），不用 # 拼接，避免被当成 URL 片段
                txt_lines.append(disp + "," + u)
            demo_lines.append(name)

    m3u_path = os.path.join(out_dir, "china.m3u")
    with open(m3u_path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(m3u_lines) + "\n")
    with open(os.path.join(out_dir, "china_flat.m3u"), "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(flat_lines) + "\n")
    with open(os.path.join(out_dir, "china.txt"), "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(txt_lines) + "\n")

    # 同步 Docker 版 iptv-api 配置（使用逐条线路格式以兼容其解析器）
    docker_cfg = os.path.join(BASE_DIR, "docker", "config")
    if os.path.isdir(docker_cfg):
        local_dir = os.path.join(docker_cfg, "local")
        os.makedirs(local_dir, exist_ok=True)
        with open(os.path.join(local_dir, "china.m3u"), "w", encoding="utf-8-sig", newline="\n") as f:
            f.write("\n".join(flat_lines) + "\n")
        with open(os.path.join(docker_cfg, "demo.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(demo_lines) + "\n")
        with open(os.path.join(docker_cfg, "subscribe.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(cfg.get("subscribe_urls_for_docker", [])) + "\n")
        with open(os.path.join(docker_cfg, "epg.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write(epg_url + "\n")
        log("已同步 Docker 配置（demo.txt / subscribe.txt / epg.txt / local/china.m3u）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="自建中国大陆 IPTV 源")
    ap.add_argument("--config", default=os.path.join(BASE_DIR, "config.json"))
    ap.add_argument("--no-probe", action="store_true", help="跳过连通性实测，仅做聚合与过滤")
    ap.add_argument("--province", default="", help="本省名称，用于优先排序（如 广东）")
    ap.add_argument("--isp", default="", help="运营商关键词，用于优先排序（如 电信）")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.province:
        cfg["province"] = args.province
    if args.isp:
        cfg["isp"] = args.isp
    build(cfg, do_probe=not args.no_probe)
