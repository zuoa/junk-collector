import re
from typing import Optional

# USD to CNY rough conversion for unified price ceiling filtering
USD_TO_CNY = 7.25

# Strong noise / non-electronics rejection words (for mixed feeds)
NOISE_KEYWORDS = (
    "茅台", "白酒", "五粮液", "红酒", "啤酒", "奶茶", "咖啡", "零食", "鱼饼", "腰果",
    "坚果", "洗洁精", "洗衣液", "羽绒服", "卫衣", "冲锋衣", "内衣", "牛仔裤", "运动鞋",
    "跑鞋", "护肤", "面膜", "口红", "母婴", "纸尿裤", "奶粉", "猫粮", "狗粮", "猫砂",
    "家政", "保洁", "外卖", "蟹煲", "火锅", "自助餐", "景区", "机票", "酒店", "复联",
    "电影票", "演唱会", "话费", "礼品卡", "会员卡", "腾讯视频", "爱奇艺", "网易云",
    "百度网盘", "夸克网盘", "WPS会员", "代购", "星座", "万年历", "黄历", "小说",
    "汽车", "新能源车", "纯电", "混动", "吉利", "比亚迪", "特斯拉", "蔚来", "小鹏",
    "理想汽车", "问界", "小米SU7", "小米YU7", "轮胎", "机油", "车险", "驾照",
    "基金", "股票", "理财", "房贷", "租房", "合租", "求职", "简历", "相亲", "考研",
    "医保", "社保", "感冒", "牙膏", "电动牙刷头", "折叠车", "自行车", "公路车",
    "摩托车", "露营", "钓鱼", "直播源", "iptv", "卫视", "看电视", "软件合集",
)

# Short ASCII tokens that must match whole words (prevents "panasonic" matching "nas", "farm" matching "arm")
_ASCII_WORD_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _kw_in_text(kw: str, text_lower: str) -> bool:
    if kw.isascii() and len(kw.strip()) <= 4 and kw.strip().isalnum():
        pat = _ASCII_WORD_RE_CACHE.get(kw)
        if pat is None:
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(kw.strip())}(?![a-z0-9])")
            _ASCII_WORD_RE_CACHE[kw] = pat
        return bool(pat.search(text_lower))
    return kw in text_lower


def _any_kw(kws: tuple[str, ...], text_lower: str) -> bool:
    return any(_kw_in_text(k, text_lower) for k in kws)

