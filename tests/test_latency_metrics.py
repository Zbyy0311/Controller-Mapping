from threading import Event

import pytest

import controller_mapper.runtime as runtime
from controller_mapper.model import ControllerState, Point, Profile, StickRegion


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def perf_counter(self):
        return self.now

    def advance_ms(self, duration_ms):
        self.now += duration_ms / 1000.0


class AlternatingReader:
    def __init__(self, clock):
        self.clock = clock
        self.reads = 0

    def read(self):
        self.clock.advance_ms(3)
        self.reads += 1
        return ControllerState(lx=0.6 if self.reads % 2 else -0.6)


class TimedBackend:
    def __init__(self, clock, stop, poll_sends):
        self.clock = clock
        self.stop = stop
        self.poll_sends = poll_sends

    async def send(self, contacts):
        if all(contact.touching for contact in contacts):
            self.poll_sends += 1
            if self.poll_sends <= 20:
                duration_ms = 40
            else:
                duration_ms = (1, 2, 3, 4, 5)[(self.poll_sends - 21) % 5]
            if self.poll_sends == self.poll_sends_target:
                self.stop.set()
        else:
            duration_ms = 7
        self.clock.advance_ms(duration_ms)

    @property
    def poll_sends_target(self):
        return 630


def test_latency_metrics_use_bounded_recent_windows_and_host_clock(monkeypatch):
    clock = FakeClock()
    stop = Event()
    statuses = []

    async def fake_sleep(duration):
        clock.advance_ms(duration * 1000)

    monkeypatch.setattr(runtime.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(runtime.time, "perf_counter", clock.perf_counter)
    monkeypatch.setattr(runtime.asyncio, "sleep", fake_sleep)

    profile = Profile(
        "latency-test",
        StickRegion(Point(0.5, 0.5), Point(0.2, 0.2)),
        deadzone=0.1,
        poll_hz=100,
    )
    reader = AlternatingReader(clock)
    backend = TimedBackend(clock, stop, 0)

    async def run():
        await runtime.run_mapping(
            profile,
            reader,
            backend,
            stop,
            statuses.append,
            require_neutral=False,
        )

    import asyncio

    asyncio.run(run())

    assert reader.reads == 630
    latency = statuses[-1].latency
    assert latency is not None
    assert latency["samples"] == 600
    for field in ("p50", "p95", "max"):
        assert latency["sample_interval_ms"][field] == pytest.approx(10.0)
    assert latency["send_ms"] == {
        "p50": pytest.approx(3.0),
        "p95": pytest.approx(5.0),
        "max": pytest.approx(5.0),
    }
    assert latency["host_processing_ms"] == {
        "p50": pytest.approx(3.0),
        "p95": pytest.approx(5.0),
        "max": pytest.approx(5.0),
    }
    assert latency["sample_hz"] == pytest.approx(100.0)
    assert latency["sample_wait_estimate_ms"] == pytest.approx(5.0)


def test_runtime_status_keeps_old_positional_constructor_compatible():
    status = runtime.RuntimeStatus(True, (), (), 0, 0.0, 0.0, "ok")
    assert status.latency is None
