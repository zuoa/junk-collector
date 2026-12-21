"""OpenAI-compatible LLM analyzer for 垃圾佬 hardware intelligence extraction."""

import asyncio
import json
import re
import time
from typing import Any, Optional

import httpx

from app.classifier import classify_device_type
from app.config import DEVICE_TYPE_SET, DEVICE_TYPES
from app.crawlers import enrich_missing_contents
from app.db import (
    get_item_by_id,
    get_items_needing_price_verdict,
    get_items_pending_llm,
    get_llm_config,
    mark_item_llm_error,
    save_item_llm_analysis,
    save_item_price_verdict,
)
from app.pricing import (
    PRICE_LEVELS,
    build_market_ref_summary,
    compute_rule_price_verdict,
    fetch_price_benchmark,
)

DEAL_TYPES = ("好价爆料", "个人二手", "刷机固件", "拆机评测", "改装教程", "避坑警示")

SYSTEM_PROMPT = """你是一名资深中文数码硬件玩家（“垃圾佬”）情报编辑，负责筛选并提炼真正有资讯价值的电子设备情报。
请严格仅输出一个合法的 JSON 对象（不要输出 markdown 代码块外的任何说明文字），包含以下字段：
{
  "is_valid": true,
  "invalid_reason": "若 is_valid 为 false，用<=20字说明原因（如：个人装机求助帖 / 故障提问 / 求软件链接 / 纯水帖）；若有效则留空字符串",
  "product_name": "最适合直接去闲鱼搜索二手/比价的精炼商品名称（<=20字，仅保留品牌+核心型号/品类，例如 小米 AX3000T、联想 WL300 鼠标、J4125 工控小主机、RTX 3070Ti；严禁包含 移动端/国补/包邮/求助/刷机/实测/价格 等非商品名修饰词；若无具体可购买商品则留空）",
  "device_type": "具体商品/设备品类，必须严格从以下20选1（若完全不涉及具体设备则留空）：小主机/瘦客户机 | NAS/矿渣 | 路由器/光猫 | 交换机/网卡 | 服务器/工作站 | 开发板/SBC | 数据线/充电 | 存储/SSD/硬盘 | 内存 | CPU/主板 | 显卡 | 电源/散热/机箱 | 手机/平板 | 笔记本 | 显示器/便携屏 | 键鼠/拓展坞 | 耳机/音频 | 掌机/游戏机 | 智能家居/摄像 | 工具/仪表",
  "one_liner": "一句话核心结论（<=45字，去标题党，直击物品、核心规格、价格或折腾价值）",
  "hardware": ["主要硬件或核心芯片型号，最多4个，例如 N100、I226-V、AX3000T、RX580、RTL9617"],
  "price_text": "精准标价，如 ¥65 或 $199；若正文与标题均无明确价格则留空字符串",
  "price_cny": 65,
  "price_note": "入手条件/成色/坑点简注，如 明盘包邮·无电源 或 需国补+淘金币；无则留空",
  "deal_type": "必须从以下6选1：好价爆料 | 个人二手 | 刷机固件 | 拆机评测 | 改装教程 | 避坑警示",
  "category": "必须从以下6选1：deals | secondhand | minipc_nas | diy_parts | tinker | overseas",
  "tags": ["2到4个精炼短标签，每个<=6字，如 百元白菜、OpenWrt、准系统、低功耗、PoE、可刷机"],
  "verdict": "给垃圾佬的实操建议或避坑提醒（<=60字，具体指出性价比、可玩性或潜在坑点）",
  "worth_stars": 4,
  "junk_score": 82
}
有效性判定规则（纯血「垃圾佬」先审后发把关标准，必须严格执行！）：
- 本站是硬核「垃圾佬 / 捡垃圾」情报站，**绝不是**普通数码好物导购站或科技新闻站！你的核心使命是替垃圾佬挡掉普通原价/高价消费电子和新品通稿，只放行真正属于垃圾佬视野的高性价比、低价捡漏、老设备/二手/矿渣/退役硬件与硬核折腾内容。
- 【一票否决 is_valid = false（严格拦截隐藏）】：
  1. **几千元/常规价位的新款消费电子**：例如 ¥2000–¥8000 的新款旗舰手机（OPPO/华为/iPhone/荣耀/小米新机）、¥1500+ 品牌成品 NAS（极空间/威联通/群晖/飞牛新款整机）、¥1000+ 常规电竞显示器/平板/轻薄本、以及普通平常价（并非白菜清仓）的常规消费级耳机/键鼠/数码好物（例：¥3110 极空间 Z4Pro+、¥5549 华为手机、¥2999 明星同款平板、¥1998 显示器、¥8050 零刻顶配主机 —— 统统判 false！）。
  2. **科技媒体新品发布/曝光通稿**：例如「某手机规格曝光」「将于某日发布」「支持个性化镌刻」「新配色图赏」「新品上市」等纯宣传新闻（除非是百元开源开发板、硬核拆解，或直接影响垃圾佬的存储/内存/矿卡行情暴涨暴跌分析）。
  3. **纯求助/提问/报错/纯软件小补丁/水帖**：如「求写配置」「锐评配置」「黑屏/死机怎么办」「WebDav 密码错误临时修复」「纯求购」「情绪吐槽」「非电子硬件」。
- 【准予展示 is_valid = true（必须符合以下 5 类之一）】：
  1. **真白菜 / 超低价捡漏**：几十元到两三百元内的超高性价比小物件、数据线、氮化镓/充电器、硬盘盒、U盘/SSD、百元路由器、工具仪表、明显清仓破发尾货。
  2. **二手老设备 / 洋垃圾 / 企业退役硬件**：瘦客户机、云终端、1L 退役小主机（HP/Dell/Lenovo TinyMiniMicro）、E5 至强 / ES 工程版 CPU（如 Q1JY）/ X99 寨板、二手服务器/主板/万兆网卡/阵列卡/U.2 企业盘、百元~千元内高可玩性洋垃圾老旗舰手机（LG V50/V60、Pixel、索尼 Xperia 等）与老 ThinkPad。
  3. **矿渣复活 / 低成本 DIY NAS 与软路由**：玩客云、斐讯 N1、星际蜗牛、猫盘、OES、RK3399/RK3568/RK3588 拆机板、百元工控机/N100/J4125/J6412 刷 OpenWrt / 梅林 / 飞牛 fnOS / 黑群晖 / PVE / Armbian。
  4. **硬核拆机 / 手工硬改 / 废旧电子复活**：换大颗粒 EMMC/内存、改散热、服务器电源改可调电源、绝版外设改蓝牙、老手机刷 Linux (postmarketOS)、芯片开卡维修、实锤趟雷避坑经验。
  5. **垃圾佬刚需硬件行情异动**：内存/固态/矿卡/洋垃圾 U 明显涨跌行情分析。
推荐星级 worth_stars 严格评分标准（系统默认仅 ≥3 星才推上首页）：
- 1–2 星：虽勉强相关，但性价比一般、价格偏高、可玩性弱或信息残缺（不会推上首页）。
- 3 星：真实靠谱的垃圾佬内容（合理低价配件、二手老机、实用刷机/拆机教程）。
- 4 星：高含金量好价白菜、稀缺矿渣/瘦客户机玩法、硬核拆机硬改或实锤避坑。
- 5 星：百元级神车/史低白菜、极高可玩性的退役洋垃圾神机（垃圾佬闭眼冲）。
其他规则：
- product_name 必须干净精炼，可以直接粘贴到闲鱼搜索框搜到同款商品；切勿照抄整句标题。
- 若无价格，price_text 设为 ""，price_cny 设为 null。
- 若价格为美元等外币，price_text 保留原币种（如 $199），price_cny 折算为人民币近似数字。
- 若正文包含「【视频中文字幕】」，请自动忽略口播寒暄（如三连、关注、大家好），重点从字幕中提炼真实硬件型号、实测功耗/温度/性能、实际入手价以及UP主提到的暗病或坑点。
- worth_stars 为 1-5 的整数，junk_score 为 1-100 的整数，综合性价比、折腾价值和稀缺度评分。"""

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)
_llm_lock = asyncio.Lock()
_llm_progress: dict[str, Any] = {
    "running": False,
    "batch_total": 0,
    "done_in_batch": 0,
    "failed_in_batch": 0,
    "current_title": "",
    "started_ts": 0,
    "last_finished_ts": 0,
    "last_summary": "",
}


