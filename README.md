[中文](README.md) | [English](README_en.md)

# AI-Collab CDP：本地 Agent ↔ Gemini 网页版 / NotebookLM 极简省额度协同套件

一套**不需要飞书/钉钉、不碰 Cookie 逆向协议**的本地协同工具：让你的本地编码 Agent（如 **Antigravity**、Claude Code、Cursor 等）把 **0→1 架构规划、Deep Research、开放性联网调研、多资料检索** 外包给你已登录的 **Gemini 网页版** 与 **NotebookLM**，把高消耗的长推理留在网页会员额度里，只把精简结论落盘带回本地，大幅节省主控 Token 额度。

同时提供**双模式**：
* **路径 A（自动 CDP 模式）**：通过本地确定性 Python 脚本连上独立 Chrome 调试端口（`127.0.0.1:9400`），**若检测到专用 Chrome 尚未启动会自动在后台拉起并复用持久登录态**（也可传 `--no-auto-launch` 禁用），自动填入文本、等待流式输出结束并转存为 Markdown——**等待和收发过程 0 大模型 Token 消耗**，比用 AI 浏览器子代理逐帧看图点击省得多。
* **路径 B（纯手动零风控兜底）**：共用同一份 `01-to-*.md` 交接文件，对 Flow、元宝/豆包或未启动独立 Chrome 时无缝退回手动复制粘贴。

---

## 核心特性

1. **按项目绑定固定对话框（`--url`）**：同一个项目始终在同一个 Gemini 对话网址或 NotebookLM 笔记本内连续追问，不丢失上下文。
2. **模型、思考强度与内置工具自动切换**：支持 `--model auto|helium|neon|carbon`、`--thinking low|medium|high` 与 `--tool deep-research|banana|canvas`；开启 `deep-research` 时自动执行两阶段等待（默认 **3 分钟**等待生成研究方案 → 自动点击「开始研究」→ **5 分钟**等待最终报告）。
3. **双向同步你手动补充的对话（`--history --last N`）**：你在网页端自己和 Gemini 多聊了几句后，本地 Agent 可以只读取最近 N 轮同步成 Markdown，不把远古历史全量拉进上下文。
3. **内置 NotebookLM CDP 支持**：支持 `notebook.google.com` 与 `notebooklm.google.com`，按笔记本 URL 直达对应资料库提问并输出 Markdown。
4. **滚动决策摘要 + 30 天自动归档**：每个项目维护精简的 `decisions.md`（新会话只需读这 1 份文件），超过 30 天的日期子目录自动移入 `_Archive/` 保存而不丢失。
5. **开箱即用的 Antigravity 规则与技能包**：内置 `integrations/antigravity/`（含 Gemini 规划、Deep Research、批量 OCR、NotebookLM、Google Flow 分镜、Colab 六大模板）。

---

## 目录结构

```text
ai-collab-cdp/
├── scripts/
│   ├── gemini_cdp.py             # Gemini 网页版 CDP 核心驱动（源自 liu3207/gemini-web-feishu-bridge，MIT）
│   ├── ask_gemini_cdp.py         # Gemini CLI：发送文件/续聊/同步最近 N 轮历史
│   ├── ask_notebooklm_cdp.py     # NotebookLM CLI：指定笔记本提问与写盘
│   ├── archive_old.ps1           # 30 天历史日期目录归档脚本
│   └── start_chrome.bat          # 启动带 9400 调试端口的独立 Chrome 分身
├── templates/
│   └── decisions-template.md     # 项目滚动决策摘要模板
├── integrations/
│   └── antigravity/              # Antigravity 全局 Rule 与 ai-collab Skill
├── setup.ps1                     # Windows 一键初始化脚本
├── NOTICE                        # 开源组件来源与修改明细
└── LICENSE                       # MIT License
```

---

## 快速开始（Windows）

### 1. 安装依赖（推荐使用 `uv`，也可使用 `pip`）

