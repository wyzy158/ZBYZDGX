import urllib.request
from urllib.parse import quote, unquote
import re
import os
import ssl
from datetime import datetime, timedelta, timezone
import opencc

try:
    from res_check import ResolutionFilter
except ImportError:  # 缺少 res_check.py 时自动降级为不过滤
    ResolutionFilter = None

# ===================== 全局核心配置 =====================
# 指定按TXT文件内顺序排列的分类，其余自动字典序排序，按需增删
ORDERED_CHANNEL_TYPES = ["央视频道", "卫视频道", "港澳台", "电影频道", "电视剧频道", "综艺频道", "埋堆堆"]
# 频道名称清理字符集
REMOVAL_LIST = [
    "「IPV4」", "「IPV6」", "[ipv6]", "[ipv4]", "_电信", "电信", "（HD）", "[超清]",
    "高清", "超清", "-HD", "(HK)", "AKtv", "@", "IPV6", "🎞️", "🎦", " ",
    "[BD]", "[VGA]", "[HD]", "[SD]", "(1080p)", "(720p)", "(480p)"
]
# 网络请求配置
USER_AGENT = "PostmanRuntime-ApipostRuntime/1.1.0"
URL_FETCH_TIMEOUT = 10
# 白名单测速阈值(ms)
RESPONSE_TIME_THRESHOLD = 2000
# 本机实测延迟上限(ms)：local_check.py 测出的耗时超过这个值的源不收（0=不限制）
MAX_RESPONSE_MS = 3000
# 每频道保底源数：优先留 MAX_RESPONSE_MS 内的源，某频道凑不够时用最快的慢源补足
# 补源只从 MAX_RESPONSE_MS ~ RESCUE_MAX_MS 之间取，超过 RESCUE_MAX_MS 的一律不收（0=不补）
RESCUE_MIN_PER_CHANNEL = 2
RESCUE_MAX_MS = 5000
# M3U相关配置
TVG_URL = "https://github.com/CCSH/IPTV/raw/refs/heads/main/e.xml.gz"
LOGO_URL_TPL = "https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/logo/{}.png"
# 所有单个频道最多保留的有效源数量，可直接修改数字（-1=无限制）
SINGLE_CHANNEL_MAX_COUNT = 20  

# ===================== 分辨率过滤配置（新增） =====================
# 是否开启分辨率过滤
ENABLE_RESOLUTION_FILTER = True
# 分辨率下限：宽、高都不低于该值才保留（默认 1920x1080）
# 即 1920x1080 / 1920x1088 / 2560x1440 / 3840x2160 保留，720p、576p、1080x608 之类一律剔除
MIN_RESOLUTION_WIDTH = 1920
MIN_RESOLUTION_HEIGHT = 1080
# 探测不出分辨率的源如何处理：
#   False = 只保留已确认达到下限的源（当前选择：只要 1920×1080 及以上，探测不出的不要）
#   True  = 保留未知源（列表更长，但混进低画质/死链的概率也更高）
KEEP_UNKNOWN_RESOLUTION = False
# 分辨率检测并发数
RESOLUTION_FILTER_WORKERS = 48
# 分辨率缓存有效期（天），过期后重新探测
RESOLUTION_CACHE_DAYS = 7
# 单频道扫描窗口系数：每个频道最多检测 单频道上限×该系数 个候选源
RESOLUTION_SCAN_FACTOR = 3
# 是否对“列表声明已达标”的源再用 ffmpeg 复验真实宽高（防 1920x1080 声明、1280x720 实际）
VERIFY_DECLARED_RESOLUTION = True
# 分辨率检测报告文件名（写在仓库根目录）
RESOLUTION_REPORT_FILE = "resolution_report.txt"
# GitHub raw 直连失败时使用的镜像前缀（本地网络拉不到 raw 时生效，留空则关闭）
RAW_GITHUB_PROXY = "https://gh-proxy.com/"

# ===================== 域名黑名单 / 本地可播校验（新增） =====================
# 域名黑名单文件：一行一个域名或片段，命中即整条剔除（按子串匹配，token 变了也挡得住）
BLACKLIST_DOMAINS_FILE = "assets/whitelist-blacklist/blacklist_domains.txt"
# 是否启用“本地实测可播”白名单：只保留 local_check.py 在本机实测能播的源
# 只有该文件存在且非空时才生效；Actions 上该文件不会被生成为空，所以云端仍照旧
USE_LOCAL_ALIVE = True
LOCAL_ALIVE_FILE = "assets/local_alive.txt"

