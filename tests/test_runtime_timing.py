import asyncio
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace

import pytest

import controller_mapper.runtime as runtime
from controller_mapper.model import ControllerState, Point, Profile, StickRegion


@pytest.mark.parametrize('failure', [False, True])
def test_windows_timer_request_is_balanced_even_on_failure(monkeypatch, failure):
    calls = []

    def begin(period):
        calls.append(('begin', period))
        return 0

    def end(period):
        calls.append(('end', period))
        return 0

    monkeypatch.setattr(runtime.sys, 'platform', 'win32')
    monkeypatch.setattr(runtime.ctypes, 'WinDLL', lambda _: SimpleNamespace(timeBeginPeriod=begin, timeEndPeriod=end), raising=False)
    with pytest.raises(RuntimeError) if failure else nullcontext():
        with runtime._mapping_timer_resolution():
            if failure:
                raise RuntimeError('send failed')
    assert calls == [('begin', 1), ('end', 1)]


def test_timer_api_failure_does_not_block_mapping_cleanup(monkeypatch):
    def unavailable(_):
        raise OSError('timer unavailable')
    monkeypatch.setattr(runtime.sys, 'platform', 'win32')
    monkeypatch.setattr(runtime.ctypes, 'WinDLL', unavailable, raising=False)
    with runtime._mapping_timer_resolution():
        pass


@pytest.mark.parametrize('send_ms', [0, 40])
def test_mapping_cadence_compensates_overshoot_without_replaying_stale_inputs(monkeypatch, send_ms):
    now = [0.0]
    reads = []
    stop = Event()
    frames = []

    def clock():
        return now[0]

    async def sleep(duration):
        # Model a timer waking two milliseconds late, but keep zero-delay yields immediate.
        now[0] += duration + (0.002 if duration else 0)

    class Reader:
        def read(self):
            reads.append(now[0])
            if len(reads) == 8:
                stop.set()
            return ControllerState(lx=0.8 if len(reads) % 2 else -0.8)

    class Backend:
        async def send(self, contacts):
            frames.append(tuple(contacts))
            now[0] += send_ms / 1000

    monkeypatch.setattr(runtime.time, 'monotonic', clock)
    monkeypatch.setattr(runtime.time, 'perf_counter', clock)
    monkeypatch.setattr(runtime.asyncio, 'sleep', sleep)
    monkeypatch.setattr(runtime, '_mapping_timer_resolution', nullcontext)
    profile = Profile('timing', StickRegion(Point(.5, .5), Point(.2, .2)), poll_hz=100)
    asyncio.run(runtime.run_mapping(profile, Reader(), Backend(), stop, require_neutral=False))

    assert len(reads) == 8
    if send_ms:
        assert reads == pytest.approx([i * .04 for i in range(8)])
    else:
        assert reads[1:] == pytest.approx([i * .01 + .002 for i in range(1, 8)])
    # A slow transport never adds queued copies and release is still the final frame.
    assert len(frames) == len(reads) + 1
    assert all(not contact.touching for contact in frames[-1])


@pytest.mark.parametrize('send_ms', [0, 4])
def test_500hz_run_keeps_sampled_button_edges_and_does_not_queue_slow_sends(monkeypatch, send_ms):
    now = [0.0]
    reads, frames = [], []
    stop = Event()

    async def sleep(duration):
        now[0] += duration

    class Reader:
        def read(self):
            reads.append(now[0])
            if len(reads) == 8:
                stop.set()
            return ControllerState(buttons=frozenset({'a'}) if len(reads) % 2 else frozenset())

    class Backend:
        async def send(self, contacts):
            frames.append(tuple(contacts))
            now[0] += send_ms / 1000

    monkeypatch.setattr(runtime.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(runtime.time, 'perf_counter', lambda: now[0])
    monkeypatch.setattr(runtime.asyncio, 'sleep', sleep)
    monkeypatch.setattr(runtime, '_mapping_timer_resolution', nullcontext)
    profile = Profile('500hz', StickRegion(Point(.5, .5), Point(.2, .2)), buttons={'a': Point(.8, .8)}, poll_hz=500)
    asyncio.run(runtime.run_mapping(profile, Reader(), Backend(), stop, require_neutral=False))

    assert reads == pytest.approx([i * max(.002, send_ms / 1000) for i in range(8)])
    assert [frame[0].touching for frame in frames] == [True, False] * 4
