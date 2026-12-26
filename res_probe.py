#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库的直播流分辨率探测（用于云端流水线，无需 ffprobe）。

支持：
  - HLS master playlist 的 #EXT-X-STREAM-INF:RESOLUTION=WxH
  - HLS media playlist 的首个 TS 分片（解析 H.264 SPS / HEVC SPS / MPEG-2 序列头）
  - 直连 TS 流
"""

import re
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
START_CODE = re.compile(rb"\x00\x00\x01")
RES_RE = re.compile(r"RESOLUTION\s*=\s*(\d+)x(\d+)", re.I)


class BitReader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def u(self, n):
        v = 0
        for _ in range(n):
            if self.pos >= len(self.data) * 8:
                raise ValueError("bit overflow")
            v = (v << 1) | ((self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v

    def ue(self):
        zeros = 0
        while True:
            if self.u(1) == 1:
                break
            zeros += 1
            if zeros > 32:
                raise ValueError("invalid exp-golomb")
        return ((1 << zeros) - 1) + (self.u(zeros) if zeros else 0)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _remove_epb(nal):
    """去掉 H.264/H.265 NAL 中的防竞争字节 00 00 03。"""
    out = bytearray()
    i = 0
    while i < len(nal):
        if i + 2 < len(nal) and nal[i] == 0 and nal[i + 1] == 0 and nal[i + 2] == 3:
            out.extend(b"\x00\x00")
            i += 3
        else:
            out.append(nal[i])
            i += 1
    return bytes(out)


def parse_h264_sps(nal):
    """nal 为去掉起始码后的 SPS NAL（含 1 字节 NAL header）。"""
    br = BitReader(_remove_epb(nal[1:]))
    profile_idc = br.u(8)
    br.u(8)  # constraint flags
    br.u(8)  # level
    br.ue()  # sps id
    chroma_format_idc = 1
    separate_colour_plane_flag = 0
    if profile_idc in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma_format_idc = br.ue()
        if chroma_format_idc == 3:
            separate_colour_plane_flag = br.u(1)
        br.ue()  # bit_depth_luma_minus8
        br.ue()  # bit_depth_chroma_minus8
        br.u(1)  # qpprime_y_zero_transform_bypass_flag
        if br.u(1):  # seq_scaling_matrix_present_flag
            for i in range(8 if chroma_format_idc != 3 else 12):
                if br.u(1):
                    size = 16 if i < 6 else 64
                    last_scale = next_scale = 8
                    for _ in range(size):
                        if next_scale != 0:
                            delta_scale = br.se()
                            next_scale = (last_scale + delta_scale + 256) % 256
                        if next_scale == 0:
                            next_scale = last_scale
                        last_scale = next_scale
    br.ue()  # log2_max_frame_num_minus4
    poc_type = br.ue()
    if poc_type == 0:
        br.ue()
    elif poc_type == 1:
        br.u(1)
        br.se()
        br.se()
        for _ in range(br.ue()):
            br.se()
    br.ue()  # max_num_ref_frames
    br.u(1)  # gaps_in_frame_num_value_allowed_flag
    w_mbs = br.ue() + 1
    h_map = br.ue() + 1
    frame_mbs_only = br.u(1)
    if not frame_mbs_only:
        br.u(1)  # mb_adaptive_frame_field_flag
    br.u(1)  # direct_8x8_inference_flag
    crop_l = crop_r = crop_t = crop_b = 0
    if br.u(1):
        crop_l, crop_r, crop_t, crop_b = br.ue(), br.ue(), br.ue(), br.ue()
    width = w_mbs * 16
    height = (2 - frame_mbs_only) * h_map * 16
    if crop_l or crop_r or crop_t or crop_b:
        chroma_arr = 0 if separate_colour_plane_flag else chroma_format_idc
        sub_w = 2 if chroma_arr in (1, 2) else 1
        sub_h = 2 if chroma_arr == 1 else 1
        width -= sub_w * (crop_l + crop_r)
        height -= sub_h * (crop_t + crop_b)
    return width, height


def _skip_hevc_rps(br, idx, prev):
    num_delta_pics = br.ue()
    inter_pred = br.u(1) if idx > 0 else 0
    for _ in range(num_delta_pics):
        br.se()
        if inter_pred:
            br.u(1)
    if br.u(1):  # num_negative_pics
        br.ue()
    if br.u(1):  # num_positive_pics
        br.ue()


def parse_hevc_sps(nal):
    br = BitReader(_remove_epb(nal[2:]))
    br.u(2)  # general_profile_space
    br.u(1)  # general_tier_flag
    br.u(5)  # general_profile_idc
    br.u(32)  # compatibility flags
    br.u(48)  # constraint flags
    br.u(8)  # level
    br.ue()  # min_spatial_segmentation_idc
    br.u(2)  # parallelism_type
    br.ue()  # chroma_format_idc
    br.ue()  # bit_depth_luma_minus8
    br.ue()  # bit_depth_chroma_minus8
    br.u(16)  # avg_frame_rate
    br.u(2)  # constant_frame_rate
    br.u(2)  # num_temporal_layers
    br.u(1)  # temporal_id_nested
    num_short = br.ue()
    for i in range(num_short):
        _skip_hevc_rps(br, i, None)
    if br.u(1):  # long_term_ref_pics_present_flag
        for _ in range(br.ue()):
            br.u(1)
            if br.u(1):
                br.u(6)
    if br.u(1):  # sps_temporal_mvp_enabled_flag
        pass
    if br.u(1):  # strong_intra_smoothing_enabled_flag
        pass
    w = br.ue()
    h = br.ue()
    if br.u(1):  # conformance_window_flag
        cl, cr, ct, cb = br.ue(), br.ue(), br.ue(), br.ue()
    else:
        cl = cr = ct = cb = 0
    return w - 2 * cl, h - 2 * ct


def _normalize_wh(wh):
    """SDTV/HDTV 广播常见的 SPS 裁剪误差（如 1084）归一到标准分辨率。"""
    if not wh:
        return None
    w, h = wh
    if 1900 <= w <= 1940 and 1070 <= h <= 1090:
        return 1920, 1080
    if 1260 <= w <= 1300 and 710 <= h <= 730:
        return 1280, 720
    if 710 <= w <= 730 and 570 <= h <= 590:
        return 720, 576
    return wh


def _ts_packets(data):
    """按 188 字节对齐解析 MPEG-TS 包，产出 (pid, pusi, payload)。"""
    n = len(data)
    if n < 188:
        return
    # 自动寻找最佳同步偏移（0~3 及首包 0x47 位置）
    candidates = [0, 1, 2, 3]
    first = data.find(b"G", 0, 188)
    if first >= 0 and first not in candidates:
        candidates.insert(0, first)
    best_off, best_hits = 0, -1
    for off in candidates:
        hits = sum(1 for i in range(off, min(n - 188, off + 188 * 12), 188) if data[i] == 0x47)
        if hits > best_hits:
            best_off, best_hits = off, hits
    if best_hits < 2:
        return
    off = best_off
    while off + 188 <= n:
        if data[off] != 0x47:
            off += 1
            continue
        pusi = (data[off + 1] & 0x40) >> 6
        pid = ((data[off + 1] & 0x1F) << 8) | data[off + 2]
        afc = (data[off + 3] >> 4) & 3
        pos = off + 4
        if afc in (2, 3):
            if pos >= off + 188:
                off += 188
                continue
            pos += 1 + data[pos]
        if afc in (1, 3) and pos < off + 188:
            yield pid, pusi, data[pos:off + 188]
        off += 188


def parse_ts_video_payload(data):
    """通过 PAT/PMT 定位视频 PID 并拼接其 PES 载荷，避免 TS 内其它表的起始码干扰。"""
    pmt_pids = set()
    video_pids = set()
    payloads = []
    for pid, pusi, payload in _ts_packets(data):
        if pid == 0 and pusi and len(payload) >= 8 and payload[0] == 0x00:
            sec_len = ((payload[1] & 0x0F) << 8) | payload[2]
            pos = 8
            end = min(len(payload), 3 + sec_len)
            while pos + 4 <= end:
                pmt_pids.add(((payload[pos + 1] & 0x1F) << 8) | payload[pos + 2])
                pos += 4
        elif pid in pmt_pids and pusi and len(payload) >= 12 and payload[0] == 0x02:
            sec_len = ((payload[1] & 0x0F) << 8) | payload[2]
            prog_info_len = ((payload[8] & 0x0F) << 8) | payload[9]
            pos = 10 + prog_info_len
            end = min(len(payload), 3 + sec_len)
            while pos + 5 <= end:
                stype = payload[pos]
                ep_pid = ((payload[pos + 1] & 0x1F) << 8) | payload[pos + 2]
                es_len = ((payload[pos + 3] & 0x0F) << 8) | payload[pos + 4]
                if stype in (0x02, 0x1B, 0x24):
                    video_pids.add(ep_pid)
                pos += 5 + es_len
        if pid in video_pids:
            payloads.append(payload)
    return b"".join(payloads) if payloads else b""


def parse_resolution_from_bytes(data):
    """从 TS / 裸流字节中解析首个视频分辨率，返回 (width, height) 或 None。"""
    if not data:
        return None
    is_ts = data[:1] == b"G" and (len(data) < 189 or data[188:189] == b"G")
    if is_ts:
        vp = parse_ts_video_payload(data)
        if vp:
            wh = _scan_sps(vp)
            if wh:
                return _normalize_wh(wh)
    return _normalize_wh(_scan_sps(data))


def _scan_sps(data):
    for m in START_CODE.finditer(data):
        p = m.end()
        if p >= len(data):
            continue
        nal_type = data[p] & 0x1F
        if data[p] & 0x80:
            continue
        # H.264 SPS
        if nal_type == 7:
            end = data.find(b"\x00\x00\x01", p + 1)
            nal = data[p:end if end > 0 else min(len(data), p + 512)]
            try:
                wh = parse_h264_sps(nal)
                if 160 <= wh[0] <= 7680 and 90 <= wh[1] <= 4320:
                    return wh
            except Exception:
                continue
        # HEVC SPS (2 字节 NAL header: (b0>>1)&0x3F == 33)
        elif nal_type == 0x26 and p + 1 < len(data):
            if (data[p + 1] >> 1) & 0x3F == 33:
                end = data.find(b"\x00\x00\x01", p + 2)
                nal = data[p - 1:end if end > 0 else min(len(data), p + 1024)]
                try:
                    wh = parse_hevc_sps(nal)
                    if 160 <= wh[0] <= 7680 and 90 <= wh[1] <= 4320:
                        return wh
                except Exception:
                    continue
        # MPEG-2 sequence header
        elif nal_type == 0xB3 and p + 3 < len(data):
            w = (data[p] << 4) | (data[p + 1] >> 4)
            h = ((data[p + 1] & 0x0F) << 8) | data[p + 2]
            if 160 <= w <= 7680 and 90 <= h <= 4320:
                return w, h
    return None


def read_part(url, referer=None, timeout=8, max_bytes=32768):
    headers = {"User-Agent": UA, "Accept": "*/*", "Range": "bytes=0-%d" % (max_bytes - 1)}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes)
        return data, resp.headers.get("Content-Type", ""), resp.status


def _resolve(base, ref):
    return urllib.parse.urljoin(base, ref.strip())


def _playlist_urls(text, base):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(_resolve(base, line))
    return out


def _master_variants(text, base):
    """返回 [(width, height, url)]，来自 #EXT-X-STREAM-INF 的 RESOLUTION。"""
    lines = text.splitlines()
    variants = []
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("#EXT-X-STREAM-INF:"):
            m = RES_RE.search(s)
            if not m:
                continue
            for j in range(i + 1, min(i + 4, len(lines))):
                nxt = lines[j].strip()
                if nxt and not nxt.startswith("#"):
                    variants.append((int(m.group(1)), int(m.group(2)), _resolve(base, nxt)))
                    break
    return variants