# ===================== 通用工具函数 =====================
def get_project_dirs() -> dict:
    script_abspath = os.path.abspath(__file__)
    root_dir = os.path.dirname(script_abspath)
    return {
        "root": root_dir,
        "blacklist_auto": os.path.join(root_dir, "assets/whitelist-blacklist/blacklist_auto.txt"),
        "whitelist_auto": os.path.join(root_dir, "assets/whitelist-blacklist/whitelist_auto.txt"),
        "blacklist_manual": os.path.join(root_dir, "assets/whitelist-blacklist/blacklist_manual.txt"),
        "whitelist_manual": os.path.join(root_dir, "assets/whitelist-blacklist/whitelist_manual.txt"),
        "blacklist_domains": os.path.join(root_dir, BLACKLIST_DOMAINS_FILE),
        "local_alive": os.path.join(root_dir, LOCAL_ALIVE_FILE),
        "corrections_name": os.path.join(root_dir, "assets/corrections_name.txt"),
        "urls": os.path.join(root_dir, "assets/urls.txt"),
        "main_channel": os.path.join(root_dir, "主频道"),
        "local_channel": os.path.join(root_dir, "地方台")
    }

def read_txt(file_path: str, strip: bool = True, skip_empty: bool = True) -> list:
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            if strip:
                lines = [line.strip() for line in lines]
            if skip_empty:
                lines = [line for line in lines if line]
            return lines
    except FileNotFoundError:
        print(f"[ERROR] 文件未找到: {file_path}")
        return []
    except Exception as e:
        print(f"[ERROR] 读取文件 {file_path} 失败: {str(e)}")
        return []

def write_txt(file_path: str, data: list or str) -> None:
    try:
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        if isinstance(data, list):
            data = '\n'.join([str(line) for line in data])
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write(data)
        print(f"[SUCCESS] 文件写入成功: {os.path.basename(file_path)}")
    except Exception as e:
        print(f"[ERROR] 写入文件 {file_path} 失败: {str(e)}")

def safe_quote_url(url: str) -> str:
    try:
        unquoted = unquote(url)
        return quote(unquoted, safe=':/?&=')
    except Exception:
        return url

def traditional_to_simplified(text: str) -> str:
    if not hasattr(traditional_to_simplified, "converter"):
        traditional_to_simplified.converter = opencc.OpenCC('t2s')
    return traditional_to_simplified.converter.convert(text) if text else ""

# ===================== 黑名单/纠错字典处理 =====================
def load_blacklist(blacklist_auto_path: str, blacklist_manual_path: str) -> set:
    def _extract_black_urls(file_path):
        lines = read_txt(file_path)
        urls = []
        for line in lines:
            if "," in line:
                url = line.split(',')[1].strip()
                if url:
                    urls.append(url)
        return urls
    auto_urls = _extract_black_urls(blacklist_auto_path)
    manual_urls = _extract_black_urls(blacklist_manual_path)
    combined = set(auto_urls + manual_urls)
    print(f"[INFO] 合并黑名单URL数: {len(combined)}")
    return combined

def load_blacklist_domains(file_path: str) -> list:
    """读取域名黑名单（一行一个域名/片段，支持 # 注释），按子串匹配整条剔除。"""
    patterns = []
    for line in read_txt(file_path):
        line = line.split('#', 1)[0].strip()
        if line and "/" not in line:
            patterns.append(line.lower())
    if patterns:
        print(f"[INFO] 域名黑名单规则数: {len(patterns)}")
    return patterns

def load_local_alive(file_path: str) -> dict:
    """读取本机实测可播列表（耗时ms,频道,地址），返回 {url: 耗时ms}。"""
    alive = {}
    for line in read_txt(file_path):
        if "#genre#" in line or "," not in line or "://" not in line:
            continue
        parts = [p.strip() for p in line.split(",")]
        try:
            ms = float(parts[0].replace("ms", ""))
        except ValueError:
            ms = 0.0
        alive[parts[-1]] = ms
    if alive:
        print(f"[INFO] 本机实测可播白名单: {len(alive)} 条")
    return alive

def load_corrections(corrections_path: str) -> dict:
    corrections = {}
    lines = read_txt(corrections_path)
    for line in lines:
        if not line or "," not in line:
            continue
        parts = line.split(',')
        correct_name = parts[0].strip()
        for wrong_name in parts[1:]:
            wrong_name = wrong_name.strip()
            if wrong_name:
                corrections[wrong_name] = correct_name
    print(f"[INFO] 加载频道纠错规则数: {len(corrections)}")
    return corrections

# ===================== 频道名称/URL处理 =====================
def clean_channel_name(name: str) -> str:
    if not name:
        return ""
    for item in REMOVAL_LIST:
        name = name.replace(item, "")
    name = name.replace("CCTV-", "CCTV")
    name = name.replace("CCTV0", "CCTV")
    name = name.replace("PLUS", "+")
    name = name.replace("NewTV-", "NewTV")
    name = name.replace("iHOT-", "iHOT")
    name = name.replace("NEW", "New")
    name = name.replace("New_", "New")
    return name.strip()

def clean_url(url: str) -> str:
    if not url:
        return ""
    dollar_idx = url.rfind('$')
    return url[:dollar_idx].strip() if dollar_idx != -1 else url.strip()

