#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Collab 本地轻量 NotebookLM (notebook.google.com / notebooklm.google.com) CDP 收发器

用法：
  检查独立 Chrome (127.0.0.1:9400) 中的 NotebookLM 状态：
    python ask_notebooklm_cdp.py --status [--url https://notebook.google.com/notebook/<id>]

  向指定笔记本提问并把回复写回 Markdown：
    python ask_notebooklm_cdp.py --url https://notebook.google.com/notebook/<id> --in 01-to-notebooklm.md --out 01-from-notebooklm.md
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

import websocket
from markdownify import markdownify as _html_to_md
from gemini_cdp import chrome_cdp_alive, ensure_chrome_cdp, open_cdp_tab

CDP_HOST = "127.0.0.1"
CDP_PORT = int(os.environ.get("GEMINI_CDP_PORT", "9400"))


class NotebookError(RuntimeError):
    pass


class _SimpleCDP:
    def __init__(self, ws_url: str, timeout: int = 60):
        self.ws = websocket.create_connection(ws_url, timeout=timeout, origin="http://127.0.0.1")
        self.timeout = timeout
        self._id = 0

    def call(self, method: str, params: dict | None = None, timeout: int | None = None) -> dict:
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        self.ws.settimeout(timeout or self.timeout)
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise NotebookError(f"CDP {method} 失败: {msg['error']}")
                return msg.get("result", {})

    def js(self, expr: str, timeout: int | None = None):
        r = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        if "exceptionDetails" in r:
            desc = r["exceptionDetails"].get("exception", {}).get("description", "js error")
            raise NotebookError(f"页面 JS 异常: {desc}")
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


JS_STATE = r"""
(() => {
  const url = location.href;
  const title = document.title;
  const isLogin = /accounts\.google\.com/i.test(url);
  const ta = document.querySelector('textarea.query-box-input');
  const taReady = !!(ta && ta.getBoundingClientRect().width > 0 && !ta.disabled);
  const inNotebook = /\/notebook\/[a-z0-9-]+/i.test(url);
  return {url, title, isLogin, taReady, inNotebook};
})()
"""

JS_SNAPSHOT = r"""
(() => {
  const panel = document.querySelector('chat-panel .chat-panel-content');
  if (!panel) return {ok: false, count: 0, lastText: '', lastHtml: '', generating: false};
  const items = [...panel.children].filter(el => {
    const tag = el.tagName;
    const cls = String(el.className || '');
    return tag !== 'CHAT-PANEL-HEADER' && !cls.includes('chat-panel-empty-state');
  });
  const count = items.length;
  let lastText = '';
  let lastHtml = '';
  if (count > 0) {
    const last = items[count - 1];
    // 尝试定位助手回复体（排除用户提问气泡）
    const resp = last.querySelector('.to-user-container, .to-user-message-card-content, .message-text-content, [class*="model-response"]')
              || last;
    const clone = resp.cloneNode(true);
    clone.querySelectorAll('button, mat-icon, .citation-marker, [class*="action-bar"], [class*="feedback"]').forEach(n => n.remove());
    lastText = (clone.innerText || '').trim();
    lastHtml = clone.innerHTML || '';
  }
  const stopBtn = [...document.querySelectorAll('chat-panel button, omnibar button')].find(b => {
    const lbl = (b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '');
    return /停止|Stop|cancel/i.test(lbl) && !b.disabled;
  });
  const thinking = !!document.querySelector('chat-panel mat-spinner, chat-panel [role="progressbar"], chat-panel .thinking, chat-panel .loading');
  return {ok: true, count, lastText, lastHtml, generating: !!stopBtn || thinking};
})()
"""

JS_FOCUS_CLEAR = r"""
(() => {
  const ta = document.querySelector('textarea.query-box-input');
  if (!ta) return 'no-input';
  ta.focus();
  ta.value = '';
  ta.dispatchEvent(new Event('input', {bubbles: true}));
  return 'ok';
})()
"""

JS_SUBMIT = r"""
(() => {
  const box = document.querySelector('omnibar query-box');
  if (!box) return 'no-query-box';
  const btn = box.querySelector('.bottom-right-container button[type="submit"], button[aria-label="提交"], button[aria-label="Submit"]');
  if (!btn) return 'no-submit-btn';
  if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return 'disabled';
  btn.click();
  return 'clicked';
})()
"""


class NotebookLMClient:
    def __init__(self, port: int = CDP_PORT, target_url: str | None = None):
        self.port = port
        self.base = f"http://{CDP_HOST}:{port}"
        self.target_url = (target_url or "").strip() or None
        self._page = self._pick_page()
        if not self._page and chrome_cdp_alive(self.port):
            self._page = open_cdp_tab(
                self.target_url or "https://notebook.google.com",
                port=self.port,
                wait_sec=3.0,
            )
            if not self._page:
                self._page = self._pick_page()
        if not self._page:
            raise NotebookError(
                "未找到 NotebookLM 页面。请先运行 启动Gemini专用Chrome.bat 并打开 https://notebook.google.com"
            )
        self._cdp = _SimpleCDP(self._page["webSocketDebuggerUrl"])
        try:
            self._cdp.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=8)
        except Exception:
            pass
        if self.target_url:
            self.ensure_url(self.target_url)

    def _list_pages(self) -> list[dict]:
        with urllib.request.urlopen(self.base + "/json", timeout=4) as r:
            targets = json.load(r)
        return [
            t for t in targets
            if t.get("type") == "page"
            and ("notebook.google.com" in t.get("url", "") or "notebooklm.google.com" in t.get("url", ""))
        ]

    def _pick_page(self) -> dict | None:
        pages = self._list_pages()
        if not pages:
            return None
        if self.target_url:
            m = re.search(r"/notebook/([a-z0-9-]+)", self.target_url, re.I)
            needle = m.group(1) if m else self.target_url.split("?")[0].rstrip("/")
            for p in pages:
                if needle in (p.get("url") or ""):
                    return p
        return pages[0]

    def state(self) -> dict:
        return self._cdp.js(JS_STATE) or {}

    def ensure_url(self, url: str, wait_sec: float = 15.0):
        m = re.search(r"/notebook/([a-z0-9-]+)", url, re.I)
        needle = m.group(1) if m else url.split("?")[0].rstrip("/")
        st = self.state()
        if needle in (st.get("url") or "") and st.get("taReady"):
            return
        self._cdp.call("Page.navigate", {"url": url})
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            time.sleep(0.6)
            st = self.state()
            if st.get("isLogin"):
                raise NotebookError("NotebookLM 需要重新登录，请在独立 Chrome 窗口完成登录。")
            if st.get("taReady"):
                return
        raise NotebookError(f"打开笔记本超时，未检测到对话输入框: {url}")

    def ask(self, text: str, timeout: int = 240) -> dict:
        text = text.strip()
        if not text:
            raise NotebookError("输入提示词为空")
        st = self.state()
        if st.get("isLogin"):
            raise NotebookError("当前处于登录页，请先在独立 Chrome 登录 Google 账号。")
        if not st.get("inNotebook") or not st.get("taReady"):
            raise NotebookError("当前页面不在具体的 NotebookLM 笔记本对话界面，请先打开目标笔记本或传 --url。")

        base = self._cdp.js(JS_SNAPSHOT) or {}
        base_count = int(base.get("count", 0))
        base_text = base.get("lastText") or ""

        if self._cdp.js(JS_FOCUS_CLEAR) != "ok":
            raise NotebookError("找不到 NotebookLM 输入框 (textarea.query-box-input)")
        time.sleep(0.2)
        self._cdp.call("Input.insertText", {"text": text})
        time.sleep(0.4)

        sub = self._cdp.js(JS_SUBMIT)
        if sub != "clicked":
            # 触发一次 input 事件后重试提交
            self._cdp.js(
                "(() => { const ta = document.querySelector('textarea.query-box-input'); "
                "if (ta) ta.dispatchEvent(new Event('input', {bubbles: true})); })()"
            )
            time.sleep(0.3)
            sub = self._cdp.js(JS_SUBMIT)
        if sub != "clicked":
            raise NotebookError(f"点击 NotebookLM 提交按钮失败: {sub}")

        deadline = time.time() + timeout
        seen_new = False
        last_text = ""
        stable_rounds = 0
        while time.time() < deadline:
            time.sleep(0.8)
            snap = self._cdp.js(JS_SNAPSHOT) or {}
            cnt = int(snap.get("count", 0))
            cur_text = snap.get("lastText") or ""
            gen = bool(snap.get("generating"))

            if not seen_new:
                if cnt > base_count or (cur_text and cur_text != base_text) or gen:
                    seen_new = True
                else:
                    continue

            # 过滤纯粹的用户提问回显或空占位
            if cur_text == text:
                stable_rounds = 0
                continue

            if cur_text != last_text:
                last_text = cur_text
                stable_rounds = 0
            else:
                if cur_text and not gen:
                    stable_rounds += 1
                    if stable_rounds >= 4:
                        html = snap.get("lastHtml") or ""
                        md = _html_to_md(html, heading_style="ATX", bullets="-") if html else cur_text
                        md = re.sub(r"\n{3,}", "\n\n", md).strip()
                        return {"text": md or cur_text, "state": self.state()}

        if last_text and last_text != text:
            return {"text": last_text, "state": self.state()}
        raise NotebookError(f"等待 NotebookLM 回复超时（>{timeout}s）")

    def close(self):
        self._cdp.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Collab NotebookLM CDP 收发器")
    parser.add_argument("--status", action="store_true", help="检查 NotebookLM 页面与输入框状态")
    parser.add_argument("--url", help="指定 NotebookLM 笔记本 URL")
    parser.add_argument("--in", dest="input", help="输入提示词 Markdown 文件路径")
    parser.add_argument("--out", dest="output", help="输出回复 Markdown 文件路径")
    parser.add_argument("--timeout", type=int, default=240, help="等待回复超时秒数（默认 240）")
    parser.add_argument("--no-auto-launch", action="store_true", help="端口未启动时不自动拉起独立 Chrome（仅被动检测）")
    args = parser.parse_args()

    launched = False
    if not args.no_auto_launch:
        launched, alive, err = ensure_chrome_cdp(
            port=CDP_PORT,
            initial_url=(args.url or "").strip() or "https://notebook.google.com",
        )
        if not alive and err:
            if args.status:
                print(json.dumps({"ready": False, "port_alive": False, "auto_launched": launched, "reason": err}, ensure_ascii=False))
                return 2
            print(f"[ERROR] {err}", file=sys.stderr)
            return 2

    if args.status:
        try:
            cli = NotebookLMClient(target_url=args.url)
        except Exception as exc:
            print(json.dumps({"ready": False, "auto_launched": launched, "reason": str(exc)}, ensure_ascii=False))
            return 2
        try:
            st = cli.state()
            ready = bool(st.get("taReady") and not st.get("isLogin") and st.get("inNotebook"))
            print(json.dumps({"ready": ready, "auto_launched": launched, **st}, ensure_ascii=False))
            return 0 if ready else 3
        finally:
            cli.close()

    if not args.input or not args.output:
        parser.print_help()
        return 1

    in_path = Path(args.input).resolve()
    out_path = Path(args.output).resolve()
    if not in_path.is_file():
        print(f"[ERROR] 输入文件不存在: {in_path}", file=sys.stderr)
        return 1

    prompt_text = in_path.read_text(encoding="utf-8").strip()
    t0 = time.time()
    cli = NotebookLMClient(target_url=args.url)
    try:
        res = cli.ask(prompt_text, timeout=args.timeout)
    except NotebookError as exc:
        print(f"[ERROR] NotebookLM CDP 执行失败: {exc}", file=sys.stderr)
        return 4
    finally:
        cli.close()

    st = res.get("state") or {}
    reply_md = (res.get("text") or "").strip()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        f"<!-- Generated via local NotebookLM CDP | elapsed={time.time() - t0:.1f}s "
        f"| notebook_url={st.get('url', '')} | title={st.get('title', '')} -->\n\n"
    )
    out_path.write_text(header + reply_md + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "out": str(out_path),
        "notebook_url": st.get("url", ""),
        "title": st.get("title", ""),
        "chars": len(reply_md),
        "elapsed_sec": round(time.time() - t0, 1),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
