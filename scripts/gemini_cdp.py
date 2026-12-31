#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gemini 网页版 CDP 客户端（独立 Chrome + 远程调试端口）

来源与开源声明 (MIT License):
    核心 CDP 驱动、DOM 选择器与流式收集逻辑源自并改编自:
    https://github.com/liu3207/gemini-web-feishu-bridge (bridge/gemini_cdp.py)
    Copyright (c) 2026 Gemini Web Bridge Contributors (MIT License)

本仓库改动:
    - 剥离飞书/Lark 依赖 (移除 config_loader 等飞书桥接耦合)
    - 新增 target_url / ensure_url() 支持按项目绑定持久化对话链接
    - 新增 _pick_page() 同 URL 重复标签页去重（按对话轮数择优）
    - 新增 read_history() 支持只读同步最近 N 轮网页端补充对话

通过 Chrome DevTools Protocol 驱动已登录 https://gemini.google.com/app 的页面，
把网页对话包装成同步的 ask() / new_chat() / read_history() 接口。

默认连接本机 127.0.0.1:9400（可用环境变量 GEMINI_CDP_PORT 覆盖）。
"""

import base64
import json
import os
import logging
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# Adapted from liu3207/gemini-web-feishu-bridge (MIT License) - Feishu-free local CDP core
import websocket
from markdownify import markdownify as _html_to_md

log = logging.getLogger("gemini_cdp")

CDP_PORT = int(os.environ.get("GEMINI_CDP_PORT", "9400"))
CDP_HOST = "127.0.0.1"
GEMINI_HOST_MARK = "gemini.google.com"

# CDP WebSocket 心跳间隔（秒）。websocket-client 1.9 的 create_connection()
# 不接受 ping_interval（那是 WebSocketApp.run_forever 专属），故采用"搭便车"：
# 每次 call() 前若距上次 ping 超 PING_INTERVAL，就先发一个 ping 帧保活。
# ping 帧可穿透中间设备的空闲超时；socket 若已静默断开，ping() 会抛异常，
# 触发上层 ask_gemini 的探活/重建连接自愈。
PING_INTERVAL = 20


class GeminiError(RuntimeError):
    pass


class GeminiPendingConfirm(GeminiError):
    """澄清卡片挂起、等人选择超时。不是故障：不重试、不重发问题。"""


class GeminiStopped(GeminiError):
    """用户发「停止」主动中断。不重试、不当作故障。"""


def _find_chrome_exe():
    env_exe = (os.environ.get("CHROME_EXE") or "").strip().strip('"')
    if env_exe and Path(env_exe).is_file():
        return env_exe
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
        ]
        for cand in candidates:
            if cand and Path(cand).is_file():
                return cand
    for name in ("google-chrome", "chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def chrome_cdp_alive(port=CDP_PORT):
    try:
        urllib.request.urlopen(f"http://{CDP_HOST}:{port}/json/version", timeout=1.5).read()
        return True
    except Exception:
        return False


def open_cdp_tab(url, port=CDP_PORT, wait_sec=2.5):
    """若 Chrome 已在调试端口运行但缺少目标标签页，通过 /json/new 自动新建标签页。"""
    base = f"http://{CDP_HOST}:{port}"
    encoded = urllib.parse.quote(url, safe=":/?&=#%")
    endpoint = f"{base}/json/new?{encoded}"
    page = None
    for method in ("PUT", "GET"):
        try:
            req = urllib.request.Request(endpoint, method=method)
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.load(r)
            if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
                page = data
                break
        except Exception:
            page = None
    if page and wait_sec > 0:
        time.sleep(wait_sec)
    return page


def ensure_chrome_cdp(port=CDP_PORT, initial_url="https://gemini.google.com/app", wait_sec=18.0):
    """确保 127.0.0.1:<port> 独立 Chrome 调试实例已启动；未启动时自动拉起。
    返回 (auto_launched: bool, alive: bool, error: str | None)。"""
    if chrome_cdp_alive(port):
        return False, True, None

    chrome_exe = _find_chrome_exe()
    if not chrome_exe:
        return False, False, "未找到 Chrome 可执行文件，请安装 Chrome 或设置环境变量 CHROME_EXE。"

    profile_dir = (
        (os.environ.get("AI_COLLAB_CHROME_PROFILE") or "").strip()
        or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ai-collab-chrome-profile")
    )
    os.makedirs(profile_dir, exist_ok=True)

    cmd = [
        chrome_exe,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        initial_url or "https://gemini.google.com/app",
    ]
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **kwargs)
    except Exception as exc:
        return False, False, f"拉起独立 Chrome 失败: {exc}"

    deadline = time.time() + wait_sec
    while time.time() < deadline:
        if chrome_cdp_alive(port):
            # 等待首个目标页面创建与初步渲染
            t_end = time.time() + 4.0
            while time.time() < t_end:
                try:
                    with urllib.request.urlopen(f"http://{CDP_HOST}:{port}/json", timeout=2) as r:
                        pages = [
                            t for t in json.load(r)
                            if t.get("type") == "page" and (t.get("url") or "").startswith("http")
                        ]
                    if pages:
                        time.sleep(2.0)
                        return True, True, None
                except Exception:
                    pass
                time.sleep(0.4)
            return True, True, None
        time.sleep(0.4)

    return True, False, f"已尝试拉起 Chrome，但调试端口 {port} 在 {wait_sec:.0f}s 内未就绪。"


# 停止令牌：桥接层调用 request_stop() 递增 epoch；正在跑的轮次每轮巡检发现变化即中断，
# 排队中的消息在等锁时发现变化即放弃（2026-12-11 用户要求：一发「停止」全停，排队的也不再执行）。
STOP = {"epoch": 0}


def request_stop():
    STOP["epoch"] += 1
    return STOP["epoch"]


# 澄清卡片人工等待延长时长（秒）：基础上限 timeout 到点后发「待人工确认」，再挂这么久
PENDING_CONFIRM_EXTEND = 1800


# ---------- 页面内 JS ----------

JS_CLEAR = r"""
(() => {
  const ed = document.querySelector('div[role="textbox"][aria-label]');
  if (!ed) return 'no-editor';
  ed.focus();
  document.execCommand('selectAll', false, null);
  document.execCommand('delete', false, null);
  return ((ed.innerText || '').trim().length === 0) ? 'cleared' : 'dirty';
})()
"""

JS_SEND = r"""
(() => {
  // 2026-12-16 改版：发送按钮 = button[data-test-id="send-button"]（aria-label「发送消息」）
  const b = document.querySelector('[data-test-id="send-button"]')
         || document.querySelector('button[aria-label="发送"]')
         || document.querySelector('button[aria-label="Send"]')
         || document.querySelector('button[aria-label*="发送"]');
  if (!b) return 'no-send-btn';
  if (b.disabled || b.getAttribute('aria-disabled') === 'true') return 'send-disabled';
  b.click();
  return 'clicked';
})()
"""

JS_REPLY = r"""
(() => {
  // 2026-12-16 Gemini 网页改版：回复区改用
  //   section[data-test-id="model-response"][data-turn-status="pending|streaming|settled"]
  //   正文在 [data-model-response-turn-id]（turn id 形如 r_xxxx），section 里还混着
  //   思考摘要 [data-testid="spark-thinking-steps"] 和操作栏 [data-testid="chat-response-action-bar"]，
  //   所以正文只取 [data-model-response-turn-id]。
  // 旧 UI 兜底：div[id^="model-response-message-content"] / <model-response>（游客态）
  let nodes = Array.from(document.querySelectorAll('section[data-test-id="model-response"]'));
  let isNew = true;
  if (!nodes.length) {
    isNew = false;
    nodes = Array.from(document.querySelectorAll('div[id^="model-response-message-content"]'));
  }
  if (!nodes.length) {
    const rs = document.querySelectorAll('model-response');
    nodes = Array.from(rs).map(el => el.querySelector('.markdown') || el);
  }
  if (!nodes.length) return {n: 0, text: '', generating: false, imgs: 0, last_id: '', stop_label: ''};
  const last = nodes[nodes.length - 1];
  const content = isNew ? (last.querySelector('[data-model-response-turn-id]') || last) : last;
  const status = isNew ? (last.getAttribute('data-turn-status') || '') : '';
  const stop = document.querySelector('button[aria-label*="停止"], button[aria-label*="Stop"]')
            || [...document.querySelectorAll('button')].find(b => /^(停止回答|停止|Stop)$/i.test((b.textContent || '').trim()))
            || document.querySelector('mat-icon[data-mat-icon-name="stop"]')
            || document.querySelector('[data-test-id="stop-button"], [data-testid="stop-button"]');
  // 新版有权威状态：pending/streaming 都算生成中；settled 才是收口
  const generating = !!stop || (status !== '' && status !== 'settled');
  const turnId = (content.getAttribute && (content.getAttribute('data-model-response-turn-id') || '')) || content.id || '';
  return {n: nodes.length, text: (content.innerText || '').trim(), generating: generating,
          imgs: Array.from(last.querySelectorAll('img')).filter(im => (im.naturalWidth || 0) >= 200).length,
          last_id: turnId || (isNew ? (last.getAttribute('aria-label') || '') : ''),
          // 2026-12-08 诊断用（只读）：命中的停止元素标签/aria-label，供收口迟滞排查
          stop_label: stop ? ((stop.getAttribute('aria-label') || '') + '|' + stop.tagName + '|' +
                     ((stop.getAttribute('data-mat-icon-name')) || '') + '|status=' + status) : ('status=' + status)};
})()
"""

# 自动点击最后一条回复中的权限确认「允许」按钮（需与「不允许/跳过」成对出现）
JS_AUTO_ALLOW = r"""
(() => {
  // 2026-12-16 改版：权限确认卡片 = section[data-test-id="confirmation-action-card"]（嵌在回复 section 内），
  //   按钮 data-test-id="confirmation-primary-button-N"（允许）/ "confirmation-secondary-button-N"（不允许/跳过）。
  //   文案藏在子 span 里，卡片收起/隐藏时 innerText 为空 → 一律用 textContent。
  const lbl = b => ((b.textContent || b.innerText || '') || '').replace(/\s+/g, ' ').trim();
  const allowRes = [/^(始终允许|Always allow)$/i, /^(允许|Allow)$/i, /^(允许一次|Allow once)$/i];
  const denyRe = /^(不允许|拒绝|跳过|跳过本轮|Skip|Skip for now|Deny|Cancel|Don't allow)$/i;

  const tryClick = (scope) => {
    const btns = [...scope.querySelectorAll('button')];
    const hasDeny = btns.some(b => denyRe.test(lbl(b)));
    for (const re of allowRes) {
      const allow = btns.find(b => re.test(lbl(b))
        && !b.disabled
        && b.getAttribute('aria-disabled') !== 'true'
        && !b.getAttribute('data-auto-allowed'));
      if (!allow) continue;
      if (!hasDeny) {
        // 新版无「不允许/跳过」文案时，用主按钮 data-test-id 兜底确认是权限卡
        const tid = allow.getAttribute('data-test-id') || allow.getAttribute('data-testid') || '';
        if (!/^confirmation-primary-button/.test(tid)) continue;
      }
      allow.setAttribute('data-auto-allowed', '1');
      allow.click();
      return true;
    }
    return false;
  };

  // 优先只查最后一条回复内的卡片，没有才全页找（旧卡片按钮是 disabled，不会误点）
  const resp = document.querySelectorAll('section[data-test-id="model-response"]');
  let cards = resp.length
    ? [...resp[resp.length - 1].querySelectorAll('section[data-test-id="confirmation-action-card"]')]
    : [];
  if (!cards.length) cards = [...document.querySelectorAll('section[data-test-id="confirmation-action-card"]')];
  for (let i = cards.length - 1; i >= 0; i--) {
    if (tryClick(cards[i])) return true;
  }
  // 旧 UI 兜底：最后一条回复容器内的按钮
  const nodes = document.querySelectorAll('div[id^="model-response-message-content"]');
  if (!nodes.length) return false;
  const last = nodes[nodes.length - 1];
  const scope = last.closest('model-response') || last.parentElement || last;
  return tryClick(scope);
})()
"""

# ---------- 交互式「澄清问题卡片」（需人工选择，禁止自动点） ----------
# 2026-12-11 实测 DOM：<remy-elicitation-card> → .qa-card[aria-label="澄清问题卡片"]
#   标题 #elicitation-card-question
#   选项 div[role="listbox"].card-options > div[role="option"].option-row(.single-select/.multi-select)
#        内含 .option-prefix（序号）+ .option-text（文案）
#   关闭按钮 button[aria-label="关闭"]；多选场景另有「提交」按钮
# 卡片出现时普通输入框 div[role="textbox"][aria-label] 会被整块替换掉（textbox=0），
# 所以不能用「输入框消失」推断任务结束，必须先识别这张卡。
JS_ELICIT = r"""
(() => {
  const card = document.querySelector('.qa-card[aria-label="澄清问题卡片"]')
            || document.querySelector('remy-elicitation-card');
  if (!card) return {present: false};
  const qEl = card.querySelector('#elicitation-card-question');
  const q = ((qEl && qEl.innerText) || '').trim();
  const opts = [...card.querySelectorAll('[role="option"]')].map(el => {
    const t = el.querySelector('.option-text') || el;
    return (t.innerText || '').trim();
  }).filter(s => s);
  const lb = card.querySelector('[role="listbox"]');
  const multi = (lb && lb.getAttribute('aria-multiselectable') === 'true')
             || !!card.querySelector('.option-row.multi-select')
             || !card.querySelector('.option-row.single-select');
  const submit = [...card.querySelectorAll('button')]
      .find(b => /^(提交|确认|Submit|Confirm)$/i.test((b.innerText || '').trim()));
  return {present: true, q: q, opts: opts, multi: !!multi, has_submit: !!submit,
          fp: (q + '|' + opts.join('|')).slice(0, 400)};
})()
"""

JS_ELICIT_CANCEL = r"""
(() => {
  const card = document.querySelector('.qa-card[aria-label="澄清问题卡片"]')
            || document.querySelector('remy-elicitation-card');
  if (!card) return 'no-card';
  const btn = card.querySelector('button[aria-label="关闭"]')
           || card.querySelector('button[aria-label="Close"]');
  if (!btn) return 'no-close';
  btn.click();
  return 'closed';
})()
"""


# 点停止生成本身（可能弹出二次确认框，见 JS_STOP_CONFIRM）
JS_CLICK_STOP = r"""
(() => {
  // 2026-12-16 改版后停止按钮 aria-label=「停止回答」（按钮内只有 stop 图标字）
  const b = document.querySelector('button[aria-label*="停止"], button[aria-label*="Stop"]')
         || [...document.querySelectorAll('button')].find(x => /^(停止回答|停止|Stop)$/i.test((x.textContent || '').trim()));
  if (!b) return 'none';
  b.click();
  return 'clicked';
})()
"""

# 「要取消生成回答吗？ 不要 / 是，取消」——点停止后 Google 会弹这层确认，
# 不点「是，取消」就永远停在弹窗上（2026-12-11 实测：连点两次停止 → 堆了 3 张框）。
JS_STOP_CONFIRM = r"""
(() => {
  const dlgs = [...document.querySelectorAll('mat-dialog-container, [role="dialog"]')]
      .filter(d => /要取消生成回答|取消生成回答|Cancel response/i.test(d.innerText || ''));
  if (!dlgs.length) return 'none';
  let clicked = 0;
  for (const d of dlgs) {
    const btn = [...d.querySelectorAll('button')]
      .find(b => /^(是，取消|是|确认|Yes|Yes, cancel)$/i.test((b.innerText || '').trim()));
    if (btn) { btn.click(); clicked += 1; }
  }
  return 'confirmed:' + clicked;
})()
"""


def js_elicit_pick(idxs):
    """点击第 N 个选项（1 基）；多选卡若带「提交」按钮则一并提交。"""
    return r"""
(() => {
  const card = document.querySelector('.qa-card[aria-label="澄清问题卡片"]')
            || document.querySelector('remy-elicitation-card');
  if (!card) return 'no-card';
  const opts = [...card.querySelectorAll('[role="option"]')];
  const clicked = [];
  for (const i of %s) {
    const el = opts[i - 1];
    if (!el) continue;
    el.click();
    clicked.push(i);
  }
  if (!clicked.length) return 'no-option';
  const submit = [...card.querySelectorAll('button')]
      .find(b => /^(提交|确认|Submit|Confirm)$/i.test((b.innerText || '').trim()));
  if (submit && !submit.disabled) { submit.click(); return 'clicked+submit'; }
  return 'clicked:' + clicked.join(',');
})()
""" % json.dumps(list(idxs))


# 待人工选择状态（桥接层写、ask() 读；每轮 ask 结束清空）
ELICIT = {"active": False, "round": 0, "options": 0, "multi": False,
          "answer": None, "cancel": False}


def submit_choice(idxs):
    ELICIT["answer"] = [int(i) for i in idxs]
    return True


def submit_cancel():
    ELICIT["cancel"] = True


def clear_elicit():
    ELICIT.update({"active": False, "round": 0, "options": 0, "multi": False,
                   "answer": None, "cancel": False})


# 新建对话后（未发消息前）自动切换到「任务」模式
JS_SWITCH_TASK_MODE = r"""
(() => {
  const btns = [...document.querySelectorAll('button.gem-segmented-button-action, button')];
  const tbtn = btns.find(b => /^(任务|Tasks?)$/i.test((b.innerText || '').trim()));
  if (!tbtn) return 'none';
  const sel = tbtn.getAttribute('aria-selected') || tbtn.getAttribute('aria-pressed') || '';
  if (sel === 'true') return 'already';
  tbtn.click();
  return 'switched';
})()
"""

# 提取纯净 HTML 并剥离 Google 引用组件噪音，再由 Python 转 Markdown。
# 直接取 innerText 会把 Gemini 的 <b>/<h2>/<ul>/<li> 全部抹平，飞书端就没格式了。
JS_REPLY_HTML = r"""
(() => {
  // 2026-12-16 改版：section[data-test-id="model-response"] 的正文在 [data-model-response-turn-id]
  let last = null;
  const resp = document.querySelectorAll('section[data-test-id="model-response"]');
  if (resp.length) last = resp[resp.length - 1];
  if (!last) {
    const nodes = document.querySelectorAll('div[id^="model-response-message-content"]');
    if (!nodes.length) return '';
    last = nodes[nodes.length - 1];
  }
  const host = last.querySelector('[data-model-response-turn-id]') || last;
  const clone = host.cloneNode(true);
  const junk = 'source-footnote, sources-carousel-inline, source-inline-chip, sources-carousel, '
             + 'follow-up, gem-icon, mat-icon, button, img, [aria-hidden="true"], '
             + '[data-testid="spark-thinking-steps"], [data-testid="chat-response-action-bar"], '
             + 'section[data-test-id="confirmation-action-card"], section[data-test-id="generated-file-chip"], '
             + '[class*="hide-from-message-actions"]';
  clone.querySelectorAll(junk).forEach(n => n.remove());
  return clone.innerHTML || '';
})()
"""

# ---- 回复收集（2026-12-01 图像支持）：HTML + 生成图 base64 一步抓取 ----
# 生成图 src 是 blob: URL，直接 fetch 会失败（blob 只活在页面 context）。
# 但 img 已解码，同源 blob 画进 canvas 不污染，toDataURL 稳（实测 1376x768 OK）。
JS_REPLY_FULL = r"""
(async () => {
  // 2026-12-16 改版：section[data-test-id="model-response"] → 正文 [data-model-response-turn-id]
  let last = null;
  const resp = document.querySelectorAll('section[data-test-id="model-response"]');
  if (resp.length) last = resp[resp.length - 1];
  if (!last) {
    const nodes = document.querySelectorAll('div[id^="model-response-message-content"]');
    if (!nodes.length) return {html: '', html_no_table: '', images: [], files: []};
    last = nodes[nodes.length - 1];
  }
  const host = last.querySelector('[data-model-response-turn-id]') || last;
  const clone = host.cloneNode(true);
  clone.querySelectorAll('button').forEach(b => {
    if ((b.textContent || '').trim() !== '导出') return;
    let cur = b.parentElement;
    while (cur && cur !== clone) {
      if (cur.querySelector('table, [role="grid"], [role="table"]') || (cur.innerText || '').length > 200) {
        cur.setAttribute('data-export-card', '1');
        break;
      }
      cur = cur.parentElement;
    }
  });
  const cloneNoTable = clone.cloneNode(true);
  // 2026-12-09 改：正文恒用本版本，只剔除带「导出」的表格预览卡片，普通 Markdown 表格保留
  cloneNoTable.querySelectorAll('[data-export-card="1"]').forEach(n => n.remove());
  const junk = 'source-footnote, sources-carousel-inline, source-inline-chip, sources-carousel, '
             + 'follow-up, gem-icon, mat-icon, button, img, [aria-hidden="true"], '
             + '[data-testid="spark-thinking-steps"], [data-testid="chat-response-action-bar"], '
             + 'section[data-test-id="confirmation-action-card"], section[data-test-id="generated-file-chip"], '
             + '[class*="hide-from-message-actions"]';
  clone.querySelectorAll(junk).forEach(n => n.remove());
  cloneNoTable.querySelectorAll(junk).forEach(n => n.remove());
  const images = [];
  last.querySelectorAll('img').forEach(im => {
    if ((im.naturalWidth || 0) < 200) return;
    if (/来源/.test(im.getAttribute('aria-label') || '')) return;
    try {
      const cv = document.createElement('canvas');
      cv.width = im.naturalWidth; cv.height = im.naturalHeight;
      cv.getContext('2d').drawImage(im, 0, 0);
      images.push(cv.toDataURL('image/png').split(',')[1]);
    } catch (e) {}
  });
  // 2026-12-09 用户要求取消「自动把网页生成内容下载下来」：不再抓 a[download]/blob:/data: 直链文件。
  // Gemini 侧已改为由它直接把内容推送到飞书，故此处恒返回空数组；正文与生成图抓取行为不变。
  const files = [];
  return {html: clone.innerHTML || '', html_no_table: cloneNoTable.innerHTML || '', images: images.slice(0, 4), files};
})()
"""

# ---- 上传（2026-12-01 实测）：点「上传和工具」→「上传文件」后 4 个 input[type=file]
# 同时挂载：accept=image/*,video/*（媒体）+ 文档长列表 ×2 + 空 accept。
# DOM.setFileInputFiles 即触发上传，blob: 缩略图出现 = 完成判据；
# 非 trusted click 不弹系统对话框（无需 fileChooser 拦截），change 自动派发。
JS_OPEN_UPLOAD = r"""
(() => {
  // 2026-12-16 改版：入口按钮 aria-label「打开输入菜单，选择上传类型」（旧版「上传和工具」）
  const b = document.querySelector('button[aria-label="上传和工具"]')
         || document.querySelector('button[aria-label*="上传"]')
         || document.querySelector('button[aria-label*="输入菜单"]')
         || document.querySelector('button[aria-label*="Upload"]');
  if (!b) return 'no-btn';
  b.click(); return 'ok';
})()
"""

JS_CLICK_UPLOAD_MENU = r"""
(() => {
  // 2026-12-16 改版：菜单项是 [role="menuitem"]，textContent 形如 "attach_file上传文件"；
  // 兼容中文与英文界面
  const items = Array.from(document.querySelectorAll('div[role=menuitem], [role=menuitem], [role=menu] button, [role=menu] a'));
  const t = items.find(e => /上传文件|Upload files|Upload image/i.test((e.textContent || '').trim()))
         || items.find(e => /上传文件|Upload files|Upload image/i.test(e.getAttribute('aria-label') || ''));
  if (!t) return 'no-menuitem';
  t.click(); return 'ok';
})()
"""

JS_INPUT_METAS = r"""
(() => Array.from(document.querySelectorAll('input[type=file]')).map(el => el.accept || ''))()
"""

# 输入区待发送附件数（排除回复区/用户历史消息区的 blob 图，避免误判）
JS_INPUT_BLOB_COUNT = r"""
(() => Array.from(document.querySelectorAll('img[src^="blob:"]'))
  .filter(im => !im.closest('div[id^="model-response-message-content"], model-response, user-query-content, section[data-test-id="model-response"], section[data-test-id="user-query"]'))
  .length)()
"""

JS_LOGIN = r"""
(() => {
  const txt = (document.body && document.body.innerText || '');
  const hasSignInBtn = Array.from(document.querySelectorAll('button, a'))
      .some(el => /^(登录|Sign in)$/i.test((el.innerText || '').trim()));
  const account = !!document.querySelector(
      'a[href*="myaccount.google.com"], img[aria-label*="Google 账号"], img[aria-label*="Google Account"]');
  const saving = /登录即可保存活动记录/.test(txt);
  return {logged_in: (!hasSignInBtn && !saving) || account,
          has_sign_in_btn: hasSignInBtn, saving_hint: saving, account_avatar: account};
})()
"""

JS_NEW_CHAT = r"""
(() => {
  // 2026-12-16 改版：新对话按钮 data-testid="new-chat-button"
  const nc = document.querySelector('[data-testid="new-chat-button"]');
  if (nc) { nc.click(); return 'clicked-newchat-btn'; }
  const a = document.querySelector('a[href="/app"], a[href*="/app?"]');
  if (a && /新对话|New chat/i.test(a.innerText || a.getAttribute('aria-label') || '')) { a.click(); return 'clicked-link'; }
  const b = Array.from(document.querySelectorAll('button, a')).find(el => {
    const t = (el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '');
    return /新对话|发起新对话|New chat/i.test(t);
  });
  if (b) { b.click(); return 'clicked-btn'; }
  location.href = 'https://gemini.google.com/app';
  return 'navigated';
})()
"""


class _CDP:
    """极简同步 CDP 连接（单 page target）"""

    def __init__(self, ws_url, timeout=60):
        # 60s：页面主线程忙(重渲染/Google轮换登录态)时 CDP 响应可从毫秒掉到数秒，
        # 25s 会被误判成"连接断了"而白重拉浏览器。社区共识是慢场景超时放大到 60s+。
        self.ws = websocket.create_connection(ws_url, timeout=timeout, origin="http://127.0.0.1")
        self._id = 0
        self.timeout = timeout
        self._last_ping = time.time()

    def _heartbeat(self):
        """搭便车心跳：距上次 ping 超 PING_INTERVAL 就发一帧保活。
        websocket-client 1.9 的 create_connection 不吃 ping_interval 参数，
        只能在每次调用前手动发；ping 帧能穿透 NAT/中间设备的空闲超时，
        socket 静默断开时 ping() 立即抛错，交给上层自愈。"""
        now = time.time()
        if now - self._last_ping >= PING_INTERVAL:
            try:
                self.ws.ping("alive")
                self._last_ping = now
            except Exception:
                # 不吞错：让 call() 的 send/recv 触发 timeout，由 ask_gemini 重建连接
                raise GeminiError("CDP 心跳 ping 失败（连接可能已静默断开）")

    def call_async(self, method, params=None):
        """只发不等：用于不关心响应的指令（如焦点仿真），防慢响应阻塞启动。
        迟到的响应帧由后续 call() 的 id 匹配自然跳过。"""
        self._heartbeat()
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))

    def call(self, method, params=None, timeout=None):
        self._heartbeat()
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        self.ws.settimeout(timeout or self.timeout)
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise GeminiError(f"CDP {method} 失败: {msg['error']}")
                return msg.get("result", {})

    def snapshot(self, reason=""):
        """失败时抓一张诊断快照落盘（visibilityState / 页面 URL / DOM 片段 / 时间），
        便于事后定位"到底卡在页面节流还是连接静默断开"。尽力而为，绝不抛错。"""
        try:
            diag_dir = Path(__file__).resolve().parent / "logs" / "diagnostics"
            diag_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            path = diag_dir / f"cdp_{ts}.txt"
            lines = [f"time: {datetime.now().isoformat(timespec='seconds')}", f"reason: {reason}"]
            probes = {
                "visibilityState": "document.visibilityState",
                "hasFocus": "document.hasFocus()",
                "url": "location.href",
                "replyCount": "(() => { const n = document.querySelectorAll('section[data-test-id=model-response]').length; return n || document.querySelectorAll('div[id^=model-response-message-content]').length; })()",
                "bodyHead": "document.body ? document.body.innerText.slice(0,600) : ''",
            }
            for k, expr in probes.items():
                try:
                    v = self.js(expr, timeout=4)
                    lines.append(f"{k}: {v!r}")
                except Exception as e:
                    lines.append(f"{k}: <ERR {e}>")
            path.write_text("\n".join(lines), encoding="utf-8")
            return str(path)
        except Exception:
            return None

    def js(self, expr, timeout=None):
        r = self.call("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True, "awaitPromise": True},
                      timeout)
        if "exceptionDetails" in r:
            desc = r["exceptionDetails"].get("exception", {}).get("description", "js error")
            raise GeminiError(f"页面 JS 异常: {desc}")
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def _normalize_md(md: str) -> str:
    """markdownify 输出归一化：Gemini 用 <br> 分行时块间只给单 \n，
    飞书 lark_md 会折叠单换行，导致 ATX 标题 / 独立加粗行与上一段粘连，这里强制空行分段。"""
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"(?<!\n)\n(?=#{1,6} )", "\n\n", md)
    md = re.sub(r"(?<!\n)\n(\*\*[^*\n]+\*\*[ \t]*)(?=\n|$)", r"\n\n\1", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


class GeminiClient:
    def __init__(self, port=CDP_PORT, connect_timeout=3.0, target_url=None):
        self.port = port
        self.base = f"http://{CDP_HOST}:{port}"
        self.target_url = (target_url or "").strip() or None
        self._cdp = None
        self._deadline = time.time() + connect_timeout
        self._page = None
        self._connect()
        if self.target_url:
            self.ensure_url(self.target_url)

    # ---------- 连接管理 ----------

    def _list_targets(self):
        with urllib.request.urlopen(self.base + "/json", timeout=4) as r:
            return json.load(r)

    def _pick_page(self, targets):
        pages = [t for t in targets
                 if t.get("type") == "page" and GEMINI_HOST_MARK in t.get("url", "")]
        if not pages:
            return None
        if self.target_url:
            needle = self.target_url.split("?")[0].rstrip("/")
            matched = [p for p in pages if needle and needle in (p.get("url") or "")]
            if len(matched) == 1:
                return matched[0]
            if len(matched) > 1:
                # 若同 URL 打开了多个重复标签页，选对话轮数最多的那个（避免读到未刷新的旧标签）
                best = matched[0]
                best_cnt = -1
                for p in matched:
                    try:
                        tmp = _CDP(p["webSocketDebuggerUrl"], timeout=5)
                        cnt = int(tmp.js(
                            "document.querySelectorAll('.conversation-container, section[data-test-id=\"model-response\"]').length"
                        ) or 0)
                        tmp.close()
                        if cnt > best_cnt:
                            best_cnt = cnt
                            best = p
                    except Exception:
                        pass
                return best
        return pages[0]

    def current_url(self):
        self._reconnect_if_lost()
        return self._cdp.js("location.href") or ""

    def read_history(self, last_n=4):
        """只读抓取最近 N 轮用户提问与 Gemini 回复（兼容离屏虚拟滚动节点的 textContent/innerHTML）。"""
        self._reconnect_if_lost()
        n = max(1, min(int(last_n or 4), 20))
        expr = r"""((limit) => {
  const cc = [...document.querySelectorAll('.conversation-container')];
  if (cc.length) {
    const start = Math.max(0, cc.length - limit);
    return cc.slice(-limit).map((c, idx) => {
      const uq = c.querySelector('user-query, [data-test-id="user-query"]');
      let userTxt = '';
      if (uq) {
        const qt = uq.querySelector('.query-text, [data-test-id="query-text"], .query-text-line');
        userTxt = ((qt ? qt.textContent : uq.textContent) || '').trim();
        userTxt = userTxt.replace(/^你说\s*/i, '').trim();
      }
      const mr = c.querySelector('section[data-test-id="model-response"], model-response');
      let modelHtml = '';
      let modelText = '';
      if (mr) {
        const body = mr.querySelector('[data-model-response-turn-id], .markdown, message-content') || mr;
        const clone = body.cloneNode(true);
        clone.querySelectorAll('source-footnote, sources-carousel-inline, source-inline-chip, sources-carousel, follow-up, gem-icon, mat-icon, button, [aria-hidden="true"], [data-testid="spark-thinking-steps"], [data-testid="chat-response-action-bar"], section[data-test-id="confirmation-action-card"], section[data-test-id="generated-file-chip"]').forEach(x => x.remove());
        modelHtml = clone.innerHTML || '';
        modelText = (clone.textContent || '').trim();
      }
      return {turn: start + idx + 1, user: userTxt, modelHtml, modelText};
    });
  }
  const resps = [...document.querySelectorAll('section[data-test-id="model-response"], model-response')];
  const start = Math.max(0, resps.length - limit);
  return resps.slice(-limit).map((mr, idx) => {
    const body = mr.querySelector('[data-model-response-turn-id], .markdown, message-content') || mr;
    const clone = body.cloneNode(true);
    clone.querySelectorAll('source-footnote, sources-carousel-inline, source-inline-chip, sources-carousel, follow-up, gem-icon, mat-icon, button, [aria-hidden="true"], [data-testid="spark-thinking-steps"], [data-testid="chat-response-action-bar"]').forEach(x => x.remove());
    return {turn: start + idx + 1, user: '', modelHtml: clone.innerHTML || '', modelText: (clone.textContent || '').trim()};
  });
})(%d)""" % n
        rows = self._cdp.js(expr, timeout=15) or []
        out = []
        for row in rows:
            html = row.get("modelHtml") or ""
            md = _normalize_md(_html_to_md(html, heading_style="ATX", bullets="-")) if html else (row.get("modelText") or "").strip()
            out.append({
                "turn": row.get("turn"),
                "user": (row.get("user") or "").strip(),
                "model": md or (row.get("modelText") or "").strip(),
            })
        return out

    def ensure_url(self, url, wait_sec=15.0):
        """若当前标签页不是指定对话 URL，则导航过去并等待输入框就绪。"""
        url = (url or "").strip()
        if not url:
            return
        cur = self.current_url()
        needle = url.split("?")[0].rstrip("/")
        if needle and needle in cur:
            return
        self._cdp.call("Page.navigate", {"url": url})
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            time.sleep(0.6)
            try:
                ready = self._cdp.js(
                    "(() => !!document.querySelector('div[role=\"textbox\"][aria-label]'))()"
                )
                if ready:
                    return
            except Exception:
                pass

    def _connect(self):
        self._page = self._pick_page(self._list_targets())
        if self._page is None and self.port_alive():
            self._page = open_cdp_tab(
                self.target_url or "https://gemini.google.com/app",
                port=self.port,
                wait_sec=3.0,
            )
            if self._page is None:
                self._page = self._pick_page(self._list_targets())
        if self._page is None:
            raise GeminiError(
                "未找到 Gemini 页面。请先运行 start_chrome.bat 打开 https://gemini.google.com/app")
        self._cdp = _CDP(self._page["webSocketDebuggerUrl"])
        self._keep_visible()

    def _keep_visible(self):
        """强制页面视为可见/有焦点。

        Chrome 在窗口最小化时会把标签页 visibilityState 置为 hidden 并冻结渲染/节流定时器，
        Gemini 前端的流式输出随之停摆，CDP 轮询只会拿到空内容直到超时。
        CDP 的 Emulation.setFocusEmulationEnabled 可在不改窗口状态（用户照样最小化办公）
        的前提下把 visibilityState 强制回 visible。连接重建后需重新下发。

        2026-11-30 实测：页面上挂着 accounts.google.com 轮 cookie 的跨进程 iframe 时，
        该指令的响应可拖到 15~40s（默认 60s 超时内不会报错但会阻塞启动）。
        故改短超时 8s；超时则降级"只发不等"，保证启动不被拖住。"""
        try:
            self._cdp.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=8)
            return
        except Exception:
            pass
        try:
            self._cdp.call_async("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:
            pass

    def _reconnect_if_lost(self):
        """页面刷新/跳转后 ws 会失效，重连一次"""
        try:
            self._cdp.js("1")
        except Exception:
            try:
                self._cdp.close()
            except Exception:
                pass
            self._connect()

    def close(self):
        if self._cdp:
            self._cdp.close()

    def snapshot(self, reason=""):
        """失败时抓诊断快照（尽力而为，绝不抛错）"""
        try:
            return self._cdp.snapshot(reason) if self._cdp else None
        except Exception:
            return None

    # ---------- 状态 ----------

    def port_alive(self):
        try:
            urllib.request.urlopen(self.base + "/json/version", timeout=3).read()
            return True
        except Exception:
            return False

    def is_logged_in(self):
        self._reconnect_if_lost()
        # 刚拉起 Chrome 时等待页面主文档就绪，避免空白页误判为已登录
        deadline = time.time() + 10.0
        while time.time() < deadline:
            ready = self._cdp.js(
                "(() => document.readyState === 'complete' && ((document.body && document.body.innerText) || '').trim().length > 0)()"
            )
            if ready:
                break
            time.sleep(0.4)
        return self._cdp.js(JS_LOGIN) or {}

    def ensure_task_mode(self):
        """若页面存在未选中的「任务」模式按钮（新建对话且尚未发首条消息时），自动点击切入任务模式。"""
        try:
            self._reconnect_if_lost()
            r = self._cdp.js(JS_SWITCH_TASK_MODE)
            if r == "switched":
                log.info("已自动切换至「任务」模式")
                time.sleep(0.6)
            return r
        except Exception:
            return "error"

    def _close_menus(self):
        for _ in range(2):
            try:
                self._cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape"})
                self._cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape"})
            except Exception:
                pass
            time.sleep(0.15)
        time.sleep(0.25)

    def _open_mode_picker(self):
        for _ in range(2):
            open_cnt = int(self._cdp.js("document.querySelectorAll('[role=\"menuitemradio\"]').length") or 0)
            if open_cnt > 0:
                return
            r = self._cdp.js(
                "(() => { const b = document.querySelector('button[aria-label*=\"模式选择器\"], button[aria-label*=\"mode\" i]'); "
                "if (!b) return 'no-btn'; b.click(); return 'ok'; })()"
            )
            if r != "ok":
                raise GeminiError(f"找不到 Gemini 模式选择器按钮: {r}")
            time.sleep(0.75)
            if int(self._cdp.js("document.querySelectorAll('[role=\"menuitemradio\"]').length") or 0) > 0:
                return
        raise GeminiError("打开 Gemini 模式选择器菜单失败（菜单未渲染）")

    def set_model(self, model_name):
        """切换顶部/底部模式选择器中的模型档位（auto / helium / neon / carbon）。"""
        raw = (model_name or "").strip().lower()
        patterns = {
            "auto": r"自动|Auto",
            "自动": r"自动|Auto",
            "helium": r"Helium|日常帮助",
            "flash": r"Helium|日常帮助|Flash",
            "日常": r"Helium|日常帮助",
            "neon": r"Neon|更深入的分析",
            "pro": r"Neon|更深入的分析|Pro",
            "分析": r"Neon|更深入的分析",
            "carbon": r"Carbon|代码和复杂工作",
            "ultra": r"Carbon|代码和复杂工作|Ultra",
            "复杂": r"Carbon|代码和复杂工作",
        }
        pat = patterns.get(raw, re.escape(model_name.strip()))
        self._reconnect_if_lost()
        self._open_mode_picker()
        try:
            res = self._cdp.js(f"""(() => {{
  const re = new RegExp({json.dumps(pat)}, 'i');
  const items = Array.from(document.querySelectorAll('[role="menuitemradio"]'));
  const t = items.find(e => re.test((e.innerText || '').trim()));
  if (!t) return {{status: 'not-found', avail: items.map(e => (e.innerText || '').trim())}};
  const tid = t.getAttribute('data-test-id') || '';
  if (/upsell/i.test(tid) || t.disabled || t.getAttribute('aria-disabled') === 'true') {{
    return {{status: 'unavailable', text: (t.innerText || '').trim()}};
  }}
  if (t.getAttribute('aria-checked') === 'true' || t.getAttribute('aria-selected') === 'true') {{
    return {{status: 'already', text: (t.innerText || '').trim()}};
  }}
  t.click();
  return {{status: 'switched', text: (t.innerText || '').trim()}};
}})()""")
        finally:
            time.sleep(0.4)
            self._close_menus()
        if not res or res.get("status") == "not-found":
            raise GeminiError(f"找不到模型选项 {model_name!r}，当前可用: {(res or {}).get('avail')}")
        if res.get("status") == "unavailable":
            raise GeminiError(f"当前账号权限无法切换至该模型档位: {res.get('text')}")
        log.info(f"模型档位 -> {res.get('status')}: {res.get('text')}")
        return res

    def set_thinking(self, level):
        """切换模式选择器中的『思考等级』（low/低、medium/中、high/高）。"""
        raw = (level or "").strip().lower()
        patterns = {
            "low": r"^(低(?:\s|$)|Low\b|快速)",
            "低": r"^(低(?:\s|$)|Low\b|快速)",
            "medium": r"^(中(?:\s|$)|Medium\b|深度适中)",
            "med": r"^(中(?:\s|$)|Medium\b|深度适中)",
            "中": r"^(中(?:\s|$)|Medium\b|深度适中)",
            "high": r"^(高(?:\s|$)|High\b|超级详尽)",
            "高": r"^(高(?:\s|$)|High\b|超级详尽)",
        }
        if raw not in patterns:
            raise GeminiError(f"未知思考等级 {level!r}，支持: low/低, medium/中, high/高")
        pat = patterns[raw]
        self._reconnect_if_lost()
        self._open_mode_picker()
        try:
            sub = self._cdp.js(
                "(() => { const m = Array.from(document.querySelectorAll('[role=\"menuitem\"]')).find(e => /思考|Thinking/i.test(e.innerText || '')); "
                "if (!m) return 'no-thinking-menu'; m.click(); return 'ok'; })()"
            )
            if sub != "ok":
                raise GeminiError(f"找不到『思考等级』菜单项: {sub}")
            res = None
            for _ in range(12):
                time.sleep(0.25)
                res = self._cdp.js(f"""(() => {{
  const re = new RegExp({json.dumps(pat)}, 'i');
  const items = Array.from(document.querySelectorAll('[role="menuitemradio"]'));
  const t = items.find(e => re.test((e.innerText || '').trim()));
  if (!t) return {{status: 'not-found', avail: items.map(e => (e.innerText || '').trim())}};
  if (t.disabled || t.getAttribute('aria-disabled') === 'true') {{
    return {{status: 'unavailable', text: (t.innerText || '').trim()}};
  }}
  if (t.getAttribute('aria-checked') === 'true' || t.getAttribute('aria-selected') === 'true') {{
    return {{status: 'already', text: (t.innerText || '').trim()}};
  }}
  t.click();
  return {{status: 'switched', text: (t.innerText || '').trim()}};
}})()""")
                if res and res.get("status") != "not-found":
                    break
        finally:
            time.sleep(0.4)
            self._close_menus()
        if not res or res.get("status") == "not-found":
            raise GeminiError(f"找不到思考等级 {level!r}，可选项: {(res or {}).get('avail')}")
        if res.get("status") == "unavailable":
            raise GeminiError(f"当前模型不可设置该思考等级: {res.get('text')}")
        log.info(f"思考等级 -> {res.get('status')}: {res.get('text')}")
        return res

    def set_tool(self, tool_name):
        """开启「上传和工具」中的内置工具：deep-research / banana / video / music / canvas / search / learning。"""
        raw = (tool_name or "").strip().lower()
        tool_map = {
            "deep-research": (r"Deep Research|深度研究", True),
            "deep_research": (r"Deep Research|深度研究", True),
            "research": (r"Deep Research|深度研究", True),
            "dr": (r"Deep Research|深度研究", True),
            "learning": (r"学习辅导|Guided Learning", True),
            "banana": (r"制作图片|Create image|Generate image|Banana", False),
            "image": (r"制作图片|Create image|Generate image|Banana", False),
            "images": (r"制作图片|Create image|Generate image|Banana", False),
            "制作图片": (r"制作图片|Create image|Generate image|Banana", False),
            "生图": (r"制作图片|Create image|Generate image|Banana", False),
            "video": (r"制作视频|Create video", False),
            "music": (r"制作音乐|Create music", False),
            "canvas": (r"^Canvas$", False),
            "search": (r"在 Google 上搜索|Google Search", False),
        }
        pat, in_more = tool_map.get(raw, (re.escape(tool_name.strip()), False))
        self._reconnect_if_lost()
        r = self._cdp.js(JS_OPEN_UPLOAD)
        if r != "ok":
            raise GeminiError(f"找不到『上传和工具』按钮: {r}")
        time.sleep(0.6)
        try:
            if in_more:
                more = self._cdp.js(
                    "(() => { const m = Array.from(document.querySelectorAll('[role=\"menuitem\"]')).find(e => /更多工具|More tools/i.test(e.innerText || '')); "
                    "if (!m) return 'no-more'; m.click(); return 'ok'; })()"
                )
                if more != "ok":
                    raise GeminiError(f"找不到『更多工具』子菜单: {more}")
                time.sleep(0.6)
            res = self._cdp.js(f"""(() => {{
  const re = new RegExp({json.dumps(pat)}, 'i');
  const items = Array.from(document.querySelectorAll('[role="menuitemcheckbox"], [role="menuitemradio"], [role="menuitem"]'));
  const t = items.find(e => re.test((e.innerText || '').replace(/\\s+/g, ' ').trim()));
  if (!t) return {{status: 'not-found', avail: items.map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())}};
  if (t.disabled || t.getAttribute('aria-disabled') === 'true') {{
    return {{status: 'unavailable', text: (t.innerText || '').trim()}};
  }}
  if (t.getAttribute('aria-checked') === 'true' || t.getAttribute('aria-selected') === 'true') {{
    return {{status: 'already', text: (t.innerText || '').trim()}};
  }}
  t.click();
  return {{status: 'enabled', text: (t.innerText || '').trim()}};
}})()""")
        finally:
            time.sleep(0.4)
            self._close_menus()
        if not res or res.get("status") == "not-found":
            raise GeminiError(f"找不到工具 {tool_name!r}，可用菜单: {(res or {}).get('avail')}")
        if res.get("status") == "unavailable":
            raise GeminiError(f"当前账号或界面状态不可开启工具: {res.get('text')}")
        log.info(f"工具开关 {tool_name} -> {res.get('status')}: {res.get('text')}")
        return res

    def _click_start_research(self):
        """检测并点击 Deep Research 研究计划卡片上的『开始研究 / Start research』按钮。"""
        return self._cdp.js(r"""(() => {
  const btns = Array.from(document.querySelectorAll('button'));
  const targets = btns.filter(b => {
    const rect = b.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    if (b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
    const lbl = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '')).replace(/\s+/g, ' ').trim();
    return /^(开始研究|Start research)$/i.test(lbl) || /开始研究|Start research/i.test(lbl);
  });
  if (!targets.length) return 'none';
  targets[targets.length - 1].click();
  return 'clicked';
})()""")

    def new_chat(self):
        self._reconnect_if_lost()
        r = self._cdp.js(JS_NEW_CHAT)
        time.sleep(2.0)
        self.ensure_task_mode()
        return r

    # ---------- 附件上传 ----------

    IMG_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'}

    @staticmethod
    def _pick_input(kind, metas):
        """按附件类型选 input：媒体走 accept 含 image 的；文档走含 .pdf 的长列表"""
        if kind == 'media':
            for i, a in enumerate(metas):
                if 'image' in a:
                    return i
        else:
            for i, a in enumerate(metas):
                if '.pdf' in a or ('image' not in a and len(a) > 20):
                    return i
        return 0 if metas else None

    def upload_files(self, paths, upload_timeout=90):
        """把本地文件挂到 Gemini 输入框并等上传完成，返回挂载附件数。
        时序（2026-12-01 实测）：开菜单挂载 input → setFileInputFiles → blob 缩略图出现。
        change 事件由浏览器内部触发，无需手动派发。"""
        paths = [Path(p).resolve() for p in paths]
        missing = [str(p) for p in paths if not p.is_file()]
        if missing:
            raise GeminiError(f"附件不存在: {missing}")
        self._reconnect_if_lost()
        # 残留附件清理（重试场景上次未发出）：刷新页面最干净，历史不丢
        if (self._cdp.js(JS_INPUT_BLOB_COUNT) or 0) > 0:
            log.warning("输入区有残留附件，刷新页面清理")
            self._cdp.js("location.reload()")
            time.sleep(4)
            self._reconnect_if_lost()
        base = int(self._cdp.js(JS_INPUT_BLOB_COUNT) or 0)

        # 按类型分组：媒体(image/*,video/* input) / 文档(长 accept 列表 input)
        groups = {}
        for p in paths:
            kind = 'media' if p.suffix.lower() in self.IMG_EXTS else 'doc'
            groups.setdefault(kind, []).append(str(p))

        # 优先复用页面已挂载的 input[type=file]（Gemini 新版页面常驻挂载，无需再点二级菜单）
        metas = self._cdp.js(JS_INPUT_METAS) or []
        need_menu = not metas or any(self._pick_input(kind, metas) is None for kind in groups)
        if need_menu:
            r = self._cdp.js(JS_OPEN_UPLOAD)
            if r != 'ok':
                raise GeminiError(f"找不到『上传和工具』按钮: {r}")
            time.sleep(1.0)
            r = self._cdp.js(JS_CLICK_UPLOAD_MENU)
            if r != 'ok':
                raise GeminiError(f"找不到『上传文件』菜单项: {r}")
            time.sleep(1.0)
            metas = self._cdp.js(JS_INPUT_METAS) or []

        doc = self._cdp.call("DOM.getDocument", {"depth": 3})
        root = doc["root"]["nodeId"]
        q = self._cdp.call("DOM.querySelectorAll",
                           {"nodeId": root, "selector": "input[type=file]"})
        nids = q.get("nodeIds", [])
        if not nids or len(nids) != len(metas):
            raise GeminiError(f"file input 挂载异常: nodes={len(nids)} metas={len(metas)}")

        for kind, files in groups.items():
            idx = self._pick_input(kind, metas)
            if idx is None:
                raise GeminiError(f"找不到对应类型的 file input: {kind}")
            self._cdp.call("DOM.setFileInputFiles",
                           {"files": files, "nodeId": nids[idx]}, timeout=30)

        deadline = time.time() + upload_timeout
        want = base + len(paths)
        while time.time() < deadline:
            time.sleep(1)
            cnt = int(self._cdp.js(JS_INPUT_BLOB_COUNT) or 0)
            if cnt >= want:
                return len(paths)
        raise GeminiError(f"附件上传超时：输入区缩略图 {cnt}/{want}")

    # ---------- 回复收集 ----------

    def _format_reply(self):
        """把 Gemini 渲染后的 HTML 还原成 Markdown（保留加粗/标题/列表），失败则退回纯文本。"""
        try:
            html = self._cdp.js(JS_REPLY_HTML) or ""
        except Exception:
            html = ""
        if not html:
            return ""
        md = _html_to_md(html, heading_style="ATX", bullets="-")
        return _normalize_md(md)

    def _collect_reply(self):
        """收集最终回复：Markdown 文本 + 生成图 PNG bytes 列表（≤4 张）+ 生成文件列表。
        JS_REPLY_FULL 内含 canvas 转码及 blob 拉取，给足超时。"""
        full = {}
        try:
            full = self._cdp.js(JS_REPLY_FULL, timeout=90) or {}
        except Exception as e:
            log.warning(f"JS_REPLY_FULL 失败，退回纯文本: {e}")
            try:
                return {"text": self._format_reply(), "images": [], "files": []}
            except Exception:
                return {"text": "", "images": [], "files": []}
        imgs = []
        for d in (full.get("images") or [])[:4]:
            try:
                imgs.append(base64.b64decode(d))
            except Exception:
                pass
        # 2026-12-09 用户要求取消「自动下载网页内容」：不再解码直链文件、不再点「导出→下载」。
        # 文件回传链路（bridge 侧 files_out 循环）随之恒空，故保留空列表以兼容原返回值结构。
        # 正文改为一律使用 html_no_table：表格预览卡片照旧被剔除、不显示，普通 Markdown 表格不受影响。
        files_out = []
        html = full.get("html_no_table") or full.get("html") or ""
        md = ""
        if html:
            md = _html_to_md(html, heading_style="ATX", bullets="-")
            md = re.sub(r"[ \t]+\n", "\n", md)
            md = re.sub(r"\n{3,}", "\n\n", md).strip()
        return {"text": md, "images": imgs, "files": files_out}

    def _try_export_download(self, wait_sec=6.0):
        """【已停用 2026-12-09】原用于点「导出 -> 下载」捕获文件。

        用户改为让 Gemini 直接把内容推送到飞书，故 ask() 不再调用本方法。
        方法体保留，如需恢复：在 ask() 中还原 files_out 解码与调用，并把
        html 选择恢复为 (html_no_table if files_out else None) or html。
        """
        dl_dir = Path(__file__).resolve().parent / "downloads"
        dl_dir.mkdir(exist_ok=True)
        for p in dl_dir.iterdir():
            try:
                p.unlink()
            except Exception:
                pass
        try:
            self._cdp.call("Browser.setDownloadBehavior", {
                "behavior": "allow",
                "downloadPath": str(dl_dir),
                "eventsEnabled": True,
            })
            has_exp = self._cdp.js(r"""
            (() => {
              const nodes = document.querySelectorAll('div[id^="model-response-message-content"]');
              if (!nodes.length) return false;
              const last = nodes[nodes.length - 1];
              const scope = last.closest('model-response') || last.parentElement || last;
              const exp = [...scope.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '导出');
              return !!exp;
            })()
            """)
            if not has_exp:
                return []
            # 先发 Escape 重置可能卡住的菜单状态，再 scroll + blur/focus + Enter 触发菜单弹出
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
            time.sleep(0.3)
            self._cdp.js(r"""
            (() => {
              const nodes = document.querySelectorAll('div[id^="model-response-message-content"]');
              const last = nodes[nodes.length - 1];
              const scope = last.closest('model-response') || last.parentElement || last;
              const exp = [...scope.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '导出');
              if (exp) exp.focus();
            })()
            """)
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
            time.sleep(0.7)
            clicked_dl = False
            for _ in range(10):
                clicked_dl = self._cdp.js(r"""
                (() => {
                  const items = [...document.querySelectorAll('gem-menu-item, [role="menuitem"]')];
                  const dl = items.find(el => (el.innerText || '').trim() === '下载');
                  if (!dl) return false;
                  dl.click();
                  return true;
                })()
                """)
                if clicked_dl:
                    break
                time.sleep(0.35)
            if not clicked_dl:
                return []
            deadline = time.time() + wait_sec
            while time.time() < deadline:
                time.sleep(0.4)
                done = [p for p in dl_dir.iterdir()
                        if p.is_file() and not p.name.endswith((".crdownload", ".tmp"))]
                if done:
                    out = []
                    for p in done[:5]:
                        data = p.read_bytes()
                        if 0 < len(data) <= 25 * 1024 * 1024:
                            out.append({"name": p.name, "bytes": data})
                        try:
                            p.unlink()
                        except Exception:
                            pass
                    return out
        except Exception as e:
            log.warning(f"尝试导出下载失败（不影响正文）: {e}")
        return []

    def _is_elicitation(self):
        """当前是否有「澄清问题卡片」；有则返回 {present,q,opts,multi,has_submit,fp}，无则 None。"""
        r = self._cdp.js(JS_ELICIT) or {}
        if not isinstance(r, dict) or not r.get("present"):
            return None
        return r

    def _settle_pending_card(self, timeout, on_elicit=None):
        """发送新问题前，处理页面上残留的澄清卡片（上一轮遗留/人工操作留下）。
        卡片占着输入区，不清掉则 JS_CLEAR 必然 no-editor。阻塞到卡片消失返回 True，超时 False。"""
        deadline = time.time() + timeout
        notified = False
        epoch0 = STOP["epoch"]
        while time.time() < deadline:
            if STOP["epoch"] != epoch0:
                raise GeminiStopped("收到「停止」，放弃等待人工选择")
            try:
                card = self._is_elicitation()
            except Exception:
                card = None
            if not card:
                if ELICIT.get("active"):
                    clear_elicit()
                    log.info("[elicit] 残留卡片已清空，继续发送")
                return True
            if not notified:
                notified = True
                ELICIT.update({"active": True, "round": 1,
                               "options": len(card.get("opts") or []),
                               "multi": bool(card.get("multi")) or bool(card.get("has_submit")),
                               "answer": None, "cancel": False})
                log.warning("[elicit] 发送前发现残留澄清卡片（%d 项），转人工"
                            % len(card.get("opts") or []))
                if on_elicit:
                    try:
                        on_elicit(1, card)
                    except Exception as e:
                        log.warning("[elicit] 通知飞书失败: %s" % e)
            if ELICIT.get("cancel"):
                r = self._cdp.js(JS_ELICIT_CANCEL)
                ELICIT.update({"cancel": False, "answer": None, "active": False})
                log.info("[elicit] 残留卡片收到「取消」 -> %r" % r)
            ans = ELICIT.get("answer")
            if ans:
                r = self._cdp.js(js_elicit_pick(ans))
                ELICIT["answer"] = None
                log.info("[elicit] 残留卡片按指令选择 %s -> %r" % (ans, r))
            time.sleep(0.6)
        return False

    def _dismiss_stop_confirm(self, tries=4):
        """清掉「要取消生成回答吗？不要/是，取消」这层确认框（点「是，取消」）。"""
        for _ in range(tries):
            try:
                r = self._cdp.js(JS_STOP_CONFIRM)
            except Exception:
                return
            if r == 'none':
                return
            log.info(f"[stop] 确认框处理 -> {r}")
            time.sleep(0.5)

    def _wait_stop_done(self, secs):
        """等页面把「生成中」翻成「已停止」：期间只点掉二次确认框，绝不重复点停止。
        Google 点停止后 generating 要 1~3 秒才翻转，急了会连弹好几个确认框。"""
        t0 = time.time()
        return self._wait_reply_loop(
            base_n=base_n,
            base_id=base_id,
            base_text=base_text,
            timeout=timeout,
            poll=poll,
            quiet_rounds=quiet_rounds,
            seen_new=seen_new,
            t0=t0,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )

    def ask_deep_research(self, text, plan_timeout=180, report_timeout=300, files=None,
                          on_elicit=None, on_pending=None):
        """两阶段 Deep Research 流程：
        1. 自动开启 Deep Research 工具并发问，最多等 plan_timeout（默认 180s=3 分钟）生成研究方案；
        2. 检测到『开始研究 / Start research』按钮后自动点击，并最多等 report_timeout（默认 300s=5 分钟）生成最终报告。"""
        self.set_tool("deep-research")
        stage1 = self.ask(
            text,
            timeout=plan_timeout,
            poll=0.8,
            quiet_rounds=2,
            files=files,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )
        clicked = self._click_start_research()
        if clicked != "clicked":
            log.info("未检测到『开始研究』按钮（可能已直接作答或需澄清），直接返回阶段一回复")
            return stage1

        log.info(f"Deep Research 方案已确认，开始等待最终研究报告（上限 {report_timeout}s）...")
        time.sleep(2.0)
        plan_text = (stage1.get("text") or "").strip()
        snap = self._cdp.js(JS_REPLY) or {}
        # 等待报告阶段真正开始生成或文本变化，防止刚点完就用旧 plan_text 收口
        wait_start = time.time()
        while time.time() - wait_start < 15.0:
            st = self._cdp.js(JS_REPLY) or {}
            cur = (st.get("text") or "").strip()
            if st.get("generating") or (cur and cur != plan_text):
                break
            time.sleep(0.8)

        return self._wait_reply_loop(
            base_n=int(snap.get("n", 0)),
            base_id=snap.get("last_id") or "",
            base_text=plan_text,
            timeout=report_timeout,
            poll=1.2,
            quiet_rounds=4,
            seen_new=True,
            t0=time.time(),
            ignore_text=plan_text,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )

    def _wait_reply_loop(self, base_n, base_id, base_text, timeout, poll=0.6,
                         quiet_rounds=2, seen_new=False, t0=None, ignore_text="",
                         on_elicit=None, on_pending=None):
        t0 = t0 or time.time()
        while time.time() - t0 < secs:
            try:
                r = self._cdp.js(JS_STOP_CONFIRM)
                if r != 'none':
                    log.info(f"[stop] 确认框处理 -> {r}")
            except Exception:
                pass
            try:
                st = self._cdp.js(JS_REPLY) or {}
                if not st.get("generating"):
                    log.info("[stop] 页面已停止生成（等了 %.1fs）" % (time.time() - t0))
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def _abort_page(self):
        """「停止」中断：关卡片 -> 点【一次】停止 -> 耐心等页面反应（只点确认框）。
        2026-12-11 实测：连点停止会各弹一个「要取消生成回答吗」，而且 generating
        要 1~3 秒才翻转，按 0.7s 复查就把停止点成了三连击，所以这里严禁短循环连点。"""
        try:
            if self._is_elicitation():
                r = self._cdp.js(JS_ELICIT_CANCEL)
                log.info("[stop] 关闭页面上的澄清卡片 -> %r" % r)
        except Exception:
            pass
        try:
            st = self._cdp.js(JS_REPLY) or {}
        except Exception:
            st = {}
        if st.get("generating"):
            r = self._cdp.js(JS_CLICK_STOP)
            log.info(f"[stop] 点停止按钮（一次）-> {r}")
        if self._wait_stop_done(8.0):
            return
        # 8 秒还没停（可能首次点击被吞），才补点一次
        log.warning("[stop] 8s 仍在生成，补点一次停止")
        try:
            self._cdp.js(JS_CLICK_STOP)
        except Exception:
            pass
        self._wait_stop_done(5.0)
        # 收尾：清掉可能残留的确认框，别挡住下一轮
        self._dismiss_stop_confirm(tries=3)

    def _wait_new_reply(self, base_id, base_text, max_wait=120.0, quiet=3.0):
        """卡片提交后等新回复生成收口并直接收集（策略 B 用）。
        返回 ask() 同构 dict；一直没出现新回复则给空文本。"""
        t0 = time.time()
        seen = False
        last = None
        stable_since = None
        epoch0 = STOP["epoch"]
        while time.time() - t0 < max_wait:
            if STOP["epoch"] != epoch0:
                raise GeminiStopped("收到「停止」，放弃等待卡片回复")
            try:
                st = self._cdp.js(JS_REPLY) or {}
            except Exception:
                time.sleep(0.6)
                continue
            cur = (st.get("text") or "").strip()
            last_id = st.get("last_id") or ""
            gen = bool(st.get("generating"))
            if not seen:
                if gen or (last_id and last_id != base_id) or (cur and cur != base_text):
                    seen = True
                    last = cur
                    stable_since = time.time()
                else:
                    time.sleep(0.5)
                    continue
            if cur != last:
                last = cur
                stable_since = time.time()
            elif cur and not gen and stable_since and (time.time() - stable_since) >= quiet:
                break
            time.sleep(0.5)
        log.info("[elicit] 卡片后新回复收口: seen=%s len=%d 用时 %.1fs"
                 % (seen, len(last or ""), time.time() - t0))
        if not seen:
            return {"text": "", "images": [], "files": []}
        return self._collect_reply()

    def ask(self, text, timeout=180, poll=0.6, quiet_rounds=2, files=None,
            on_elicit=None, on_pending=None):
        """发送一条消息（可带本地附件）并等待回复收口。
        返回 dict: {text: markdown, images: [PNG bytes, ≤4]}。
        兼容纯图回复：新回复出现且流式收口即返回，text 可为空。

        on_elicit(round_no, card)：出现澄清卡片时回调（桥接层发飞书选项列表）
        on_pending(round_no, card)：超过 timeout 仍等人工时回调一次
        人工选择走模块级 ELICIT 状态（submit_choice / submit_cancel）。"""
        text = str(text or "").strip()
        if not text and not files:
            raise GeminiError("消息为空")
        self._reconnect_if_lost()
        self.ensure_task_mode()
        clear_elicit()   # 新一轮开始，清掉上一轮可能残留的人工选择状态
        # 先点掉残留的「要取消生成回答吗？」确认框：它会盖住输入区，导致 no-editor
        self._dismiss_stop_confirm(tries=2)
        # 页面若有残留澄清卡片，先转人工等它消失，否则输入框被卡片顶掉（no-editor）
        try:
            residual = self._is_elicitation()
        except Exception:
            residual = None
        if residual:
            pre = self._cdp.js(JS_REPLY) or {}
            if not self._settle_pending_card(min(timeout, PENDING_CONFIRM_EXTEND), on_elicit):
                raise GeminiPendingConfirm("页面上仍挂着未处理的澄清卡片，人工选择超时，本条问题未发送")
            # 策略 B（2026-12-11 用户定）：卡片占着这一轮，排队消息一律不发，
            # 否则刚提交完就发下一句会把选项卡的生成挤掉（实测只剩 13 字回复）。
            log.info("[elicit] 策略B：丢弃排队消息，改为回推卡片提交后的回复")
            res = self._wait_new_reply(pre.get("last_id") or "", (pre.get("text") or "").strip())
            res["skipped_text"] = text or "附件消息"
            return res

        if files:
            self.upload_files(files)

        before = self._cdp.js(JS_REPLY) or {}
        base_n = int(before.get("n", 0))
        base_id = before.get("last_id") or ""
        base_text = (before.get("text") or "").strip()
        seen_new = False

        cleared = self._cdp.js(JS_CLEAR)
        if cleared != "cleared":
            raise GeminiError(f"输入框清空失败: {cleared}")
        time.sleep(0.3)

        if text:
            self._cdp.call("Input.insertText", {"text": text})
            time.sleep(0.6)

        send_deadline = time.time() + (20.0 if files else 5.0)
        sent = self._cdp.js(JS_SEND)
        while sent == "send-disabled" and time.time() < send_deadline:
            time.sleep(0.5)
            sent = self._cdp.js(JS_SEND)
        if sent != "clicked":
            raise GeminiError(f"发送失败: {sent}")
        # 防发送点击失效（2026-12-08 重写）：旧逻辑点击后仅等 0.5s 就判失败并补发回车，
        # 但 Gemini 输入框（Quill）清空有 0.6~1s 滞后，第一次点击其实已发出，
        # 于是同一句被发两次（网页出现两条相同提问 → 双份生成 → stop 久挂 → 收口再等 25s）。
        # 新规则：先找强证据（模型回复节点数增加 / 已进入生成态），有证据绝不补发；
        # 连续两次复查仍残留且无任何生成迹象，才补发一次（最多两次）。
        # 带附件时大图后台上传可能耗时十余秒，放宽复查窗口至最多 30s（每 2s 复查并补点一次）；
        # 纯文本维持 3 次 × 1.2s 快速复查。每次补发前均先检查是否已清空或进入生成态，绝不重发。
        max_attempts = 15 if files else 3
        wait_step = 2.0 if files else 1.2
        for attempt in range(max_attempts):
            time.sleep(wait_step)
            ed_left = self._cdp.js(
                "(() => { const ed = document.querySelector('div[role=\"textbox\"][aria-label]'); "
                "return ed ? (ed.innerText || '').trim().length : 0; })()"
            )
            if not ed_left:
                break
            chk = self._cdp.js(JS_REPLY) or {}
            if int(chk.get("n", 0)) > base_n or chk.get("generating"):
                log.info(f"发送已生效（n={chk.get('n')}>base={base_n} "
                         f"generating={bool(chk.get('generating'))}），输入框残留 {ed_left} 字属清空滞后，不补发")
                break
            if attempt == 0:
                log.warning(f"发送后 {wait_step}s 输入框仍残留 {ed_left} 字且无生成迹象，再等 {wait_step}s 复查")
                continue
            log.warning(f"确认点击未生效（残留 {ed_left} 字、无生成迹象，第 {attempt} 次补发）")
            self._cdp.js("(() => { const ed = document.querySelector('div[role=\"textbox\"][aria-label]'); if (ed) ed.focus(); })()")
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "text": "\r", "windowsVirtualKeyCode": 13})
            self._cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
            time.sleep(0.2)
            self._cdp.js(JS_SEND)

        t0 = time.time()
        return self._wait_reply_loop(
            base_n=base_n,
            base_id=base_id,
            base_text=base_text,
            timeout=timeout,
            poll=poll,
            quiet_rounds=quiet_rounds,
            seen_new=seen_new,
            t0=t0,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )

    def ask_deep_research(self, text, plan_timeout=180, report_timeout=300, files=None,
                          on_elicit=None, on_pending=None):
        """两阶段 Deep Research 流程：
        1. 自动开启 Deep Research 工具并发问，最多等 plan_timeout（默认 180s=3 分钟）生成研究方案；
        2. 检测到『开始研究 / Start research』按钮后自动点击，并最多等 report_timeout（默认 300s=5 分钟）生成最终报告。"""
        self.set_tool("deep-research")
        stage1 = self.ask(
            text,
            timeout=plan_timeout,
            poll=0.8,
            quiet_rounds=2,
            files=files,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )
        clicked = self._click_start_research()
        if clicked != "clicked":
            log.info("未检测到『开始研究』按钮（可能已直接作答或需澄清），直接返回阶段一回复")
            return stage1

        log.info(f"Deep Research 方案已确认，开始等待最终研究报告（上限 {report_timeout}s）...")
        time.sleep(2.0)
        plan_text = (stage1.get("text") or "").strip()
        snap = self._cdp.js(JS_REPLY) or {}
        # 等待报告阶段真正开始生成或文本变化，防止刚点完就用旧 plan_text 收口
        wait_start = time.time()
        while time.time() - wait_start < 15.0:
            st = self._cdp.js(JS_REPLY) or {}
            cur = (st.get("text") or "").strip()
            if st.get("generating") or (cur and cur != plan_text):
                break
            time.sleep(0.8)

        return self._wait_reply_loop(
            base_n=int(snap.get("n", 0)),
            base_id=snap.get("last_id") or "",
            base_text=plan_text,
            timeout=report_timeout,
            poll=1.2,
            quiet_rounds=4,
            seen_new=True,
            t0=time.time(),
            ignore_text=plan_text,
            on_elicit=on_elicit,
            on_pending=on_pending,
        )

    def _wait_reply_loop(self, base_n, base_id, base_text, timeout, poll=0.6,
                         quiet_rounds=2, seen_new=False, t0=None, ignore_text="",
                         on_elicit=None, on_pending=None):
        t0 = t0 or time.time()
        last = ""
        last_imgs = 0
        stable = 0
        last_change_t = t0
        # 2026-12-08 诊断（只读，不参与判定）：记录"最后一次出字"与"停止按钮消失"的时刻
        trc_last_len = -1
        trc_gen = None
        trc_text_stop_t = None
        trc_stop_gone_t = None
        warned_30s = False
        auto_allowed_used = False
        STUCK_FORCE_SECS = 25.0
        # 空轮兜底（2026-12-11）：发出去了但一条回复都没产出时，别枯等到 timeout。
        # 实测 22:29:32 那轮 generating 转 False 后正文仍 0 字，硬等 422s 才报超时，
        # 期间一直占着 CHAT_LOCK，后面消息全被堵住。
        EMPTY_FAIL_SECS = 20.0
        empty_since = None
        # 澄清卡片（人工选择）状态
        deadline = t0 + timeout
        elicit_done = set()      # 已提醒过的卡片指纹，避免同一张反复发
        elicit_round = 0
        pending_card = None
        pending_extended = False
        # 「停止」令牌快照：桥接层 request_stop() 递增 epoch，这里一发现就中断
        epoch0 = STOP["epoch"]
        while True:
            time.sleep(poll)
            if STOP["epoch"] != epoch0:
                self._abort_page()
                raise GeminiStopped("已按「停止」中断本轮")
            try:
                st = self._cdp.js(JS_REPLY) or {}
            except Exception:
                self._reconnect_if_lost()
                continue
            n = int(st.get("n", 0))
            cur = (st.get("text") or "").strip()
            imgs = int(st.get("imgs", 0))
            last_id = st.get("last_id") or ""
            # 2026-12-08 诊断（只读）：出字时刻 / generating 翻转时刻
            _len = len(cur)
            _gen = bool(st.get("generating"))
            if _len != trc_last_len:
                trc_last_len = _len
                trc_text_stop_t = time.time()
            if trc_gen is None:
                trc_gen = _gen
            elif _gen != trc_gen:
                log.info("[ask_trc] generating %s->%s t=+%.1fs len=%d stable=%d stop=%r"
                         % (trc_gen, _gen, time.time() - t0, _len, stable, st.get("stop_label")))
                trc_gen = _gen
                if not _gen and trc_stop_gone_t is None:
                    trc_stop_gone_t = time.time()
            if not warned_30s and time.time() - t0 >= 30:
                warned_30s = True
                log.warning(
                    f"等待回复超过 30s: n={n} base_n={base_n} len={len(cur)} imgs={imgs} "
                    f"generating={bool(st.get('generating'))} stable={stable} seen_new={seen_new}"
                )
            # ---- 澄清问题卡片：绝不自动点，只转人工（序号/取消由飞书下发） ----
            card = None
            try:
                card = self._is_elicitation()
            except Exception:
                card = None
            if card:
                pending_card = card
                fp = card.get("fp") or "?"
                if fp not in elicit_done:
                    elicit_done.add(fp)
                    elicit_round += 1
                    pending_extended = False
                    ELICIT.update({"active": True, "round": elicit_round,
                                   "options": len(card.get("opts") or []),
                                   "multi": bool(card.get("multi")) or bool(card.get("has_submit")),
                                   "answer": None, "cancel": False})
                    log.info("[elicit] 第%d轮澄清卡片: q=%r 选项=%d 多选=%s"
                             % (elicit_round, (card.get("q") or "")[:60],
                                len(card.get("opts") or []), bool(card.get("multi"))))
                    if on_elicit:
                        try:
                            on_elicit(elicit_round, card)
                        except Exception as e:
                            log.warning("[elicit] 通知飞书失败: %s" % e)
                if ELICIT.get("cancel"):
                    r = self._cdp.js(JS_ELICIT_CANCEL)
                    ELICIT.update({"cancel": False, "answer": None, "active": False})
                    log.info("[elicit] 收到「取消」，关闭卡片 -> %r" % r)
                    stable = 0
                    last_change_t = time.time()
                    time.sleep(0.6)
                    continue
                ans = ELICIT.get("answer")
                if ans:
                    r = self._cdp.js(js_elicit_pick(ans))
                    ELICIT["answer"] = None
                    log.info("[elicit] 按飞书指令选择 %s -> %r" % (ans, r))
                    stable = 0
                    last_change_t = time.time()
                    time.sleep(0.8)
                    continue
                # 挂起等人工：不计入收口；timeout 到点先告知「待人工确认」，再延一段
                if time.time() >= deadline:
                    if not pending_extended:
                        pending_extended = True
                        deadline = time.time() + PENDING_CONFIRM_EXTEND
                        log.warning("[elicit] 超过 %ss 仍未收到选择，转「待人工确认」并再等 %ss"
                                    % (timeout, PENDING_CONFIRM_EXTEND))
                        if on_pending:
                            try:
                                on_pending(elicit_round, card)
                            except Exception as e:
                                log.warning("[elicit] 超时提醒发送失败: %s" % e)
                    else:
                        raise GeminiPendingConfirm(
                            "第 %d 轮澄清卡片仍在等人选择，已等满 %ds"
                            % (elicit_round, timeout + PENDING_CONFIRM_EXTEND))
                continue
            if pending_card is not None:
                pending_card = None
                if ELICIT.get("active"):
                    clear_elicit()
                    log.info("[elicit] 卡片已消失（人工已在网页处理或指令已生效），继续等待回复")
            # ---- 空轮兜底：生成已停止、却一条回复都没产出，20 秒后判失败，不再枯等 timeout ----
            if (not seen_new) and (not _gen) and n <= base_n and not cur and imgs == 0 \
                    and trc_stop_gone_t is not None:
                if empty_since is None:
                    empty_since = time.time()
                    log.warning("[ask_empty] 生成已停止但未捕获任何回复，%ds 后判空轮 t=+%.1fs"
                                % (EMPTY_FAIL_SECS, time.time() - t0))
                elif time.time() - empty_since >= EMPTY_FAIL_SECS:
                    log.warning("[ask_empty] 空轮确认 t=+%.1fs n=%d base_n=%d len=0 生成已停 -> 判失败重试"
                                % (time.time() - t0, n, base_n))
                    raise GeminiError("发送后未产生任何回复（空轮）：生成已停止、回复条数未增加、正文为空")
            else:
                empty_since = None
            if time.time() >= deadline:
                break
            if not seen_new:
                if (n > base_n) or (last_id and last_id != base_id) or (cur and cur != base_text):
                    seen_new = True
                else:
                    continue
            try:
                if self._cdp.js(JS_AUTO_ALLOW):
                    log.info("检测到安全确认卡片，已自动点击「允许」继续执行")
                    auto_allowed_used = True
                    stable = 0
                    last_change_t = time.time()
                    time.sleep(0.5)
                    continue
            except Exception:
                pass
            if not cur and not imgs:
                continue   # 新回复已出现但尚无内容（纯思考期）
            if ignore_text and cur == ignore_text and (st.get("generating") or (time.time() - t0) < 20.0):
                continue   # Deep Research 阶段二刚起步，仍在展示旧方案文本，继续等待正式报告
            if cur == last and imgs == last_imgs:
                stable += 1
                eff_quiet = 8 if auto_allowed_used else quiet_rounds
                eff_stuck = 45.0 if auto_allowed_used else STUCK_FORCE_SECS
                normal_done = stable >= eff_quiet and not st.get("generating")
                # 2026-12-16 修：新版 data-turn-status 权威，generating=True 期间（任务/搜索类步骤，
                # 例如「更新新闻」要跑 Google Search + skill，几十秒不刷新正文）静默不代表卡死。
                # 旧版按静默 25s 强行收口 → 收集到空正文 → 掐停生成 → 回飞书「Gemini 返回空内容」。
                force_done = (not st.get("generating")) and (last != "" or last_imgs > 0) \
                             and (time.time() - last_change_t >= eff_stuck)
                if normal_done or force_done:
                    log.info("[ask_done] reason=%s t=+%.1fs 最后出字=+%.1fs stop消失=%s len=%d"
                             % ("force" if (force_done and not normal_done) else "normal",
                                time.time() - t0,
                                (trc_text_stop_t - t0) if trc_text_stop_t else -1.0,
                                ("+%.1fs" % (trc_stop_gone_t - t0)) if trc_stop_gone_t else "未消失",
                                len(cur)))
                    if force_done and not normal_done:
                        log.warning(
                            f"内容静默 {STUCK_FORCE_SECS:.0f}s 触发兜底收口: "
                            f"len={len(cur)} imgs={imgs} generating={bool(st.get('generating'))}"
                        )
                    # 二次确认（2026-12-01 实测）：生图占位 img 会在瞬间满足收口
                    # 条件，成图替换占位时 imgs/text 会再变。等 1.5s 复查。
                    time.sleep(1.5)
                    st2 = self._cdp.js(JS_REPLY) or {}
                    cur2 = (st2.get("text") or "").strip()
                    imgs2 = int(st2.get("imgs", 0))
                    if cur2 != cur or imgs2 != imgs:
                        stable = 0
                        last = cur2
                        last_imgs = imgs2
                        last_change_t = time.time()
                        continue
                    res = self._collect_reply()
                    # 2026-12-16 修：收口瞬间若页面仍显示生成中且一条内容都没取到，不返回空回复，继续等
                    if not (res.get("text") or res.get("images") or res.get("files")) and st2.get("generating"):
                        log.warning("[ask_done] 页面仍显示生成中且暂未取到内容，继续等待（不返回空回复）")
                        stable = 0
                        last_change_t = time.time()
                        continue
                    # 若因停止按钮卡死而强行收口，顺手点一次停止按钮解开前端状态，防止堵住下一轮发送
                    if force_done and st2.get("generating"):
                        try:
                            self._cdp.js(
                                "(() => { const b = document.querySelector('button[aria-label*=\"停止\"], button[aria-label*=\"Stop\"]') "
                                "|| [...document.querySelectorAll('button')].find(x => /^(停止回答|停止|Stop)$/i.test((x.textContent || '').trim())); "
                                "if (b) { b.click(); return 'stopped'; } return 'none'; })()"
                            )
                            log.warning("强制收口后已尝试点击停止按钮释放前端状态")
                        except Exception:
                            pass
                    # 兜底：有图但没抓到（占位未解码完）→ 等重试收集
                    for _ in range(4):
                        if res.get("text") or res.get("images") or res.get("files"):
                            return res
                        if imgs2 <= 0:
                            break
                        time.sleep(4)
                        st2 = self._cdp.js(JS_REPLY) or {}
                        cur2 = (st2.get("text") or "").strip()
                        imgs2 = int(st2.get("imgs", 0))
                        if imgs2 > 0:
                            res = self._collect_reply()
                    return res
            else:
                stable = 0
                last = cur
                last_imgs = imgs
                last_change_t = time.time()
        if last or last_imgs:
            return self._collect_reply()
        raise GeminiError(f"等待回复超时（>{timeout}s），未捕获到任何回复内容")


def _selftest():
    cli = GeminiClient()
    info = cli.is_logged_in()
    print("端口存活:", cli.port_alive())
    print("登录状态:", json.dumps(info, ensure_ascii=False))
    if not info.get("logged_in"):
        print("!! 当前为游客模式：可用但会限流、不保存历史，建议登录后再正式桥接")
    msg = sys.argv[1] if len(sys.argv) > 1 else "只回复两个字：收到"
    files = [a for a in sys.argv[2:] if Path(a).is_file()]
    t0 = time.time()
    print("发送:", msg, "附件:", files)
    ans = cli.ask(msg, files=files or None)
    print(f"[OK] {time.time()-t0:.1f}s")
    print(ans.get("text"))
    for i, d in enumerate(ans.get("images") or []):
        p = Path(__file__).parent / 'tmp' / f'selftest_img_{i}.png'
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(d)
        print(f"  图{i}: {p} ({len(d)} bytes)")
    cli.close()


if __name__ == "__main__":
    _selftest()
