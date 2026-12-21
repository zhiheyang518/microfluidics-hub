# AI + 微流控 信息咨询台（全栈本地 + GitHub Pages 双模版）

面向 **AI + 微流控 / 液滴 / 功能微颗粒 / 自驱动实验室** 的每日论文与行业情报工作台。
融合多源自动抓取、阅读优先原文展示、五维 AI 结构化精读、多篇横向对比、多渠道每日推送与 OPML 生态联动，**纯 Python 3.11 标准库零依赖运行**。

## 核心功能

1. **多源自动抓取（`fetcher.py`）**
   - **OpenAlex**：按主题精准检索 AI+微流控、微粒逆向设计、自驱动实验室/LNP 最新期刊论文（自动还原完整英文摘要、作者、期刊、DOI、开放 PDF 链接与引用数）。
   - **重点学者追踪**：自动追踪褚良银、潘大伟、骆广生等学者的微流控/微化工最新文献。
   - **PubMed**：生物医学微流控 + 机器学习论文及完整分段摘要。
   - **HuggingFace Daily Papers**：AI 圈每日精选论文（含内置 AI 摘要、arXiv PDF、开源代码仓链接）。
   - **期刊与热点 RSS**：*Chemical Engineering Journal*、*Green Chemical Engineering*、*arXiv Fluid Dynamics*、*arXiv AI4S*、*Nature*、*量子位* 等，且支持在界面内自由增删任意 RSS 源。
2. **阅读优先界面（`index.html`）**
   - 点击任意条目进入**全文阅读器**：展示 **AI 五维精读卡（TL;DR / 核心痛点 / 方法亮点 / 主要结论 / 研究启发 + 摘要中文精译）**、**完整原文摘要/纯净正文**、**原文网页 / PDF / 开源代码直达按钮**以及**个人精读批注区**。
   - 支持**一键抓取网页正文**、**单篇实时 AI 精读/翻译**、**勾选多篇文献一键生成横向对比表**（可复制/导出 Markdown）、**BibTeX（`.bib`）文献导出**、**OPML 2.0 订阅源导出**（可直接导入 Folo / FreshRSS 等阅读器）。
3. **每日更新**
   - **手动即时刷新**：在网页右上角点“抓取更新”（快捷键 `R`），或双击 `立即抓取更新.bat`。
   - **本机每日定时**：双击 `安装每日定时任务.bat`，每天 08:30 自动静默抓取并推送（可用 `卸载每日定时任务.bat` 移除）。
   - **云端零成本托管**：将本目录推至 GitHub 仓库，在仓库 `Settings → Pages` 选择 `GitHub Actions`，计划在北京时间每天 06:37 和 08:43 抓取并发布，实际启动时间取决于队列。
   - **政采网定向补抓**由能访问中国政府采购网的 Windows 电脑执行，单独检查新公告、变更及未截标项目。

## 中国政府采购网定向补抓

在仓库根目录用 PowerShell 运行。需要 Git、uv、本机 Python 3.11 以上版本以及可免交互推送到本项目的 GitHub 登录。先用预览确认政采网可达。

- 运行 `uv run --offline --no-project python ccgp_sync.py` 可预览新增和复查数量。只有指定 `--publish` 且数据确实变化才会发布。
- 运行 `.\install_ccgp_task.ps1` 注册 `Microfluidics_CCGP_Public_Sync`。每天按电脑本地时间 10:20 和 16:20 运行，错过时由任务计划程序安排补跑。需要当前用户已登录、电脑联网，锁屏可用。此任务独立于 08:30 的本地更新。
- 任务运行安装时已提交的代码副本，从远端 main 读取数据，不加载本机笔记和个人配置。更新抓取代码后，审查提交并用 `.\install_ccgp_task.ps1 -Update` 更新副本。
- 在任务计划程序查看上次结果。运行状态及计数保存在本地 Git 目录的 `ccgp-task` 子目录，返回值 0 表示成功，1 表示查询不完整或执行异常。用 `Disable-ScheduledTask -TaskName Microfluidics_CCGP_Public_Sync` 可暂停。
- 同一政采链接只保留一份。每轮优先核验最多 18 条新公告，并独立复查最多 6 条旧公告。单次查询遇到临时故障时，检索结束后可补查一次，每轮最多补查两个列表页。本机计划任务的请求间隔至少为 10 秒。限流和访问受限不补查。连续两次失败即熔断，原有记录继续保留。完整复核后会清除上次补抓的异常提示。发布仅更新五份资讯数据，遇到并发提交会重读远端后合并。任务不会改动本地工作树和暂存区。

## 快速开始

### 方式一：本机一键启动（推荐，功能最全）
1. 双击 **`启动咨询台.bat`**，自动启动本地服务并在浏览器打开 `http://127.0.0.1:8765/`。
2. 点击右上角 **⚙ 系统设置**：
   - **大模型 API**：选择 DeepSeek / 阿里百炼 / Gemini / OpenAI / 本机 Ollama，填入 API Key 并启用，即可使用单篇与定时 **AI 五维精读**及 **AI 多篇深度对比**。
   - **每日推送**：填入飞书 Webhook、企业微信 Webhook 或邮箱 SMTP，点击“立即测试发送”验证。
   - **RSS 订阅源**：管理自定义订阅并下载 `feeds.opml` 导入 Folo 等阅读器。
   > 所有密钥仅保存在本地 `config.local.json`（已加入 `.gitignore`），不会上传 GitHub。

### 方式二：GitHub Actions + GitHub Pages 零成本托管
将整个 `信息咨询台` 目录内容推到你的 GitHub 仓库后，在仓库 `Settings → Secrets and variables → Actions` 按需添加以下 Secrets 即可每日自动抓取、精读、推送并更新网页：
- `OPENALEX_API_KEY`（可选）。配置后使用 [OpenAlex 账户额度](https://help.openalex.org/api/authentication/)，未配置时使用匿名额度。本地可设置同名环境变量。请勿把密钥写入公开配置或查询地址。
- `LLM_API_KEY`、`LLM_BASE_URL`（如 `https://api.deepseek.com/v1`）、`LLM_MODEL`（如 `deepseek-chat`）
- `FEISHU_WEBHOOK` / `WECOM_WEBHOOK`
- `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASS`、`SMTP_TO`
