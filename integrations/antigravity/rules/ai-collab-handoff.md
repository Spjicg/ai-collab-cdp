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
- **Dual-mode compatible**: Always write `01-to-*.md` first; if isolated Chrome CDP (`127.0.0.1:9400`) is active and logged in, invoke `ask_gemini_cdp.py` / `ask_notebooklm_cdp.py`; otherwise fall back seamlessly to manual copy-paste.
- On return, read `decisions.md` or only the top summary lines of `from-*.md` rather than ingesting raw long transcripts.
