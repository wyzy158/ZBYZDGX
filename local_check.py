#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本机可播校验（local_check.py）

用途
----
GitHub Actions 上的“测速”只是从微软机房发一次 GET，看到 200 就收录；
而你家里宽带能不能播，取决于运营商、地区、是否内网白名单——两者经常完全不同，
所以云端白名单里会出现大量“状态码 200 但一播就死”的源。

这个脚本在你自己的电脑上跑，用你自己的网络做两级校验：
  1) 播放列表能下载，且内容确实是 HLS（#EXTM3U），MP4/FLV/HTML 错误页直接判死；
  2) 真的把第一个分片（.ts/.m4s/子播放列表）下载一段字节，确认不是空壳。

输出 assets/local_alive.txt（格式与 whitelist_auto.txt 一致：耗时ms,频道,地址）。
main.py 检测到该文件存在时，只保留其中的地址作为候选源。

用法
----
    python local_check.py                     # 校验 whitelist_auto.txt 全量
    python local_check.py --limit 300         # 只测前 300 条（先摸底用）
    python local_check.py --source live.txt   # 换成校验其它列表
    python local_check.py --workers 64        # 加并发（默认 48）
    python local_check.py --min-kbps 200      # 要求首包速度不低于 200KB/s
"""

import argparse
import os
import ssl
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

UA = "PostmanRuntime-ApipostRuntime/1.1.0"
PLAYLIST_TIMEOUT = 6
SEGMENT_TIMEOUT = 10
FAKE_MAGIC = (b"ftyp", b"FLV\x01", b"\x1aE\xdf\xa3", b"RIFF")

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def _get(url, timeout, rng=None):
    headers = {"User-Agent": UA}
    if rng:
        headers["Range"] = rng
    req = urllib.request.Request(url, headers=headers)
    started = time.time()
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as resp:
        body = resp.read(200000)
        status = resp.status
    return status, body, (time.time() - started) * 1000


def _abs_url(base, ref):
    if ref.startswith("http"):
        return ref
    p = urlparse(base)
    root = f"{p.scheme}://{p.netloc}"
    if ref.startswith("/"):
        return root + ref
    folder = p.path.rsplit("/", 1)[0] if "/" in p.path else ""
    return f"{root}{folder}/{ref}"


def check_one(url, min_kbps=0, segments=2):
    """返回 (可播bool, 说明str, 耗时ms)。segments>1 时要求连续多段都能下（抓“首段能拉、后面断”的假活源）。"""
    if not url.lower().startswith("http"):
        return False, "非 http 协议", 0
    try:
        status, body, ms = _get(url, PLAYLIST_TIMEOUT)
    except Exception as e:
        return False, f"播放列表失败 {type(e).__name__}", 0
    if status not in (200, 206) or not body:
        return False, f"播放列表 HTTP {status}", 0
    head = body.lstrip()
    if any(m in body[:32] for m in FAKE_MAGIC):
        return False, "返回的是 MP4/FLV 点播文件，不是直播流", ms
    if not head.startswith(b"#EXTM3U"):
        snippet = head[:32].decode("utf-8", "ignore").replace("\n", " ")
        return False, f"不是 m3u8（{snippet!r}）", ms

    text = body.decode("utf-8", "ignore")
    refs = [x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")]
    if not refs:
        return False, "m3u8 里没有分片", ms

    target = refs[0]
    base = url
    if "#EXT-X-STREAM-INF" in text:          # 多码率：先取第一个子播放列表
        try:
            base = _abs_url(url, target)
            st2, b2, _ = _get(base, PLAYLIST_TIMEOUT)
            text2 = b2.decode("utf-8", "ignore")
            refs2 = [x.strip() for x in text2.splitlines() if x.strip() and not x.startswith("#")]
            if not refs2:
                return False, "子播放列表里没有分片", ms
            refs = refs2
        except Exception as e:
            return False, f"子播放列表失败 {type(e).__name__}", ms

    # 连续下 N 段：只要有一段下不来，就判“看着活、实际会断”
    seg_urls = [_abs_url(base, r) for r in refs[: max(1, segments)]]
    seg_ms, total_kb, slowest = 0.0, 0, 0.0
    for i, seg in enumerate(seg_urls, 1):
        try:
            st3, b3, ms3 = _get(seg, SEGMENT_TIMEOUT, rng="bytes=0-131071")
        except Exception as e:
            return False, f"第{i}段下载失败 {type(e).__name__}", ms
        if st3 not in (200, 206) or not b3:
            return False, f"第{i}段 HTTP {st3} 空内容", ms
        if any(m in b3[:32] for m in FAKE_MAGIC):
            return False, f"第{i}段是点播文件", ms
        kb = len(b3) / 1024 / max(ms3 / 1000, 0.001)
        slowest = max(slowest, kb)
        total_kb += len(b3) // 1024
        seg_ms += ms3
    kbps = total_kb / max(seg_ms / 1000, 0.001)
    if min_kbps and kbps < min_kbps:
        return False, f"首包太慢 {kbps:.0f}KB/s", ms
    return True, f"{len(seg_urls)}段 {total_kb}KB {seg_ms:.0f}ms", min(ms * 2, ms + seg_ms) if seg_ms else ms


def read_lines(path):
    """兼容两种行格式：`频道,地址` 和 `耗时ms,频道,地址`。"""
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if "#genre#" in line or "," not in line or "://" not in line:
                continue
            parts = [p.strip() for p in line.split(",")]
            idx = next((i for i, p in enumerate(parts) if "://" in p), None)
            if idx is None:
                continue
            url = parts[idx]
            name = parts[idx - 1] if idx >= 1 else ""
            if url:
                out.append((name, url))
    return out


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=os.path.join(here, "assets/whitelist-blacklist/whitelist_auto.txt"))
    ap.add_argument("--out", default=os.path.join(here, "assets/local_alive.txt"))
    ap.add_argument("--workers", type=int, default=48)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--min-kbps", type=int, default=0)
    ap.add_argument("--host-probe", type=int, default=2,
                    help="先按域名抽测 N 条，整域全灭的直接跳过该域名剩余链接（0=关闭）")
    ap.add_argument("--segments", type=int, default=1,
                    help="连续下载几段才算活；默认 1，设 2 可抓“首段能拉、后面断”的假活源（全量耗时约翻 5 倍）")
    args = ap.parse_args()

    if not os.path.exists(args.source):
        sys.exit(f"源文件不存在: {args.source}")
    rows = read_lines(args.source)
    if args.limit:
        rows = rows[: args.limit]
    print(f"[LOCAL] 待校验 {len(rows)} 条，并发 {args.workers}，源: {args.source}")

    # 同域名大量重复，先按 URL 去重
    seen, uniq = set(), []
    for name, url in rows:
        if url in seen:
            continue
        seen.add(url)
        uniq.append((name, url))
    print(f"[LOCAL] 去重后 {len(uniq)} 条")

    by_host = {}
    for name, url in uniq:
        by_host.setdefault(urlparse(url).netloc.lower(), []).append((name, url))

    if args.host_probe > 0 and len(by_host) > 1:
        print(f"[LOCAL] 域名预筛：{len(by_host)} 个域名，每个先试 {args.host_probe} 条")

        def probe_host(host):
            for name, url in by_host[host][: args.host_probe]:
                ok, msg, _ = check_one(url, 0, args.segments)
                if ok:
                    return host, True
            return host, False

        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            dead = [h for h, alive in ex.map(probe_host, list(by_host)) if not alive]
        dead_set = set(dead)
        dropped = sum(len(by_host[h]) for h in dead)
        kept = [(n, u) for n, u in uniq if urlparse(u).netloc.lower() not in dead_set]
        print(f"[LOCAL] 预筛判定不可用域名 {len(dead)} 个，跳过 {dropped} 条；继续校验 {len(kept)} 条")
        uniq = kept

    started = time.time()
    ok_rows, fail_reason = [], {}
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {ex.submit(check_one, url, args.min_kbps, args.segments): (name, url) for name, url in uniq}
        for fut in as_completed(futures):
            name, url = futures[fut]
            done += 1
            try:
                ok, msg, ms = fut.result()
            except Exception as e:
                ok, msg, ms = False, f"异常 {type(e).__name__}", 0
            if ok:
                ok_rows.append((ms, name, url))
            else:
                reason = msg.split(" HTTP")[0]
                fail_reason[reason] = fail_reason.get(reason, 0) + 1
            if done % 500 == 0:
                print(f"[LOCAL] 进度 {done}/{len(uniq)}，通过 {len(ok_rows)}，耗时 {time.time()-started:.0f}s")

    ok_rows.sort(key=lambda x: x[0])
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("更新时间,#genre#\n")
        f.write(time.strftime("%Y%m%d %H:%M") + ",local\n\n")
        f.write("RespoTime,whitelist,#genre#\n")
        for ms, name, url in ok_rows:
            f.write(f"{ms:.2f}ms,{name},{url}\n")

    host_ok = {}
    for ms, name, url in ok_rows:
        host_ok[urlparse(url).netloc] = host_ok.get(urlparse(url).netloc, 0) + 1
    print("=" * 52)
    print(f"通过 {len(ok_rows)} / 校验 {len(uniq)}  通过率 {len(ok_rows)/max(len(uniq),1)*100:.1f}%")
    print(f"总耗时 {(time.time()-started)/60:.1f} 分钟，输出 {args.out}")
    print("失败原因 TOP:")
    for reason, cnt in sorted(fail_reason.items(), key=lambda x: -x[1])[:8]:
        print(f"  {cnt:6d}  {reason}")
    print("可用域名 TOP:")
    for host, cnt in sorted(host_ok.items(), key=lambda x: -x[1])[:12]:
        print(f"  {cnt:6d}  {host}")
    print("=" * 52)


if __name__ == "__main__":
    main()
