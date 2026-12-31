---
name: ai-collab
description: >-
  Offload heavy planning, Deep Research, open web research, bulk OCR, NotebookLM synthesis,
  and Google Flow storyboard prompting via structured Markdown handoff packets and optional
  local Chrome CDP runners to save primary coding-agent tokens.
---

# AI-Collab Dual-Mode Collaboration Skill

This skill coordinates handoffs between a local coding agent (e.g., Antigravity) and authenticated web AI tools (**Gemini Web**, **NotebookLM**, **Google Flow**, and on-demand **Colab**):
**"Agent writes compact prompt → Web subscription does heavy reasoning → Distilled decision returns to disk."**

## Directory Convention

- Workspace root: `<AI_COLLAB_DIR>` (e.g. `D:\AI-Collab\` or `./workspace/`)
- Project folder: `<AI_COLLAB_DIR>\<ProjectName>\`
- Core files:
  - `<AI_COLLAB_DIR>\<ProjectName>\decisions.md` — Rolling decision summary + bound `Gemini Chat URL` and `NotebookLM URL` (always read this first on resume!)
  - `<AI_COLLAB_DIR>\<ProjectName>\<YYYY-MM-DD>\01-to-*.md` — Self-contained prompt written for the web AI
  - `<AI_COLLAB_DIR>\<ProjectName>\<YYYY-MM-DD>\01-from-*.md` — Web AI response (auto-saved via CDP or pasted manually)

## Workflow

### Phase 1: Prepare Handoff (`Agent -> Web AI`)

1. **Check project state**: Read `decisions.md` if it exists to recover prior decisions and bound `Gemini Chat URL` / `NotebookLM URL`.
2. **Pick a template**: Load the matching template from [templates.md](./references/templates.md) and compress context to essentials (never include `.env`, API keys, or secrets).
3. **Require a top summary**: Append an output-format instruction asking the web AI to place a `## 核心结论 / Executive Summary (<= 400 words)` block at the very top.
4. **Dual-Mode Execution (Auto-Launch Dedicated Chrome CDP First / Zero-Risk Fallback)**:
   - **Mode A (Automated Local CDP)**:
     - **Gemini Web**: Run `<PYTHON_EXE> <SCRIPTS_DIR>\ask_gemini_cdp.py --status [--url <chat_url>]` (if isolated Chrome on port `9400` is not running yet, the script automatically launches it in the background using the persistent `ai-collab-chrome-profile` unless `--no-auto-launch` is passed). If `ready: true`, run `ask_gemini_cdp.py --in <01-to-gemini.md> --out <01-from-gemini.md> [--url <chat_url> | --new-chat] [--model auto|helium|neon|carbon] [--thinking low|medium|high] [--tool deep-research|banana|canvas|search]`, and save the returned `chat_url` into `decisions.md`.
       - **Deep Research Two-Stage Wait**: `--tool deep-research` defaults to `--plan-timeout 180` (waits up to 3 min for the Research Plan card, auto-clicks **Start research / 开始研究**) + `--report-timeout 300` (waits up to 5 min for the final report). Wait passively for the command to finish (`NotificationTimeoutSeconds: 540`) without polling; Python's local CDP listener consumes **0 LLM tokens**.
     - **NotebookLM**: Run `<PYTHON_EXE> <SCRIPTS_DIR>\ask_notebooklm_cdp.py --status [--url <notebook_url>]` (also auto-launches Chrome `:9400` and opens a NotebookLM tab when missing). If `ready: true`, run `ask_notebooklm_cdp.py --in <01-to-notebooklm.md> --out <01-from-notebooklm.md> [--url <notebook_url>]`.
     - If `ready: false` because the freshly launched Chrome needs a manual Google sign-in (`logged_in: false`) or CAPTCHA check, ask the user to complete sign-in in the opened Chrome window or fall back cleanly to Mode B.
   - **Mode B (Manual Zero-Risk Fallback)**: Share clickable file links with the user for manual copy-paste into Gemini Web, NotebookLM, or Google Flow.

### Phase 2: Ingest & Sync (`Web AI -> Agent`)

0. **Sync manual web follow-ups (optional)**: If the user chatted extra rounds directly in Chrome, run:
   `<PYTHON_EXE> <SCRIPTS_DIR>\ask_gemini_cdp.py --history --last 4 --url <chat_url> --out <sync.md>`
1. **Read selectively**: For long replies (`>200` lines), read only the top summary lines (`StartLine=1, EndLine=80`) or outline first.
2. **Update `decisions.md`**: Distill the agreed decision and next steps into `<AI_COLLAB_DIR>\<ProjectName>\decisions.md`.
