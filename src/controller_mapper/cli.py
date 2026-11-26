from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import math
import sys
from pathlib import Path
from threading import Event

from .backends import DryRunBackend, list_devices, open_coredevice
from .model import Profile
from .runtime import run_mapping
from .xinput import XInputReader, emergency_pressed

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE = ROOT / "profiles" / "nba2k-allstar-mini6-controller-layout.json"


async def doctor() -> dict:
    result: dict = {"python": sys.version.split()[0], "hardware_validated": False}
    try:
        result["pymobiledevice3"] = importlib.metadata.version("pymobiledevice3")
        from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
        from pymobiledevice3.remote.core_device.hid_service import (
            TouchscreenContact, UniversalHIDServiceService, touch_session,
        )
        result["backend_api"] = bool(PreferredRsdTunnel and TouchscreenContact and touch_session
                                     and hasattr(UniversalHIDServiceService, "send_multitouch"))
    except Exception as exc:
        result["backend_error"] = f"{type(exc).__name__}: {exc}"
    try:
        result["controllers"] = [{"index": c.index, "description": c.description} for c in XInputReader.discover()]
    except Exception as exc:
        result["controller_error"] = f"{type(exc).__name__}: {exc}"
    try:
        result["devices"] = await asyncio.wait_for(list_devices(), timeout=8)
    except Exception as exc:
        result["device_error"] = f"{type(exc).__name__}: {exc}"
    return result


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="iPad 手柄映射原型：Windows 读取手柄，CoreDevice 发送触摸。默认模拟。")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("doctor", help="只读检查依赖、手柄和可见设备，不发送触摸")
    probe = sub.add_parser("touch-test", help="提供只观察触点的空白测试页，不控制设备")
    probe.add_argument("--host", default="127.0.0.1", help="iPad 经局域网访问时使用 0.0.0.0")
    probe.add_argument("--port", default=8765, type=int)
    gui = sub.add_parser("gui", help="打开桌面控制面板")
    gui.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    run = sub.add_parser("run", help="运行模拟或明确指定真实输出")
    run.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    run.add_argument("--controller", type=int, choices=range(4), default=0)
    run.add_argument("--live", action="store_true", help="向指定 iPad 发送触摸")
    run.add_argument("--udid", help="真实输出时必填，doctor 可读取")
    run.add_argument("--calibrated", action="store_true", help="确认当前配置坐标和横屏方向已由你校准")
    run.add_argument("--seconds", type=float, default=0, help="自动停止时间，0 表示直到 F8 / Back+Start / Ctrl+C")
    return parser


async def _run(args) -> None:
    profile = Profile.load(args.profile)
    reader = XInputReader(args.controller)
    stop = Event()
    timer = asyncio.get_running_loop().call_later(args.seconds, stop.set) if args.seconds > 0 else None
    last_text = ""

    def status(s):
        nonlocal last_text
        text = f"{s.message} | 触点 {len(s.active)}/5 | 已发送 {s.frames} 帧 | 主机发送 {s.send_ms:.2f}ms | 未采纳 {s.dropped}"
        if text != last_text:
            print(text, flush=True)
            last_text = text

    print("真实输出" if args.live else "模拟模式：不会连接或控制 iPad", flush=True)
    print("F8 或手柄 Back+Start 停止。", flush=True)
    try:
        if args.live:
            async with open_coredevice(args.udid) as backend:
                await run_mapping(profile, reader, backend, stop, status, emergency=emergency_pressed)
        else:
            await run_mapping(profile, reader, DryRunBackend(), stop, status, emergency=emergency_pressed)
    finally:
        if timer:
            timer.cancel()


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            print(json.dumps(asyncio.run(doctor()), indent=2, ensure_ascii=False))
        elif args.command == "touch-test":
            from .touch_probe import serve
            serve(args.host, args.port)
        elif args.command in (None, "gui"):
            from .gui import launch
            launch(getattr(args, "profile", DEFAULT_PROFILE))
        else:
            if not math.isfinite(args.seconds) or args.seconds < 0:
                parser.error("--seconds 必须是非负有限数字")
            if args.live and (not args.udid or not args.calibrated):
                parser.error("真实输出需要 --udid 和 --calibrated；请先在模拟模式校准坐标。")
            asyncio.run(_run(args))
        return 0
    except KeyboardInterrupt:
        print("\n已停止。")
        return 130
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
