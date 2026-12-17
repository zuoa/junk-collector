# 拾荒台 // BINLOG

面向电子设备爱好者（“垃圾佬”）打造的**极简、高速、小而美**的「捡垃圾」情报聚合站。

自动汇聚中文与海外 16 个硬核数码信源，支持**双阶段完整正文采集**、**大语言模型（LLM）结构化分析**与**前后端权限分离的 `/admin` 管理后台**，并提供多架构 Docker 镜像（`linux/amd64` + `linux/arm64`，兼容 x86 服务器、N100 小主机、树莓派与 ARM64 NAS）。

---

## 核心特性

- **16 个高含金量硬件信源**（完整实测调研见 [`docs/SOURCE_RESEARCH.md`](docs/SOURCE_RESEARCH.md)）
  - **好价捡漏**：什么值得买（电脑数码 / 海淘 / 社区好文）、V2EX 优惠车牌、IT之家硬件快讯
  - **二手出清**：V2EX 二手交易 (`all4all`)、恩山无线论坛 3 大二手交易子版块 (`fid=88/288/292`)、NodeSeek 交易贴
  - **矿渣 / NAS / 软路由 / 刷机折腾**：恩山无线论坛 8 大核心子版块（OpenWrt / 软路由 X86 / 私有云 NAS / 拆机乐园 / 斐讯 N1 矿渣）、B站捡垃圾视频、V2EX 硬件六节点
  - **硬核 DIY & 海外洋垃圾**：百度贴吧·图拉丁吧（后台填 Cookie 启用）、Chiphell 电脑讨论（后台填 Cookie+UA 启用）、超能网、ServeTheHome (TinyMiniMicro)、CNX Software、Liliputing
- **正文采集 + AI 垃圾佬研报**
  - 不仅抓标题，还增量抓取完整一楼/详情页正文，自动反推隐藏在正文里的价格。
  - 支持任意 OpenAI 兼容大语言模型（OpenAI / DeepSeek / 硅基流动 / 阿里云百炼 / 本地 Ollama 等），提取 **一句话结论、主要硬件/芯片型号、精准到手价与入手条件、呈现形式（好价爆料 / 个人二手 / 刷机固件 / 拆机评测 / 改装教程 / 避坑求助）、精选标签、避坑建议与 1–5★ 推荐度**。
- **前后端彻底隔离的安全架构**
  - 公开前台 `/` 严格只读，不暴露信源列表、运行状态、Cookie 或采集入口；
  - 管理后台 `/admin` 独立密码鉴权（PBKDF2-SHA256 哈希 + `HttpOnly` HMAC 会话 Cookie + 登录失败限流），集中管理 LLM 配置、站点 Cookie、16 信源监控与单源/全量调度。
- **极致轻量与秒开体验**
  - FastAPI SSR 首屏直出 + 零外部前端框架/CDN/字体依赖，HTML + CSS + JS 首屏 GZip 传输仅约 **25KB**；
  - SQLite WAL 模式 + 内存 TTL 缓存 + HTTP `ETag / 304` + `GZipMiddleware`；
  - 默认无图极速扫货模式（可按需开启缩略图懒加载）、亮/暗工作台主题、本地收藏夹，支持全键盘流（`/`、`j`/`k`、`e` 看正文研报、`o` 打开原帖、`s` 收藏、`1`–`7` 切分类）。

---

## 服务器 Docker Compose 一键部署（推荐）

镜像由 GitHub Actions 自动构建并推送至 GitHub Container Registry（`ghcr.io/zuoa/junk-collector:latest`），原生支持 `linux/amd64` 与 `linux/arm64`。

### 1. 创建部署目录并下载编排文件

```bash
mkdir -p ~/binlog && cd ~/binlog
curl -fsSLO https://raw.githubusercontent.com/zuoa/junk-collector/main/docker-compose.yml
curl -fsSLO https://raw.githubusercontent.com/zuoa/junk-collector/main/.env.example
cp .env.example .env
```

### 2. 编辑 `.env` 设置管理员密码与端口

```bash
nano .env
```

示例配置：

```env
BINLOG_PORT=8765
BINLOG_ADMIN_PASSWORD=替换为你自己的强密码
BINLOG_REFRESH_MINUTES=15
TZ=Asia/Shanghai
```

