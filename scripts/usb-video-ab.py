"""Measure the real USB video pipeline for an LTRP A/B run.

This opens only the USB screen stream: it does not create HID, send touches,
or start the Electron UI. Requires a connected, unlocked, trusted iPad with
developer mode enabled. Run it while no other mapping session is active.

Example:

    .venv/Scripts/python.exe scripts/usb-video-ab.py --udid <UDID> --both --seconds 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time

from controller_mapper.usb_media import CoreDeviceMediaSession


async def measure(udid: str, quality: str, seconds: float, ltrp: bool) -> dict:
    os.environ["CM_USB_LTRP"] = "1" if ltrp else "0"
    frames = 0
    first_frame = None
    error = None

    def on_frame(metadata, _data):
        nonlocal frames, first_frame
        frames += 1
        if first_frame is None:
            first_frame = {
                "width": metadata.get("width"), "height": metadata.get("height"),
                "hwaccel": metadata.get("hwaccel"), "scaled": metadata.get("scaled"),
            }

    def on_error(exc):
        nonlocal error
        error = error or f"{type(exc).__name__}: {exc}"

    started = time.monotonic()
    session = CoreDeviceMediaSession(udid, on_frame, on_error)
    session.set_video(True, quality)
    try:
        await session.__aenter__()
        while time.monotonic() - started < seconds:
            await asyncio.sleep(0.25)
            if error:
                break
        elapsed = max(0.001, time.monotonic() - started)
        snapshot = session.pipeline_snapshot()
        snapshot["receive_hz"] = round(frames / elapsed, 1)
    finally:
        await session.__aexit__(None, None, None)
    return {
        "ltrp": ltrp, "quality": quality, "seconds": round(elapsed, 1),
        "frames": frames, "first_frame": first_frame, "error": error,
        "pipeline": snapshot,
    }


async def main_async(args) -> int:
    settings = [True, False] if args.both else [args.ltrp]
    results = []
    for index, ltrp in enumerate(settings):
        if index:
            await asyncio.sleep(5)
        try:
            results.append(await measure(args.udid, args.quality, args.seconds, ltrp))
        except Exception as exc:
            results.append({"ltrp": ltrp, "error": f"{type(exc).__name__}: {exc}"})
        print(json.dumps(results[-1], ensure_ascii=False, indent=2), flush=True)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(results, handle, ensure_ascii=False, indent=2)
    return 0 if all(not item.get("error") for item in results) else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--udid", required=True)
    parser.add_argument("--quality", choices=("sharp", "balanced"), default="sharp")
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--both", action="store_true", help="run LTRP on and off sequentially")
    parser.add_argument("--ltrp", type=lambda value: value in ("1", "true", "on"),
                        default=False, help="single run: 1/0, used without --both")
    parser.add_argument("--output", help="optional JSON output path")
    args = parser.parse_args()
    if args.seconds < 5:
        parser.error("seconds must be at least 5")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