def get_llm_progress() -> dict[str, Any]:
    return {**_llm_progress, "running": _llm_lock.locked()}


def _is_qwen3_model(model: str) -> bool:
    m = (model or "").lower()
    return "qwen3" in m or "qwen-3" in m


def _endpoint_url(base_url: str) -> str:
    base = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("模型返回内容为空")
    # Strip <think>...</think> blocks from reasoning models (e.g. DeepSeek-R1 / QwQ)
    text = re.sub(r"(?is)<think>.*?</think>", "", text).strip()

    m = _JSON_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()

    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(text[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"无法解析模型返回的 JSON：{text[:120]}")


async def _call_chat_completion(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int = 2048,
    temperature: float = 0.2,
    json_mode: bool = True,
    disable_thinking: bool = False,
) -> str:
    url = _endpoint_url(base_url)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if disable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    elif json_mode:
        payload["response_format"] = {"type": "json_object"}

    r = await client.post(url, headers=headers, json=payload, timeout=120.0)
    # Graceful fallback if gateway rejects chat_template_kwargs or response_format
    if r.status_code in (400, 422) and ("chat_template_kwargs" in payload or "response_format" in payload):
        payload.pop("chat_template_kwargs", None)
        payload.pop("response_format", None)
        r = await client.post(url, headers=headers, json=payload, timeout=120.0)

    if r.status_code != 200:
        detail = r.text[:240].replace("\n", " ")
        raise RuntimeError(f"LLM API HTTP {r.status_code}: {detail}")

    data = r.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("LLM API 返回缺少 choices 字段")
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if not content and msg.get("reasoning_content"):
        # Fallback if a reasoning model put JSON inside reasoning_content
        content = str(msg.get("reasoning_content") or "").strip()
    return content


async def test_llm_connection(cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    conf = cfg or get_llm_config()
    base_url = (conf.get("api_base_url") or "").strip()
    api_key = (conf.get("api_key") or "").strip()
    model = (conf.get("model") or "").strip()
    if not base_url or not model:
        return {"ok": False, "error": "请先填写 API Base URL 和模型名称"}

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=60.0) as client:
            reply = await _call_chat_completion(
                client,
                base_url=base_url,
                api_key=api_key,
                model=model,
                messages=[
                    {"role": "system", "content": '请回复简短 JSON：{"status":"ok"}'},
                    {"role": "user", "content": "ping"},
                ],
                max_tokens=64,
                temperature=0.0,
                json_mode=False,
                disable_thinking=_is_qwen3_model(model),
            )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "model": model,
            "endpoint": _endpoint_url(base_url),
            "reply": reply.strip()[:120],
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        err_text = f"{type(exc).__name__}: {exc}" if str(exc) else f"{type(exc).__name__}: 请求超时或连接中断"
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "endpoint": _endpoint_url(base_url),
            "error": err_text,
        }


