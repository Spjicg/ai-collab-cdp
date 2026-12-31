#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Collab 本地轻量 Gemini CDP 自动收发器（去飞书版）

用法：
  检查独立 Chrome (127.0.0.1:9400) 与登录状态：
    python ask_gemini_cdp.py --status

  发送 Markdown 提示词文件并把回复落盘：
    python ask_gemini_cdp.py --in D:\\AI-Collab\\Proj\\2026-12-30\\01-to-gemini.md --out D:\\AI-Collab\\Proj\\2026-12-30\\01-from-gemini.md --new-chat
"""

import argparse
import json
import sys
import time
from pathlib import Path

from gemini_cdp import CDP_PORT, GeminiClient, GeminiError, ensure_chrome_cdp


def _ensure_ready_chrome(auto_launch: bool, target_url: str | None = None) -> tuple[bool, str | None]:
    if not auto_launch:
        return False, None
    launched, alive, err = ensure_chrome_cdp(
        port=CDP_PORT,
        initial_url=(target_url or "").strip() or "https://gemini.google.com/app",
    )
    if not alive and err:
        return launched, err
    return launched, None


def cmd_status(target_url: str | None = None, auto_launch: bool = True) -> int:
    launched, launch_err = _ensure_ready_chrome(auto_launch=auto_launch, target_url=target_url)
    if launch_err:
        print(json.dumps({
            "ready": False,
            "port_alive": False,
            "auto_launched": launched,
            "reason": launch_err,
        }, ensure_ascii=False))
        return 2

    try:
        cli = GeminiClient(connect_timeout=3.0, target_url=target_url)
    except Exception as exc:
        print(json.dumps({
            "ready": False,
            "auto_launched": launched,
            "reason": str(exc),
        }, ensure_ascii=False))
        return 2

    try:
        login_info = cli.is_logged_in()
        logged_in = bool(login_info.get("logged_in"))
        print(json.dumps({
            "ready": logged_in,
            "port_alive": cli.port_alive(),
            "logged_in": logged_in,
            "auto_launched": launched,
            "chat_url": cli.current_url(),
            "detail": login_info,
        }, ensure_ascii=False))
        return 0 if logged_in else 3
    finally:
        cli.close()


def cmd_history(args: argparse.Namespace) -> int:
    _, launch_err = _ensure_ready_chrome(auto_launch=not args.no_auto_launch, target_url=args.url)
    if launch_err:
        print(f"[ERROR] {launch_err}", file=sys.stderr)
        return 2
    cli = GeminiClient(connect_timeout=5.0, target_url=args.url)
    try:
        login_info = cli.is_logged_in()
        if not login_info.get("logged_in") and not args.allow_guest:
            print("[ERROR] Chrome 已连接但尚未登录 Google 账号。", file=sys.stderr)
            return 3
        turns = cli.read_history(last_n=args.last)
        chat_url = cli.current_url()
    finally:
        cli.close()

    lines = [f"<!-- Gemini History Sync | last={args.last} | chat_url={chat_url} -->\n"]
    for item in turns:
        lines.append(f"## Turn {item['turn']}\n")
        if item["user"]:
            lines.append(f"### 用户\n{item['user']}\n")
        lines.append(f"### Gemini\n{item['model']}\n")
    content = "\n".join(lines).strip() + "\n"

    if args.output:
        out_path = Path(args.output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        print(json.dumps({
            "ok": True,
            "out": str(out_path),
            "chat_url": chat_url,
            "turns": len(turns),
            "chars": len(content),
        }, ensure_ascii=False))
    else:
        print(content)
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    in_path = Path(args.input).resolve()
    out_path = Path(args.output).resolve()

    if not in_path.is_file():
        print(f"[ERROR] 输入文件不存在: {in_path}", file=sys.stderr)
        return 1

    prompt_text = in_path.read_text(encoding="utf-8").strip()
    if not prompt_text and not args.files:
        print(f"[ERROR] 输入文件为空: {in_path}", file=sys.stderr)
        return 1

    files = []
    for f in (args.files or []):
        fp = Path(f).resolve()
        if not fp.is_file():
            print(f"[ERROR] 附件不存在: {fp}", file=sys.stderr)
            return 1
        files.append(str(fp))

    t0 = time.time()
    target_url = None if args.new_chat else args.url
    _, launch_err = _ensure_ready_chrome(
        auto_launch=not args.no_auto_launch,
        target_url=target_url or "https://gemini.google.com/app",
    )
    if launch_err:
        print(f"[ERROR] {launch_err}", file=sys.stderr)
        return 2
    cli = GeminiClient(connect_timeout=5.0, target_url=target_url)
    final_url = ""
    try:
        login_info = cli.is_logged_in()
        if not login_info.get("logged_in") and not args.allow_guest:
            print("[ERROR] Chrome 已连接但尚未登录 Google 账号，请先在独立 Chrome 窗口手动登录后重试。", file=sys.stderr)
            return 3

        if args.new_chat:
            cli.new_chat()

        if args.model:
            cli.set_model(args.model)
        if args.thinking:
            cli.set_thinking(args.thinking)

        tool_norm = (args.tool or "").strip().lower()
        is_dr = tool_norm in ("deep-research", "deep_research", "research", "dr")
        if is_dr:
            res = cli.ask_deep_research(
                prompt_text,
                plan_timeout=args.plan_timeout,
                report_timeout=args.report_timeout,
                files=files or None,
            )
        else:
            if args.tool:
                cli.set_tool(args.tool)
            res = cli.ask(
                prompt_text,
                timeout=args.timeout,
                files=files or None,
            )
        final_url = cli.current_url()
    except GeminiError as exc:
        print(f"[ERROR] CDP 执行失败: {exc}", file=sys.stderr)
        return 4
    finally:
        cli.close()

    reply_md = (res.get("text") or "").strip()
    images = res.get("images") or []

    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        f"<!-- Generated via local Gemini CDP | elapsed={time.time() - t0:.1f}s "
        f"| source={in_path.name} | chat_url={final_url} -->\n\n"
    )
    saved_imgs = []
    for idx, img_bytes in enumerate(images):
        img_path = out_path.with_name(f"{out_path.stem}_img_{idx}.png")
        img_path.write_bytes(img_bytes)
        saved_imgs.append(str(img_path))

    body = reply_md
    if saved_imgs:
        img_section = "\n\n## 附带生成图片\n" + "\n".join(f"- `{p}`" for p in saved_imgs)
        body = (body + img_section).strip()

    out_path.write_text(header + body + "\n", encoding="utf-8")

    # 只打印精简元数据摘要，避免整篇长文灌入主控上下文
    print(json.dumps({
        "ok": True,
        "out": str(out_path),
        "chat_url": final_url,
        "chars": len(reply_md),
        "images": len(saved_imgs),
        "elapsed_sec": round(time.time() - t0, 1),
    }, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Collab 本地 Gemini CDP 收发器")
    parser.add_argument("--status", action="store_true", help="检查独立 Chrome CDP 与登录状态")
    parser.add_argument("--history", action="store_true", help="只读同步最近 N 轮对话（不发送新消息）")
    parser.add_argument("--last", type=int, default=4, help="配合 --history 使用，读取最近几轮对话（默认 4）")
    parser.add_argument("--url", help="指定要续聊的 Gemini 对话 URL（用于按项目绑定同一对话框）")
    parser.add_argument("--in", dest="input", help="输入提示词 Markdown 文件路径 (如 01-to-gemini.md)")
    parser.add_argument("--out", dest="output", help="输出回复 Markdown 文件路径 (如 01-from-gemini.md)")
    parser.add_argument("--new-chat", action="store_true", help="发送前先在 Gemini 开启新对话")
    parser.add_argument("--timeout", type=int, default=240, help="等待网页回复超时秒数（默认 240）")
    parser.add_argument("--model", help="可选：切换模型档位 (auto / helium / neon / carbon)")
    parser.add_argument("--thinking", help="可选：切换思考等级 (low/低 / medium/中 / high/高)")
    parser.add_argument("--tool", help="可选：开启工具开关 (deep-research / banana / canvas / search / video / music / learning)")
    parser.add_argument("--plan-timeout", type=int, default=180, help="Deep Research 阶段一等待生成研究方案的超时秒数（默认 180=3分钟）")
    parser.add_argument("--report-timeout", type=int, default=300, help="Deep Research 阶段二等待生成最终报告的超时秒数（默认 300=5分钟）")
    parser.add_argument("--files", nargs="*", help="可选本地附件路径列表")
    parser.add_argument("--allow-guest", action="store_true", help="允许未登录游客模式（默认禁止）")
    parser.add_argument("--no-auto-launch", action="store_true", help="端口未启动时不自动拉起独立 Chrome（仅被动检测）")
    args = parser.parse_args()

    if args.status:
        return cmd_status(args.url, auto_launch=not args.no_auto_launch)

    if args.history:
        return cmd_history(args)

    if not args.input or not args.output:
        parser.print_help()
        return 1

    return cmd_ask(args)


if __name__ == "__main__":
    raise SystemExit(main())