def correct_channel_name(name: str, corrections: dict) -> str:
    if not name or name not in corrections:
        return name
    return corrections[name] if corrections[name] != name else name

# ===================== 频道字典加载 =====================
def load_channel_dictionaries(main_dir: str, local_dir: str) -> tuple[dict, dict, list]:
    main_channels = {
        "央视频道": "央视频道.txt", "卫视频道": "卫视频道.txt", "体育频道": "体育频道.txt",
        "电影频道": "电影.txt", "电视剧频道": "电视剧.txt", "港澳台": "港澳台.txt",
        "国际台": "国际台.txt", "纪录片": "纪录片.txt", "戏曲频道": "戏曲频道.txt",
        "解说频道": "解说频道.txt", "春晚": "春晚.txt", "NewTV": "NewTV.txt",
        "iHOT": "iHOT.txt", "儿童频道": "儿童频道.txt", "综艺频道": "综艺频道.txt",
        "埋堆堆": "埋堆堆.txt", "音乐频道": "音乐频道.txt", "游戏频道": "游戏频道.txt",
        "收音机频道": "收音机频道.txt", "直播中国": "直播中国.txt", "MTV": "MTV.txt",
        "咪咕直播": "咪咕直播.txt"
    }
    local_channels = {
        "上海频道": "上海频道.txt", "浙江频道": "浙江频道.txt", "江苏频道": "江苏频道.txt",
        "广东频道": "广东频道.txt", "湖南频道": "湖南频道.txt", "安徽频道": "安徽频道.txt",
        "海南频道": "海南频道.txt", "内蒙频道": "内蒙频道.txt", "湖北频道": "湖北频道.txt",
        "辽宁频道": "辽宁频道.txt", "陕西频道": "陕西频道.txt", "山西频道": "山西频道.txt",
        "山东频道": "山东频道.txt", "云南频道": "云南频道.txt", "北京频道": "北京频道.txt",
        "重庆频道": "重庆频道.txt", "福建频道": "福建频道.txt", "甘肃频道": "甘肃频道.txt",
        "广西频道": "广西频道.txt", "贵州频道": "贵州频道.txt", "河北频道": "河北频道.txt",
        "河南频道": "河南频道.txt", "黑龙江频道": "黑龙江频道.txt", "吉林频道": "吉林频道.txt",
        "江西频道": "江西频道.txt", "宁夏频道": "宁夏频道.txt", "青海频道": "青海频道.txt",
        "四川频道": "四川频道.txt", "天津频道": "天津频道.txt", "新疆频道": "新疆频道.txt"
    }
    lite_sort = [
        "央视频道", "卫视频道", "港澳台", "电影频道", "电视剧频道", "综艺频道",
        "NewTV", "iHOT", "体育频道", "咪咕直播", "埋堆堆", "音乐频道", "游戏频道", "解说频道"
    ]

    main_dict = {}
    for chn_type, filename in main_channels.items():
        file_path = os.path.join(main_dir, filename)
        lines = read_txt(file_path)
        main_dict[chn_type] = lines
        print(f"[INFO] 加载主频道 {chn_type}: {len(lines)} 个")

    local_dict = {}
    for chn_type, filename in local_channels.items():
        file_path = os.path.join(local_dir, filename)
        lines = read_txt(file_path)
        local_dict[chn_type] = lines
        print(f"[INFO] 加载地方台 {chn_type}: {len(lines)} 个")

    return main_dict, local_dict, lite_sort