# Electronics / hardware whitelist keywords (used to filter broad sources)
HARDWARE_KEYWORDS = (
    # Core 垃圾佬 / 网络 / 存储 / 折腾
    "矿渣", "捡垃圾", "洋垃圾", "垃圾佬", "软路由", "硬路由", "路由器", "openwrt", "padavan",
    "immortalwrt", "routeros", "爱快", "ikuai", "pve", "proxmox", "esxi", "unraid", "群晖",
    "飞牛", "fnos", "nas", "私有云", "玩客云", "斐讯", "蜗牛星际", "n1盒子", "网心云", "京东云",
    "交换机", "poe", "光猫", "猫棒", "2.5g", "万兆", "10g", "sfp", "wifi6", "wifi7", "mesh",
    "telnet", "ssh", "ttl", "uboot", "breed", "刷机", "救砖", "固件", "拆机", "魔改",
    "工控机", "准系统", "小主机", "迷你主机", "mini pc", "minipc", "瘦客户机", "tinyminimicro",
    "n100", "n150", "n95", "n97", "n305", "j4125", "j1900", "j6412", "n5105", "n6005", "i226", "rtl8125",
    "rk3399", "rk3566", "rk3568", "rk3588", "云终端", "硬改", "梅林", "istoreos", "老旗舰", "复古掌机", "开源掌机",
    "开发板", "树莓派", "raspberry", "香橙派", "orangepi", "esp32", "stm32", "单片机", "risc-v",
    "arm", "sbc", "homelab", "机柜", "服务器", "至强", "xeon", "ecc", "epyc", "ipmi", "bmc", "supermicro", "nvdimm",
    # PC DIY 配件
    "cpu", "处理器", "主板", "显卡", "gpu", "rtx", "gtx", "rx ", "radeon", "amd", "intel",
    "锐龙", "酷睿", "ryzen", "ultra", "内存", "ddr4", "ddr5", "固态", "ssd", "nvme", "m.2",
    "机械硬盘", "hdd", "企业盘", "氦气盘", "硬盘盒", "阵列卡", "hba", "直通", "电源", "金牌",
    "散热器", "水冷", "机箱", "itx", "matx", "风扇", "硅脂", "显示器", "便携屏", "oled", "miniled",
    # 消费电子与外设
    "macbook", "mac mini", "imac", "ipad", "iphone", "apple", "watch", "airpods", "thinkpad",
    "笔记本", "台式机", "平板", "手机", "掌机", "steam deck", "switch", "ps5", "xbox", "手柄",
    "机械键盘", "键盘", "鼠标", "耳机", "音响", "解码器", "dac", "功放", "充电器", "充电头",
    "氮化镓", "gan", "充电宝", "移动电源", "拓展坞", "雷电", "usb4", "type-c", "数据线",
    "摄像机", "摄像头", "相机", "镜头", "云台", "大疆", "运动相机", "无人机", "投影仪",
    "电子书", "kindle", "墨水屏", "打印机", "3d打印", "示波器", "电烙铁", "万用表", "热风枪",
    "ups", "电池", "电芯", "蓝牙", "zigbee", "home assistant", "智能家居", "传感器", "网关",
    "盒子", "电视盒子", "播放器", "采集卡", "声卡", "麦克风", "网卡", "主板套装",
    # English hardware terms
    "server", "router", "switch", "motherboard", "storage", "workstation", "laptop", "handheld",
    "board", "soc", "pcie", "sata", "usb-c", "ethernet", "firewall", "cluster", "bios", "firmware",
    "teardown", "repair", "solder", "pcb", "fpga", "microcontroller",
)

# Category detection signals
MINIPC_NAS_KWS = (
    "矿渣", "软路由", "硬路由", "路由器", "nas", "私有云", "群晖", "飞牛", "fnos", "pve", "proxmox",
    "unraid", "openwrt", "routeros", "爱快", "交换机", "poe", "光猫", "猫棒", "2.5g", "万兆",
    "小主机", "迷你主机", "mini pc", "minipc", "准系统", "工控机", "瘦客户机", "n100", "n150",
    "n305", "j4125", "j1900", "n5105", "玩客云", "斐讯", "蜗牛", "网心云", "京东云", "homelab",
    "服务器", "至强", "xeon", "mac mini", "盒子", "机柜", "ups", "i226", "ax3000", "ax6000",
)

TINKER_KWS = (
    "刷机", "固件", "救砖", "telnet", "ssh", "ttl", "uboot", "breed", "拆机", "拆解", "改装",
    "魔改", "维修", "开卡", "量产", "编译", "openwrt", "padavan", "immortalwrt", "树莓派",
    "raspberry", "香橙派", "esp32", "开发板", "单片机", "电烙铁", "示波器", "3d打印",
    "home assistant", "zigbee", "直通", "教程", "折腾", "救活", "pcb", "firmware", "teardown",
)

DIY_PARTS_KWS = (
    "cpu", "处理器", "主板", "显卡", "rtx", "rx ", "amd", "intel", "锐龙", "酷睿", "ryzen",
    "内存", "ddr4", "ddr5", "固态", "ssd", "nvme", "m.2", "机械硬盘", "hdd", "企业盘",
    "硬盘盒", "电源", "散热", "水冷", "机箱", "itx", "风扇", "显示器", "便携屏", "显卡坞",
    "网卡", "阵列卡", "主板套装", "gpu", "motherboard",
)

SECONDHAND_KWS = (
    "出 ", "出一", "出个", "出两", "出套", "出自用", "闲置", "二手", "自用", "包邮", "面交",
    "明盘", "收个", "求购", "回血", "退烧", "成色", "箱说全", "仅拆", "咸鱼", "闲鱼",
)