### 3. 启动服务

```bash
docker compose up -d
```

- 公开前台：`http://服务器IP:8765/`
- 管理后台：`http://服务器IP:8765/admin`（使用 `.env` 中设置的 `BINLOG_ADMIN_PASSWORD` 登录）
- 持久化数据目录：`./data`（包含 `binlog.db`、管理员哈希配置、站点 Cookie 与 LLM 配置，升级镜像不丢失）

> **提示**：如果你在 `.env` 中留空 `BINLOG_ADMIN_PASSWORD`，首次启动会自动生成随机强密码并写入 `./data/admin_password.txt`，可通过 `cat ./data/admin_password.txt` 查看。

### 4. 更新到最新版本

```bash
cd ~/binlog
docker compose pull
docker compose up -d
```

### 5. 查看运行日志与手动触发全量采集

```bash
# 查看容器日志
docker compose logs -f

# 在容器内手动执行一次全量采集
docker compose exec binlog python3 scripts/crawl.py
```

### 6. 反代 HTTPS（Caddy 示例）

```caddyfile
junk.yourdomain.com {
    reverse_proxy 127.0.0.1:8765
}
```

容器内 `uvicorn` 已开启 `--proxy-headers`，在 Nginx/Caddy HTTPS 反代后会自动为后台登录 Cookie 启用 `Secure` 属性。

---

## 管理后台 (`/admin`) 配置说明

登录 `/admin` 后可完成全部运维操作：

1. **大语言模型 (LLM) 分析配置**
   - 填写 `API Base URL`、`API Key` 与 `Model`（内置 OpenAI / DeepSeek / 硅基流动 / 本地 Ollama 预设）。
   - 点击 **「保存并测试连通」** 验证接口；开启 **「采集后自动 AI 分析」** 或手动点击 **「立即批量分析待处理」**。
2. **信源 Cookie 凭证配置**
   - **B站捡垃圾**与**恩山 8 大核心子版块**默认即可免 Cookie 采集，支持自定义关键词/板块 `fid`。
   - **百度贴吧·图拉丁吧**与**Chiphell**：先在浏览器打开对应站点加载完成，按 `F12` → `Network` → 刷新 → 复制请求头中的 `Cookie` 字符串（`key1=val1; key2=val2`），并点击 **「填入当前浏览器 UA」**，最后点击 **「保存并测试采集」** 即可。
3. **全量信源监控与调度**
   - 实时查看 16 个信源的 HTTP 状态、耗时、库内条数与报错信息，支持按单源触发或一键全量采集。

---

## 本地开发运行

```bash
git clone https://github.com/zuoa/junk-collector.git
cd junk-collector
pip install -r requirements.txt

# 首次采集（可选，启动服务后也会自动后台采集）
python3 scripts/crawl.py

# 启动开发服务
BINLOG_ADMIN_PASSWORD="dev-password" uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload
```

---

## 目录结构

```text
junk-collector/
├── Dockerfile                        # 多架构轻量化镜像构建文件
├── docker-compose.yml                # 服务器一键编排文件（直拉 GHCR 镜像）
├── .env.example                      # 环境变量模板
├── .github/workflows/
│   └── docker-publish.yml            # GitHub Actions 自动构建发布 amd64/arm64 镜像
├── docs/
│   └── SOURCE_RESEARCH.md            # 垃圾佬电子设备信源调研报告
├── scripts/
│   └── crawl.py                      # 独立命令行采集脚本
├── templates/
│   ├── index.html                    # SSR 公开前台首页
│   ├── admin_login.html              # 管理员登录页
│   └── admin.html                    # 管理后台页面
└── app/
    ├── config.py                     # 信源注册表、分类与配置
    ├── auth.py                       # 管理员 PBKDF2 鉴权与 HMAC 会话
    ├── db.py                         # SQLite WAL 存储、全文检索与设置表
    ├── classifier.py                 # 价格正则提取、去噪与含金量评分
    ├── crawlers.py                   # 16 源异步爬虫与详情页正文补抓
    ├── llm.py                        # OpenAI 兼容 LLM 垃圾佬分析引擎
    ├── main.py                       # FastAPI 应用与路由
    └── static/                       # 零依赖 CSS / 前后台 Vanilla JS
```
