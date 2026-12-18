# 📺 直播源 & 台标 & EPG 网络采集工具

一个免费、轻量、全自动化的直播源、台标 Logo 与 EPG 电子节目指南网络采集同步工具。自动拉取并整合互联网公开资源，格式化输出，适配 IPTV、电视盒子、手机直播 APP 等主流使用场景。

---

## 📁 资源直链（直接调用）

>使用不了直链的搜下GitHub代理加速

### 直播源 (Live Channels)
支持 TXT 和 M3U 两种格式，提供完整版、精简版、直播平台轮博及其他未收入频道版本。

| 格式 | 完整版（含地方台等） | 精简版（不含地方台等） | 直播平台（虎牙、斗鱼、B站、YY） | 其他未收入频道 |
| :--- | :--- | :--- | :--- | :--- |
| **TXT** | [live.txt](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live.txt) | [live_lite.txt](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live_lite.txt) | — | [others.txt](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/others.txt) |
| **M3U** | [live.m3u](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live.m3u) | [live_lite.m3u](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live_lite.m3u) | [live_platforms.m3u](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live_platforms.m3u) | — |

### EPG 电子节目指南
提供原始 XML 和压缩 GZ 双版本，压缩版体积更小，适合网络调用。

| 格式 | 直链地址 | 核心特点 |
| :--- | :--- | :--- |
| **XML** | [e.xml](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/e.xml) | 原始格式，兼容性最佳，适配所有播放器 |
| **GZ** | [e.xml.gz](https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/e.xml.gz) | 压缩格式，体积大幅减小，传输更快 |

### 台标 LOGO
采用标准化命名规则，与直播源频道名一一对应，可直接在播放器中自动加载显示。

**调用格式：**
```
https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/logo/{频道名}.png
```

**调用示例：**
- 央视一套 → `https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/logo/CCTV1.png`
- 湖南卫视 → `https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/logo/湖南卫视.png`

**覆盖范围：** 央视全频道、省级卫视、主流地方频道、数字付费频道、特色网络频道等。

---

## 🔄 自动更新说明（北京时间）
所有资源均由 GitHub Actions 全自动更新，无需手动干预。

| 文件类型 | 更新频率 | 更新说明 |
| :--- | :--- | :--- |
| **直播源** | 每日 04:00 更新一次 ✅ | 同步最新可用直播链路， 整理收集合并|
| **黑白名单** | 每周五 00:00 更新一次 ✅ | 测速现有直播源，自动检测并剔除失效源 |
| **EPG 节目单** | 每日 00:30 开始，每 4 小时更新一次 ✅ | 高频更新，确保节目信息准确及时 |
| **台标 LOGO** | 每周五 08:00 更新一次 ✅ | 同步新增频道台标，修复失效链接，补充高清图标 |
| **直播平台** | 每日 00:15 开始，每 2 小时更新一次 ✅ | 直播平台（虎牙、斗鱼、B站、YY）轮播整理收集合并 |

---

## 🎚 分辨率过滤（只要 1920×1080 及以上）
`main.py` 在分类入库前会先做一次分辨率检测，**低于 1920×1080 的源直接剔除**（1080p、2K、4K 都保留）；
`KEEP_UNKNOWN_RESOLUTION = False` 时，**探测不出分辨率的源也不保留**，所以输出里每一条都是已确认 ≥1080p 的源。

- 检测方式：先读 m3u8 播放列表里的 `RESOLUTION` 声明（快），读不到再用 `ffprobe/ffmpeg` 解一小段拿真实宽高（准）。
- 判定规则：宽 ≥ 1920 且 高 ≥ 1080 才保留；1280×720、1080×608、720×576 之类一律丢弃。
- 结果写入 `assets/resolution_cache.txt` 缓存：已识别 7 天，未识别 3 天，避免每天重复探测。
- 每次运行输出 `resolution_report.txt`，按分辨率分组列出被剔除的源。
- 常用开关（`main.py` 顶部“分辨率过滤配置”）：

