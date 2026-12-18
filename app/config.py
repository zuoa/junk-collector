import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BINLOG_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "binlog.db"
DATABASE_URL = (os.environ.get("BINLOG_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
IS_POSTGRES = DATABASE_URL.lower().startswith(("postgres://", "postgresql://"))
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "app" / "static"

# Background refresh interval (minutes), configurable via BINLOG_REFRESH_MINUTES
REFRESH_INTERVAL_MINUTES = max(5, int(os.environ.get("BINLOG_REFRESH_MINUTES", "15")))

# HTTP client defaults
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

HTTP_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# Category definitions (ordered for UI tabs)
CATEGORIES = [
    {"id": "all", "label": "全部", "short": "全部", "desc": "所有已清洗的电子设备与捡垃圾信息"},
    {"id": "deals", "label": "好价捡漏", "short": "好价", "desc": "白菜数码、史低、国补与全网好价"},
    {"id": "secondhand", "label": "二手出清", "short": "二手", "desc": "极客社区个人自用闲置与二手交易"},
    {"id": "minipc_nas", "label": "矿渣/NAS/软路由", "short": "矿渣NAS", "desc": "小主机、软路由、NAS、交换机与矿渣改造"},
    {"id": "diy_parts", "label": "DIY配件", "short": "配件", "desc": "CPU、显卡、主板、SSD、内存、电源散热"},
    {"id": "tinker", "label": "刷机折腾", "short": "折腾", "desc": "OpenWrt、拆机、救砖、开发板与改造指南"},
    {"id": "overseas", "label": "洋垃圾/海外", "short": "海外", "desc": "海淘数码好价与海外 TinyMiniMicro/SBC 情报"},
]

CATEGORY_MAP = {c["id"]: c for c in CATEGORIES}

# Standardized hardware/product device types for precision filtering & user-pinned favorites
DEVICE_TYPES = (
    "小主机/瘦客户机",
    "NAS/矿渣",
    "路由器/光猫",
    "交换机/网卡",
    "服务器/工作站",
    "开发板/SBC",
    "数据线/充电",
    "存储/SSD/硬盘",
    "内存",
    "CPU/主板",
    "显卡",
    "电源/散热/机箱",
    "手机/平板",
    "笔记本",
    "显示器/便携屏",
    "键鼠/拓展坞",
    "耳机/音频",
    "掌机/游戏机",
    "智能家居/摄像",
    "工具/仪表",
)
DEVICE_TYPE_SET = set(DEVICE_TYPES)

# Active automated sources registry
SOURCES = [
    {
        "id": "smzdm_digital",
        "name": "什么值得买·数码",
        "short": "值得买数码",
        "kind": "HTML",
        "url": "https://faxian.smzdm.com/h1s0t0f163c0p1/",
        "tier": "实时好价",
        "interval": "15分钟",
        "desc": "电脑数码频道实时好价爆料（含价格、商城与国补信息）",
    },
    {
        "id": "smzdm_haitao",
        "name": "什么值得买·海淘",
        "short": "值得买海淘",
        "kind": "RSS",
        "url": "https://haitao.smzdm.com/feed",
        "tier": "海淘低价",
        "interval": "30分钟",
        "desc": "海外数码与洋垃圾低价精选（已滤除非电子类）",
    },
    {
        "id": "smzdm_post",
        "name": "什么值得买·好文",
        "short": "值得买好文",
        "kind": "RSS",
        "url": "https://post.smzdm.com/feed",
        "tier": "折腾经验",
        "interval": "30分钟",
        "desc": "捡垃圾实战、NAS/软路由装机与硬件开箱晒单",
    },
    {
        "id": "v2ex_all4all",
        "name": "V2EX·二手交易",
        "short": "V2EX二手",
        "kind": "JSON API",
        "url": "https://www.v2ex.com/go/all4all",
        "tier": "二手出清",
        "interval": "15分钟",
        "desc": "程序员社区个人闲置数码出清，自用成色好、价格透明",
    },
    {
        "id": "v2ex_deals",
        "name": "V2EX·优惠车牌",
        "short": "V2EX优惠",
        "kind": "JSON API",
        "url": "https://www.v2ex.com/go/deals",
        "tier": "实时好价",
        "interval": "15分钟",
        "desc": "极客分享的数码促销、叠加券与漏洞好价",
    },
    {
        "id": "v2ex_hardware",
        "name": "V2EX·硬件/NAS/路由",
        "short": "V2EX硬件",
        "kind": "JSON API",
        "url": "https://www.v2ex.com/go/hardware",
        "tier": "硬件折腾",
        "interval": "20分钟",
        "desc": "聚合 hardware / nas / homelab / openwrt / router / pi 六大节点",
    },
    {
        "id": "right_enshan",
        "name": "恩山无线论坛·全区",
        "short": "恩山论坛",
        "kind": "HTML",
        "url": "https://www.right.com.cn/forum/forum.php",
        "tier": "矿渣/二手/固件",
        "interval": "15分钟",
        "desc": "深度聚合 OpenWrt、软路由X86、NAS、拆机乐园、斐讯N1矿渣及 3 大二手交易子版块",
        "supports_cookie": True,
        "requires_cookie": False,
    },
    {
        "id": "bilibili_junk",
        "name": "B站·捡垃圾视频",
        "short": "B站捡垃圾",
        "kind": "JSON API",
        "url": "https://search.bilibili.com/all?keyword=%E6%95%B0%E7%A0%81%E6%8D%A1%E5%9E%83%E5%9C%BE&order=pubdate",
        "tier": "视频行情",
        "interval": "20分钟",
        "desc": "实时汇聚数码捡垃圾、矿渣NAS、软路由与百元准系统最新视频",
        "supports_cookie": True,
        "requires_cookie": False,
    },
    {
        "id": "tieba_tuba",
        "name": "百度贴吧·图拉丁吧",
        "short": "图拉丁吧",
        "kind": "HTML",
        "url": "https://tieba.baidu.com/f?kw=%E5%9B%BE%E6%8B%89%E4%B8%81&ie=utf-8",
        "tier": "垃圾佬圣地",
        "interval": "15分钟",
        "desc": "图拉丁吧实时新帖与洋垃圾攒机情报",
        "supports_cookie": True,
        "requires_cookie": True,
    },
    {
        "id": "chiphell",
        "name": "Chiphell·电脑硬件",
        "short": "Chiphell",
        "kind": "HTML",
        "url": "https://www.chiphell.com/forum-2-1.html",
        "tier": "硬核硬件",
        "interval": "20分钟",
        "desc": "Chiphell 电脑讨论与硬件拆解评测",
        "supports_cookie": True,
        "requires_cookie": True,
    },
    {
        "id": "nodeseek",
        "name": "NodeSeek",
        "short": "NodeSeek",
        "kind": "RSS",
        "url": "https://www.nodeseek.com/",
        "tier": "极客交易",
        "interval": "15分钟",
        "desc": "极客社区闲置硬件、软路由、服务器与羊毛情报（已去水）",
    },
    {
        "id": "expreview",
        "name": "超能网",
        "short": "超能网",
        "kind": "RSS",
        "url": "https://www.expreview.com/",
        "tier": "DIY行情",
        "interval": "30分钟",
        "desc": "硬核 PC 硬件拆解评测、显卡/CPU/电源/SSD 行情",
    },
    {
        "id": "ithome",
        "name": "IT之家·硬件",
        "short": "IT之家",
        "kind": "RSS",
        "url": "https://www.ithome.com/",
        "tier": "降价快讯",
        "interval": "20分钟",
        "desc": "国内最快的硬件降价、国补与迷你主机/存储新品快讯（已筛硬件）",
    },
    {
        "id": "sth",
        "name": "ServeTheHome",
        "short": "STH洋垃圾",
        "kind": "RSS",
        "url": "https://www.servethehome.com/",
        "tier": "海外洋垃圾",
        "interval": "60分钟",
        "desc": "全球 1L 小主机 (TinyMiniMicro)、二手服务器与交换机评测圣经",
    },
    {
        "id": "cnx_software",
        "name": "CNX Software",
        "short": "CNX硬件",
        "kind": "RSS",
        "url": "https://www.cnx-software.com/",
        "tier": "开发板/SBC",
        "interval": "60分钟",
        "desc": "开源开发板、N100 软路由、廉价 ARM 盒子与嵌入式设备",
    },
    {
        "id": "liliputing",
        "name": "Liliputing",
        "short": "Liliputing",
        "kind": "RSS",
        "url": "https://liliputing.com/",
        "tier": "迷你主机",
        "interval": "60分钟",
        "desc": "高性价比 Mini PC、掌机、开源掌上设备与低价折腾硬件",
    },
    {
        "id": "lajilao_top",
        "name": "垃圾佬点拓扑",
        "short": "垃圾佬拓扑",
        "kind": "HTML",
        "url": "https://lajilao.top/forum.php",
        "tier": "老硬件/硬改",
        "interval": "20分钟",
        "desc": "垂直电子垃圾论坛：拆机、手工硬改、拆机板固件、开车与二手出售",
    },
    {
        "id": "fnnas_hardware",
        "name": "飞牛社区·老机/矿渣NAS",
        "short": "飞牛硬件",
        "kind": "HTML",
        "url": "https://club.fnnas.com/forum.php?mod=forumdisplay&fid=18",
        "tier": "老机复活NAS",
        "interval": "20分钟",
        "desc": "旧电脑、淘汰笔记本与 RK3568/RK3588 ARM 矿渣盒子刷飞牛 NAS 改造",
    },
    {
        "id": "tieba_junk_bars",
        "name": "贴吧·垃圾佬/瘦客户机/软路由",
        "short": "贴吧垃圾佬",
        "kind": "JSON API",
        "url": "https://tieba.baidu.com/f?kw=%E5%9E%83%E5%9C%BE%E4%BD%AC&ie=utf-8",
        "tier": "二手/老设备",
        "interval": "20分钟",
        "desc": "免登录直采垃圾佬吧、瘦客户机吧、捡垃圾吧、软路由吧、NAS吧与洋垃圾手机吧",
    },
    {
        "id": "koolcenter",
        "name": "酷友社·老路由/硬件固件",
        "short": "酷友社",
        "kind": "JSON API",
        "url": "https://www.koolcenter.com/",
        "tier": "路由固件",
        "interval": "30分钟",
        "desc": "原 KoolShare，华硕/网件老路由梅林改版固件、iStoreOS 与硬件折腾",
    },
    {
        "id": "bilibili_retro",
        "name": "B站·老设备/洋垃圾/拆机复活",
        "short": "B站老设备",
        "kind": "JSON API",
        "url": "https://search.bilibili.com/all?keyword=%E6%B4%8B%E5%9E%83%E5%9C%BE%20%E6%89%8B%E6%9C%BA&order=pubdate",
        "tier": "老机视频",
        "interval": "25分钟",
        "desc": "聚焦洋垃圾手机、瘦客户机改装、电子垃圾改造与老硬件复活（共享 B站字幕 Cookie）",
    },
    {
        "id": "sth_deals",
        "name": "STH论坛·企业退役车牌",
        "short": "STH车牌",
        "kind": "RSS",
        "url": "https://forums.servethehome.com/index.php?forums/great-deals.8/",
        "tier": "退役服务器",
        "interval": "30分钟",
        "desc": "全球 Homelab 垃圾佬第一企业级退役服务器、U.2 固态、万兆卡与二手小主机爆料",
    },
    {
        "id": "hackaday",
        "name": "Hackaday·废旧硬件改造",
        "short": "Hackaday",
        "kind": "RSS",
        "url": "https://hackaday.com/",
        "tier": "硬核魔改",
        "interval": "60分钟",
        "desc": "废旧电子设备拆机逆向、绝版外设复活与硬核 DIY 改造项目",
    },
    {
        "id": "retro_handhelds",
        "name": "Retro Handhelds·复古掌机",
        "short": "复古掌机",
        "kind": "RSS",
        "url": "https://retrohandhelds.gg/",
        "tier": "开源/复古掌机",
        "interval": "60分钟",
        "desc": "高性价比开源掌机、老游戏机改装与怀旧硬件实测",
    },
    {
        "id": "retro_revival",
        "name": "极客老机复活·pmOS/iFixit",
        "short": "老机复活",
        "kind": "RSS",
        "url": "https://www.jeffgeerling.com/",
        "tier": "拆机/Linux复活",
        "interval": "60分钟",
        "desc": "聚合 Jeff Geerling、postmarketOS（老手机刷 Linux）与 iFixit 拆机维修报告",
    },
]

SOURCE_MAP = {s["id"]: s for s in SOURCES}

# Credential-configurable sources metadata for the local backend panel
CREDENTIAL_SOURCES = [
    {
        "source_id": "tieba_tuba",
        "name": "百度贴吧 · 图拉丁吧",
        "required": True,
        "site_url": "https://tieba.baidu.com/f?kw=%E5%9B%BE%E6%8B%89%E4%B8%81&ie=utf-8",
        "guide": "先在浏览器打开图拉丁吧（确保能正常看到帖子列表），按 F12 -> Network -> 刷新页面 -> 选中第一个 f?kw=... 请求 -> 复制 Request Headers 中的完整 Cookie（关键字段含 BAIDUID / BDUSS）。",
        "cookie_placeholder": "粘贴完整 Cookie，例如：BAIDUID=...; BDUSS=...; STOKEN=...",
        "extra_label": "贴吧名称（逗号分隔，默认：图拉丁）",
        "extra_key": "bars",
        "extra_default": "图拉丁",
    },
    {
        "source_id": "chiphell",
        "name": "Chiphell · 电脑硬件区",
        "required": True,
        "site_url": "https://www.chiphell.com/forum-2-1.html",
        "guide": "先在浏览器访问 Chiphell 电脑讨论区完成页面加载，按 F12 -> Network -> 刷新 -> 复制 forum-2-1.html 请求头中的完整 Cookie，并点击下方按钮填入同浏览器的 User-Agent（WAF 会校验 Cookie 与 UA 一致）。",
        "cookie_placeholder": "粘贴完整 Cookie，例如：sl-session=...; cpn_2132_saltkey=...",
        "extra_label": "采集板块 fid（逗号分隔，默认：2=电脑讨论,240=外设）",
        "extra_key": "fids",
        "extra_default": "2",
    },
    {
        "source_id": "bilibili_junk",
        "name": "B站 · 捡垃圾视频与中文字幕",
        "required": False,
        "site_url": "https://search.bilibili.com/all?keyword=%E6%95%B0%E7%A0%81%E6%8D%A1%E5%9E%83%E5%9C%BE&order=pubdate",
        "guide": "免登录仅抓取视频标题与简介；填入登录后的 B站 Cookie（必须包含 SESSDATA 字段）后，系统会自动通过 Wbi 播放器接口抓取视频的「中文字幕 / AI 中文字幕」全文，供本地阅读和大模型深度分析！",
        "cookie_placeholder": "推荐填入含 SESSDATA 的完整 B站 Cookie，例如：buvid3=...; SESSDATA=...; bili_jct=...",
        "extra_label": "搜索关键词（逗号分隔）",
        "extra_key": "keywords",
        "extra_default": "数码捡垃圾,矿渣 NAS,软路由 捡垃圾,百元 准系统",
    },
    {
        "source_id": "right_enshan",
        "name": "恩山无线论坛 · 核心子版块",
        "required": False,
        "site_url": "https://www.right.com.cn/forum/forum.php",
        "guide": "默认已可免登录直采 OpenWrt / 软路由 / NAS / 拆机 / 斐讯矿渣 / 二手交易 8 大核心子版块；如需抓取登录可见板块或更多分页，可填入浏览器 Cookie。",
        "cookie_placeholder": "可选：粘贴恩山 Cookie，例如：rHEX_2132_auth=...; rHEX_2132_saltkey=...",
        "extra_label": "子版块 fid（逗号分隔，默认：72,169,73,80,158,88,288,292）",
        "extra_key": "fids",
        "extra_default": "72,169,73,80,158,88,288,292",
    },
]

CREDENTIAL_SOURCE_MAP = {c["source_id"]: c for c in CREDENTIAL_SOURCES}

# External quick-search portals (for platforms still needing manual/app browsing)
MANUAL_PORTALS = [
    {
        "name": "闲鱼搜货",
        "url_tpl": "https://www.goofish.com/search?q={q}",
        "default_q": "矿渣 N100 准系统",
        "reason": "App 强风控需登录，支持一键带词直达比价",
    },
    {
        "name": "值得买搜好价",
        "url_tpl": "https://search.smzdm.com/?c=faxian&s={q}&v=b",
        "default_q": "捡垃圾 迷你主机",
        "reason": "按最新排序直达全站关键词好价检索",
    },
    {
        "name": "图拉丁吧搜",
        "url_tpl": "https://tieba.baidu.com/f/search/res?ie=utf-8&kw=%E5%9B%BE%E6%8B%89%E4%B8%81&qw={q}",
        "default_q": "捡垃圾",
        "reason": "已支持后台填 Cookie 自动采集，也可直达吧内搜索",
    },
    {
        "name": "B站最新视频",
        "url_tpl": "https://search.bilibili.com/all?keyword={q}&order=pubdate",
        "default_q": "数码捡垃圾",
        "reason": "已接入自动采集，支持带词直达更多视频",
    },
    {
        "name": "恩山站内搜",
        "url_tpl": "https://www.right.com.cn/forum/search.php?mod=forum&srchtxt={q}",
        "default_q": "OpenWrt",
        "reason": "已接入 8 大核心子版块采集，也可精准搜固件",
    },
    {
        "name": "Chiphell",
        "url_tpl": "https://www.chiphell.com/forum-2-1.html",
        "default_q": "",
        "reason": "已支持后台填 Cookie+UA 自动采集，也可直达电脑讨论区",
    },
]
