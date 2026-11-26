"""Compare shoulder-first and stick-first touch sequences in the training scene."""

import argparse
import asyncio
import json
import time
from dataclasses import asdict
from pathlib import Path

from controller_mapper.backends import open_coredevice
from controller_mapper.engine import MappingEngine
from controller_mapper.model import ControllerState, Profile
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    profile = Profile.load(args.profile)
    engine = MappingEngine(profile)
    receipt = {"profile": str(args.profile), "button": args.button, "synthetic_controller_states": True, "phases": []}
    shoulder = frozenset({args.button})
    phases = [
        ("neutral-before", ControllerState(), .2),
        ("shoulder-only", ControllerState(buttons=shoulder), .4),
        ("shoulder-first-right", ControllerState(buttons=shoulder, lx=.65), .8),
        ("shoulder-first-up", ControllerState(buttons=shoulder, ly=-.65), .8),
        ("shoulder-released-stick", ControllerState(ly=-.65), .5),
        ("neutral-between", ControllerState(), .3),
        ("stick-only", ControllerState(lx=-.65), .5),
        ("stick-first-shoulder", ControllerState(lx=-.65, buttons=shoulder), .8),
        ("stick-first-down", ControllerState(ly=.65, buttons=shoulder), .8),
        ("neutral-after", ControllerState(), .2),
    ]
    async with open_coredevice(args.udid) as backend:
        try:
            async with DvtProvider(backend.service.rsd) as dvt:
                async with Screenshot(dvt) as screen:
                    for name, state, duration in phases:
                        frames = []
                        until = time.monotonic() + duration
                        while time.monotonic() < until:
                            started = time.monotonic()
                            frame = engine.update(state, started)
                            if frame is not None:
                                await backend.send(frame)
                                frames.append([asdict(c) for c in frame])
                            await asyncio.sleep(max(0, 1/60-(time.monotonic()-started)))
                        path = args.output / f"{name}.png"
                        path.write_bytes(await asyncio.wait_for(screen.get_screenshot(), 5))
                        receipt["phases"].append({"name": name, "state": {**asdict(state), "buttons": sorted(state.buttons)}, "frames": frames, "screenshot": str(path)})
                        print(f"{name}: {len(frames)} frames", flush=True)
            receipt["completed"] = True
        finally:
            release = engine.release_all()
            if release:
                await backend.send(release)
            (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--udid", required=True)
    parser.add_argument("--profile", type=Path, default=Path("profiles/nba2k-allstar-mini6-controller-layout.json"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/shoulder-combo-before"))
    parser.add_argument("--button", choices=("lb", "rb"), default="lb")
    parser.add_argument("--training-ready", action="store_true")
    args = parser.parse_args()
    if not args.training_ready:
        parser.error("requires --training-ready; stop the other mapper and keep training foregrounded")
    asyncio.run(asyncio.wait_for(run(args), 50))


if __name__ == "__main__":
    main()
