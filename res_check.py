# -*- coding: utf-8 -*-
"""
分辨率检测模块（新增）
------------------------------------------------
用途：
  1) 供 main.py 在合并直播源前做“只要 1920x1080”的过滤；
  2) 也可单独当命令行工具用，检测任意 txt/m3u 列表里每个源的分辨率。

检测策略（由快到慢，逐级降级）：
  第 1 级  m3u8 播放列表文本解析
          - 主播放列表（#EXT-X-STREAM-INF ... RESOLUTION=1920x1080）直接取最高档
          - 这是最快的方式，一次 HTTP GET 即可，不消耗解码资源
  第 2 级  ffprobe（或 ffmpeg）探测真实视频流宽高
          - 适用于不带 RESOLUTION 的媒体播放列表、flv/mp4/ts 等直链
          - 需要本机或 CI 里装了 ffmpeg/ffprobe；没有则跳过
  探测不到的统一记为 “unknown”（未知），由调用方决定保留还是丢弃。

缓存：
  assets/resolution_cache.txt，格式 `url<TAB>分辨率<TAB>检测日期`
  已识别的结果缓存 7 天，未识别的结果只缓存 1 天（防止网络抖动把源永久判成未知）。

命令行用法：
  python res_check.py 源列表.txt                 # 只输出统计
  python res_check.py 源列表.txt --report         # 输出统计 + 低于下限的明细
  python res_check.py 源列表.txt --out ok.txt     # 把达到下限（默认≥1920x1080）的源另存
  python res_check.py 源列表.txt --min 1280x720   # 临时改下限（默认 1920x1080）
  python res_check.py 源列表.txt --workers 48 --keep-unknown
"""
import os
import re
import ssl
import sys
import shutil
import subprocess
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import quote, unquote

USER_AGENT = "PostmanRuntime-ApipostRuntime/1.1.0"
PLAYLIST_TIMEOUT = 5        # 拉取 m3u8 播放列表超时（秒）
MAX_PLAYLIST_BYTES = 512 * 1024
FFPROBE_TIMEOUT = 6         # ffprobe 探测超时（秒）
DEFAULT_WORKERS = 32
CACHE_DAYS = 7              # 已识别分辨率的结果缓存天数
UNKNOWN_CACHE_DAYS = 3      # 未识别（含网络失败）的结果只缓存 3 天，避免误判长期留着
MIN_WIDTH = 1920            # 分辨率下限：宽、高都不低于该值才视为合格
MIN_HEIGHT = 1080
UNKNOWN = ""
AUTO_INSTALL_FFMPEG = True  # 没装 ffmpeg 时尝试 pip 安装 imageio-ffmpeg 取内置静态二进制
_FFMPEG_PATH = None         # ffmpeg 路径缓存（首次解析后固定）

_RESOLUTION_RE = re.compile(r"RESOLUTION=(\d{2,4})x(\d{2,4})", re.I)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _encode_url(url: str) -> str:
    try:
        return quote(unquote(url), safe=":/?&=#%+,")
    except Exception:
        return url


_SSL_NO_VERIFY = ssl.create_default_context()
_SSL_NO_VERIFY.check_hostname = False
_SSL_NO_VERIFY.verify_mode = ssl.CERT_NONE


def _urlopen(req, timeout: int, context=None):
    if context is None:
        return urllib.request.urlopen(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout, context=context)