# ===================== 频道分类核心 =====================
class ChannelClassifier:
    def __init__(self, main_dict: dict, local_dict: dict, blacklist: set, blacklist_domains: list = None):
        self.main_dict = main_dict
        self.local_dict = local_dict
        self.blacklist = blacklist
        self.blacklist_domains = blacklist_domains or []
        self.channel_data = {}
        self.other_lines = []
        self.other_urls = set()
        self.all_urls = {}
        # === 全局单频道限流 新增：单频道计数字典 ===
        self.single_chn_count = {}  # key: 频道名(如CCTV1), value: 已添加源数量
        # 初始化分类数据
        for chn_type in list(main_dict.keys()) + list(local_dict.keys()):
            self.channel_data[chn_type] = []
            self.all_urls[chn_type] = set()

    def check_url_exist(self, chn_type: str, url: str) -> bool:
        if url in self.all_urls.get(chn_type, set()) or "127.0.0.1" in url:
            return True
        return False

    # === 全局单频道限流 ===
    def is_single_chn_limit(self, channel_name: str) -> bool:
        if SINGLE_CHANNEL_MAX_COUNT == -1:
            return False  # -1表示无限制
        # 获取该频道已添加数量，默认0
        current_count = self.single_chn_count.get(channel_name, 0)
        # 达到上限返回True，否则False
        if current_count >= SINGLE_CHANNEL_MAX_COUNT:
            # 仅首次达到上限时打印日志，避免刷屏
            if current_count == SINGLE_CHANNEL_MAX_COUNT:
                print(f"[SINGLE_LIMIT] 频道「{channel_name}」已达最大源数量({SINGLE_CHANNEL_MAX_COUNT}个)，后续源不再添加")
            return True
        return False

    def add_channel_line(self, chn_type: str, line: str, url: str):
        self.channel_data[chn_type].append(line)
        self.all_urls[chn_type].add(url)
        # === 全局单频道限流 新增：更新单频道计数 ===
        channel_name = line.split(',')[0].strip()
        self.single_chn_count[channel_name] = self.single_chn_count.get(channel_name, 0) + 1

    def add_other_line(self, line: str, url: str):
        if url not in self.other_urls and url not in self.blacklist:
            self.other_urls.add(url)
            self.other_lines.append(line)

    # === 全局单频道限流 ===
    def is_domain_blocked(self, url: str) -> bool:
        if not self.blacklist_domains:
            return False
        low = url.lower()
        return any(d in low for d in self.blacklist_domains)

    def classify(self, channel_name: str, channel_url: str, line: str):
        # 先判断：黑名单/黑域名/空URL → 跳过；单频道达上限 → 跳过
        if (channel_url in self.blacklist or not channel_url
                or self.is_domain_blocked(channel_url) or self.is_single_chn_limit(channel_name)):
            return
        # 原有分类逻辑不变
        for chn_type, chn_names in self.main_dict.items():
            if channel_name in chn_names and not self.check_url_exist(chn_type, channel_url):
                self.add_channel_line(chn_type, line, channel_url)
                return
        for chn_type, chn_names in self.local_dict.items():
            if channel_name in chn_names and not self.check_url_exist(chn_type, channel_url):
                self.add_channel_line(chn_type, line, channel_url)
                return
        self.add_other_line(line, channel_url)

    def get_channel_data(self, chn_type: str) -> list:
        return self.channel_data.get(chn_type, [])

    def get_all_other(self) -> list:
        return self.other_lines

# ===================== 数据处理与生成 =====================
def is_m3u_content(text: str) -> bool:
    if not text:
        return False
    stripped = text.strip()
    if not stripped:          # 全是空白/换行时 splitlines 返回空列表，直接取 [0] 会抛 IndexError
        return False
    first_line = stripped.splitlines()[0].strip()
    return first_line.startswith("#EXTM3U")

def convert_m3u_to_txt(m3u_content: str) -> list:
    lines = [line.strip() for line in m3u_content.split('\n') if line.strip()]
    txt_lines, channel_name = [], ""
    for line in lines:
        if line.startswith("#EXTM3U"):
            continue
        elif line.startswith("#EXTINF"):
            channel_name = line.split(',')[-1].strip()
        elif line.startswith(("http", "rtmp", "p3p")):
            if channel_name:
                txt_lines.append(f"{channel_name},{line}")
        elif "#genre#" not in line and "," in line and "://" in line:
            if re.match(r'^[^,]+,[^\s]+://[^\s]+$', line):
                txt_lines.append(line)
    return txt_lines

_SSL_NO_VERIFY = ssl.create_default_context()
_SSL_NO_VERIFY.check_hostname = False
_SSL_NO_VERIFY.verify_mode = ssl.CERT_NONE


def _request(url: str, timeout: int, context=None):
    req = urllib.request.Request(safe_quote_url(url), headers={'User-Agent': USER_AGENT})
    if context is None:
        return urllib.request.urlopen(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout, context=context)


def open_url(url: str, timeout: int):
    """打开 URL；证书链不完整时降级重试，raw.githubusercontent.com 直连失败时自动改走镜像。"""
    try:
        return _request(url, timeout)
    except Exception as e:
        msg = str(e)
        # 对方站点证书链缺中间证书时，校验会失败；只拉文本播放列表，降级跳过校验再试一次
        if "CERTIFICATE_VERIFY_FAILED" in msg or "certificate verify failed" in msg:
            print(f"[RETRY] 证书链校验失败，跳过校验重试: {url}")
            return _request(url, timeout, _SSL_NO_VERIFY)
        if RAW_GITHUB_PROXY and "raw.githubusercontent.com" in url:
            proxied = RAW_GITHUB_PROXY + url
            print(f"[RETRY] 直连失败，走镜像: {proxied}")
            return _request(proxied, timeout)
        raise

def fetch_remote_lines(url: str) -> list:
    """只负责把远程源拉取并转成 txt 行，不做分类。"""
    print(f"[PROCESS] 拉取远程源: {url}")
    try:
        with open_url(url, URL_FETCH_TIMEOUT) as resp:
            data = resp.read()
            text = None
            for encoding in ['utf-8', 'gbk', 'gb2312', 'iso-8859-1']:
                try:
                    text = data.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            if not text:
                print(f"[ERROR] 远程源 {url} 解码失败")
                return []
            if is_m3u_content(text):
                lines = convert_m3u_to_txt(text)
            else:
                lines = [line.strip() for line in text.split('\n') if line.strip()]
        print(f"[PROCESS] 远程源 {url} 提取有效行: {len(lines)}")
        return lines
    except Exception as e:
        print(f"[ERROR] 处理远程源 {url} 失败: {str(e)}")
        return []