def _resolve_media(url, text, referer, timeout, segment_bytes, max_segments, depth, origin_base=None):
    """解析 HLS 播放列表，返回 (实际播放地址, (width, height))；失败返回 (url, None)。"""
    if depth > 3:
        return url, None
    origin_base = origin_base or url
    variants = _master_variants(text, url)
    if variants:
        # 优先 1080P 子流；没有 1080P 时回落 720P
        target = [v for v in variants if 1070 <= v[1] <= 1090]
        if not target:
            target = [v for v in variants if 710 <= v[1] <= 730]
        if not target:
            return url, None
        w, h, sub_url = target[0]
        try:
            sdata, _, _ = read_part(sub_url, referer, timeout, 32768)
            sub_text = sdata.decode("utf-8", errors="replace")
            if sub_text.lstrip().startswith("#EXTM3U"):
                furl, wh = _resolve_media(sub_url, sub_text, referer, timeout,
                                          segment_bytes, max_segments, depth + 1, origin_base)
                if wh:
                    return furl, wh
            # 不信任 master 列表标签上的 RESOLUTION（上游常把 576p 标成 720p），解析不到真实 SPS 就返回 None
            return sub_url, None
        except Exception:
            return url, None
    # 代理型播放列表（如 url.php?id=...）里的相对分片应以原始 .m3u8 路径为基准
    base = origin_base if urllib.parse.urlparse(url).path.lower().endswith(".php") else url
    for seg in _playlist_urls(text, base)[:max_segments]:
        try:
            sbytes, _, _ = read_part(seg, referer, timeout, segment_bytes)
        except Exception:
            continue
        if sbytes.lstrip()[:8].startswith(b"#EXTM3U"):
            furl, wh = _resolve_media(seg, sbytes.decode("utf-8", errors="replace"), referer,
                                      timeout, segment_bytes, max_segments, depth + 1, origin_base)
            if wh:
                return furl, wh
            continue
        wh = parse_resolution_from_bytes(sbytes)
        if wh:
            return url, wh
    return url, None