| 开关 | 默认 | 说明 |
| :--- | :--- | :--- |
| `MIN_RESOLUTION_WIDTH` / `MIN_RESOLUTION_HEIGHT` | `1920` / `1080` | 分辨率下限，低于此值剔除 |
| `KEEP_UNKNOWN_RESOLUTION` | `False` | 探测不出的源是否保留；当前为 `False`，即**只留已确认 ≥1920×1080 的源** |
| `VERIFY_DECLARED_RESOLUTION` | `True` | 列表声明已达标时是否再用 ffmpeg 复验真实宽高，不符以实测为准（ffmpeg 探不出时仍按声明保留） |
| `MAX_RESPONSE_MS` | `3000` | 本机实测延迟上限（毫秒），超过不收；`0` 表示不限制 |
| `RESCUE_MIN_PER_CHANNEL` | `2` | 每频道保底源数：某频道在 `MAX_RESPONSE_MS` 内凑不够时，用最快的慢源补足；`0` 表示不补 |
| `RESCUE_MAX_MS` | `5000` | 保底补源只从 `MAX_RESPONSE_MS`~此值之间取，超过这个延迟的源无论如何都不收 |
| `RESOLUTION_FILTER_WORKERS` | `48` | 检测并发数 |
| `SINGLE_CHANNEL_MAX_COUNT` | `20` | 单频道最多保留的源数（过滤后仍按此限量） |

单独检测任意源列表：
```bash
python res_check.py 你的列表.txt              # 看分辨率分布
python res_check.py 你的列表.txt --report     # 附低于下限的明细
python res_check.py 你的列表.txt --out ok.txt # 只导出 ≥1920x1080 的源
python res_check.py 你的列表.txt --min 1280x720  # 临时改下限
```

> 有 `ffprobe/ffmpeg` 时探测最准；没装也不用手动配：`res_check.py` 会自动 `pip install imageio-ffmpeg` 取内置静态 ffmpeg 兜底
> （开关 `AUTO_INSTALL_FFMPEG`）。两者都没有时才只按 m3u8 声明判断，识别率会低很多。

---

## 🩺 本机可播校验（解决“列表里一堆源放不出来”）

云端测速是在 GitHub 的服务器上发一次请求，看到 200 就收录；但**你家宽带能不能播**，取决于运营商、地区、是否内网白名单，两者经常完全不同——
所以云端白名单里会混进大量“状态码 200 但一播就死”的源（返回 MP4 点播文件的假源、只有移动内网能连的地址等）。

`local_check.py` 用**你自己的网络**做真播校验：播放列表必须是 HLS（`#EXTM3U`），并且真的把第一个分片下载下来确认不是空壳。
结果写入 `assets/local_alive.txt`；`main.py` 检测到该文件存在时，只保留其中的地址作为候选源。

```bash
python local_check.py                 # 全量校验 whitelist_auto.txt
python local_check.py --limit 300     # 先摸底 300 条
python local_check.py --workers 96    # 加并发
python local_check.py --host-probe 3  # 每域名先试 3 条，整域全灭的直接跳过（默认 2）
python local_check.py --min-kbps 200  # 还要求首包速度 ≥200KB/s
```

| 开关（`main.py` 顶部） | 默认 | 说明 |
| :--- | :--- | :--- |
| `USE_LOCAL_ALIVE` | `True` | 是否启用本机可播白名单；文件不存在时自动跳过，不影响云端运行 |
| `BLACKLIST_DOMAINS_FILE` | `assets/whitelist-blacklist/blacklist_domains.txt` | 域名黑名单，一行一个域名/片段，命中整条剔除 |

域名黑名单也接进了云端测速脚本：命中域名的链接不发起连接直接判死；同时云端测速新增内容嗅探，
返回 `ftyp`（MP4）、`FLV`、HTML/JSON 的地址一律不算有效源。

