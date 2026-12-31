---
trigger: always_on
description: Offload heavy planning, Deep Research, open web research, bulk OCR, and NotebookLM synthesis to web subscriptions via AI-Collab to save primary agent quota.
---

# AI-Collab Zero-Risk Compute Offloading Rule

When a task crosses one of the high-compute thresholds below, **propose the handoff briefly and confirm with the user (or execute directly if requested)**, then follow the `ai-collab` skill (`<AI_COLLAB_DIR>/<ProjectName>/<YYYY-MM-DD>/`):

1. **0→1 Architecture Planning / Multi-Option Tradeoffs / Debugging Deadlocks** → **Gemini Web**
2. **Deep Research / Open-Ended Web Research** → **Gemini Deep Research**
3. **Long Documents / Multi-PDF Synthesis** → **NotebookLM**
4. **Bulk OCR (Screenshots, Scans, Table Extraction)** → **Gemini Web / NotebookLM** (avoid flooding the primary agent session with bulk images)
5. **Video / Image Storyboard Prompt Engineering** → **Google Flow** prompt packet

**Token-Saving Discipline**:
- Keep normal file lookups, coding, small refactors, and test runs inside the primary agent—do NOT offload trivial work.
- **Dual-mode compatible (auto-launch enabled)**: Always write `01-to-*.md` first; invoke `ask_gemini_cdp.py` / `ask_notebooklm_cdp.py` (which automatically launch isolated Chrome `127.0.0.1:9400` with the saved profile if it is not running yet); fall back seamlessly to manual copy-paste if sign-in is pending or for non-CDP web tools like Google Flow.
- **Optional MCP tip**: When prompting Gemini Web, you may note that if a local MCP server is attached in the browser, it can read project workspace files directly on demand.
- On return, read `decisions.md` or only the top summary lines of `from-*.md` rather than ingesting raw long transcripts.