# Tag rules: (display_tag, tuple_of_match_keywords)
TAG_RULES = [
    ("矿渣", ("矿渣", "玩客云", "斐讯", "蜗牛", "网心云", "京东云", "魔百盒", "oes", "rk3399", "rk3568", "rk3588")),
    ("瘦客户机", ("瘦客户机", "云终端", "thin client", "tinyminimicro", "hp t6", "hp t7", "wyse", "j6412")),
    ("OpenWrt", ("openwrt", "immortalwrt", "padavan", "breed", "uboot", "刷wrt", "梅林", "istoreos")),
    ("软路由", ("软路由", "routeros", "爱快", "ikuai", "i226", "双网口", "多网口", "旁路由")),
    ("NAS", ("nas", "群晖", "飞牛", "fnos", "unraid", "私有云", "盘位", "黑群")),
    ("小主机", ("小主机", "迷你主机", "mini pc", "minipc", "准系统", "工控机", "tinyminimicro", "mac mini")),
    ("N100/低功耗", ("n100", "n150", "n95", "n97", "n305", "j4125", "n5105", "j1900")),
    ("路由器", ("路由器", "光猫", "wifi6", "wifi7", "ax3000", "ax6000", "mesh", "7615")),
    ("交换机/PoE", ("交换机", "poe", "2.5g", "万兆", "10g", "sfp", "光口")),
    ("开发板", ("树莓派", "raspberry", "香橙派", "orangepi", "esp32", "开发板", "risc-v", "sbc")),
    ("存储/SSD", ("ssd", "固态", "nvme", "机械硬盘", "hdd", "企业盘", "硬盘盒", "m.2", "内存", "ddr")),
    ("CPU/显卡", ("显卡", "rtx", "radeon", "rx ", "cpu", "锐龙", "酷睿", "主板", "至强", "xeon")),
    ("外设/充电", ("氮化镓", "充电器", "充电宝", "键盘", "鼠标", "显示器", "便携屏", "拓展坞", "耳机")),
    ("国补/史低", ("国补", "国家补贴", "史低", "历史低价", "历史新低", "白菜", "神价")),
    ("刷机/拆机", ("刷机", "拆机", "拆解", "telnet", "救砖", "魔改", "改装", "固件")),
    ("包邮/自用", ("包邮", "自用", "明盘", "箱说全")),
]

# Price extraction patterns (supports comma-formatted numbers like $2,599 or ¥1,299.50)
_NUM = r"((?:\d{1,3}(?:,\d{3})+|\d{1,6})(?:\.\d{1,2})?)"
_CNY_PATTERNS = [
    re.compile(rf"[¥￥]\s*{_NUM}"),
    re.compile(rf"(?<![A-Za-z0-9.]){_NUM}\s*(?:元|块(?:钱)?)"),
    re.compile(rf"(?:RMB|rmb|CNY)\s*{_NUM}"),
    re.compile(rf"(?<![A-Za-z0-9.]){_NUM}\s*(?:包邮|出|明盘|顺丰包邮|到付|自提|r\b|R\b)"),
    re.compile(rf"(?:明盘|价格|现价|特价|到手|低至|仅需)\s*[:：]?\s*{_NUM}"),
]
_USD_PATTERN = re.compile(rf"\$\s*{_NUM}")


def _to_float(num_str: str) -> float:
    return float(num_str.replace(",", ""))