def fetch_text(url: str, timeout: int = PLAYLIST_TIMEOUT) -> str:
    """抓取播放列表文本，失败返回空串。
    很多国内 CDN 证书链不完整，校验会失败但内容可读，这种情况下跳过校验再试一次。"""
    if not url.lower().startswith(("http://", "https://")):
        return ""
    req = urllib.request.Request(_encode_url(url), headers={"User-Agent": USER_AGENT})
    try:
        with _urlopen(req, timeout) as resp:
            raw = resp.read(MAX_PLAYLIST_BYTES)
    except Exception as e:
        head = str(e)
        if "CERTIFICATE_VERIFY_FAILED" not in head and "certificate verify failed" not in head:
            return ""
        try:
            with _urlopen(req, timeout, _SSL_NO_VERIFY) as resp:
                raw = resp.read(MAX_PLAYLIST_BYTES)
        except Exception:
            return ""
    for enc in ("utf-8", "gbk", "gb2312", "iso-8859-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def parse_resolution_from_m3u8(text: str) -> str:
    """从播放列表文本里取最高档 RESOLUTION，格式 '1920x1080'，取不到返回 ''。"""
    if not text or "#EXT" not in text:
        return ""
    best_w = best_h = 0
    for m in _RESOLUTION_RE.finditer(text):
        try:
            w, h = int(m.group(1)), int(m.group(2))
        except ValueError:
            continue
        if w * h > best_w * best_h:      # 按像素量取最大档
            best_w, best_h = w, h
    return f"{best_w}x{best_h}" if best_w and best_h else ""


def _imageio_ffmpeg() -> str:
    """imageio-ffmpeg 自带的静态 ffmpeg（只有 ffmpeg，没有 ffprobe），用于没装 ffmpeg 的环境。"""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe if exe and os.path.exists(exe) else ""
    except Exception:
        return ""


def _pip_install(pkg: str) -> bool:
    """尽力自动安装依赖（GitHub Actions 等没有 ffmpeg 的环境），失败静默返回 False。"""
    if not AUTO_INSTALL_FFMPEG:
        return False
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet",
                        "--disable-pip-version-check", pkg],
                       capture_output=True, timeout=300)
        return True
    except Exception:
        return False


def _ffprobe_bin() -> str:
    return shutil.which("ffprobe") or ""


def _ffmpeg_bin() -> str:
    global _FFMPEG_PATH
    if _FFMPEG_PATH is None:
        path = shutil.which("ffmpeg") or ""
        if not path:
            path = _imageio_ffmpeg()
        if not path and _pip_install("imageio-ffmpeg"):
            path = _imageio_ffmpeg()
        if path:
            print(f"[RES] 使用 ffmpeg: {path}")
        _FFMPEG_PATH = path
    return _FFMPEG_PATH


def ffprobe_available() -> bool:
    return bool(_ffprobe_bin() or _ffmpeg_bin())


def probe_by_ffmpeg(url: str, timeout: int = FFPROBE_TIMEOUT) -> str:
    """用 ffprobe/ffmpeg 探测真实宽高，格式 '1920x1080'，失败返回 ''。"""
    target = _encode_url(url)
    ffprobe = _ffprobe_bin()
    try:
        if ffprobe:
            cmd = [ffprobe, "-v", "error", "-select_streams", "v:0",
                   "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", target]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
            for line in out.splitlines():
                m = re.match(r"\s*(\d{2,4})x(\d{2,4})\s*$", line)
                if m:
                    return f"{int(m.group(1))}x{int(m.group(2))}"
            return ""
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            return ""
        # ffmpeg 没有 ffprobe 时，从 -i 的 stderr 里抓 “1920x1080”
        proc = subprocess.run([ffmpeg, "-hide_banner", "-i", target],
                              capture_output=True, text=True, timeout=timeout)
        m = re.search(r"Video:.*?(\d{2,4})x(\d{2,4})", proc.stderr or "")
        return f"{int(m.group(1))}x{int(m.group(2))}" if m else ""
    except Exception:
        return ""


def detect_resolution(url: str, timeout: int = PLAYLIST_TIMEOUT,
                      use_ffmpeg: bool = True, verify_declared: bool = False) -> str:
    """单地址分辨率检测：先解析播放列表，再（可选）用 ffmpeg 兜底。
    verify_declared=True 时，若列表声明的分辨率已达标，还会用 ffmpeg 复验一次真实宽高，
    声明与实测不符就以实测为准（声明 1920x1080、实际 1280x720 的假高清会被纠出来）。"""
    lower = url.lower()
    if not lower.startswith(("http://", "https://")):
        # rtmp/rtsp 这类只能靠 ffmpeg 连一次
        return probe_by_ffmpeg(url) if use_ffmpeg else UNKNOWN
    text = fetch_text(url, timeout)
    if not text:
        # 连播放列表都拉不到，基本就是失效源，不再浪费一次 ffmpeg 超时
        return UNKNOWN
    res = parse_resolution_from_m3u8(text)
    if res:
        if verify_declared and use_ffmpeg and meets_minimum(res, MIN_WIDTH, MIN_HEIGHT):
            real = probe_by_ffmpeg(url)
            if real and not meets_minimum(real, MIN_WIDTH, MIN_HEIGHT):
                print(f"[RES] 声明 {res} 实测 {real}，以实测为准: {url[:90]}")
                return real
        return res
    # 媒体播放列表里没有 RESOLUTION，交给 ffmpeg 解一段真实画面
    return probe_by_ffmpeg(url) if use_ffmpeg else UNKNOWN