```powershell
# 方式一：运行一键初始化脚本（创建 .venv、初始化工作目录、可选安装 Antigravity 规则与技能）
powershell -ExecutionPolicy Bypass -File .\setup.ps1

# 方式二：手动安装依赖
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 2. 启动独立 Chrome 分身并登录（只需登录一次）

双击或运行：

```bat
scripts\start_chrome.bat
```

它使用独立的 `--user-data-dir="%LOCALAPPDATA%\ai-collab-chrome-profile"` 启动 Chrome（端口 `127.0.0.1:9400`），与你日常浏览的 Chrome 彻底隔离。在弹出窗口中手动登录你的 Google 账号（Gemini / NotebookLM），登录态会自动持久化保存。

### 3. 常用命令

```powershell
# 1) 检查 Gemini 与 NotebookLM 连接/登录状态
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py --status
.\.venv\Scripts\python.exe scripts\ask_notebooklm_cdp.py --status --url "https://notebook.google.com/notebook/<你的笔记本ID>"

# 2) 向 Gemini 发送提示词文件并把 Markdown 回复写入本地（默认在当前对话续聊；加 --new-chat 开新对话）
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py `
  --url "https://gemini.google.com/app/<对话ID>" `
  --in  "D:\AI-Collab\MyProj\2026-12-31\01-to-gemini.md" `
  --out "D:\AI-Collab\MyProj\2026-12-31\01-from-gemini.md"

# 3) 只读同步你自己在网页端新追问的最近 4 轮对话
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py `
  --history --last 4 `
  --url "https://gemini.google.com/app/<对话ID>" `
  --out "D:\AI-Collab\MyProj\2026-12-31\sync.md"

# 4) 向指定 NotebookLM 笔记本提问
.\.venv\Scripts\python.exe scripts\ask_notebooklm_cdp.py `
  --url "https://notebook.google.com/notebook/<你的笔记本ID>" `
  --in  "D:\AI-Collab\MyProj\2026-12-31\01-to-notebooklm.md" `
  --out "D:\AI-Collab\MyProj\2026-12-31\01-from-notebooklm.md"

# 5) 演练归档 30 天前的日期文件夹到 _Archive
powershell -ExecutionPolicy Bypass -File scripts\archive_old.ps1 -RootDir "D:\AI-Collab" -DryRun
```

---

## 致谢与开源来源说明（Acknowledgments）

本项目采用 **MIT License** 开源，完整来源与修改记录见 [NOTICE](NOTICE)：

* **复用并改编自 [`liu3207/gemini-web-feishu-bridge`](https://github.com/liu3207/gemini-web-feishu-bridge)（MIT License, `Copyright (c) 2026 Gemini Web Bridge Contributors`）**：
  * `scripts/gemini_cdp.py` 的核心 WebSocket CDP 通信、焦点维持、Gemini 网页 DOM 选择器、文件上传与流式回复收集逻辑（本项目在此基础上剥离了飞书/Lark 桥接代码，并新增 `--url` 指定对话跳转、重复标签去重以及 `--history` 最近 N 轮历史同步）；
  * `scripts/start_chrome.bat` 独立 Chrome 调试端口启动方案。
* **本项目原创开发部分**：
  * `scripts/ask_gemini_cdp.py`（面向本地 Coding Agent 的文件级收发与历史同步 CLI）；
  * `scripts/ask_notebooklm_cdp.py`（独立实现的 NotebookLM CDP 客户端）；
  * `scripts/archive_old.ps1`、`templates/decisions-template.md` 以及 `integrations/antigravity/` 下的双模式省额度 Rule / Skill 与六大提示词模板。

---

## 合规与风险提示

* 本工具通过 Chrome 调试协议连接你本机**已手动登录**的浏览器会话，不涉及绕过登录、破解 CAPTCHA 或提取 Cookie 脱机重放。
* 但任何网页自动化操作仍可能受网站前端改版影响（选择器失效时需更新对应 `JS_*` 规则）或受平台防自动化策略限制；请仅用于个人低频辅助协作，勿高频并发刷量，遇到登录或人机验证请直接在浏览器窗口中手动处理。
* 本软件按 MIT 协议按“原样”提供，使用者需自行遵守相关平台的服务条款与法律法规。