def extract_price(title: str, price_hint: str = "", summary: str = "") -> tuple[str, Optional[float]]:
    """Return (display_price_text, normalized_cny_float_or_None)."""
    # 1. Explicit price hint from structured sources like SMZDM
    if price_hint:
        hint = price_hint.strip()
        m_cny = _CNY_PATTERNS[1].search(hint) or _CNY_PATTERNS[0].search(hint)
        if m_cny:
            val = _to_float(m_cny.group(1))
            if 0.1 <= val <= 99999:
                fmt = f"¥{int(val)}" if val.is_integer() else f"¥{val:.2f}".rstrip("0").rstrip(".")
                return fmt, val
        m_usd = _USD_PATTERN.search(hint)
        if m_usd:
            usd = _to_float(m_usd.group(1))
            if 1 <= usd <= 20000:
                fmt = f"${int(usd)}" if usd.is_integer() else f"${usd:.2f}".rstrip("0").rstrip(".")
                return fmt, round(usd * USD_TO_CNY, 1)

    # 2. Parse from title first, then summary (only explicit currency markers in summary)
    for text, allow_loose in ((title, True), (summary[:160], False)):
        if not text:
            continue
        patterns = _CNY_PATTERNS if allow_loose else _CNY_PATTERNS[:3]
        for pat in patterns:
            m = pat.search(text)
            if m:
                val = _to_float(m.group(1))
                # Reject likely year numbers (2020-2030) if matched loosely
                if allow_loose and pat is _CNY_PATTERNS[3] and 2020 <= val <= 2030:
                    continue
                if 0.5 <= val <= 99999:
                    fmt = f"¥{int(val)}" if val.is_integer() else f"¥{val:.2f}".rstrip("0").rstrip(".")
                    return fmt, val
        m_usd = _USD_PATTERN.search(text)
        if m_usd:
            usd = _to_float(m_usd.group(1))
            if 1 <= usd <= 20000:
                fmt = f"${int(usd)}" if usd.is_integer() else f"${usd:.2f}".rstrip("0").rstrip(".")
                return fmt, round(usd * USD_TO_CNY, 1)

    return "", None


def is_relevant_electronics(source_id: str, title: str, summary: str = "") -> bool:
    """Filter out non-electronics noise from broad/mixed feeds."""
    combined = f"{title} {summary[:200]}".lower()

    # Dedicated hardware/digital sources pass unless explicitly junk/announcement
    if source_id in (
        "smzdm_digital", "expreview", "sth", "sth_deals", "cnx_software", "liliputing",
        "v2ex_hardware", "chiphell", "lajilao_top", "fnnas_hardware", "koolcenter",
        "hackaday", "retro_handhelds", "retro_revival",
    ):
        return True

    # Reject obvious non-electronics noise
    if _any_kw(NOISE_KEYWORDS, combined):
        # Allow through only if strong hardware keyword is ALSO present in title
        t_low = title.lower()
        if not _any_kw(HARDWARE_KEYWORDS, t_low):
            return False

    # Enshan forum: keep networking/router/NAS/hardware/secondhand, drop desktop software & pure IPTV channel lists
    if source_id == "right_enshan":
        soft_noise = (
            "万年历", "黄历", "星座", "视频格式转换", "视频播放器", "mpc-hc", "blender",
            "看图软件", "壁纸", "iptv", "直播源", "卫视", "歌单", "音乐播放器", "破解版",
            "绿色版", "办公软件", "下载工具",
        )
        if _any_kw(soft_noise, combined):
            return False
        return True

    # 图拉丁吧 & 贴吧垃圾佬/瘦客户机/软路由/NAS/洋垃圾手机: keep DIY/hardware/secondhand posts, drop off-topic water/spam
    if source_id in ("tieba_tuba", "tieba_junk_bars"):
        if _any_kw(HARDWARE_KEYWORDS, combined):
            return True
        tuba_extra = (
            "配置", "装机", "图吧", "预算", "主机", "二手", "闲鱼", "翻车", "捡漏", "矿卡", "寨板",
            "整机", "散热", "跑分", "超频", "准系统", "索尼", "xzp", "lg", "pixel", "三星", "老旗舰",
            "瘦客户机", "云终端", "交易", "明盘", "包邮", "出 ", "出一", "收个",
        )
        return _any_kw(tuba_extra, combined)

    # B站视频搜索: require strong hardware/electronics keyword in title or description (filters out unrelated drama clips containing "垃圾")
    if source_id in ("bilibili_junk", "bilibili_retro"):
        return _any_kw(HARDWARE_KEYWORDS, combined)

    # Broad feeds (SMZDM post/haitao, IT之家, NodeSeek, V2EX all4all/deals) require hardware keyword match
    if _any_kw(HARDWARE_KEYWORDS, combined):
        return True

    # For V2EX secondhand (all4all), also accept obvious personal electronics sales patterns
    if source_id == "v2ex_all4all":
        extra_v2 = ("mac", "air", "pro", "mini", "pad", "watch", "sony", "bose", "logitech", "罗技", "戴尔", "联想", "华为", "小米", "红米", "中兴", "华硕", "技嘉", "微星", "七彩虹", "群晖", "威联通", "极空间", "绿联", "零刻", "铭凡", "倍思", "安克", "酷态科", "京造")
        if _any_kw(extra_v2, combined):
            return True

    return False