# --------------------------------------------------------------------------- #
# 缓存 + 批量探测
# --------------------------------------------------------------------------- #
class ResolutionCache:
    """url -> (分辨率, 检测日期) 的轻量文本缓存。

    已识别的结果按 CACHE_DAYS 天有效；未识别的结果只按 UNKNOWN_CACHE_DAYS 天有效，
    避免一次网络抖动让某个源被永久标记成“未知”。
    """

    def __init__(self, path: str, days: int = CACHE_DAYS, unknown_days: int = UNKNOWN_CACHE_DAYS):
        self.path = path
        self.days = days
        self.unknown_days = unknown_days
        self.data = {}
        self.hits = 0
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) < 2:
                        continue
                    url, res = parts[0], parts[1]
                    try:
                        day = (datetime.strptime(parts[2], "%Y-%m-%d").date()
                               if len(parts) > 2 else date.today())
                    except Exception:
                        day = date.today()
                    self.data[url] = (res, day)
        except Exception:
            self.data = {}

    def _alive(self, entry) -> bool:
        res, day = entry
        limit = self.days if res else self.unknown_days
        return (date.today() - day).days < limit

    def get(self, url: str):
        entry = self.data.get(url)
        if entry is not None and self._alive(entry):
            self.hits += 1
            return entry[0]
        return None

    def set(self, url: str, res: str):
        self.data[url] = (res, date.today())

    def save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for url, (res, day) in self.data.items():
                    if self._alive((res, day)):        # 过期的不再写回，自动瘦身
                        f.write(f"{url}\t{res}\t{day.strftime('%Y-%m-%d')}\n")
            os.replace(tmp, self.path)
        except Exception as e:
            print(f"[WARN] 分辨率缓存写入失败: {e}")


class ResolutionFilter:
    """批量探测 + 缓存 + 判定，供 main.py 调用。"""

    def __init__(self, cache_path: str = "", workers: int = DEFAULT_WORKERS,
                 cache_days: int = CACHE_DAYS, use_ffmpeg: bool = True,
                 verify_declared: bool = False):
        self.cache = ResolutionCache(cache_path, cache_days) if cache_path else None
        self.workers = max(1, workers)
        self.use_ffmpeg = use_ffmpeg and ffprobe_available()
        self.verify_declared = verify_declared and self.use_ffmpeg
        self.results = {}
        self.probed = 0

    def prefetch(self, urls):
        """并行探测一批 url，结果写入 self.results。"""
        todo = []
        for url in dict.fromkeys(urls):
            cached = self.cache.get(url) if self.cache else None
            if cached is not None:
                self.results[url] = cached
            else:
                todo.append(url)
        self.probed = len(todo)
        if not todo:
            return self.results
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for url, res in zip(todo, pool.map(self._detect_one, todo)):
                self.results[url] = res
                if self.cache:
                    self.cache.set(url, res)
        if self.cache:
            self.cache.save()
        return self.results

    def _detect_one(self, url: str) -> str:
        try:
            return detect_resolution(url, use_ffmpeg=self.use_ffmpeg,
                                     verify_declared=self.verify_declared)
        except Exception:
            return UNKNOWN

    def get(self, url: str) -> str:
        if url in self.results:
            return self.results[url]
        cached = self.cache.get(url) if self.cache else None
        return cached if cached is not None else UNKNOWN

    def summary(self, urls=None) -> dict:
        from collections import Counter
        urls = list(urls if urls is not None else self.results.keys())
        cnt = Counter(self.results.get(u, UNKNOWN) for u in urls)
        named = {f"{k or 'unknown'}": v for k, v in cnt.items()}
        return dict(sorted(named.items(), key=lambda kv: -kv[1]))


