"""One producer and one sender: current frames only, never a growing input queue."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from math import fsum
from threading import Event
from typing import Protocol

from .backends import TouchBackend
from .engine import MappingEngine
from .model import ControllerState, Profile


class InputReader(Protocol):
    def read(self) -> ControllerState: ...


@dataclass(frozen=True)
class RuntimeStatus:
    """Runtime counters plus host-observed latency summaries, never device latency."""

    connected: bool
    active: tuple
    dropped: tuple
    frames: int
    send_ms: float
    interval_ms: float
    message: str
    latency: dict[str, object] | None = None


def _percentile_summary(values: deque[float]) -> dict[str, float | None]:
    """Summarize one bounded sample window with linearly interpolated percentiles."""
    if not values:
        return {"p50": None, "p95": None, "max": None}

    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)

    return {
        "p50": percentile(0.50),
        "p95": percentile(0.95),
        "max": ordered[-1],
    }


def _latency_snapshot(
    intervals: deque[float], sends: deque[float], processing: deque[float]
) -> dict[str, object]:
    interval_summary = _percentile_summary(intervals)
    average_interval = fsum(intervals) / len(intervals) if intervals else None
    return {
        "samples": len(intervals),
        "sample_interval_ms": interval_summary,
        "send_ms": _percentile_summary(sends),
        "host_processing_ms": _percentile_summary(processing),
        "sample_hz": None if not average_interval or average_interval <= 0 else 1000.0 / average_interval,
        # Estimated polling wait assumes input arrives uniformly within an observed poll interval.
        "sample_wait_estimate_ms": None if average_interval is None else average_interval / 2.0,
    }


@contextlib.contextmanager
def _mapping_timer_resolution():
    """Request precise Windows waits only for the lifetime of a mapping run."""
    winmm = None
    requested = False
    if sys.platform == "win32":
        try:
            winmm = ctypes.WinDLL("winmm")
            for function in (winmm.timeBeginPeriod, winmm.timeEndPeriod):
                function.argtypes = [ctypes.c_uint]
                function.restype = ctypes.c_uint
            requested = winmm.timeBeginPeriod(1) == 0
        except (AttributeError, OSError):
            # An unavailable timer API must not prevent stop/release handling.
            pass
    try:
        yield
    finally:
        if requested:
            winmm.timeEndPeriod(1)


async def run_mapping(
    profile: Profile,
    reader: InputReader,
    backend: TouchBackend,
    stop: Event,
    on_status: Callable[[RuntimeStatus], None] = lambda status: None,
    *,
    require_neutral: bool = True,
    emergency: Callable[[], bool] = lambda: False,
    reset_touches: Event | None = None,
    stick_settle_ms: float = 0.0,
) -> None:
    with _mapping_timer_resolution():
        await _run_mapping_loop(
            profile, reader, backend, stop, on_status,
            require_neutral=require_neutral, emergency=emergency,
            reset_touches=reset_touches, stick_settle_ms=stick_settle_ms,
        )


async def _run_mapping_loop(
    profile: Profile,
    reader: InputReader,
    backend: TouchBackend,
    stop: Event,
    on_status: Callable[[RuntimeStatus], None] = lambda status: None,
    *,
    require_neutral: bool = True,
    emergency: Callable[[], bool] = lambda: False,
    reset_touches: Event | None = None,
    stick_settle_ms: float = 0.0,
) -> None:
    engine = MappingEngine(profile, stick_settle_ms=stick_settle_ms)
    period = 1.0 / profile.poll_hz
    frames = 0
    ready = not require_neutral
    started = False
    last_status = 0.0
    previous_tick = time.monotonic()
    next_tick = previous_tick
    last_poll_tick: float | None = None
    send_ms = 0.0
    poll_intervals: deque[float] = deque(maxlen=600)
    send_durations: deque[float] = deque(maxlen=600)
    host_processing_durations: deque[float] = deque(maxlen=600)
    try:
        while not stop.is_set():
            tick = time.monotonic()
            if last_poll_tick is not None:
                poll_intervals.append((tick - last_poll_tick) * 1000.0)
            last_poll_tick = tick
            state = reader.read()
            read_completed = time.perf_counter()
            if emergency() or {"start", "back"} <= state.buttons:
                stop.set()
                break
            if not state.connected:
                on_status(RuntimeStatus(
                    False, (), (), frames, send_ms, 0,
                    "手柄断开，停止映射并释放触点。",
                    latency=_latency_snapshot(poll_intervals, send_durations, host_processing_durations),
                ))
                raise ConnectionError("手柄未连接，或连接中断。请使用 PC/XInput 模式连接电脑。")
            if reset_touches is not None and reset_touches.is_set():
                reset_touches.clear()
                release = engine.release_all()
                if release:
                    await backend.send(release)
                    frames += 1
                # Recreate contacts from the current input after a real up/down
                # gap. This is an explicit recovery action, never an automatic
                # periodic release that would interrupt intentional long holds.
                await asyncio.sleep(0.025)
                next_tick = time.monotonic()
                on_status(RuntimeStatus(True, (), (), frames, send_ms, 0, "触点已释放，下一次采样会从中心重建。"))
                previous_tick = tick
                continue
            # Never let a button already held when starting become an unintended tap.
            if not ready:
                ready = (
                    not state.buttons and max(abs(state.lx), abs(state.ly), abs(state.rx), abs(state.ry)) <= profile.deadzone
                    and max(state.lt, state.rt) <= min(profile.threshold, 0.05)
                )
            frame = engine.update(state, tick) if ready else None
            if frame is not None:
                before = time.perf_counter()
                await backend.send(frame)
                sent = time.perf_counter()
                send_ms = (sent - before) * 1000
                send_durations.append(send_ms)
                host_processing_durations.append((sent - read_completed) * 1000)
                frames += 1
            if tick - last_status >= 0.1 or not started:
                on_status(RuntimeStatus(
                    True, tuple(engine.active_contacts), tuple(engine.dropped_inputs), frames,
                    send_ms, (tick - previous_tick) * 1000,
                    "映射运行中" if ready else "请先松开全部按键，并将摇杆回中。",
                    latency=_latency_snapshot(poll_intervals, send_durations, host_processing_durations),
                ))
                last_status = tick
                started = True
            previous_tick = tick
            # Keep a stable cadence instead of adding timer overshoot every tick.
            # A stalled send drops the missed schedule; it never replays inputs.
            now = time.monotonic()
            next_tick = max(next_tick + period, now)
            await asyncio.sleep(max(0.0, next_tick - now))
    finally:
        release = engine.release_all()
        if release:
            try:
                await asyncio.wait_for(backend.send(release), timeout=1.25)
            except Exception as exc:
                raise RuntimeError("停止时释放触点失败；请在 iPad 上确认触摸已结束，必要时重开游戏。") from exc
