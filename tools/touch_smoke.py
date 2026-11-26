"""Capture the iPad or run an explicitly armed, bounded blank-page touch test."""

import argparse
import asyncio
import json
import time
from dataclasses import asdict
from pathlib import Path

from controller_mapper.backends import get_device_info, open_coredevice
from controller_mapper.engine import MappingEngine
from controller_mapper.model import ControllerState, Point, Profile, StickRegion
from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
from pymobiledevice3.remote.core_device.device_info import DeviceInfoService
from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel


async def screenshot(rsd, path):
    async def capture():
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
        from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
        async with DvtProvider(rsd) as dvt:
            async with Screenshot(dvt) as screen:
                return await screen.get_screenshot()
    data = await asyncio.wait_for(capture(), 8)
    path.write_bytes(data)
    print(f"Screenshot: {path}", flush=True)


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    info = await asyncio.wait_for(get_device_info(args.udid), 8)
    if info.get("developer_mode") is not True:
        raise RuntimeError("Developer Mode must be enabled")
    if not args.inject:
        async with PreferredRsdTunnel(serial=args.udid, autopair=False) as rsd:
            await screenshot(rsd, args.output / "before.png")
            if args.display_probe:
                async with DeviceInfoService(rsd) as service:
                    display = await asyncio.wait_for(service.get_display_info(), 8)
                (args.output / "display-info.json").write_text(json.dumps(display, indent=2), encoding="utf-8")
                print(json.dumps({"orientation": display.get("orientation"), "primary": [d for d in display.get("displays", []) if d.get("primary")]}, indent=2), flush=True)
                async with ScreenCaptureService(rsd) as screen:
                    data = await asyncio.wait_for(screen.capture_screenshot(), 8)
                (args.output / "before-coredevice.png").write_bytes(data["image"])
                print("Alternate CoreDevice screenshot saved", flush=True)
        return
    mapping = {"a": Point(.65, .68)} if args.fingers == 2 else {
        "a": Point(.45, .5), "b": Point(.65, .5), "x": Point(.45, .72), "y": Point(.65, .72),
    }
    profile = Profile("Blank page touch verification", StickRegion(Point(.25, .65), Point(.07, .10)), mapping, orientation=args.orientation)
    engine = MappingEngine(profile)
    receipt = {"device": info, "requested_fingers": args.fingers, "dispatches": [], "screenshots": [], "visual_result": "pending inspection"}

    async with open_coredevice(args.udid) as backend:
        async def send(state):
            frame = engine.update(state, time.monotonic())
            if frame is not None:
                started = time.perf_counter()
                await backend.send(frame)
                receipt["dispatches"].append({"contacts": [asdict(c) for c in frame], "host_send_ms": (time.perf_counter() - started)*1000})

        async def capture(name, expected):
            path = args.output / f"{name}.png"
            await screenshot(backend.service.rsd, path)
            receipt["screenshots"].append({"path": str(path), "expected_fingers": expected})

        try:
            await capture("before", 0)
            await send(ControllerState(lx=.5, buttons=frozenset(mapping)))
            for index in range(10):
                await asyncio.sleep(.025)
                await send(ControllerState(lx=.5 + index*.03, buttons=frozenset(mapping)))
            await capture("held", args.fingers)
            await asyncio.sleep(.25)
            await send(ControllerState(lx=.77))
            await asyncio.sleep(.15)
            await capture("one-finger", 1)
            await send(ControllerState())
            await asyncio.sleep(.2)
            await capture("released", 0)
            receipt["dispatch_complete"] = True
        finally:
            release = engine.release_all()
            if release:
                await backend.send(release)
            (args.output / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Dispatch sequence finished; inspect held/one-finger/released screenshots before claiming success.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--udid", required=True)
    parser.add_argument("--output", type=Path, default=Path("artifacts/touch-smoke"))
    parser.add_argument("--inject", action="store_true")
    parser.add_argument("--test-page-ready", action="store_true")
    parser.add_argument("--display-probe", action="store_true", help="also inspect display metadata and a DVT screenshot; no touches")
    parser.add_argument("--fingers", type=int, choices=(2, 5), default=2)
    parser.add_argument("--orientation", choices=("portrait", "landscape-left", "landscape-right"), default="landscape-left")
    args = parser.parse_args()
    if args.inject and not args.test_page_ready:
        parser.error("--inject requires --test-page-ready; keep the blank test page foregrounded")
    asyncio.run(asyncio.wait_for(run(args), 50))


if __name__ == "__main__":
    main()
