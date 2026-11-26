"""Bounded live controller test with local receipts; no generated game actions."""

import argparse
import asyncio
import contextlib
import json
import statistics
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from threading import Event

from controller_mapper.backends import open_coredevice
from controller_mapper.model import Profile
from controller_mapper.runtime import run_mapping
from controller_mapper.xinput import XInputReader, emergency_pressed
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    profile = Profile.load(args.profile)
    source = XInputReader(args.controller)
    if not source.read().connected:
        raise RuntimeError("XInput controller not connected")
    stop = Event()
    counts = Counter()
    combinations = Counter()
    left_ranges = Counter()
    left_extrema = {"min_lx": 0.0, "max_lx": 0.0, "min_ly": 0.0, "max_ly": 0.0, "max_radial": 0.0}
    snapshots = []
    send_times = []
    max_contacts = 0
    samples = 0
    sent_frames = 0
    started = time.monotonic()
    status_printed = 0
    receipt = {"profile": str(args.profile), "duration_limit_seconds": args.seconds, "hardware_validated": False}
    first_input = asyncio.Event()
    neutral_seen = False
    duration_timer = None
    trace_path = args.output / "input-output.jsonl"
    trace_stream = trace_path.open("w", encoding="utf-8", buffering=65536) if args.trace else None

    def trace(kind, **fields):
        if trace_stream:
            trace_stream.write(json.dumps({"kind": kind, "t": time.monotonic()-started, **fields}, separators=(",", ":"))+"\n")

    class Reader:
        def read(self):
            nonlocal samples, neutral_seen, duration_timer
            state = source.read()
            samples += 1
            trace("sample", sample=samples, state={**asdict(state), "buttons": sorted(state.buttons)})
            active = sorted(state.buttons)
            left_magnitude = (state.lx**2 + state.ly**2)**.5
            left_extrema["min_lx"] = min(left_extrema["min_lx"], state.lx)
            left_extrema["max_lx"] = max(left_extrema["max_lx"], state.lx)
            left_extrema["min_ly"] = min(left_extrema["min_ly"], state.ly)
            left_extrema["max_ly"] = max(left_extrema["max_ly"], state.ly)
            left_extrema["max_radial"] = max(left_extrema["max_radial"], min(left_magnitude, 1))
            band = "neutral" if left_magnitude <= profile.deadzone else "low" if left_magnitude < .5 else "medium" if left_magnitude < .9 else "full"
            left_ranges.update([band])
            if left_magnitude > profile.deadzone:
                active.append("left_stick")
            if (state.rx**2 + state.ry**2)**.5 > profile.deadzone:
                active.append("right_stick")
            if state.lt >= profile.threshold:
                active.append("lt")
            if state.rt >= profile.threshold:
                active.append("rt")
            if not active:
                neutral_seen = True
            if neutral_seen and active and not first_input.is_set():
                first_input.set()
                receipt["first_input_seconds"] = round(time.monotonic()-started,3)
                if args.wait_for_input:
                    duration_timer = asyncio.get_running_loop().call_later(args.seconds,stop.set)
                    print(f"INPUT DETECTED: {args.seconds}s of testing starts now.",flush=True)
            counts.update(active)
            if active:
                combinations.update(["+".join(sorted(active))])
            return state

    try:
        async with open_coredevice(args.udid) as backend:
            started = time.monotonic()
            timer = asyncio.get_running_loop().call_later(180 if args.wait_for_input else args.seconds, stop.set)

            class Backend:
                async def send(self, contacts):
                    nonlocal sent_frames
                    before = time.perf_counter()
                    await backend.send(contacts)
                    trace("frame", sample=samples, contacts=[asdict(c) for c in contacts])
                    send_times.append((time.perf_counter() - before) * 1000)
                    sent_frames += 1

            def status(value):
                nonlocal max_contacts, status_printed
                max_contacts = max(max_contacts, len(value.active))
                if time.monotonic() - status_printed >= 5:
                    print(f"{time.monotonic()-started:.1f}s | {value.message} | active={len(value.active)} | frames={value.frames}", flush=True)
                    status_printed = time.monotonic()

            async def capture():
                try:
                    if args.wait_for_input:
                        await first_input.wait()
                    async with DvtProvider(backend.service.rsd) as dvt:
                        async with Screenshot(dvt) as screen:
                            for index in range(1, 11 if args.wait_for_input else 6):
                                await asyncio.sleep(1.0 if args.wait_for_input else args.seconds/6)
                                if stop.is_set():
                                    return
                                path = args.output / f"frame-{index}.png"
                                data = await asyncio.wait_for(screen.get_screenshot(), 5)
                                path.write_bytes(data)
                                snapshots.append(str(path))
                                print(f"Captured {path.name}", flush=True)
                except Exception as exc:
                    receipt["screenshot_error"] = f"{type(exc).__name__}: {exc}"

            capture_task = asyncio.create_task(capture())
            try:
                print(f"LIVE READY: {'waiting for neutral then input; ' if args.wait_for_input else ''}{args.seconds}s. F8 or Back+Start stops. Release controls before testing.", flush=True)
                await run_mapping(profile, Reader(), Backend(), stop, status, emergency=emergency_pressed)
                receipt["runtime_completed_and_release_attempted"] = True
            finally:
                stop.set()
                timer.cancel()
                if duration_timer:
                    duration_timer.cancel()
                capture_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await capture_task
    except BaseException as exc:
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        receipt.update({
            "elapsed_seconds": round(time.monotonic()-started, 2),
            "controller_samples": samples,
            "active_input_sample_counts": dict(counts),
            "input_combinations": dict(combinations),
            "left_stick_range_samples": dict(left_ranges),
            "left_stick_extrema": left_extrema,
            "max_sampled_contacts": max_contacts,
            "sent_frames": sent_frames,
            "median_host_send_ms": round(statistics.median(send_times), 3) if send_times else None,
            "max_host_send_ms": round(max(send_times), 3) if send_times else None,
            "screenshots": snapshots,
            "game_result": "requires screenshot inspection and user feedback",
            "input_output_trace": str(trace_path) if args.trace else None,
        })
        (args.output / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        if trace_stream:
            trace_stream.close()
        print(json.dumps(receipt, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--udid", required=True)
    parser.add_argument("--controller", type=int, choices=range(4), default=0)
    parser.add_argument("--profile", type=Path, default=Path("profiles/nba2k-allstar-mini6-controller-layout.json"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/game-playtest"))
    parser.add_argument("--seconds", type=int, choices=range(5, 181), default=60)
    parser.add_argument("--training-ready", action="store_true")
    parser.add_argument("--trace", action="store_true", help="record each raw sample and outgoing contact frame locally")
    parser.add_argument("--wait-for-input", action="store_true", help="allow up to 180s to begin; run duration starts after a neutral state and first input")
    args = parser.parse_args()
    if not args.training_ready:
        parser.error("requires --training-ready and the actual game training page")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