# --------------------------------------------------------------------------- #
# 命令行：检测任意源列表
# --------------------------------------------------------------------------- #
def _read_source_lines(path: str):
    """兼容 `频道,地址` 和 `耗时ms,频道,地址` 两种行格式。"""
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#genre#" in line or "#EXTINF" in line or "," not in line:
                    continue
                parts = [p.strip() for p in line.split(",")]
                idx = next((i for i, p in enumerate(parts) if "://" in p), None)
                if idx is None:
                    continue
                name = parts[idx - 1] if idx >= 1 else ""
                out.append((name, parts[idx]))
    except FileNotFoundError:
        print(f"[ERROR] 文件不存在: {path}")
    return out


def parse_resolution(res: str):
    """'1920x1080' -> (1920, 1080)，无效返回 (0, 0)。"""
    try:
        w, h = (int(x) for x in (res or "").lower().split("x"))
        return w, h
    except Exception:
        return 0, 0


def meets_minimum(res: str, min_width: int = MIN_WIDTH, min_height: int = MIN_HEIGHT) -> bool:
    """宽、高都不低于下限才算合格（1920x1080 及以上都保留）。"""
    w, h = parse_resolution(res)
    return w >= min_width and h >= min_height


def main(argv):
    args = argv[1:]
    if not args:
        print(__doc__)
        return 1
    path = args[0]
    workers = DEFAULT_WORKERS
    if "--workers" in args:
        workers = int(args[args.index("--workers") + 1])
    out_path = args[args.index("--out") + 1] if "--out" in args else ""
    keep_unknown = "--keep-unknown" in args
    show_report = "--report" in args
    min_w, min_h = MIN_WIDTH, MIN_HEIGHT
    if "--min" in args:
        mw, mh = parse_resolution(args[args.index("--min") + 1])
        if mw and mh:
            min_w, min_h = mw, mh
        else:
            print(f"[WARN] --min 参数无法解析，沿用 {MIN_WIDTH}x{MIN_HEIGHT}")

    items = _read_source_lines(path)
    if not items:
        print("没有可检测的源")
        return 1
    print(f"[INFO] 待检测 {len(items)} 条，并发 {workers}，"
          f"下限 {min_w}x{min_h}，ffmpeg={'有' if ffprobe_available() else '无'}")

    cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "assets", "resolution_cache.txt")
    rf = ResolutionFilter(cache_path, workers)
    t0 = datetime.now()
    rf.prefetch([u for _, u in items])
    cost = (datetime.now() - t0).total_seconds()

    from collections import Counter
    cnt = Counter(rf.get(u) or "unknown" for _, u in items)
    total = len(items)
    ok = sum(1 for _, u in items if meets_minimum(rf.get(u), min_w, min_h))
    print(f"\n[RESULT] 耗时 {cost:.1f}s，探测 {rf.probed} 条（缓存命中 {len(items) - rf.probed} 条）")
    print(f"[RESULT] 达到下限 {min_w}x{min_h}: {ok} ({ok / total * 100:.1f}%)")
    for res, n in cnt.most_common():
        if not meets_minimum(res, min_w, min_h):
            print(f"[RESULT] {res}: {n} ({n / total * 100:.1f}%)")

    if show_report:
        print(f"\n---- 低于 {min_w}x{min_h} 的明细（最多 200 条）----")
        shown = 0
        for name, url in items:
            res = rf.get(url)
            if meets_minimum(res, min_w, min_h):
                continue
            print(f"{(res or 'unknown'):>10}  {name}  {url}")
            shown += 1
            if shown >= 200:
                print("... 其余省略")
                break

    if out_path:
        kept = [f"{n},{u}" for n, u in items
                if meets_minimum(rf.get(u), min_w, min_h) or (keep_unknown and not rf.get(u))]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(kept))
        print(f"\n[OUT] 已写入 {out_path}：保留 {len(kept)} / {total} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