def _normalize_analysis(raw: dict[str, Any]) -> dict[str, Any]:
    deal_type = str(raw.get("deal_type") or "").strip()
    if deal_type not in DEAL_TYPES:
        deal_type = ""
    hardware = raw.get("hardware")
    if isinstance(hardware, str):
        hardware = [x.strip() for x in re.split(r"[,，、/]+", hardware) if x.strip()]
    elif not isinstance(hardware, list):
        hardware = []
    hardware = [str(x).strip()[:24] for x in hardware if str(x).strip()][:5]

    tags = raw.get("tags")
    if isinstance(tags, str):
        tags = [x.strip() for x in re.split(r"[,，、]+", tags) if x.strip()]
    elif not isinstance(tags, list):
        tags = []
    tags = [str(x).strip()[:10] for x in tags if str(x).strip()][:4]

    product_name = str(raw.get("product_name") or "").strip()[:28]
    if not product_name and hardware:
        product_name = hardware[0][:28]

    is_valid_raw = raw.get("is_valid", True)
    if isinstance(is_valid_raw, str):
        is_valid = is_valid_raw.strip().lower() not in ("false", "0", "no", "否")
    else:
        is_valid = bool(is_valid_raw)
    invalid_reason = str(raw.get("invalid_reason") or "").strip()[:80] if not is_valid else ""

    raw_dtype = str(raw.get("device_type") or "").strip()
    device_type = raw_dtype if raw_dtype in DEVICE_TYPE_SET else ""
    if not device_type and raw_dtype:
        # Try fuzzy match against canonical DEVICE_TYPES (e.g. "数据线" -> "数据线/充电", "小主机" -> "小主机/瘦客户机")
        for dt in DEVICE_TYPES:
            if raw_dtype in dt or any(part in raw_dtype for part in dt.split("/")):
                device_type = dt
                break

    return {
        "is_valid": is_valid,
        "invalid_reason": invalid_reason,
        "product_name": product_name,
        "device_type": device_type,
        "one_liner": str(raw.get("one_liner") or "").strip(),
        "hardware": hardware,
        "price_text": str(raw.get("price_text") or "").strip(),
        "price_cny": raw.get("price_cny"),
        "price_note": str(raw.get("price_note") or "").strip(),
        "deal_type": deal_type,
        "category": str(raw.get("category") or "").strip(),
        "tags": tags,
        "verdict": str(raw.get("verdict") or "").strip(),
        "worth_stars": raw.get("worth_stars") or 3,
        "junk_score": raw.get("junk_score") or 60,
    }