def parse_source_line(line: str, corrections: dict):
    """把一行原始源解析成 (频道名, 地址)，无效返回 None。"""
    if "#genre#" in line or "#EXTINF:" in line or "," not in line or "://" not in line:
        return None
    try:
        channel_name, channel_address = line.split(',', 1)
    except ValueError:
        return None
    # 频道名标准化（简繁转换→清理→纠错）
    channel_name = traditional_to_simplified(channel_name)
    channel_name = clean_channel_name(channel_name)
    channel_name = correct_channel_name(channel_name, corrections)
    channel_address = clean_url(channel_address)
    if not channel_name or not channel_address:
        return None
    return channel_name, channel_address

def collect_source_groups(dirs: dict) -> list:
    """收集所有来源，按“来源分组”返回，保留 others.txt 的分组结构。"""
    groups = []
    print(f"[PROCESS] 处理手动白名单")
    groups.append({
        "header": "白名单,#genre#",
        "lines": read_txt(dirs["whitelist_manual"]),
        "trailer": None
    })

    print(f"[PROCESS] 处理自动白名单（响应时间<{RESPONSE_TIME_THRESHOLD}ms）")
    auto_lines = []
    for line in read_txt(dirs["whitelist_auto"]):
        if "#genre#" in line or "," not in line or "://" not in line:
            continue
        parts = line.split(",")
        if len(parts) < 2:
            continue
        try:
            resp_time = float(parts[0].replace("ms", ""))
        except ValueError:
            resp_time = 60000
        if resp_time < RESPONSE_TIME_THRESHOLD:
            auto_lines.append(",".join(parts[1:]))
    groups.append({
        "header": "白名单测速,#genre#",
        "lines": auto_lines,
        "trailer": None
    })

    print(f"[PROCESS] 处理远程URL源")
    for url in read_txt(dirs["urls"]):
        if url.startswith("http"):
            groups.append({
                "header": f"{url},#genre#",
                "lines": fetch_remote_lines(url),
                "trailer": '\n'
            })
    return groups

def build_candidates(groups: list, corrections: dict, local_alive: dict = None):
    """把分组内的原始行解析成候选源列表，并按单频道扫描窗口截断。
    传了 local_alive（本机实测 {url: 耗时ms}）时，不在其中的源直接丢弃；
    耗时超过 MAX_RESPONSE_MS 的不进候选，但会收进 slow_pool 备用——
    某频道候选不足 RESCUE_MIN_PER_CHANNEL 时再从 slow_pool 补（见 apply_channel_rescue）。
    返回 (candidates, slow_pool)。"""
    window = SINGLE_CHANNEL_MAX_COUNT * RESOLUTION_SCAN_FACTOR if SINGLE_CHANNEL_MAX_COUNT > 0 else 0
    per_channel = {}
    slow_per_channel = {}
    candidates, slow_pool, skipped, not_alive, slow = [], [], 0, 0, 0
    for gi, group in enumerate(groups):
        for raw in group["lines"]:
            parsed = parse_source_line(raw, corrections)
            if not parsed:
                continue
            name, url = parsed
            if local_alive is not None:
                if url not in local_alive:
                    not_alive += 1
                    continue
                if MAX_RESPONSE_MS and local_alive[url] > MAX_RESPONSE_MS:
                    slow += 1
                    # 备用池：只收 MAX_RESPONSE_MS ~ RESCUE_MAX_MS，每频道最多留 10 条
                    ms = local_alive[url]
                    if (RESCUE_MIN_PER_CHANNEL > 0 and RESCUE_MAX_MS
                            and ms <= RESCUE_MAX_MS and slow_per_channel.get(name, 0) < 10):
                        slow_per_channel[name] = slow_per_channel.get(name, 0) + 1
                        slow_pool.append((gi, name, url, f"{name},{url}"))
                    continue
            if window and per_channel.get(name, 0) >= window:
                skipped += 1
                continue
            per_channel[name] = per_channel.get(name, 0) + 1
            candidates.append((gi, name, url, f"{name},{url}"))
    if not_alive:
        print(f"[RES] 不在本机实测可播列表，已剔除: {not_alive} 条")
    if slow:
        print(f"[RES] 本机实测延迟超过 {MAX_RESPONSE_MS}ms，已剔除: {slow} 条"
              f"（其中 {len(slow_pool)} 条进入保底备用池，{MAX_RESPONSE_MS}~{RESCUE_MAX_MS}ms）")
    if skipped:
        print(f"[RES] 超出单频道扫描窗口({window}个)已跳过: {skipped} 条")
    return candidates, slow_pool