---

## ✨ 核心功能
- 🤖 **全自动化运维**：基于 GitHub Actions 实现定时采集、校验、更新与发布，零部署成本，无需人工干预。
- 🎯 **多源容错机制**：主数据源失效时自动切换备用源，显著提升资源整体可用性。
- 📦 **数据优化处理**：自动格式化直播源、压缩 EPG 文件，减少存储与传输开销。
- 📱 **多端无缝适配**：输出格式兼容 IPTV 电视盒子（如 TiviMate）、手机直播 APP、电脑播放器及投屏工具。
- 🧹 **智能清理维护**：定期检测并清理失效直播链路、空文件及无效台标，自动补充替代资源。
- ⚡ **极速直链调用**：支持 GitHub Raw 地址直接调用，无需下载到本地，复制链接即可使用。

---

## 🚀 快速开始

### 方式一：直接调用（推荐，零配置）
无需部署，复制链接到播放器即可使用。

1.  **添加直播源**：
    - 打开你的 IPTV 播放器（如 TiviMate, Perfect Player, 电视家等）。
    - 在源设置中，粘贴 `live.m3u` 或 `live.txt` 的直链地址。
2.  **配置 EPG 节目单**：
    - 在播放器的 EPG 设置中，粘贴 `e.xml` 或 `e.xml.gz` 的直链地址。
3.  **启用台标**：
    - 播放器会根据频道名称自动匹配上述台标规则，通常无需额外设置即可显示。

### 方式二：Fork 仓库自用（支持自定义）
适合需要个性化定制的用户。

1.  **Fork 仓库**：点击本页右上角的 **Fork** 按钮，将仓库复制到你的 GitHub 账户下。
2.  **启用 Actions**：
    - 进入你 Fork 的仓库。
    - 点击顶部 **Actions** 标签页。
    - 点击 **“I understand my workflows, go ahead and enable them”** 以启用自动化工作流。
3.  **自定义配置**（可选）：
    - 修改 `.github/workflows/` 目录下的 YAML 文件，可以调整更新频率、添加自定义数据源等。
4.  **使用自有资源**：
    - 将资源链接中的 `CCSH/IPTV` 替换为 `你的用户名/IPTV` 即可调用自己仓库的资源。
5.  **手动触发更新**：
    - 在 **Actions** 页面，选择对应的工作流，点击 **Run workflow** 可随时手动更新。

---

## ⚠️ 免责声明

1.  **项目性质**：本项目为**纯技术开源工具**，仅用于个人技术研究、学习与非商业交流，**严禁任何商业用途**。
2.  **数据来源**：项目本身不存储、不制作、不修改任何直播流及 EPG 数据。所有内容均来自互联网公开可访问的资源，相关版权归原始提供方或广播电视机构所有。
3.  **无责任担保**：开发者按 **“现状”** 提供本工具，不保证数据的可用性、准确性、时效性及功能稳定性。对于因第三方源变更、网络问题等导致的功能异常，开发者无义务提供兜底维护。
4.  **使用者责任**：使用者需自行确保使用行为符合所在国家/地区的法律法规。因违规使用、恶意采集本工具引发的任何法律纠纷、经济损失或行政处罚，均由使用者自行承担全部责任，与项目开发者无关。
5.  **接受条款**：使用本项目即表示您已充分阅读、理解并自愿接受本声明全部条款。若不同意，请勿下载、安装或使用本项目的任何代码及资源。

---

## 📜 开源许可证
本项目基于 **MIT License** 开源。
© CCSH

---

## 🎁 支持与赞赏
如果这个工具对您有帮助，并希望支持项目的持续维护与优化，欢迎通过下方的赞赏码给予鼓励。感谢您的认可！

![赞赏码](https://raw.githubusercontent.com/CCSH/CCSH/refs/heads/main/ccsh.png)

---
**祝您使用愉快！**