async def analyze_batch(
    *,
    limit: Optional[int] = None,
    item_ids: Optional[list[int]] = None,
    include_errors: bool = False,
    force_run: bool = False,
) -> dict[str, Any]:
    """Enrich bodies if needed, then analyze items with configured LLM."""
    conf = get_llm_config()
    if not force_run and not conf.get("enabled"):
        return {"ok": False, "skipped": True, "message": "LLM 自动分析未开启", "analyzed": 0, "failed": 0}
    base_url = (conf.get("api_base_url") or "").strip()
    api_key = (conf.get("api_key") or "").strip()
    model = (conf.get("model") or "").strip()
    if not base_url or not model:
        return {"ok": False, "message": "请先在后台配置 API Base URL 与模型名称", "analyzed": 0, "failed": 0}
    # Allow empty api_key only for local endpoints (Ollama / vLLM / localhost)
    is_local = any(h in base_url for h in ("127.0.0.1", "localhost", "0.0.0.0"))
    if not api_key and not is_local:
        return {"ok": False, "message": "请先在后台配置 API Key", "analyzed": 0, "failed": 0}

    if _llm_lock.locked():
        return {"ok": False, "busy": True, "message": "已有 LLM 分析任务正在运行，请稍候", "analyzed": 0, "failed": 0}

    async with _llm_lock:
        batch_limit = limit or int(conf.get("batch_size") or 12)
        concurrency = max(1, min(6, int(conf.get("concurrency") or 3)))
        rows = get_items_pending_llm(limit=batch_limit, include_errors=include_errors, item_ids=item_ids)
        if not rows:
            return {"ok": True, "message": "当前没有待分析条目", "analyzed": 0, "failed": 0, "total": 0}

        # Step 1: Ensure target rows have full bodies before calling LLM
        need_body = [r for r in rows if not r.get("content_fetched")]
        if need_body:
            await enrich_missing_contents(item_rows=need_body)
            # Reload enriched rows
            rows = [get_item_by_id(r["id"]) or r for r in rows]

        sem = asyncio.Semaphore(concurrency)
        analyzed = 0
        failed = 0
        errors: list[str] = []
        samples: list[dict[str, Any]] = []
        disable_think = _is_qwen3_model(model)

        _llm_progress.update(
            {
                "running": True,
                "batch_total": len(rows),
                "done_in_batch": 0,
                "failed_in_batch": 0,
                "current_title": "",
                "started_ts": int(time.time()),
            }
        )

        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=125.0) as client:
                async def _run_one(item: dict[str, Any]):
                    nonlocal analyzed, failed
                    async with sem:
                        _llm_progress["current_title"] = (item.get("title") or "")[:45]
                        raw_body = (item.get("content") or item.get("summary") or "").strip()
                        if len(raw_body) > 12000:
                            body = raw_body[:8500] + "\n\n...（中间略）...\n\n" + raw_body[-3500:]
                        else:
                            body = raw_body
                        user_prompt = (
                            f"来源：{item.get('source_name', '')} ({item.get('mall', '')})\n"
                            f"标题：{item.get('title', '')}\n"
                            f"初步识别价格：{item.get('price_text') or '无'}\n"
                            f"回复数：{item.get('replies', 0)}\n"
                            f"正文/字幕内容：\n{body or '（仅标题，无更多正文）'}"
                        )
                        try:
                            raw_reply = await _call_chat_completion(
                                client,
                                base_url=base_url,
                                api_key=api_key,
                                model=model,
                                messages=[
                                    {"role": "system", "content": SYSTEM_PROMPT},
                                    {"role": "user", "content": user_prompt},
                                ],
                                max_tokens=2048,
                                temperature=0.2,
                                json_mode=True,
                                disable_thinking=disable_think,
                            )
                            parsed = _normalize_analysis(_extract_json_object(raw_reply))
                            if not parsed.get("device_type"):
                                parsed["device_type"] = classify_device_type(
                                    item.get("title") or "",
                                    product_name=parsed.get("product_name") or "",
                                    hardware=parsed.get("hardware") or [],
                                    summary=parsed.get("one_liner") or (item.get("summary") or ""),
                                )
                            save_item_llm_analysis(item["id"], parsed, model)
                            # If valid item has concrete product_name + numeric price, run real-time multi-source price judge
                            final_pc = parsed.get("price_cny")
                            if not isinstance(final_pc, (int, float)) or final_pc <= 0:
                                final_pc = item.get("price_cny")
                            final_pt = parsed.get("price_text") or item.get("price_text") or ""
                            final_pn = parsed.get("product_name") or ""
                            price_verdict_info = {}
                            if parsed.get("is_valid") and final_pn and final_pc and float(final_pc) > 0:
                                price_verdict_info = await _judge_item_price_with_rag(
                                    client,
                                    item_id=item["id"],
                                    title=item.get("title") or "",
                                    product_name=final_pn,
                                    price_text=final_pt or f"¥{final_pc}",
                                    price_cny=float(final_pc),
                                    price_note=parsed.get("price_note") or "",
                                    deal_type=parsed.get("deal_type") or "",
                                    category=parsed.get("category") or item.get("category") or "",
                                    base_url=base_url,
                                    api_key=api_key,
                                    model=model,
                                    disable_think=disable_think,
                                )
                            analyzed += 1
                            _llm_progress["done_in_batch"] = analyzed
                            if len(samples) < 3:
                                samples.append(
                                    {
                                        "title": item.get("title", "")[:40],
                                        "is_valid": parsed["is_valid"],
                                        "invalid_reason": parsed["invalid_reason"],
                                        "product_name": final_pn,
                                        "price_level": price_verdict_info.get("price_level", ""),
                                        "deal_type": parsed["deal_type"],
                                        "hardware": parsed["hardware"],
                                        "one_liner": parsed["one_liner"],
                                    }
                                )
                        except Exception as exc:
                            failed += 1
                            _llm_progress["failed_in_batch"] = failed
                            err_text = f"{type(exc).__name__}: {exc}" if str(exc) else f"{type(exc).__name__}: 请求超时或连接中断"
                            mark_item_llm_error(item["id"], err_text)
                            if len(errors) < 3:
                                errors.append(err_text[:160])

                await asyncio.gather(*(_run_one(r) for r in rows))
        finally:
            _llm_progress.update(
                {
                    "running": False,
                    "current_title": "",
                    "last_finished_ts": int(time.time()),
                    "last_summary": f"最近批次：成功 {analyzed} 条，失败 {failed} 条（模型 {model}）",
                }
            )

        return {
            "ok": analyzed > 0 or failed == 0,
            "total": len(rows),
            "analyzed": analyzed,
            "failed": failed,
            "model": model,
            "samples": samples,
            "errors": errors,
        }