def classify_category(source_id: str, title: str, summary: str = "", price_cny: Optional[float] = None) -> str:
    """Assign the best 垃圾佬 category."""
    text = f"{title} {summary[:160]}".lower()
    t_low = title.lower()

    if source_id in ("sth", "sth_deals", "cnx_software", "liliputing", "smzdm_haitao", "retro_handhelds"):
        return "overseas"

    if source_id in ("hackaday", "retro_revival"):
        return "tinker"

    if source_id == "lajilao_top":
        if "出售" in summary or "开车" in summary or _any_kw(SECONDHAND_KWS, t_low):
            return "secondhand"
        if _any_kw(MINIPC_NAS_KWS, text):
            return "minipc_nas"
        return "tinker"

    if source_id == "fnnas_hardware":
        if _any_kw(TINKER_KWS, t_low):
            return "tinker"
        return "minipc_nas"

    if source_id == "koolcenter":
        if _any_kw(TINKER_KWS, text) or "固件" in text or "梅林" in text:
            return "tinker"
        return "minipc_nas"

    if source_id == "v2ex_all4all":
        return "secondhand"

    if source_id == "right_enshan":
        if "二手" in summary or _any_kw(("出", "收", "闲置", "二手", "包邮", "明盘"), t_low):
            return "secondhand"
        if "拆机" in summary or "OpenWrt" in summary or _any_kw(("刷", "固件", "telnet", "ssh", "uboot", "breed", "救砖", "教程", "开telnet", "直通", "拆机"), text):
            return "tinker"
        return "minipc_nas"

    if source_id in ("tieba_tuba", "tieba_junk_bars"):
        if _any_kw(SECONDHAND_KWS, t_low):
            return "secondhand"
        if _any_kw(MINIPC_NAS_KWS, text):
            return "minipc_nas"
        if _any_kw(TINKER_KWS, t_low):
            return "tinker"
        return "diy_parts"

    if source_id == "chiphell":
        if _any_kw(MINIPC_NAS_KWS, t_low):
            return "minipc_nas"
        if _any_kw(TINKER_KWS, t_low):
            return "tinker"
        return "diy_parts"

    if source_id in ("bilibili_junk", "bilibili_retro"):
        if _any_kw(MINIPC_NAS_KWS, text):
            return "minipc_nas"
        if _any_kw(DIY_PARTS_KWS, t_low):
            return "diy_parts"
        return "tinker"

    if source_id == "smzdm_digital":
        if _any_kw(MINIPC_NAS_KWS, t_low):
            return "minipc_nas"
        if _any_kw(DIY_PARTS_KWS, t_low):
            return "diy_parts"
        return "deals"

    if source_id == "v2ex_deals":
        return "deals"

    if source_id == "expreview":
        if _any_kw(MINIPC_NAS_KWS, t_low):
            return "minipc_nas"
        return "diy_parts"

    # Content-based routing for remaining sources (v2ex_hardware, smzdm_post, nodeseek, ithome)
    if _any_kw(SECONDHAND_KWS, t_low) and source_id in ("nodeseek", "v2ex_hardware"):
        return "secondhand"
    if _any_kw(MINIPC_NAS_KWS, text):
        return "minipc_nas"
    if _any_kw(TINKER_KWS, text):
        return "tinker"
    if _any_kw(DIY_PARTS_KWS, text):
        return "diy_parts"
    if price_cny is not None or _any_kw(("国补", "降价", "史低", "好价", "优惠", "特价", "清仓"), t_low):
        return "deals"
    return "tinker"


def extract_tags(title: str, summary: str = "", mall: str = "", price_cny: Optional[float] = None) -> list[str]:
    """Extract up to 3 compact high-signal tags."""
    text = f"{title} {summary[:120]}".lower()
    tags: list[str] = []

    if price_cny is not None and price_cny <= 100:
        tags.append("百元白菜")

    for tag, kws in TAG_RULES:
        if _any_kw(kws, text):
            if tag not in tags:
                tags.append(tag)
        if len(tags) >= 3:
            break

    return tags[:3]