def apply_channel_rescue(candidates: list, slow_pool: list, res_filter, keep_unknown: bool,
                         local_alive: dict) -> list:
    """每频道保底：候选源不足 RESCUE_MIN_PER_CHANNEL 的频道，用备用池里最快的慢源补足。
    补进来的源同样要过分辨率闸门，避免补进一堆 720p 又把列表撑大。"""
    if not slow_pool:
        return candidates
    ok_by_channel = {}
    for _, name, url, _ in candidates:
        if resolution_allowed(url, res_filter, keep_unknown):
            ok_by_channel[name] = ok_by_channel.get(name, 0) + 1
    pool_by_channel = {}
    for item in slow_pool:
        pool_by_channel.setdefault(item[1], []).append(item)

    added, rescued_channels, details = [], 0, []
    for name, items in pool_by_channel.items():
        need = RESCUE_MIN_PER_CHANNEL - ok_by_channel.get(name, 0)
        if need <= 0:
            continue
        picked, seen = [], set()
        for item in sorted(items, key=lambda c: local_alive.get(c[2], 1e9)):
            if len(picked) >= need:
                break
            if item[2] in seen or not resolution_allowed(item[2], res_filter, keep_unknown):
                continue
            seen.add(item[2])
            picked.append(item)
        if picked:
            added.extend(picked)
            rescued_channels += 1
            cost = ", ".join(f"{local_alive.get(p[2], 0):.0f}ms" for p in picked)
            details.append(f"[RES] 保底补源「{name}」：3秒内仅 {ok_by_channel.get(name, 0)} 条，补 {len(picked)} 条（{cost}）")
    if added:
        for line in details[:10]:
            print(line)
        if len(details) > 10:
            print(f"[RES] 保底补源明细还有 {len(details) - 10} 个频道，略（仅打印前 10 个）")
        print(f"[RES] 每频道保底共补入 {len(added)} 条（{rescued_channels} 个频道）")
        return sorted(candidates + added, key=lambda c: c[0])
    return candidates

def resolution_allowed(url: str, res_filter, keep_unknown: bool) -> bool:
    """分辨率判定：宽高都不低于下限才保留；未知的按开关处理。"""
    res = res_filter.get(url)
    if not res:
        return keep_unknown
    try:
        w, h = (int(x) for x in res.lower().split('x'))
    except (ValueError, AttributeError):
        return keep_unknown
    return w >= MIN_RESOLUTION_WIDTH and h >= MIN_RESOLUTION_HEIGHT

def sort_channel_data(channel_data: list, chn_type: str, cfg_list: list) -> list:
    if not channel_data:
        return channel_data
    
    if chn_type in ORDERED_CHANNEL_TYPES:
        cfg_index_map = {cfg_name: idx for idx, cfg_name in enumerate(cfg_list)}
        def _ordered_key(line):
            name = line.split(',')[0] if ',' in line else ""
            return cfg_index_map.get(name, len(cfg_list))
        return sorted(channel_data, key=_ordered_key)
    else:
        def _dict_key(line):
            name = line.split(',')[0] if ',' in line else ""
            pure_name = re.sub(r'[^\w\u4e00-\u9fff]', '', name)
            return pure_name if pure_name else name
        return sorted(channel_data, key=_dict_key)

def generate_live_text(classifier: ChannelClassifier, main_dict: dict, lite_sort: list) -> tuple[list, list]:
    bj_time = datetime.now(timezone.utc) + timedelta(hours=8)
    formatted_time = bj_time.strftime("%Y%m%d %H:%M")
    version = f"{formatted_time},https://gcalic.v.myalicdn.com/gc/wgw05_1/index.m3u8?contentid=2820180516001"
    header = ["更新时间,#genre#", version, '\n']

    # 生成lite版
    lite_lines = header.copy()
    for chn_type in lite_sort:
        chn_data = classifier.get_channel_data(chn_type)
        sorted_data = sort_channel_data(chn_data, chn_type, main_dict[chn_type])
        if not sorted_data:      # 没有可用源的分类不输出，避免只剩一个空标题
            continue
        lite_lines += [f"{chn_type},#genre#"] + sorted_data + ['\n']
    lite_lines = lite_lines[:-1] if lite_lines and lite_lines[-1] == '\n' else lite_lines

    # 生成full版
    full_lines = lite_lines.copy() + ['\n']
    full_other_types = [
        "儿童频道", "国际台", "纪录片", "戏曲频道", "上海频道", "湖南频道",
        "湖北频道", "广东频道", "浙江频道", "山东频道", "江苏频道", "安徽频道",
        "海南频道", "内蒙频道", "辽宁频道", "陕西频道", "山西频道", "云南频道",
        "北京频道", "重庆频道", "福建频道", "甘肃频道", "广西频道", "贵州频道",
        "河北频道", "河南频道", "黑龙江频道", "吉林频道", "江西频道", "宁夏频道",
        "青海频道", "四川频道", "天津频道", "新疆频道", "春晚", "直播中国", "MTV", "收音机频道"
    ]
    for chn_type in full_other_types:
        chn_data = classifier.get_channel_data(chn_type)
        sort_list = main_dict.get(chn_type, []) or classifier.local_dict.get(chn_type, [])
        sorted_data = sort_channel_data(chn_data, chn_type, sort_list)
        if not sorted_data:      # 同上：空分类不输出标题
            continue
        full_lines += [f"{chn_type},#genre#"] + sorted_data + ['\n']
    full_lines = full_lines[:-1] if full_lines and full_lines[-1] == '\n' else full_lines

    return full_lines, lite_lines