PRICE_JUDGE_PROMPT = """你是“垃圾佬”全网比价裁判。根据当前商品的标价、新旧/附带条件，结合提供的真实全网行情样本（慢慢买电商历史好价、V2EX社区二手、站内历史价），给出客观、毒辣、不废话的买不买裁决。
请严格仅输出一个合法 JSON 对象：
{
  "price_level": "必须4选1：神价闭眼冲 | 好价值得买 | 行情平价 | 偏贵不值",
  "market_ref": "精炼参考行情区间（<=45字），例如：全新好价 ¥103-143 · 二手约 ¥90-110",
  "price_diff_pct": -18,
  "price_advice": "一句话购买/避坑裁决（<=70字），明确说明比参考价便宜/贵多少、考虑全新与二手差价后值不值得冲"
}
规则：
- 若当前是「二手/无电源/准系统/矿渣」，必须考虑与「全新电商价」的合理折价（二手通常至少比全新好价低 20% 才算值得买；若二手接近全新好价则果断判「偏贵不值」）。
- price_diff_pct 为整数百分比（负数表示比参考中位价便宜，正数表示更贵）。
- 严格基于给出的真实行情样本，不得凭空捏造样本里没有的平台价格。"""


async def _judge_item_price_with_rag(
    client: httpx.AsyncClient,
    *,
    item_id: int,
    title: str,
    product_name: str,
    price_text: str,
    price_cny: float,
    price_note: str,
    deal_type: str,
    category: str,
    base_url: str,
    api_key: str,
    model: str,
    disable_think: bool,
) -> dict[str, Any]:
    bench = await fetch_price_benchmark(product_name, current_price_cny=price_cny, exclude_item_id=item_id)
    if bench.get("sample_count", 0) == 0:
        # No real external/local benchmark found — store clean marker so we don't loop endlessly
        save_item_price_verdict(
            item_id,
            price_level="暂无比价",
            market_ref="全网暂无同款可比样本",
            price_diff_pct=None,
            price_advice="",
            benchmark=bench,
        )
        return {"compared": False, "sample_count": 0}

    is_secondhand = category == "secondhand" or deal_type == "个人二手"
    fallback = compute_rule_price_verdict(price_cny, bench, is_secondhand=is_secondhand)

    sample_lines = "\n".join(
        f"- [{s['source']}] {s['price_text']} | {s['title']}" + (f" ({s['date']})" if s.get("date") else "")
        for s in (bench.get("samples") or [])[:6]
    )
    user_prompt = (
        f"当前商品：{product_name}\n"
        f"原始标题：{title}\n"
        f"当前形态：{deal_type or category}（{'二手/个人闲置' if is_secondhand else '电商/新品或折腾'}）\n"
        f"当前标价：{price_text}（折合 ¥{price_cny}）{f' · 条件：{price_note}' if price_note else ''}\n"
        f"统计摘要：{bench.get('market_ref') or '见下方样本'}\n"
        f"真实比价样本：\n{sample_lines}"
    )

    try:
        raw = await _call_chat_completion(
            client,
            base_url=base_url,
            api_key=api_key,
            model=model,
            messages=[
                {"role": "system", "content": PRICE_JUDGE_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=512,
            temperature=0.15,
            json_mode=True,
            disable_thinking=disable_think,
        )
        obj = _extract_json_object(raw)
        lvl = str(obj.get("price_level") or "").strip()
        if lvl not in PRICE_LEVELS:
            lvl = fallback["price_level"] or "行情平价"
        mref = str(obj.get("market_ref") or "").strip() or fallback["market_ref"] or build_market_ref_summary(bench)
        diff = obj.get("price_diff_pct")
        if isinstance(diff, (int, float)) and -95 <= int(diff) <= 500:
            diff_int: Optional[int] = int(round(diff))
        else:
            diff_int = fallback["price_diff_pct"]
        advice = str(obj.get("price_advice") or "").strip() or fallback["price_advice"]
    except Exception:
        lvl = fallback["price_level"] or "行情平价"
        mref = fallback["market_ref"]
        diff_int = fallback["price_diff_pct"]
        advice = fallback["price_advice"]

    save_item_price_verdict(
        item_id,
        price_level=lvl,
        market_ref=mref,
        price_diff_pct=diff_int,
        price_advice=advice,
        benchmark=bench,
    )
    return {
        "compared": True,
        "sample_count": bench["sample_count"],
        "price_level": lvl,
        "market_ref": mref,
        "price_diff_pct": diff_int,
        "price_advice": advice,
    }


async def backfill_price_verdicts(limit: int = 8) -> dict[str, Any]:
    """Run real-time price comparison + AI verdict for already-analyzed priced items missing a verdict."""
    conf = get_llm_config()
    if not conf.get("enabled"):
        return {"ok": False, "compared": 0}
    base_url = (conf.get("api_base_url") or "").strip()
    api_key = (conf.get("api_key") or "").strip()
    model = (conf.get("model") or "").strip()
    if not base_url or not model:
        return {"ok": False, "compared": 0}
    if _llm_lock.locked():
        return {"ok": False, "busy": True, "compared": 0}

    rows = get_items_needing_price_verdict(limit=limit)
    if not rows:
        return {"ok": True, "compared": 0}

    async with _llm_lock:
        disable_think = _is_qwen3_model(model)
        sem = asyncio.Semaphore(max(1, min(3, int(conf.get("concurrency") or 2))))
        compared = 0
        async with httpx.AsyncClient(follow_redirects=True, timeout=125.0) as client:
            async def _one(it: dict[str, Any]):
                nonlocal compared
                async with sem:
                    pname = (it.get("product_name") or (it.get("hardware") or [""])[0] or "").strip()
                    if not pname or not it.get("price_cny"):
                        return
                    res = await _judge_item_price_with_rag(
                        client,
                        item_id=it["id"],
                        title=it["title"],
                        product_name=pname,
                        price_text=it.get("price_text") or f"¥{it['price_cny']}",
                        price_cny=float(it["price_cny"]),
                        price_note=it.get("price_note") or "",
                        deal_type=it.get("deal_type") or "",
                        category=it.get("category") or "",
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        disable_think=disable_think,
                    )
                    if res.get("compared"):
                        compared += 1

            await asyncio.gather(*(_one(r) for r in rows))
        return {"ok": True, "checked": len(rows), "compared": compared}


def is_llm_running() -> bool:
    return _llm_lock.locked()