def compute_junk_score(
    source_id: str,
    title: str,
    price_cny: Optional[float],
    tags: list[str],
    replies: int = 0,
) -> int:
    """Heuristic '垃圾佬含金量' score (0-100) for '高含金量优先' sorting."""
    score = 40
    t_low = title.lower()

    # Price sweet spots for 垃圾佬
    if price_cny is not None:
        if price_cny <= 50:
            score += 24
        elif price_cny <= 150:
            score += 20
        elif price_cny <= 400:
            score += 14
        elif price_cny <= 1000:
            score += 8

    # High-signal 垃圾佬 keywords
    high_signal = (
        "矿渣", "捡垃圾", "洋垃圾", "准系统", "openwrt", "软路由", "nas", "史低",
        "白菜", "国补", "n100", "n150", "poe", "万兆", "2.5g", "包邮", "明盘",
        "刷机", "拆机", "tinyminimicro", "工控机", "树莓派", "玩客云", "斐讯",
    )
    hits = sum(1 for k in high_signal if k in t_low)
    score += min(hits * 9, 27)

    # Source signal boost
    if source_id in ("smzdm_digital", "v2ex_all4all", "right_enshan", "tieba_tuba", "tieba_junk_bars", "chiphell", "lajilao_top", "sth_deals"):
        score += 8
    elif source_id in ("v2ex_deals", "bilibili_junk", "bilibili_retro", "sth", "cnx_software", "fnnas_hardware", "koolcenter", "hackaday"):
        score += 5

    # Community discussion heat
    if replies > 0:
        score += min(replies, 15)

    return min(score, 100)


_BRACKET_PREFIX_RE = re.compile(r"^(?:【[^】]{1,24}】|\[[^\]]{1,24}\]|「[^」]{1,12}」|\([^)]{1,16}\)\s*)+")
_NOISE_PREFIX_RE = re.compile(
    r"^(?:移动端[:：]|京东[:：]|天猫[:：]|拼多多[:：]|百亿补贴[:：]?|政府补贴\d+%/?|国补\d*%?/?|"
    r"出一个?|出个|出两[台个只]?|出套|出自用|出一台|收一台|收个|求购|求助|请教|急出|明盘出|闲置出|自用出)\s*"
)
_HASH_TAG_RE = re.compile(r"#\S+")
_TRAILING_PRICE_RE = re.compile(r"(?:[¥￥$]\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*(?:元|块(?:钱)?|包邮))")
_PUNCT_SPLIT_RE = re.compile(r"[，,。！？!?\n|｜—–·•：:]+")


def clean_product_query(title: str, hardware: Optional[list[str]] = None) -> str:
    """Fallback product-name cleaner for Goofish search before AI product_name is extracted."""
    if hardware:
        for h in hardware:
            h_clean = str(h).strip()
            if 2 <= len(h_clean) <= 24:
                return h_clean

    s = (title or "").strip()
    s = _HASH_TAG_RE.sub(" ", s)
    s = _BRACKET_PREFIX_RE.sub("", s).strip()
    s = _NOISE_PREFIX_RE.sub("", s).strip()
    s = _TRAILING_PRICE_RE.sub(" ", s)
    # Remove common non-product clickbait/action phrases
    for phrase in (
        "OpenWrt", "ImmortalWrt", "Padavan", "刷机", "救砖", "固件分享", "开telnet",
        "全网首拆", "拆机", "评测", "开箱", "实测", "上手", "教程", "避雷", "避坑",
        "怎么样", "值得买吗", "能买吗", "够用吗", "行不行", "怎么办", "推荐一下",
        "政府补贴", "国家补贴", "官方标配", "现货速发", "顺丰包邮", "包邮",
    ):
        s = re.sub(re.escape(phrase), " ", s, flags=re.I)

    # Take the first meaningful clause and trim to 2-3 core tokens (~18 chars)
    parts = [p.strip() for p in _PUNCT_SPLIT_RE.split(s) if len(p.strip()) >= 2]
    cand = parts[0] if parts else s
    cand = re.sub(r"\s+", " ", cand).strip()
    if len(cand) > 22:
        words = cand.split(" ")
        acc = ""
        for w in words:
            if len(acc) + len(w) + (1 if acc else 0) <= 22:
                acc = f"{acc} {w}".strip()
            else:
                break
        cand = acc or cand[:20]
    return cand.strip()