def make_m3u(txt_file: str, m3u_file: str, tvg_url: str, logo_tpl: str):
    try:
        if not os.path.exists(txt_file):
            print(f"[ERROR] M3U源文件不存在: {txt_file}")
            return
        m3u_content = f"#EXTM3U x-tvg-url=\"{tvg_url}\"\n"
        lines = read_txt(txt_file, strip=True, skip_empty=True)
        group_name = ""
        for line in lines:
            if "," not in line:
                continue
            parts = line.split(',', 1)
            if len(parts) != 2:
                continue
            if "#genre#" in parts[1]:
                group_name = parts[0].strip()
                continue
            channel_name, channel_url = parts[0].strip(), parts[1].strip()
            if not channel_url or "://" not in channel_url:
                continue
            logo_url = logo_tpl.format(channel_name)
            m3u_content += (
                f"#EXTINF:-1  tvg-name=\"{channel_name}\" tvg-logo=\"{logo_url}\"  group-title=\"{group_name}\",{channel_name}\n"
                f"{channel_url}\n"
            )
        write_txt(m3u_file, m3u_content)
    except Exception as e:
        print(f"[ERROR] 生成M3U失败 {m3u_file}: {str(e)}")

# ===================== 主函数执行 =====================
if __name__ == "__main__":
    timestart = datetime.now()
    print(f"[START] 程序开始执行: {timestart.strftime('%Y%m%d %H:%M:%S')}")
    dirs = get_project_dirs()
    
    blacklist = load_blacklist(dirs["blacklist_auto"], dirs["blacklist_manual"])
    blacklist_domains = load_blacklist_domains(dirs["blacklist_domains"])
    corrections = load_corrections(dirs["corrections_name"])
    main_dict, local_dict, lite_sort = load_channel_dictionaries(dirs["main_channel"], dirs["local_channel"])
    classifier = ChannelClassifier(main_dict, local_dict, blacklist, blacklist_domains)

    print(f"[PROCESS] 收集所有来源")
    groups = collect_source_groups(dirs)
    local_alive = load_local_alive(dirs["local_alive"]) if USE_LOCAL_ALIVE else None
    candidates, slow_pool = build_candidates(groups, corrections, local_alive)
    unique_urls = list(dict.fromkeys(c[2] for c in candidates))
    print(f"[RES] 候选源 {len(candidates)} 条，去重地址 {len(unique_urls)} 个")

    # ===================== 分辨率过滤（新增） =====================
    res_filter = None
    keep_unknown = KEEP_UNKNOWN_RESOLUTION
    if ENABLE_RESOLUTION_FILTER and candidates and ResolutionFilter is not None:
        try:
            res_filter = ResolutionFilter(
                cache_path=os.path.join(dirs["root"], "assets", "resolution_cache.txt"),
                workers=RESOLUTION_FILTER_WORKERS,
                cache_days=RESOLUTION_CACHE_DAYS,
                verify_declared=VERIFY_DECLARED_RESOLUTION,
            )
            res_t0 = datetime.now()
            # 备用池（慢源）也一起测：保底补源时要按分辨率挑，否则未知会被当不合格
            res_filter.prefetch(unique_urls + [c[2] for c in slow_pool])
            res_cost = (datetime.now() - res_t0).total_seconds()
            unknown = sum(1 for u in unique_urls if not res_filter.get(u))
            print(f"[RES] 分辨率检测完成：耗时 {res_cost:.0f}s，"
                  f"实际探测 {res_filter.probed} 个，缓存命中 {len(unique_urls) - res_filter.probed} 个")
            print(f"[RES] 检测到分辨率分布: {res_filter.summary(unique_urls)}")
            # 严格模式下若识别率过低（网络受限/未装 ffmpeg），自动放宽，避免把列表清空
            if not keep_unknown and unknown > len(unique_urls) * 0.6:
                print(f"[WARN] 分辨率未知占比 {unknown}/{len(unique_urls)} 过高，已自动改为保留未知源")
                keep_unknown = True
        except Exception as e:
            print(f"[ERROR] 分辨率检测不可用，本次跳过过滤: {e}")
            res_filter = None
    elif ENABLE_RESOLUTION_FILTER and ResolutionFilter is None:
        print("[WARN] 未找到 res_check.py，跳过分辨率过滤")

    # 每频道保底：3 秒内凑不够 2 条的频道，用备用池里最快的慢源补足（补源也要过分辨率闸门）
    if slow_pool:
        candidates = apply_channel_rescue(candidates, slow_pool, res_filter, keep_unknown, local_alive)
        unique_urls = list(dict.fromkeys(c[2] for c in candidates))
        if res_filter is not None:
            res_filter.prefetch(unique_urls)   # 补进来的源还没测过分辨率，补测一次
        print(f"[RES] 保底后候选源 {len(candidates)} 条，去重地址 {len(unique_urls)} 个")

    print(f"[PROCESS] 分类入库")
    dropped = {}
    cur_group = -1
    for gi, name, url, line in candidates:
        if gi != cur_group:
            if cur_group >= 0 and groups[cur_group]["trailer"]:
                classifier.other_lines.append(groups[cur_group]["trailer"])
            classifier.other_lines.append(groups[gi]["header"])
            cur_group = gi
        if res_filter is not None and not resolution_allowed(url, res_filter, keep_unknown):
            res = res_filter.get(url) or "unknown"
            dropped.setdefault(res, []).append(line)
            continue
        classifier.classify(name, url, line)
    if cur_group >= 0 and groups[cur_group]["trailer"]:
        classifier.other_lines.append(groups[cur_group]["trailer"])

    # 分辨率过滤结果统计 + 报告
    if res_filter is not None:
        drop_total = sum(len(v) for v in dropped.values())
        print(f"[RES] 按分辨率剔除 {drop_total} 条（保留 {len(candidates) - drop_total} 条）")
        for res, lines in sorted(dropped.items(), key=lambda kv: -len(kv[1])):
            print(f"[RES]   剔除 {res}: {len(lines)} 条")
        report = [
            f"更新时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"候选源: {len(candidates)} 条 / 去重地址: {len(unique_urls)} 个",
            f"分辨率下限: {MIN_RESOLUTION_WIDTH}x{MIN_RESOLUTION_HEIGHT}（低于此值的已剔除），未知分辨率{'保留' if keep_unknown else '剔除'}",
            f"剔除: {drop_total} 条",
            "",
            "剔除明细（分辨率 → 频道,地址）:",
        ]
        for res, lines in sorted(dropped.items(), key=lambda kv: -len(kv[1])):
            report.append("")
            report.append(f"{res} （{len(lines)} 条）")
            report.extend(lines)
        write_txt(os.path.join(dirs["root"], RESOLUTION_REPORT_FILE), report)
        # 明细同时打到标准输出，GitHub Actions 日志里可直接看到（报告文件本身不便入库时也有据可查）
        shown = 0
        for res, lines in sorted(dropped.items(), key=lambda kv: -len(kv[1])):
            for ln in lines:
                if shown >= 200:
                    break
                print(f"[RES]   明细 {res}: {ln}")
                shown += 1
            if shown >= 200:
                break
        if drop_total > shown:
            print(f"[RES] 明细共 {drop_total} 条，仅打印前 {shown} 条")

    print(f"[GENERATE] 生成live.txt/live_lite.txt")
    live_full, live_lite = generate_live_text(classifier, main_dict, lite_sort)
    live_full_path = os.path.join(dirs["root"], "live.txt")
    live_lite_path = os.path.join(dirs["root"], "live_lite.txt")
    others_path = os.path.join(dirs["root"], "others.txt")
    write_txt(live_full_path, live_full)
    write_txt(live_lite_path, live_lite)
    write_txt(others_path, classifier.other_lines)

    print(f"[GENERATE] 生成M3U文件")
    make_m3u(live_full_path, os.path.join(dirs["root"], "live.m3u"), TVG_URL, LOGO_URL_TPL)
    make_m3u(live_lite_path, os.path.join(dirs["root"], "live_lite.m3u"), TVG_URL, LOGO_URL_TPL)

    timeend = datetime.now()
    elapsed = timeend - timestart
    minutes, seconds = int(elapsed.total_seconds() // 60), int(elapsed.total_seconds() % 60)
    blacklist_count = len(blacklist)
    live_count = len(live_full)
    others_count = len(classifier.other_lines)
    
    print("=" * 60)
    print(f"[END] 程序执行完成: {timeend.strftime('%Y%m%d %H:%M:%S')}")
    print(f"[STAT] 执行时间: {minutes} 分 {seconds} 秒")
    print(f"[STAT] live.txt行数: {live_count}")
    print(f"[STAT] others.txt行数: {others_count}")
    if res_filter is not None:
        print(f"[STAT] 分辨率剔除行数: {sum(len(v) for v in dropped.values())}"
              f"（分辨率下限 {MIN_RESOLUTION_WIDTH}x{MIN_RESOLUTION_HEIGHT}，未知分辨率{'保留' if keep_unknown else '剔除'}）")
    print("=" * 60)


