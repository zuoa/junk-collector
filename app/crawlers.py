import asyncio
import calendar
import hashlib
import html
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urljoin

import feedparser
import httpx
from bs4 import BeautifulSoup

from app.classifier import (
    classify_category,
    classify_device_type,
    compute_junk_score,
    extract_price,
    extract_tags,
    is_relevant_electronics,
)
from app.config import HTTP_HEADERS, SOURCE_MAP
from app.db import (
    get_credential,
    get_items_needing_content,
    record_source_run,
    resolve_source_proxy,
    update_item_content,
    upsert_items,
)

CN_TZ = timezone(timedelta(hours=8))
_TAG_STRIP = re.compile(r"<[^>]+>")
_WS_COLLAPSE = re.compile(r"\s+")
_BLOCK_BREAKS = re.compile(r"(?i)</?(?:p|br|div|li|h[1-6]|tr|blockquote)[^>]*>")
_MULTI_NL = re.compile(r"\n{3,}")


def _clean_text(raw: str, max_len: int = 280) -> str:
    if not raw:
        return ""
    s = html.unescape(_TAG_STRIP.sub(" ", raw))
    s = _WS_COLLAPSE.sub(" ", s).strip()
    return s[:max_len]


def _clean_body(raw: str, max_len: int = 4000) -> str:
    """Clean HTML into readable multi-paragraph plain text for reader & LLM analysis."""
    if not raw:
        return ""
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    text = _BLOCK_BREAKS.sub("\n", text)
    text = html.unescape(_TAG_STRIP.sub(" ", text))
    lines = [_WS_COLLAPSE.sub(" ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    joined = "\n\n".join(lines)
    joined = _MULTI_NL.sub("\n\n", joined).strip()
    return joined[:max_len]


def _parse_feed_ts(entry: Any) -> int:
    for key in ("published_parsed", "updated_parsed"):
        tp = entry.get(key)
        if tp:
            try:
                return int(calendar.timegm(tp))
            except Exception:
                pass
    # Fallback for feeds that omit timezone offset (e.g. SMZDM Haitao "Tue, 08 Dec 2026 22:56:46")
    for key in ("published", "updated"):
        raw = (entry.get(key) or "").strip()
        if not raw:
            continue
        for fmt in (
            "%a, %d %b %Y %H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S",
        ):
            try:
                dt = datetime.strptime(raw[:25].strip(), fmt).replace(tzinfo=CN_TZ)
                return int(dt.timestamp())
            except ValueError:
                continue
    return int(time.time())


def _parse_smzdm_time(date_str: str, timesort: str = "") -> int:
    # Prefer SMZDM's numeric timesort when it looks like a valid Unix timestamp
    if timesort and timesort.isdigit():
        ts = int(timesort)
        now = int(time.time())
        if now - 86400 * 90 <= ts <= now + 86400:
            return ts

    now_dt = datetime.now(CN_TZ)
    s = (date_str or "").strip()
    try:
        if re.match(r"^\d{1,2}:\d{2}$", s):
            h, m = map(int, s.split(":"))
            dt = now_dt.replace(hour=h, minute=m, second=0, microsecond=0)
            if dt > now_dt + timedelta(minutes=10):
                dt -= timedelta(days=1)
            return int(dt.timestamp())
        m = re.match(r"^(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})$", s)
        if m:
            mo, d, h, mi = map(int, m.groups())
            dt = now_dt.replace(month=mo, day=d, hour=h, minute=mi, second=0, microsecond=0)
            return int(dt.timestamp())
    except Exception:
        pass
    return int(time.time())


_IMG_NOISE_TOKENS = (
    "none.gif", "spacer", "smilies", "smiley", "/emoji", "emoticon", "avatar", "uc_server",
    "/icons/", "icon_", "qrcode", "wechat_qr", "1x1", "pixel.gif", "loading.gif", "placeholder",
    "static/image/common/", "static/image/filetype/", "static/image/smiley/", "data:image/",
    "gravatar.com/avatar", "badge", "logo", "btn_", "button_",
)
_INLINE_IMG_URL_RE = re.compile(
    r"https?://[^\s\"'<>()\[\]]+\.(?:jpg|jpeg|png|webp|gif)(?:\?[^\s\"'<>()\[\]]*)?",
    re.I,
)


def _clean_img_url(raw: str, base_url: str = "") -> str:
    u = (raw or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif base_url and not u.startswith(("http://", "https://", "data:")):
        u = urljoin(base_url, u)
    if not u.startswith(("http://", "https://")):
        return ""
    low = u.lower()
    if any(tok in low for tok in _IMG_NOISE_TOKENS):
        return ""
    return u


def _extract_images_from_html(html_or_tag: Any, base_url: str = "", limit: int = 12) -> list[str]:
    if not html_or_tag:
        return []
    soup = html_or_tag if isinstance(html_or_tag, BeautifulSoup) or hasattr(html_or_tag, "find_all") else BeautifulSoup(str(html_or_tag), "html.parser")
    out: list[str] = []
    seen: set[str] = set()
    for img in soup.find_all("img"):
        # Skip tiny icons declared explicitly in width/height attrs
        try:
            w = int(str(img.get("width") or "0").rstrip("px"))
            h = int(str(img.get("height") or "0").rstrip("px"))
            if (0 < w < 48) or (0 < h < 48):
                continue
        except ValueError:
            pass
        cand = ""
        for attr in ("zoomfile", "data-original", "data-actualsrc", "data-src", "file", "src"):
            val = img.get(attr)
            if val:
                cleaned = _clean_img_url(str(val), base_url=base_url)
                if cleaned:
                    cand = cleaned
                    break
        if cand and cand not in seen:
            seen.add(cand)
            out.append(cand)
        if len(out) >= limit:
            break
    return out


def _extract_images_from_text(text: str, limit: int = 12) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in _INLINE_IMG_URL_RE.finditer(text):
        cleaned = _clean_img_url(m.group(0))
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
        if len(out) >= limit:
            break
    return out


def _dedup_images(*groups: list[str], limit: int = 12) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for g in groups:
        for u in g or []:
            c = _clean_img_url(u)
            if c and c not in seen:
                seen.add(c)
                out.append(c)
            if len(out) >= limit:
                return out
    return out


def _build_item(
    *,
    source_id: str,
    title: str,
    url: str,
    summary: str = "",
    content: str = "",
    content_fetched: bool = False,
    price_hint: str = "",
    mall: str = "",
    image_url: str = "",
    images: list[str] | None = None,
    author: str = "",
    replies: int = 0,
    published_ts: int = 0,
) -> dict[str, Any] | None:
    title_clean = _clean_text(title, 180)
    body_clean = _clean_body(content, 4000) if content else ""
    summary_clean = _clean_text(summary or body_clean, 320)
    if not title_clean or not url:
        return None
    price_text, price_cny = extract_price(title_clean, price_hint=price_hint, summary=body_clean or summary_clean)
    if not is_relevant_electronics(source_id, title_clean, summary_clean, price_cny=price_cny):
        return None

    category = classify_category(source_id, title_clean, summary_clean, price_cny)
    device_type = classify_device_type(title_clean, summary=summary_clean)
    tags = extract_tags(title_clean, summary_clean, mall=mall, price_cny=price_cny)
    junk_score = compute_junk_score(source_id, title_clean, price_cny, tags, replies=replies)

    merged_imgs = _dedup_images([image_url] if image_url else [], images or [], limit=12)
    primary_img = image_url.strip() or (merged_imgs[0] if merged_imgs else "")

    return {
        "title": title_clean,
        "url": url.strip(),
        "source_id": source_id,
        "source_name": SOURCE_MAP[source_id]["short"],
        "category": category,
        "device_type": device_type,
        "price_text": price_text,
        "price_cny": price_cny,
        "mall": mall.strip(),
        "summary": summary_clean,
        "content": body_clean,
        "content_fetched": content_fetched or (len(body_clean) >= 120),
        "tags": tags,
        "image_url": primary_img,
        "images": merged_imgs,
        "author": author.strip(),
        "replies": replies,
        "junk_score": junk_score,
        "published_ts": published_ts or int(time.time()),
    }


async def fetch_smzdm_digital(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 什么值得买 电脑数码好价 (pages 1-2)."""
    items: list[dict[str, Any]] = []
    last_code = 200
    for page in (1, 2):
        url = f"https://faxian.smzdm.com/h1s0t0f163c0p{page}/"
        r = await client.get(url, timeout=15.0)
        last_code = r.status_code
        if r.status_code != 200:
            break
        soup = BeautifulSoup(r.text, "html.parser")
        cards = soup.select("ul#feed-main-list > li")
        for card in cards:
            title_a = card.select_one(".feed-ver-title a, .z-feed-title a, h5 a")
            if not title_a:
                continue
            href = title_a.get("href") or ""
            if href.startswith("//"):
                href = "https:" + href
            title = title_a.get_text(" ", strip=True)
            price_el = card.select_one(".z-highlight, .feed-ver-price")
            price_hint = price_el.get_text(" ", strip=True) if price_el else ""
            mall_el = card.select_one(".tag-bottom-right, .z-feed-foot-l a")
            mall = mall_el.get_text(strip=True) if mall_el else ""
            desc_el = card.select_one(".feed-ver-descripe, .feed-block-descripe")
            summary = desc_el.get_text(" ", strip=True) if desc_el else ""
            date_el = card.select_one(".feed-ver-date, .feed-block-extras")
            date_str = date_el.get_text(" ", strip=True) if date_el else ""
            author_el = card.select_one(".z-avatar-name")
            author = author_el.get_text(strip=True) if author_el else ""
            img_el = card.select_one(".feed-ver-pic img")
            img_url = (img_el.get("src") or img_el.get("data-original") or "") if img_el else ""
            if img_url.startswith("//"):
                img_url = "https:" + img_url

            pub_ts = _parse_smzdm_time(date_str, card.get("timesort", ""))
            item = _build_item(
                source_id="smzdm_digital",
                title=title,
                url=href,
                summary=summary,
                price_hint=price_hint,
                mall=mall,
                image_url=img_url,
                author=author,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.35)
    return last_code, items


async def fetch_rss_source(
    client: httpx.AsyncClient,
    source_id: str,
    feed_url: str,
    max_entries: int = 35,
) -> tuple[int, list[dict[str, Any]]]:
    """Generic RSS/Atom parser with electronics relevance & price intelligence."""
    r = await client.get(feed_url, timeout=15.0)
    if r.status_code != 200:
        return r.status_code, []
    feed = feedparser.parse(r.text)
    items: list[dict[str, Any]] = []
    for entry in feed.entries[:max_entries]:
        title = entry.get("title") or ""
        link = entry.get("link") or ""
        raw_content = ""
        if entry.get("content") and isinstance(entry["content"], list):
            raw_content = entry["content"][0].get("value") or ""
        summary = entry.get("summary") or entry.get("description") or ""
        full_body = raw_content if len(raw_content) > len(summary) else summary
        author = entry.get("author") or ""
        pub_ts = _parse_feed_ts(entry)

        # Extract ALL images from RSS media, enclosures, and full HTML body
        rss_imgs: list[str] = []
        for mt in entry.get("media_thumbnail") or []:
            if isinstance(mt, dict) and mt.get("url"):
                rss_imgs.append(str(mt["url"]))
        for mc in entry.get("media_content") or []:
            if isinstance(mc, dict) and mc.get("url") and ("image" in (mc.get("type") or "") or mc.get("medium") == "image"):
                rss_imgs.append(str(mc["url"]))
        for enc in entry.get("enclosures") or []:
            if isinstance(enc, dict) and "image" in (enc.get("type") or "") and enc.get("href"):
                rss_imgs.append(str(enc["href"]))
        html_imgs = _extract_images_from_html(f"{raw_content}\n{summary}", base_url=link, limit=12)
        all_imgs = _dedup_images(rss_imgs, html_imgs, limit=12)
        img_url = all_imgs[0] if all_imgs else ""

        item = _build_item(
            source_id=source_id,
            title=title,
            url=link,
            summary=summary,
            content=full_body,
            content_fetched=bool(len(_clean_body(full_body)) >= 40),
            author=author,
            image_url=img_url,
            images=all_imgs,
            published_ts=pub_ts,
        )
        if item:
            items.append(item)
    return r.status_code, items


async def fetch_v2ex_nodes(
    client: httpx.AsyncClient,
    source_id: str,
    nodes: list[str],
) -> tuple[int, list[dict[str, Any]]]:
    """Fetch topics from V2EX public JSON API."""
    items: list[dict[str, Any]] = []
    last_code = 200
    for node in nodes:
        url = f"https://www.v2ex.com/api/topics/show.json?node_name={node}"
        r = await client.get(url, timeout=15.0)
        last_code = r.status_code
        if r.status_code != 200:
            continue
        data = r.json()
        if not isinstance(data, list):
            continue
        for topic in data:
            node_title = (topic.get("node") or {}).get("title") or node
            member = (topic.get("member") or {}).get("username") or ""
            raw_body = topic.get("content") or ""
            rendered = topic.get("content_rendered") or ""
            v2_imgs = _dedup_images(
                _extract_images_from_html(rendered, base_url="https://www.v2ex.com/", limit=12),
                _extract_images_from_text(raw_body, limit=12),
                limit=12,
            )
            item = _build_item(
                source_id=source_id,
                title=topic.get("title") or "",
                url=topic.get("url") or f"https://www.v2ex.com/t/{topic.get('id')}",
                summary=raw_body,
                content=raw_body,
                content_fetched=True,
                mall=node_title if source_id == "v2ex_hardware" else "",
                image_url=v2_imgs[0] if v2_imgs else "",
                images=v2_imgs,
                author=member,
                replies=int(topic.get("replies") or 0),
                published_ts=int(topic.get("created") or time.time()),
            )
            if item:
                items.append(item)
        if len(nodes) > 1:
            await asyncio.sleep(0.25)
    return last_code, items


class AuthRequiredError(Exception):
    """Raised when a source needs user-supplied Cookie or triggers anti-bot verification."""

    def __init__(self, message: str, http_code: int = 0):
        super().__init__(message)
        self.http_code = http_code


def _build_cred_headers(cred: dict[str, Any], referer: str = "") -> dict[str, str]:
    headers = dict(HTTP_HEADERS)
    if cred.get("user_agent"):
        headers["User-Agent"] = cred["user_agent"]
    if cred.get("cookie"):
        headers["Cookie"] = cred["cookie"]
    if referer:
        headers["Referer"] = referer
    return headers


def _parse_discuz_date(text: str) -> int:
    s = (text or "").strip()
    now_dt = datetime.now(CN_TZ)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=CN_TZ)
            return int(dt.timestamp())
        except ValueError:
            continue
    m_min = re.search(r"(\d+)\s*分钟前", s)
    if m_min:
        return int((now_dt - timedelta(minutes=int(m_min.group(1)))).timestamp())
    m_hr = re.search(r"(\d+)\s*小时前", s)
    if m_hr:
        return int((now_dt - timedelta(hours=int(m_hr.group(1)))).timestamp())
    m_day = re.search(r"(\d+)\s*天前", s)
    if m_day:
        return int((now_dt - timedelta(days=int(m_day.group(1)))).timestamp())
    return int(time.time())


ENSHAN_BOARD_NAMES = {
    "72": "OpenWrt固件",
    "169": "软路由X86",
    "73": "私有云NAS",
    "80": "拆机乐园",
    "158": "斐讯N1矿渣",
    "88": "二手路由交换机",
    "288": "二手数码存储",
    "292": "二手软路由小主机",
    "175": "边缘硬件矿渣",
    "56": "硬件维修改造",
}


async def fetch_right_enshan(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 恩山无线论坛 core subforums (OpenWrt/软路由/NAS/拆机/矿渣/二手) with optional user Cookie."""
    base_url = "https://www.right.com.cn/forum/"
    cred = get_credential("right_enshan")
    fids_raw = (cred.get("extra") or {}).get("fids") or "72,169,73,80,158,88,288,292"
    fids = [f.strip() for f in re.split(r"[,，\s]+", str(fids_raw)) if f.strip().isdigit()][:10]
    if not fids:
        fids = ["72", "169", "73", "80", "158", "88", "288", "292"]

    hdrs = _build_cred_headers(cred, referer=base_url + "forum.php")
    # Establish normal session cookie from homepage first
    await client.get(base_url + "forum.php", headers=hdrs, timeout=15.0)

    items: list[dict[str, Any]] = []
    seen_hrefs: set[str] = set()
    last_code = 200
    now = int(time.time())

    for fid in fids:
        r = await client.get(f"{base_url}forum-{fid}-1.html", headers=hdrs, timeout=15.0)
        last_code = r.status_code
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        board_label = ENSHAN_BOARD_NAMES.get(fid, f"恩山fid:{fid}")
        tbodies = soup.select("tbody[id^='normalthread_']")
        for idx, tb in enumerate(tbodies[:15]):
            a = tb.select_one("a.s.xst")
            if not a:
                continue
            href = (a.get("href") or "").strip()
            if not href:
                continue
            full_url = urljoin(base_url, href)
            if full_url in seen_hrefs:
                continue
            title = a.get_text(" ", strip=True)
            if not title or len(title) < 4:
                continue
            seen_hrefs.add(full_url)

            author_el = tb.select_one("td.by cite a")
            author = author_el.get_text(strip=True) if author_el else ""
            reply_el = tb.select_one("td.num a")
            replies = int(reply_el.get_text(strip=True)) if reply_el and reply_el.get_text(strip=True).isdigit() else 0
            date_el = tb.select_one("td.by em span[title], td.by em span, td.by em")
            date_raw = (date_el.get("title") or date_el.get_text(strip=True)) if date_el else ""
            pub_ts = _parse_discuz_date(date_raw) if date_raw else (now - idx * 60)

            item = _build_item(
                source_id="right_enshan",
                title=title,
                url=full_url,
                summary=f"恩山 · {board_label}",
                mall=board_label,
                author=author,
                replies=replies,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.2)

    return last_code, items


async def _fetch_bilibili_search(
    client: httpx.AsyncClient,
    source_id: str,
    keywords: list[str],
) -> tuple[int, list[dict[str, Any]]]:
    """Shared Bilibili video search crawler (reuses bilibili_junk Cookie for Wbi/subtitle access)."""
    cred = get_credential("bilibili_junk")
    base_hdrs = _build_cred_headers(cred, referer="https://www.bilibili.com/")
    # If user didn't supply a Cookie, warm up search.bilibili.com to obtain normal anonymous buvid3/b_nut
    if not cred.get("cookie"):
        await client.get(
            f"https://search.bilibili.com/all?keyword={quote(keywords[0])}&order=pubdate",
            headers=base_hdrs,
            timeout=15.0,
        )

    api_hdrs = _build_cred_headers(cred, referer="https://search.bilibili.com/")
    items: list[dict[str, Any]] = []
    seen_bv: set[str] = set()
    last_code = 200

    for kw in keywords:
        url = (
            "https://api.bilibili.com/x/web-interface/search/type"
            f"?search_type=video&keyword={quote(kw)}&order=pubdate&page=1"
        )
        r = await client.get(url, headers=api_hdrs, timeout=15.0)
        last_code = r.status_code
        if r.status_code == 412:
            raise AuthRequiredError("B站搜索触发 412 风控，请在管理后台填写登录后的 B站 Cookie (含 SESSDATA/buvid3)", 412)
        if r.status_code != 200:
            continue
        body = r.json()
        if body.get("code") != 0:
            continue
        for v in (body.get("data") or {}).get("result") or []:
            bvid = v.get("bvid") or ""
            if not bvid or bvid in seen_bv:
                continue
            seen_bv.add(bvid)
            title = _clean_text(v.get("title") or "", 160)
            desc = _clean_text(v.get("description") or "", 220)
            author = v.get("author") or ""
            duration = v.get("duration") or ""
            play = v.get("play") or 0
            review = int(v.get("review") or 0)
            pic = v.get("pic") or ""
            if pic.startswith("//"):
                pic = "https:" + pic
            pub_ts = int(v.get("pubdate") or time.time())
            summary_parts = [f"UP: {author}"] if author else []
            if duration:
                summary_parts.append(f"时长 {duration}")
            if play:
                summary_parts.append(f"{play} 播放")
            if desc:
                summary_parts.append(desc)

            full_bili_body = "\n\n".join(
                p for p in [
                    " · ".join(summary_parts[:3]),
                    f"视频标签：{v.get('tag')}" if v.get("tag") else "",
                    desc,
                ] if p
            )

            item = _build_item(
                source_id=source_id,
                title=title,
                url=f"https://www.bilibili.com/video/{bvid}",
                summary=" · ".join(summary_parts),
                content=full_bili_body,
                # Leave content_fetched=False so enrich_missing_contents fetches Chinese subtitles when SESSDATA Cookie is set
                content_fetched=False,
                mall=f"UP:{author[:8]}" if author else "B站视频",
                image_url=pic,
                author=author,
                replies=review,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.25)

    return last_code, items


async def fetch_bilibili_junk(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl Bilibili latest hardware bargain-hunting videos (works anonymously or with user Cookie)."""
    cred = get_credential("bilibili_junk")
    kw_raw = (cred.get("extra") or {}).get("keywords") or "数码捡垃圾,矿渣 NAS,软路由 捡垃圾,百元 准系统"
    keywords = [k.strip() for k in re.split(r"[,，\n]+", str(kw_raw)) if k.strip()][:6]
    if not keywords:
        keywords = ["数码捡垃圾", "矿渣 NAS", "软路由 捡垃圾", "百元 准系统"]
    return await _fetch_bilibili_search(client, "bilibili_junk", keywords)


async def fetch_bilibili_retro(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl Bilibili videos focusing on obsolete/secondhand playable hardware & teardowns."""
    keywords = ["洋垃圾 手机", "瘦客户机 改装", "电子垃圾 改造", "老硬件 复活", "二手 笔记本 捡垃圾"]
    return await _fetch_bilibili_search(client, "bilibili_retro", keywords)


async def _fetch_tieba_bars(
    client: httpx.AsyncClient,
    source_id: str,
    bars: list[str],
    *,
    require_cookie: bool = True,
    rn: int = 35,
) -> tuple[int, list[dict[str, Any]]]:
    """Crawl Baidu Tieba bars via JSON feed API (getFrsData)."""
    cred = get_credential("tieba_tuba")
    if require_cookie and not cred.get("cookie"):
        raise AuthRequiredError("尚未配置百度 Cookie：请在管理后台填入个人图拉丁吧 Cookie 后测试采集", 0)

    hdrs = _build_cred_headers(cred, referer="https://tieba.baidu.com/")
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    last_code = 200
    now = int(time.time())
    skip_words = ("百度贴吧活动", "吧规", "水楼", "吧主招募", "删封查询", "撤销", "公告", "申请精品")

    for bar in bars:
        api_url = (
            "https://tieba.baidu.com/mg/f/getFrsData"
            f"?kw={quote(bar)}&rn={rn}&pn=1&is_good=0&sort_type=0"
        )
        r = await client.get(api_url, headers=hdrs, timeout=15.0)
        last_code = r.status_code
        text = r.text or ""
        if r.status_code in (403, 412) or "百度安全验证" in text or "wappass.baidu.com" in str(r.url):
            if require_cookie:
                raise AuthRequiredError(
                    f"触发百度安全验证 (HTTP {r.status_code})，请先在浏览器打开图拉丁吧通过验证后再更新 Cookie 与 UA",
                    r.status_code,
                )
            continue
        if r.status_code != 200:
            continue

        thread_list = []
        try:
            payload = r.json()
            thread_list = ((payload.get("data") or {}).get("thread_list")) or []
        except Exception:
            thread_list = []

        if not thread_list:
            if require_cookie:
                raise AuthRequiredError(
                    "未解析到帖子列表（可能 Cookie 已过期或触发登录校验），请刷新浏览器图拉丁吧后更新 Cookie",
                    r.status_code,
                )
            continue

        for idx, t in enumerate(thread_list):
            tid = t.get("tid") or t.get("id")
            if not tid:
                continue
            full_url = f"https://tieba.baidu.com/p/{tid}"
            if full_url in seen_urls:
                continue
            title = (t.get("title") or "").strip()
            if not title or any(skip in title for skip in skip_words):
                continue
            seen_urls.add(full_url)

            abstract_parts = []
            raw_abs = t.get("abstract") or t.get("rich_abstract") or []
            if isinstance(raw_abs, list):
                for seg in raw_abs:
                    if isinstance(seg, dict) and seg.get("text"):
                        abstract_parts.append(str(seg["text"]))
            elif isinstance(raw_abs, str):
                abstract_parts.append(raw_abs)
            summary = " ".join(abstract_parts).strip()

            author_obj = t.get("author") or {}
            author = (
                author_obj.get("show_nickname")
                or author_obj.get("name_show")
                or author_obj.get("name")
                or ""
            )
            replies = int(t.get("reply_num") or 0)
            is_top = bool(t.get("is_top"))
            pub_ts = int(t.get("create_time") or now) if is_top else int(t.get("last_time_int") or t.get("create_time") or (now - idx * 60))

            tieba_imgs: list[str] = []
            media = t.get("media") or []
            if isinstance(media, list):
                for m in media:
                    if isinstance(m, dict):
                        pic = m.get("big_pic") or m.get("origin_pic") or m.get("src_pic") or ""
                        if pic:
                            tieba_imgs.append(str(pic))
            tieba_imgs = _dedup_images(tieba_imgs, limit=12)
            img_url = tieba_imgs[0] if tieba_imgs else ""

            item = _build_item(
                source_id=source_id,
                title=title,
                url=full_url,
                summary=summary,
                mall=f"{bar}吧",
                image_url=img_url,
                images=tieba_imgs,
                author=author,
                replies=replies,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.25)

    return last_code, items


async def fetch_tieba_tuba(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 百度贴吧 · 图拉丁吧 via Tieba's JSON feed API (getFrsData)."""
    cred = get_credential("tieba_tuba")
    bars_raw = (cred.get("extra") or {}).get("bars") or "图拉丁"
    bars = [b.strip() for b in re.split(r"[,，\n]+", str(bars_raw)) if b.strip()][:4]
    if not bars:
        bars = ["图拉丁"]
    return await _fetch_tieba_bars(client, "tieba_tuba", bars, require_cookie=True, rn=35)


async def fetch_tieba_junk_bars(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl retro/secondhand Tieba bars (works directly without Cookie, also uses Baidu Cookie if configured)."""
    bars = ["垃圾佬", "瘦客户机", "捡垃圾", "软路由", "NAS", "洋垃圾手机"]
    return await _fetch_tieba_bars(client, "tieba_junk_bars", bars, require_cookie=False, rn=15)


async def fetch_lajilao_top(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 垃圾佬点拓扑论坛 (lajilao.top) teardowns, hardmods, firmware, secondhand & group-buy boards."""
    boards = [
        ("https://lajilao.top/forum.php?mod=guide&view=newthread", "最新帖"),
        ("https://lajilao.top/forum-16-1.html", "拆解拆封"),
        ("https://lajilao.top/forum-12-1.html", "手工硬改"),
        ("https://lajilao.top/forum-28-1.html", "二手出售"),
        ("https://lajilao.top/forum-42-1.html", "商家开车"),
        ("https://lajilao.top/forum-21-1.html", "固件分享"),
    ]
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    last_code = 200
    now = int(time.time())

    for board_url, board_label in boards:
        try:
            r = await client.get(board_url, headers={**HTTP_HEADERS, "Referer": "https://lajilao.top/forum.php"}, timeout=14.0)
            last_code = r.status_code
            if r.status_code != 200:
                continue
        except Exception:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        tbodies = soup.select("tbody[id^='normalthread_']")
        for idx, tb in enumerate(tbodies[:12]):
            a = tb.select_one("a.xst") or tb.select_one("a[href*='thread-']")
            if not a:
                continue
            href = (a.get("href") or "").strip()
            if not href or "thread-" not in href:
                continue
            full_url = urljoin("https://lajilao.top/", href)
            if full_url in seen_urls:
                continue
            title = a.get_text(" ", strip=True)
            if len(title) < 4 or any(w in title for w in ("破解WiFi", "破解wifi", "邻居WiFi", "交易纠纷")):
                continue
            seen_urls.add(full_url)

            author_el = tb.select_one("td.by cite a")
            author = author_el.get_text(strip=True) if author_el else ""
            reply_el = tb.select_one("td.num a")
            replies = int(reply_el.get_text(strip=True)) if reply_el and reply_el.get_text(strip=True).isdigit() else 0
            date_el = tb.select_one("td.by em span[title], td.by em span, td.by em")
            date_raw = (date_el.get("title") or date_el.get_text(strip=True)) if date_el else ""
            pub_ts = _parse_discuz_date(date_raw) if date_raw else (now - idx * 120)

            item = _build_item(
                source_id="lajilao_top",
                title=title,
                url=full_url,
                summary=f"垃圾佬点拓扑 · {board_label}",
                mall=board_label,
                author=author,
                replies=replies,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.2)

    return last_code, items


async def fetch_fnnas_hardware(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 飞牛 fnOS 社区 hardware modding, ARM box revival, and NAS build guides."""
    boards = [
        (18, "硬件讨论"),
        (36, "ARM矿渣"),
        (25, "攻略分享"),
    ]
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    last_code = 200
    now = int(time.time())
    skip_prefixes = ("【求助】", "[求助]", "【Bug", "[Bug", "【问题", "求助")

    for fid, board_label in boards:
        board_url = f"https://club.fnnas.com/forum.php?mod=forumdisplay&fid={fid}&filter=author&orderby=dateline"
        try:
            r = await client.get(board_url, headers={**HTTP_HEADERS, "Referer": "https://club.fnnas.com/forum.php"}, timeout=14.0)
            last_code = r.status_code
            if r.status_code != 200:
                continue
        except Exception:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        tbodies = soup.select("tbody[id^='normalthread_']")
        for idx, tb in enumerate(tbodies[:18]):
            a = tb.select_one("a.xst")
            if not a:
                continue
            href = (a.get("href") or "").strip()
            if not href:
                continue
            full_url = urljoin("https://club.fnnas.com/", href).split("&extra=")[0]
            if full_url in seen_urls:
                continue
            title = a.get_text(" ", strip=True)
            if len(title) < 5 or title.startswith(skip_prefixes):
                continue
            seen_urls.add(full_url)

            author_el = tb.select_one("td.by cite a")
            author = author_el.get_text(strip=True) if author_el else ""
            reply_el = tb.select_one("td.num a")
            replies = int(reply_el.get_text(strip=True)) if reply_el and reply_el.get_text(strip=True).isdigit() else 0
            date_el = tb.select_one("td.by em span[title], td.by em span, td.by em")
            date_raw = (date_el.get("title") or date_el.get_text(strip=True)) if date_el else ""
            pub_ts = _parse_discuz_date(date_raw) if date_raw else (now - idx * 90)

            item = _build_item(
                source_id="fnnas_hardware",
                title=title,
                url=full_url,
                summary=f"飞牛NAS社区 · {board_label}",
                mall=board_label,
                author=author,
                replies=replies,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.2)

    return last_code, items


async def fetch_koolcenter(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl 酷友社 (KoolCenter / KoolShare) Discourse JSON API for hardware & firmware updates."""
    endpoints = [
        ("https://www.koolcenter.com/c/30.json", "硬件专区"),
        ("https://www.koolcenter.com/c/16.json", "软件固件"),
        ("https://www.koolcenter.com/c/72.json", "酷友分享"),
        ("https://www.koolcenter.com/latest.json", "最新动态"),
    ]
    # Exclude Q&A/help categories (13=我有问题, 14/15/26/83=售后/求助)
    qa_cat_ids = {13, 14, 15, 26, 83}
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    last_code = 200
    now = int(time.time())

    for url, label in endpoints:
        try:
            r = await client.get(url, headers={**HTTP_HEADERS, "Accept": "application/json"}, timeout=14.0)
            last_code = r.status_code
            if r.status_code != 200:
                continue
            topics = ((r.json().get("topic_list") or {}).get("topics")) or []
        except Exception:
            continue

        for t in topics[:15]:
            tid = t.get("id")
            if not tid or tid in seen_ids:
                continue
            if t.get("category_id") in qa_cat_ids:
                continue
            title = (t.get("title") or "").strip()
            if not title or title.startswith("关于“") or "综合索引" in title or "本次运行失败" in title:
                continue
            seen_ids.add(tid)

            # Prefer last_posted_at for actively updated firmware release threads, else created_at
            ts_str = t.get("created_at") or t.get("last_posted_at") or ""
            pub_ts = now
            if ts_str:
                try:
                    pub_ts = int(datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp())
                except Exception:
                    pub_ts = now

            item = _build_item(
                source_id="koolcenter",
                title=title,
                url=f"https://www.koolcenter.com/t/topic/{tid}",
                summary=f"酷友社 · {label} · {int(t.get('posts_count') or 1)} 帖",
                mall=label,
                replies=max(0, int(t.get("posts_count") or 1) - 1),
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.2)

    return last_code, items


async def fetch_retro_revival(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Curated feed merging Jeff Geerling, postmarketOS (old phones -> Linux), and iFixit teardowns."""
    feeds = [
        ("Jeff Geerling", "https://www.jeffgeerling.com/blog.xml", 8),
        ("postmarketOS", "https://postmarketos.org/blog/feed.atom", 6),
        ("iFixit 拆解", "https://www.ifixit.com/News/feed", 6),
    ]
    items: list[dict[str, Any]] = []
    last_code = 200
    for label, url, lim in feeds:
        try:
            r = await client.get(url, timeout=15.0)
            last_code = r.status_code
            if r.status_code != 200:
                continue
            parsed = feedparser.parse(r.text)
            for e in parsed.entries[:lim]:
                title = (e.get("title") or "").strip()
                link = (e.get("link") or "").strip()
                if not title or not link:
                    continue
                raw_html = ""
                if e.get("content") and isinstance(e["content"], list):
                    raw_html = e["content"][0].get("value") or ""
                if not raw_html:
                    raw_html = e.get("summary") or e.get("description") or ""
                full_body = _clean_body(raw_html, 4000)
                summary = _clean_text(raw_html, 260) or f"{label} · 老设备/拆机复活"
                rev_imgs = _extract_images_from_html(raw_html, base_url=link, limit=12)
                pub_ts = _parse_feed_ts(e)
                item = _build_item(
                    source_id="retro_revival",
                    title=title,
                    url=link,
                    summary=summary,
                    content=full_body,
                    content_fetched=len(full_body) >= 120,
                    mall=label,
                    image_url=rev_imgs[0] if rev_imgs else "",
                    images=rev_imgs,
                    author=e.get("author") or label,
                    published_ts=pub_ts,
                )
                if item:
                    items.append(item)
        except Exception:
            continue
    return last_code, items


CHIPHELL_BOARD_NAMES = {
    "2": "电脑讨论",
    "240": "外设/键鼠",
    "26": "开箱/败家",
    "80": "掌设/数码",
}


async def fetch_chiphell(client: httpx.AsyncClient) -> tuple[int, list[dict[str, Any]]]:
    """Crawl Chiphell using user-supplied browser Cookie + matching User-Agent (never bypasses WAF)."""
    cred = get_credential("chiphell")
    if not cred.get("cookie"):
        raise AuthRequiredError("尚未配置 Chiphell Cookie：请在管理后台填入个人 Cookie 及同浏览器 UA", 0)

    fids_raw = (cred.get("extra") or {}).get("fids") or "2"
    fids = [f.strip() for f in re.split(r"[,，\s]+", str(fids_raw)) if f.strip().isdigit()][:5]
    if not fids:
        fids = ["2"]

    hdrs = _build_cred_headers(cred, referer="https://www.chiphell.com/")
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    last_code = 200
    now = int(time.time())

    for fid in fids:
        url = f"https://www.chiphell.com/forum-{fid}-1.html"
        r = await client.get(url, headers=hdrs, timeout=15.0)
        last_code = r.status_code
        if r.status_code in (403, 567) or "SafeLine" in (r.text or "") or len(r.text or "") < 12000:
            raise AuthRequiredError(
                f"Chiphell WAF 拦截 (HTTP {r.status_code})，请先在浏览器打开 Chiphell 完成加载，再复制最新 Cookie 并填入同浏览器 UA",
                r.status_code,
            )
        soup = BeautifulSoup(r.text, "html.parser")
        board_label = CHIPHELL_BOARD_NAMES.get(fid, f"CHH fid:{fid}")
        tbodies = soup.select("tbody[id^='normalthread_']")
        if not tbodies:
            raise AuthRequiredError(
                "未解析到 Chiphell 帖子列表（Cookie 可能已失效），请在浏览器刷新后重新复制 Cookie",
                r.status_code,
            )
        for idx, tb in enumerate(tbodies[:25]):
            a = tb.select_one("a.s.xst")
            if not a:
                continue
            href = (a.get("href") or "").strip()
            if not href:
                continue
            full_url = urljoin("https://www.chiphell.com/", href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            title = a.get_text(" ", strip=True)
            author_el = tb.select_one("td.by cite a")
            author = author_el.get_text(strip=True) if author_el else ""
            reply_el = tb.select_one("td.num a")
            replies = int(reply_el.get_text(strip=True)) if reply_el and reply_el.get_text(strip=True).isdigit() else 0
            date_el = tb.select_one("td.by em span[title], td.by em span, td.by em")
            date_raw = (date_el.get("title") or date_el.get_text(strip=True)) if date_el else ""
            pub_ts = _parse_discuz_date(date_raw) if date_raw else (now - idx * 90)

            item = _build_item(
                source_id="chiphell",
                title=title,
                url=full_url,
                summary=f"Chiphell · {board_label}",
                mall=board_label,
                author=author,
                replies=replies,
                published_ts=pub_ts,
            )
            if item:
                items.append(item)
        await asyncio.sleep(0.3)

    return last_code, items


# Dispatcher mapping source_id -> coroutine factory
async def crawl_single_source(client: httpx.AsyncClient, source_id: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    http_code = 0
    try:
        if source_id == "smzdm_digital":
            http_code, items = await fetch_smzdm_digital(client)
        elif source_id == "smzdm_haitao":
            http_code, items = await fetch_rss_source(client, "smzdm_haitao", "https://haitao.smzdm.com/feed", 35)
        elif source_id == "smzdm_post":
            http_code, items = await fetch_rss_source(client, "smzdm_post", "https://post.smzdm.com/feed", 35)
        elif source_id == "v2ex_all4all":
            http_code, items = await fetch_v2ex_nodes(client, "v2ex_all4all", ["all4all"])
        elif source_id == "v2ex_deals":
            http_code, items = await fetch_v2ex_nodes(client, "v2ex_deals", ["deals"])
        elif source_id == "v2ex_hardware":
            http_code, items = await fetch_v2ex_nodes(
                client, "v2ex_hardware", ["hardware", "nas", "homelab", "openwrt", "router", "pi"]
            )
        elif source_id == "right_enshan":
            http_code, items = await fetch_right_enshan(client)
        elif source_id == "bilibili_junk":
            http_code, items = await fetch_bilibili_junk(client)
        elif source_id == "tieba_tuba":
            http_code, items = await fetch_tieba_tuba(client)
        elif source_id == "chiphell":
            http_code, items = await fetch_chiphell(client)
        elif source_id == "nodeseek":
            http_code, items = await fetch_rss_source(client, "nodeseek", "https://rss.nodeseek.com/", 30)
        elif source_id == "expreview":
            http_code, items = await fetch_rss_source(client, "expreview", "https://www.expreview.com/rss.php", 25)
        elif source_id == "ithome":
            http_code, items = await fetch_rss_source(client, "ithome", "https://www.ithome.com/rss/", 45)
        elif source_id == "sth":
            http_code, items = await fetch_rss_source(client, "sth", "https://www.servethehome.com/feed/", 15)
        elif source_id == "cnx_software":
            http_code, items = await fetch_rss_source(client, "cnx_software", "https://www.cnx-software.com/feed/", 20)
        elif source_id == "liliputing":
            http_code, items = await fetch_rss_source(client, "liliputing", "https://liliputing.com/feed/", 20)
        elif source_id == "lajilao_top":
            http_code, items = await fetch_lajilao_top(client)
        elif source_id == "fnnas_hardware":
            http_code, items = await fetch_fnnas_hardware(client)
        elif source_id == "tieba_junk_bars":
            http_code, items = await fetch_tieba_junk_bars(client)
        elif source_id == "koolcenter":
            http_code, items = await fetch_koolcenter(client)
        elif source_id == "bilibili_retro":
            http_code, items = await fetch_bilibili_retro(client)
        elif source_id == "sth_deals":
            http_code, items = await fetch_rss_source(
                client, "sth_deals", "https://forums.servethehome.com/index.php?forums/great-deals.8/index.rss", 20
            )
        elif source_id == "hackaday":
            http_code, items = await fetch_rss_source(client, "hackaday", "https://hackaday.com/feed/", 15)
        elif source_id == "retro_handhelds":
            http_code, items = await fetch_rss_source(client, "retro_handhelds", "https://retrohandhelds.gg/feed/", 15)
        elif source_id == "retro_revival":
            http_code, items = await fetch_retro_revival(client)
        else:
            raise ValueError(f"Unknown source_id: {source_id}")

        saved = upsert_items(items)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        status = "ok" if http_code == 200 else "warn"
        record_source_run(source_id, status, http_code, latency_ms, len(items), saved)
        return {
            "source_id": source_id,
            "status": status,
            "http_code": http_code,
            "latency_ms": latency_ms,
            "fetched": len(items),
            "saved": saved,
            "samples": [it["title"] for it in items[:3]],
        }
    except AuthRequiredError as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        record_source_run(source_id, "need_auth", exc.http_code, latency_ms, 0, 0, str(exc))
        return {
            "source_id": source_id,
            "status": "need_auth",
            "http_code": exc.http_code,
            "latency_ms": latency_ms,
            "fetched": 0,
            "saved": 0,
            "error": str(exc),
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        record_source_run(source_id, "error", http_code, latency_ms, 0, 0, f"{type(exc).__name__}: {exc}")
        return {
            "source_id": source_id,
            "status": "error",
            "http_code": http_code,
            "latency_ms": latency_ms,
            "fetched": 0,
            "saved": 0,
            "error": str(exc),
        }


# Bilibili Wbi mixin key table (official web player parameter signing)
_BILI_WBI_MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]
_wbi_cache: dict[str, Any] = {"key": "", "ts": 0.0}


async def _get_bili_wbi_key(client: httpx.AsyncClient, hdrs: dict[str, str]) -> str:
    now = time.time()
    if _wbi_cache["key"] and now - _wbi_cache["ts"] < 1800:
        return _wbi_cache["key"]
    r = await client.get("https://api.bilibili.com/x/web-interface/nav", headers=hdrs, timeout=12.0)
    if r.status_code != 200:
        return ""
    wbi = ((r.json().get("data") or {}).get("wbi_img")) or {}
    img_url = wbi.get("img_url") or ""
    sub_url = wbi.get("sub_url") or ""
    if not img_url or not sub_url:
        return ""
    raw_key = img_url.rsplit("/", 1)[-1].split(".")[0] + sub_url.rsplit("/", 1)[-1].split(".")[0]
    if len(raw_key) < 64:
        return ""
    mixin_key = "".join(raw_key[i] for i in _BILI_WBI_MIXIN_TAB)[:32]
    _wbi_cache["key"] = mixin_key
    _wbi_cache["ts"] = now
    return mixin_key


def _sign_bili_wbi(params: dict[str, str], mixin_key: str) -> dict[str, str]:
    signed = {k: re.sub(r"[!'()*]", "", str(v)) for k, v in params.items()}
    signed["wts"] = str(int(time.time()))
    qs = urlencode(sorted(signed.items()))
    signed["w_rid"] = hashlib.md5((qs + mixin_key).encode("utf-8")).hexdigest()
    return signed


def _pick_zh_subtitle(subtitles: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not subtitles:
        return None
    # Priority: human Chinese CC -> AI Chinese -> any Chinese track
    for pref in ("zh-cn", "zh-hans", "zh-hk", "zh-tw", "ai-zh"):
        for s in subtitles:
            lan = (s.get("lan") or "").lower()
            if lan == pref and s.get("subtitle_url"):
                return s
    for s in subtitles:
        lan = (s.get("lan") or "").lower()
        doc = s.get("lan_doc") or ""
        if ("zh" in lan or "中" in doc) and s.get("subtitle_url"):
            return s
    return None


def _format_subtitle_lines(body_list: list[dict[str, Any]], max_len: int = 15000) -> str:
    lines = []
    for seg in body_list:
        txt = _WS_COLLAPSE.sub(" ", str(seg.get("content") or "")).strip()
        if txt:
            lines.append(txt)
    if not lines:
        return ""
    # Group every 7 subtitle lines into a readable paragraph
    paragraphs = []
    for i in range(0, len(lines), 7):
        paragraphs.append("，".join(lines[i : i + 7]))
    return "\n\n".join(paragraphs)[:max_len]


async def fetch_bilibili_subtitle_body(client: httpx.AsyncClient, url: str) -> tuple[str, dict[str, Any]]:
    """Fetch Bilibili video metadata + Chinese subtitles (requires user's SESSDATA Cookie for AI subtitles)."""
    m = re.search(r"(BV[0-9A-Za-z]{10})", url)
    if not m:
        return "", {"has_subtitle": False}
    bvid = m.group(1)
    cred = get_credential("bilibili_junk")
    hdrs = _build_cred_headers(cred, referer=f"https://www.bilibili.com/video/{bvid}")

    rv = await client.get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=hdrs, timeout=14.0)
    if rv.status_code != 200:
        return "", {"has_subtitle": False}
    vjson = rv.json()
    if vjson.get("code") != 0 or not vjson.get("data"):
        return "", {"has_subtitle": False}

    vd = vjson["data"]
    cid = vd.get("cid")
    desc = (vd.get("desc") or "").strip()
    owner = (vd.get("owner") or {}).get("name") or ""
    tname = vd.get("tname") or ""
    stat = vd.get("stat") or {}
    meta_line = " · ".join(
        p
        for p in [
            f"UP主：{owner}" if owner else "",
            f"分区：{tname}" if tname else "",
            f"播放 {stat.get('view', 0)}",
            f"点赞 {stat.get('like', 0)}",
            f"投币 {stat.get('coin', 0)}",
            f"收藏 {stat.get('favorite', 0)}",
        ]
        if p
    )

    subtitle_text = ""
    subtitle_doc = ""
    logged_in = False
    if cid and cred.get("cookie"):
        mixin_key = await _get_bili_wbi_key(client, hdrs)
        if mixin_key:
            params = _sign_bili_wbi({"bvid": bvid, "cid": str(cid)}, mixin_key)
            rp = await client.get("https://api.bilibili.com/x/player/wbi/v2", params=params, headers=hdrs, timeout=14.0)
            if rp.status_code == 200:
                pjson = rp.json()
                pdata = pjson.get("data") or {}
                logged_in = bool(pdata.get("login_mid"))
                subs = ((pdata.get("subtitle") or {}).get("subtitles")) or []
                chosen = _pick_zh_subtitle(subs)
                if chosen:
                    sub_url = chosen["subtitle_url"]
                    if sub_url.startswith("//"):
                        sub_url = "https:" + sub_url
                    subtitle_doc = chosen.get("lan_doc") or chosen.get("lan") or "中文字幕"
                    rs = await client.get(sub_url, headers={"User-Agent": hdrs["User-Agent"], "Referer": "https://www.bilibili.com/"}, timeout=14.0)
                    if rs.status_code == 200:
                        sbody = rs.json().get("body") or []
                        subtitle_text = _format_subtitle_lines(sbody, max_len=15000)

    blocks = [meta_line]
    if desc and desc != "-":
        blocks.append(f"【视频简介】\n{desc[:1000]}")
    if subtitle_text:
        blocks.append(f"【视频中文字幕 · {subtitle_doc}】\n{subtitle_text}")

    full_text = "\n\n".join(b for b in blocks if b).strip()[:16000]
    return full_text, {"has_subtitle": bool(subtitle_text), "logged_in": logged_in, "subtitle_doc": subtitle_doc}


def _extract_discuz_body_and_images(soup: BeautifulSoup, base_url: str) -> tuple[str, list[str]]:
    """Extract clean text AND all post/attachment images (including zoomfile/file inside ignore_js_op & .pattl)."""
    tf = soup.select_one("td.t_f")
    if not tf:
        return "", []
    # Collect images from post body + sibling attachment gallery (.pattl) BEFORE stripping ignore_js_op
    post_imgs = _extract_images_from_html(tf, base_url=base_url, limit=12)
    post_box = tf.find_parent(class_="pcb") or tf.find_parent("table")
    pattl = post_box.select_one(".pattl") if post_box else None
    attach_imgs = _extract_images_from_html(pattl, base_url=base_url, limit=12) if pattl else []
    all_imgs = _dedup_images(post_imgs, attach_imgs, limit=12)

    for junk in tf.select("i.pstatus, .quote, .jammer, script, style, ignore_js_op"):
        junk.decompose()
    return _clean_body(str(tf), 4000), all_imgs


async def fetch_item_detail(client: httpx.AsyncClient, item: dict[str, Any]) -> tuple[str, list[str]]:
    """Fetch full post/deal/subtitle body AND all content images for detail-capable sources."""
    sid = item.get("source_id", "")
    url = item.get("url", "")
    if not url:
        return "", []

    try:
        if sid in ("bilibili_junk", "bilibili_retro"):
            body, _meta = await fetch_bilibili_subtitle_body(client, url)
            return body, []

        if sid in ("tieba_tuba", "tieba_junk_bars"):
            m = re.search(r"/p/(\d+)", url)
            if not m:
                return "", []
            tid = m.group(1)
            cred = get_credential("tieba_tuba")
            if sid == "tieba_tuba" and not cred.get("cookie"):
                return "", []
            hdrs = _build_cred_headers(cred, referer="https://tieba.baidu.com/")
            r = await client.get(f"https://tieba.baidu.com/mg/p/getPbData?kz={tid}&rn=6&pn=1", headers=hdrs, timeout=14.0)
            if r.status_code != 200:
                return "", []
            posts = ((r.json().get("data") or {}).get("post_list")) or []
            chunks: list[str] = []
            pb_imgs: list[str] = []
            for idx, p in enumerate(posts[:3]):
                parts = []
                for seg in p.get("content") or []:
                    if not isinstance(seg, dict):
                        continue
                    if seg.get("text"):
                        t_seg = re.sub(r"image_emoticon\d+", "", str(seg["text"]))
                        t_seg = _clean_body(t_seg, 1500)
                        if t_seg:
                            parts.append(t_seg)
                    # Capture OP's images (type=3 or origin_src/big_cdn_src/cdn_src/src)
                    if idx == 0:
                        pic = seg.get("origin_src") or seg.get("big_cdn_src") or seg.get("cdn_src") or (seg.get("src") if str(seg.get("type")) == "3" else "")
                        if pic:
                            pb_imgs.append(str(pic))
                txt = " ".join(x for x in parts if x).strip()
                if txt:
                    prefix = "" if idx == 0 else f"【热评{idx}】"
                    chunks.append(prefix + txt)
            return "\n\n".join(chunks)[:4000], _dedup_images(pb_imgs, limit=12)

        if sid in ("lajilao_top", "fnnas_hardware"):
            base = "https://lajilao.top/" if sid == "lajilao_top" else "https://club.fnnas.com/"
            r = await client.get(url, headers={**HTTP_HEADERS, "Referer": base + "forum.php"}, timeout=14.0)
            if r.status_code != 200:
                return "", []
            soup = BeautifulSoup(r.text, "html.parser")
            return _extract_discuz_body_and_images(soup, base_url=base)

        if sid == "koolcenter":
            m = re.search(r"/t/topic/(\d+)", url)
            if not m:
                return "", []
            r = await client.get(
                f"https://www.koolcenter.com/t/{m.group(1)}.json",
                headers={**HTTP_HEADERS, "Accept": "application/json"},
                timeout=14.0,
            )
            if r.status_code != 200:
                return "", []
            posts = ((r.json().get("post_stream") or {}).get("posts")) or []
            if not posts:
                return "", []
            cooked = posts[0].get("cooked") or ""
            imgs = _extract_images_from_html(cooked, base_url="https://www.koolcenter.com/", limit=12)
            return _clean_body(cooked, 4000), imgs

        if sid == "right_enshan":
            cred = get_credential("right_enshan")
            hdrs = _build_cred_headers(cred, referer="https://www.right.com.cn/forum/forum.php")
            r = await client.get(url, headers=hdrs, timeout=14.0)
            if r.status_code != 200:
                return "", []
            soup = BeautifulSoup(r.text, "html.parser")
            return _extract_discuz_body_and_images(soup, base_url="https://www.right.com.cn/forum/")

        if sid == "chiphell":
            cred = get_credential("chiphell")
            if not cred.get("cookie"):
                return "", []
            hdrs = _build_cred_headers(cred, referer="https://www.chiphell.com/")
            r = await client.get(url, headers=hdrs, timeout=14.0)
            if r.status_code != 200 or len(r.text) < 10000:
                return "", []
            soup = BeautifulSoup(r.text, "html.parser")
            return _extract_discuz_body_and_images(soup, base_url="https://www.chiphell.com/")

        if sid in ("smzdm_digital", "smzdm_haitao", "smzdm_post"):
            hdrs = {**HTTP_HEADERS, "Referer": "https://faxian.smzdm.com/"}
            r = await client.get(url, headers=hdrs, timeout=14.0)
            if r.status_code != 200:
                return "", []
            soup = BeautifulSoup(r.text, "html.parser")
            blocks = soup.select(".txt-detail, .baoliao-block, .item-preferential .describe, article.txt-detail, .article-content")
            smzdm_imgs: list[str] = []
            # Also collect main product gallery thumbnails if present
            for g in soup.select(".focus-pic, .pic-wrap, .txt-detail, .baoliao-block, .article-content, .item-box.item-preferential"):
                smzdm_imgs.extend(_extract_images_from_html(g, base_url=url, limit=12))
            smzdm_imgs = _dedup_images(smzdm_imgs, limit=12)

            if blocks:
                texts = [_clean_body(str(b), 2500) for b in blocks]
                joined = "\n\n".join(t for t in texts if len(t) > 15)
                if joined:
                    return joined[:4000], smzdm_imgs
            box = soup.select_one(".item-box.item-preferential, .detail-content")
            if box:
                for junk in box.select(".crumbs, .operate_box, .qrcode, script, style"):
                    junk.decompose()
                return _clean_body(str(box), 4000), smzdm_imgs
            return "", smzdm_imgs
    except Exception:
        return "", []
    return "", []


async def fetch_item_detail_body(client: httpx.AsyncClient, item: dict[str, Any]) -> str:
    body, _imgs = await fetch_item_detail(client, item)
    return body


def _make_source_client(source_id: str, timeout: float = 18.0) -> httpx.AsyncClient:
    proxy_url = resolve_source_proxy(source_id)
    kwargs: dict[str, Any] = {
        "headers": HTTP_HEADERS,
        "follow_redirects": True,
        "timeout": timeout,
        "trust_env": False,
    }
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return httpx.AsyncClient(**kwargs)


async def enrich_missing_contents(
    limit: int = 20,
    source_id: str | None = None,
    item_rows: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Politely fetch full post bodies for items whose content hasn't been captured yet."""
    targets = item_rows if item_rows is not None else get_items_needing_content(limit=limit, source_id=source_id)
    targets = [t for t in targets if not t.get("content_fetched")]
    if not targets:
        return {"checked": 0, "enriched": 0}

    sem = asyncio.Semaphore(3)
    enriched = 0
    # Create one per-source client so each source respects its own proxy rule
    source_ids = {t.get("source_id") or "" for t in targets}
    clients: dict[str, httpx.AsyncClient] = {sid: _make_source_client(sid, timeout=15.0) for sid in source_ids}

    try:
        # Warm up Enshan session once if any Enshan item is in batch
        if "right_enshan" in clients:
            try:
                ehdrs = _build_cred_headers(get_credential("right_enshan"), referer="https://www.right.com.cn/forum/forum.php")
                await clients["right_enshan"].get("https://www.right.com.cn/forum/forum.php", headers=ehdrs, timeout=10.0)
            except Exception:
                pass

        async def _worker(row: dict[str, Any]) -> bool:
            async with sem:
                cli = clients[row.get("source_id") or ""]
                body, imgs = await fetch_item_detail(cli, row)
                await asyncio.sleep(0.2)
                if body or imgs:
                    text_for_parse = body or (row.get("summary") or "")
                    pt, pc = extract_price(row.get("title") or "", summary=text_for_parse)
                    tags = extract_tags(row.get("title") or "", text_for_parse, price_cny=pc if pc is not None else row.get("price_cny"))
                    score = compute_junk_score(
                        row.get("source_id") or "",
                        row.get("title") or "",
                        pc if pc is not None else row.get("price_cny"),
                        tags,
                        replies=int(row.get("replies") or 0),
                    )
                    update_item_content(row["id"], text_for_parse, price_text=pt, price_cny=pc, tags=tags, junk_score=score, images=imgs)
                    return True
                update_item_content(row["id"], row.get("summary") or "")
                return False

        flags = await asyncio.gather(*(_worker(r) for r in targets))
        enriched = sum(1 for ok in flags if ok)
    finally:
        await asyncio.gather(*(c.aclose() for c in clients.values()), return_exceptions=True)

    return {"checked": len(targets), "enriched": enriched}


async def crawl_all_sources(source_ids: list[str] | None = None, enrich_limit: int = 16) -> list[dict[str, Any]]:
    targets = source_ids or list(SOURCE_MAP.keys())
    sem = asyncio.Semaphore(5)

    async def _bounded(sid: str):
        async with sem:
            async with _make_source_client(sid, timeout=18.0) as client:
                return await crawl_single_source(client, sid)

    results = await asyncio.gather(*(_bounded(sid) for sid in targets))

    if enrich_limit > 0:
        sid_filter = targets[0] if len(targets) == 1 else None
        try:
            await enrich_missing_contents(limit=enrich_limit, source_id=sid_filter)
        except Exception:
            pass

    return list(results)
