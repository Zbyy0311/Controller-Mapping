"""Offline HEVC decode benchmark for the USB screen pipeline.

Generates a synthetic motion clip with libx265, then runs the same
``HevcDecoder`` used by the USB mirror path in software and, when available,
hardware modes. No iPad, USB device or driver is opened.

Run from the project root, for example:

    .venv/Scripts/python.exe scripts/bench-hevc-decode.py --width 2266 --height 1488
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import time
from fractions import Fraction

import av

from controller_mapper.usb_media import HevcDecoder


def split_annex_b(data: bytes) -> list[bytes]:
    starts: list[tuple[int, int]] = []
    index = 0
    while True:
        found = data.find(b"\x00\x00\x01", index)
        if found < 0:
            break
        begin = found + 3
        if found > 0 and data[found - 1] == 0:
            begin = found + 3
        starts.append((found, begin))
        index = begin
    nals = []
    for position, (_, begin) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(data)
        nal = data[begin:end].rstrip(b"\x00")
        if nal:
            nals.append(nal)
    return nals


def to_length_prefixed(annex_b: bytes, keyframe: bool) -> bytes:
    body = b"".join(struct.pack(">I", len(nal)) + nal for nal in split_annex_b(annex_b))
    return struct.pack(">I", len(body) + 1) + bytes([0 if keyframe else 1]) + body


def synthetic_frame(width: int, height: int, index: int) -> av.VideoFrame:
    """A moving high-contrast band keeps P-frames non-trivial without numpy."""
    frame = av.VideoFrame(width, height, "yuv420p")
    block = 64
    phase = (index * 8) % (block * 2)
    row = bytearray(width)
    for x in range(width):
        value = 32 if ((x + phase) // block) % 2 == 0 else 224
        row[x] = value
    chroma_width = (width + 1) // 2
    chroma = bytes([128]) * chroma_width

    def fill(plane, payload: bytes) -> None:
        padding = bytes(max(0, plane.line_size - len(payload)))
        plane.update((payload + padding) * plane.height)

    fill(frame.planes[0], bytes(row))
    fill(frame.planes[1], chroma)
    fill(frame.planes[2], chroma)
    return frame


def encode_clip(width: int, height: int, frames: int) -> list[bytes]:
    encoder = av.CodecContext.create("libx265", "w")
    encoder.width, encoder.height = width, height
    encoder.pix_fmt = "yuv420p"
    encoder.time_base = Fraction(1, 60)
    encoder.framerate = Fraction(60, 1)
    encoder.options = {
        "preset": "ultrafast",
        "x265-params": "log-level=error:keyint=60:min-keyint=60:bframes=0:scenecut=0",
    }
    messages: list[bytes] = []
    for index in range(frames):
        for packet in encoder.encode(synthetic_frame(width, height, index)):
            messages.append(to_length_prefixed(bytes(packet), bool(packet.is_keyframe)))
    for packet in encoder.encode(None):
        messages.append(to_length_prefixed(bytes(packet), bool(packet.is_keyframe)))
    if not messages:
        raise RuntimeError("libx265 produced no packets")
    return messages


def summarize(values: list[float]) -> dict:
    if not values:
        return {"samples": 0, "p50": None, "p95": None, "max": None}
    ordered = sorted(values)

    def pct(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower), 3)

    return {"samples": len(values), "p50": pct(0.5), "p95": pct(0.95), "max": round(ordered[-1], 3)}


def run_decoder(messages: list[bytes], width: int, height: int, hwaccel: str | None) -> dict:
    previous = os.environ.get("CM_USB_HWACCEL")
    if hwaccel is None:
        os.environ.pop("CM_USB_HWACCEL", None)
    else:
        os.environ["CM_USB_HWACCEL"] = hwaccel
    try:
        decoder = HevcDecoder()
        decoder.prepare()
        stages: dict[str, list[float]] = {name: [] for name in
            ("annexb_ms", "init_ms", "decode_ms", "rotate_ms", "reformat_ms", "copy_ms", "total_ms")}
        wall: list[float] = []
        decoded = 0
        reported_hw = None
        for index, message in enumerate(messages):
            started = time.perf_counter()
            result = decoder.decode(message, reset=index == 0, quality="sharp",
                                    display_size=(width, height))
            wall.append((time.perf_counter() - started) * 1000.0)
            if result is None:
                continue
            metadata, _ = result
            decoded += 1
            reported_hw = metadata.get("hwaccel") or reported_hw
            for name in stages:
                value = (metadata.get("timings") or {}).get(name)
                if isinstance(value, (int, float)):
                    stages[name].append(float(value))
        return {
            "requested": hwaccel or "software",
            "reported_hwaccel": reported_hw,
            "decoded_frames": decoded,
            "decode_hz": round(decoded * 1000.0 / sum(wall), 1) if sum(wall) > 0 else None,
            "wall_ms": summarize(wall),
            **{name: summarize(values) for name, values in stages.items()},
        }
    finally:
        if previous is None:
            os.environ.pop("CM_USB_HWACCEL", None)
        else:
            os.environ["CM_USB_HWACCEL"] = previous


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--frames", type=int, default=60)
    parser.add_argument("--hwaccel", nargs="*", default=["d3d11va", "dxva2", "cuda"],
                        help="hardware device names to try; pass none to run software only")
    args = parser.parse_args()
    if args.width < 2 or args.height < 2 or args.width % 2 or args.height % 2 or args.frames < 3:
        parser.error("dimensions must be even and at least 2; frames must be at least 3")
    started = time.perf_counter()
    messages = encode_clip(args.width, args.height, args.frames)
    encode_ms = (time.perf_counter() - started) * 1000.0
    results = [run_decoder(messages, args.width, args.height, None)]
    for name in args.hwaccel:
        try:
            results.append(run_decoder(messages, args.width, args.height, name))
        except Exception as exc:  # one unavailable device must not hide the others
            results.append({"requested": name, "error": f"{type(exc).__name__}: {exc}"})
    print(json.dumps({
        "width": args.width, "height": args.height, "frames": args.frames,
        "encode_ms": round(encode_ms, 1), "results": results,
        "note": "Synthetic clip; use a real USB capture for acceptance. init_ms and the first frames include decoder setup.",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
