[中文](README.md) | [English](README_en.md)

# AI-Collab CDP: Zero-Feishu Local Agent ↔ Gemini Web & NotebookLM Token-Saving Bridge

A lightweight, **non-Feishu, non-cookie-replay** local workflow toolkit that lets local coding agents (such as **Antigravity**, Claude Code, or Cursor) offload **0→1 architecture planning, Gemini Deep Research, open web research, and NotebookLM document synthesis** to your authenticated **Gemini Web** and **NotebookLM** sessions—saving your primary coding-agent token budget by keeping long exploratory reasoning in your web subscription and bringing back only distilled Markdown conclusions.

Includes **dual-mode compatibility** out of the box:
* **Mode A (Automated Local CDP)**: A deterministic local Python script connects to an isolated Chrome debugging port (`127.0.0.1:9400`)—**automatically launching the isolated Chrome profile in the background if port `9400` is not running yet** (pass `--no-auto-launch` to disable)—inserts the prompt from `01-to-gemini.md`, waits for generation to settle, and writes clean Markdown to `01-from-gemini.md` while spending **zero LLM tokens** to drive the browser.
* **Mode B (Zero-Risk Manual Fallback)**: Shares the exact same `01-to-*.md` handoff files so you can seamlessly copy-paste manually for Google Flow, other web AIs, or whenever the debug Chrome window is closed.

---

## Key Features

1. **Per-Project Persistent Chat URLs (`--url`)**: Keep an entire project bound to one dedicated Gemini conversation URL or NotebookLM notebook URL across sessions and restarts.
2. **Model, Thinking Level & Tool Switching**: Supports `--model auto|helium|neon|carbon`, `--thinking low|medium|high`, and `--tool deep-research|banana|canvas`; `--tool deep-research` runs a two-stage wait (`--plan-timeout 180` = 3 min for the Research Plan → auto-clicks **Start research** → `--report-timeout 300` = 5 min for the final report).
3. **Sync Manual Web Follow-ups (`--history --last N`)**: If you chat a few extra rounds directly in Chrome, your local agent can pull only the last `N` turns into Markdown without flooding its context window with ancient history.
3. **Dedicated NotebookLM CDP Runner**: Works with both `notebook.google.com` and `notebooklm.google.com`, targeting any notebook URL directly.
4. **Rolling `decisions.md` + 30-Day Archival**: Each project maintains a compact `decisions.md` summary for instant cold-start resumes, while date subfolders older than 30 days are moved cleanly to `_Archive/`.
5. **Ready-to-Use Antigravity Rule & Skill**: Includes `integrations/antigravity/` with prompt templates for Gemini Planning, Deep Research, Bulk OCR, NotebookLM, Google Flow Storyboarding, and Colab snippets.

---

## Repository Layout

```text
ai-collab-cdp/
├── scripts/
│   ├── gemini_cdp.py             # Core Gemini Web CDP driver (adapted from liu3207/gemini-web-feishu-bridge, MIT)
│   ├── ask_gemini_cdp.py         # Gemini CLI: send markdown, attach files, sync recent history
│   ├── ask_notebooklm_cdp.py     # NotebookLM CLI: query specific notebooks via CDP
│   ├── archive_old.ps1           # Moves date folders >30 days into _Archive/
│   └── start_chrome.bat          # Launches an isolated Chrome profile on port 9400
├── templates/
│   └── decisions-template.md     # Compact rolling project decision template
├── integrations/
│   └── antigravity/              # Portable Antigravity Rule & ai-collab Skill
├── setup.ps1                     # Optional Windows setup helper
├── NOTICE                        # Detailed provenance & attribution notice
└── LICENSE                       # MIT License
```

---

## Quick Start (Windows)

### 1. Install Dependencies

```powershell
# Option 1: Run the setup helper (creates .venv and optionally installs Antigravity Rule & Skill)
powershell -ExecutionPolicy Bypass -File .\setup.ps1

# Option 2: Manual install
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 2. Launch Isolated Chrome & Sign In Once

Run:

```bat
scripts\start_chrome.bat
```

This starts Chrome with a dedicated `--user-data-dir="%LOCALAPPDATA%\ai-collab-chrome-profile"` and debug port `127.0.0.1:9400`, isolated from your daily browser profile. Sign in manually to Gemini and NotebookLM once; Chrome persists your session locally.

### 3. Usage Examples

```powershell
# 1) Check Gemini & NotebookLM CDP readiness
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py --status
.\.venv\Scripts\python.exe scripts\ask_notebooklm_cdp.py --status --url "https://notebook.google.com/notebook/<NOTEBOOK_ID>"

# 2) Send a prompt file to a persistent Gemini thread (pass --new-chat to start a new thread)
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py `
  --url "https://gemini.google.com/app/<CHAT_ID>" `
  --in  "D:\AI-Collab\MyProj\2026-12-31\01-to-gemini.md" `
  --out "D:\AI-Collab\MyProj\2026-12-31\01-from-gemini.md"

# 3) Sync the last 4 turns after chatting manually in Chrome
.\.venv\Scripts\python.exe scripts\ask_gemini_cdp.py `
  --history --last 4 `
  --url "https://gemini.google.com/app/<CHAT_ID>" `
  --out "D:\AI-Collab\MyProj\2026-12-31\sync.md"

# 4) Query a specific NotebookLM notebook
.\.venv\Scripts\python.exe scripts\ask_notebooklm_cdp.py `
  --url "https://notebook.google.com/notebook/<NOTEBOOK_ID>" `
  --in  "D:\AI-Collab\MyProj\2026-12-31\01-to-notebooklm.md" `
  --out "D:\AI-Collab\MyProj\2026-12-31\01-from-notebooklm.md"

# 5) Dry-run 30-day archival
powershell -ExecutionPolicy Bypass -File scripts\archive_old.ps1 -RootDir "D:\AI-Collab" -DryRun
```

---

## Acknowledgments & Provenance

This project is released under the **MIT License**. Full attribution details are documented in [NOTICE](NOTICE):

* **Reused & adapted from [`liu3207/gemini-web-feishu-bridge`](https://github.com/liu3207/gemini-web-feishu-bridge) (MIT License, `Copyright (c) 2026 Gemini Web Bridge Contributors`)**:
  * Core WebSocket CDP driver, focus emulation, Gemini DOM selectors, file upload, and streaming collection logic in `scripts/gemini_cdp.py` (Feishu/Lark dependencies removed; added `--url` navigation, duplicate-tab selection by turn count, and `read_history()`).
  * Isolated Chrome debug-port launcher pattern in `scripts/start_chrome.bat`.
* **Original additions in this repository**:
  * `scripts/ask_gemini_cdp.py` (file-based CLI & `--history` sync)
  * `scripts/ask_notebooklm_cdp.py` (dedicated NotebookLM CDP runner)
  * `scripts/archive_old.ps1`, `templates/decisions-template.md`, `setup.ps1`, and the `integrations/antigravity/` dual-mode Rule, Skill, and prompt templates.

---

## Disclaimer

* This toolkit automates a locally authenticated Chrome window via CDP and does not bypass login screens, CAPTCHAs, or extract cookies for headless replay.
* Web UI updates may occasionally break DOM selectors, and automated browser actions remain subject to each platform's Terms of Service. Use conservatively for personal workflows and handle any sign-in or verification prompt manually in the browser window.