def detect_stream(url, referer=None, timeout=8, segment_bytes=524288, max_segments=2):
    """探测单条直播流的真实分辨率。

    返回 dict：
      ok: 是否为有效流
      width / height: 解析到的分辨率（可能为 None）
      final_url: 若 master playlist 选择了 1080P（或回落的 720P）子流，返回该子流地址，否则原地址
      status / bytes / latency_ms
    """
    import time
    t0 = time.monotonic()
    try:
        data, ctype, status = read_part(url, referer, timeout, 32768)
    except Exception:
        return {"ok": False, "width": None, "height": None, "final_url": url,
                "status": 0, "bytes": 0, "latency_ms": 99999}

    text = data[:32768].decode("utf-8", errors="replace")
    head = text.lstrip()[:256].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "<body", "error", '{"', "not found")):
        return {"ok": False, "width": None, "height": None, "final_url": url,
                "status": status, "bytes": len(data), "latency_ms": int((time.monotonic() - t0) * 1000)}
    is_m3u = head.startswith("#extm3u")
    is_ts = data[:1] == b"G" and (len(data) < 189 or data[188:189] == b"G")

    result = {"ok": True, "width": None, "height": None, "final_url": url,
              "status": status, "bytes": len(data), "latency_ms": int((time.monotonic() - t0) * 1000)}

    if is_m3u:
        final_url, wh = _resolve_media(url, text, referer, timeout, segment_bytes, max_segments, depth=0)
        result["final_url"] = final_url
        if wh:
            result["width"], result["height"] = wh
        return result

    if is_ts:
        wh = parse_resolution_from_bytes(data)
        if wh:
            result["width"], result["height"] = wh
        return result

    low_ct = ctype.lower()
    if any(k in low_ct for k in ("mpegurl", "mp2t", "octet-stream", "video/", "application/vnd.apple")):
        wh = parse_resolution_from_bytes(data)
        if wh:
            result["width"], result["height"] = wh
        return result
    result["ok"] = len(data) >= 256
    return result