def resolve_goofish_query(item: dict) -> str:
    """Resolve the best Goofish search query: AI product_name > AI hardware > cleaned title."""
    pn = (item.get("product_name") or "").strip()
    if pn:
        return pn[:28]
    # If LLM explicitly analyzed this item and left both product_name & hardware empty, it's not a buyable product
    if item.get("llm_status") == "done" and not item.get("hardware"):
        return ""
    return clean_product_query(item.get("title") or "", item.get("hardware") or [])


# Ordered from most specific accessory/device to broader hardware types
_DEVICE_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("数据线/充电", (
        "数据线", "充电线", "快充线", "编织线", "type-c线", "c2c", "c to c", "雷电线", "usb4线", "hdmi线", "dp线", "网线", "光纤跳线",
        "充电器", "充电头", "氮化镓", "gan", "充电宝", "移动电源", "排插", "插线板", "桌面充", "车充", "无线充", "诱骗线", "pd快充",
    )),
    ("键鼠/拓展坞", (
        "机械键盘", "键盘", "鼠标", "轨迹球", "鼠标垫", "键帽", "轴体", "拓展坞", "扩展坞", "分线器", "hub", "雷电坞", "kvm", "采集卡",
    )),
    ("耳机/音频", (
        "耳机", "耳塞", "airpods", "音箱", "音响", "蓝牙音箱", "解码器", "耳放", "功放", "dac", "声卡", "麦克风", "麦", "hifi", "动铁", "tws",
    )),
    ("掌机/游戏机", (
        "掌机", "开源掌机", "复古掌机", "steam deck", "rog ally", "switch", "ps5", "ps4", "psv", "psp", "3ds", "xbox", "手柄", "playdate", "anbernic", "miyoo", "retroid", "ayaneo", "游戏机",
    )),
    ("显示器/便携屏", (
        "显示器", "便携屏", "副屏", "墨水屏", "电子书", "kindle", "boox", "投影仪", "oled屏", "4k屏", "高刷屏", "色域屏幕", "hdmi接口5寸",
    )),
    ("交换机/网卡", (
        "交换机", "poe交换机", "管理交换机", "网卡", "万兆网卡", "2.5g网卡", "光口卡", "sfp+", "cx4", "cx3", "x520", "x540", "x710", "i226", "rtl8125", "rtl8156", "ap6255", "ax210", "be200", "无线网卡", "光模块",
    )),
    ("路由器/光猫", (
        "路由器", "软路由", "硬路由", "旁路由", "光猫", "猫棒", "wifi6", "wifi7", "mesh", "openwrt", "梅林", "ax3000", "ax6000", "be58", "be3600", "rax3000", "红米ax", "华硕rt-", "gt-ax", "中兴巡天", "7615", "ap面板",
    )),
    ("NAS/矿渣", (
        "nas", "群晖", "黑群晖", "威联通", "极空间", "绿联nas", "飞牛", "fnos", "unraid", "私有云", "盘位", "矿渣", "玩客云", "斐讯n1", "n1盒子", "蜗牛星际", "星际蜗牛", "猫盘", "网心云", "京东云", "oes", "魔百盒", "电视盒子", "机顶盒", "齐心nas",
    )),
    ("小主机/瘦客户机", (
        "小主机", "迷你主机", "mini pc", "minipc", "瘦客户机", "云终端", "thin client", "tinyminimicro", "准系统", "工控机", "工控主机", "mac mini", "nuc", "零刻", "铭凡", "天钡", "极摩客", "n100", "n150", "n95", "n97", "n305", "j4125", "j6412", "j1900", "n5105", "hp t6", "hp t7", "wyse", "optiplex micro", "thinkcentre tiny", "elitedesk mini",
    )),
    ("开发板/SBC", (
        "开发板", "树莓派", "raspberry", "香橙派", "orangepi", "纳米派", "nanopi", "香蕉派", "esp32", "esp8266", "stm32", "单片机", "risc-v", "sbc", "rk3588", "rk3568", "rk3566", "rk3399", "rk3288", "全志", "晶晨", "fpga", "arduino", "cyberdeck",
    )),
    ("服务器/工作站", (
        "服务器", "工作站", "机架", "机柜", "poweredge", "proliant", "supermicro", "超微", "xserve", "epyc", "至强", "xeon", "ipmi", "bmc", "阵列卡", "hba", "直通卡", "nvdimm",
    )),
    ("存储/SSD/硬盘", (
        "固态", "ssd", "nvme", "m.2", "u.2", "机械硬盘", "hdd", "企业盘", "氦气盘", "硬盘盒", "移动硬盘", "u盘", "闪迪", "致态", "铠侠", "西数", "希捷", "东芝硬盘", "梵想", "内存卡", "tf卡", "sd卡", "emmc", "颗粒", "磁盘阵列",
    )),
    ("内存", (
        "内存条", "内存", "ddr4", "ddr5", "ddr3", "ecc内存", "rdimm", "sodimm", "金百达", "光威", "海力士a-die", "镁光内存",
    )),
    ("显卡", (
        "显卡", "gpu", "rtx", "gtx", "rx 6", "rx 7", "rx 9", "rx580", "rx590", "radeon", "显卡坞", "矿卡", "独显", "亮机卡", "核显", "arc a", "arc b",
    )),
    ("电源/散热/机箱", (
        "电源", "金牌电源", "全模组", "sfx电源", "flex电源", "服务器电源", "ups", "不间断电源", "散热器", "风冷", "水冷", "机箱", "itx机箱", "matx机箱", "风扇", "硅脂", "电池", "电芯", "锂电池",
    )),
    ("CPU/主板", (
        "主板", "板u", "主板套装", "cpu", "处理器", "锐龙", "酷睿", "ryzen", "intel core", "i5-", "i7-", "i9-", "i3-", "r5 ", "r7 ", "r9 ", "x99", "b650", "b760", "b550", "z790", "h610", "寨板", "妖板", "加密主板",
    )),
    ("笔记本", (
        "笔记本", "轻薄本", "游戏本", "macbook", "thinkpad", "小新pro", "机械革命", "惠普战", "战66", "242g2", "chromebook", "二合一", "laptop",
    )),
    ("手机/平板", (
        "手机", "平板", "ipad", "iphone", "洋垃圾手机", "老旗舰", "pixel", "xperia", "lg v50", "lg v60", "lg g7", "索尼xz", "红米k", "一加", "iqoo", "真我", "小米1", "荣耀", "galaxy", "samsung", "surface", "miix", "postmarketos",
    )),
    ("智能家居/摄像", (
        "智能家居", "home assistant", "zigbee", "网关", "传感器", "摄像头", "摄像机", "监控", "相机", "微单", "镜头", "大疆", "运动相机", "无人机", "云台", "智能门锁", "智能开关", "温湿度",
    )),
    ("工具/仪表", (
        "电烙铁", "热风枪", "焊台", "示波器", "万用表", "螺丝刀", "电动螺丝刀", "维修工具", "热成像", "可调电源", "编程器", "ch341", "逻辑分析仪", "3d打印", "打印机", "标签机", "功率计", "测电仪", "usb表",
    )),
)


def classify_device_type(
    title: str,
    product_name: str = "",
    hardware: Optional[list[str]] = None,
    summary: str = "",
) -> str:
    """Classify the concrete electronic device/product type (e.g. 数据线/充电, 小主机/瘦客户机)."""
    # Pass 1: high-precision check on product_name + title first
    primary = f"{product_name or ''} {title or ''}".lower()
    for dtype, kws in _DEVICE_TYPE_RULES:
        if _any_kw(kws, primary):
            return dtype

    # Pass 2: fallback to hardware chips + short summary
    hw_str = " ".join(str(x) for x in (hardware or []))
    secondary = f"{hw_str} {(summary or '')[:180]}".lower()
    for dtype, kws in _DEVICE_TYPE_RULES:
        if _any_kw(kws, secondary):
            return dtype

    return ""
