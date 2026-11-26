"""Bounded packaged native-video/shared-mux check; never opens HID or sends touches."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
UDID = "00008110-00123D090285401E"
BACKEND = ROOT / "release/0.5.9/win-unpacked/resources/backend/mapper-backend.exe"


async def check_video():
    sys.path.insert(0, str(ROOT / "src"))
    from controller_mapper import native_usb
    native_usb.worker_command = lambda udid: [str(BACKEND), "--native-usb-worker", "--udid", udid]
    frame_times, failures, dimensions = [], [], []

    def frame(metadata, _pixels):
        frame_times.append(time.monotonic())
        dimensions[:] = [metadata["width"], metadata["height"]]

    capture = native_usb.NativeUsbCapture(UDID, frame, lambda error: failures.append(str(error)))
    shared = False
    try:
        await capture.start()
        shared = bool(capture.mux_endpoint)
        await asyncio.sleep(5)
    except Exception as error:
        failures.append(str(error))
    finally:
        try:
            await capture.close()
        except Exception as error:
            failures.append("cleanup: " + str(error))
    seconds = frame_times[-1] - frame_times[0] if len(frame_times) > 1 else 0
    return {"version": "0.5.9", "udid": UDID, "frames": len(frame_times),
            "observedFps": (len(frame_times) - 1) / seconds if seconds else None,
            "dimensions": dimensions, "sharedMuxReady": shared,
            "videoPassed": bool(frame_times) and not failures, "errors": failures,
            "touchesSent": False, "hidOpened": False,
            "driverChangedByThisCheck": False, "deviceLatencyMeasured": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-video-check", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.execute_video_check:
        parser.error("Video activation requires explicit --execute-video-check after driver confirmation")
    if not BACKEND.is_file():
        parser.error("Verified 0.5.9 package is missing")
    result = asyncio.run(check_video())
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["videoPassed"] and result["sharedMuxReady"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
