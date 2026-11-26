import asyncio
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from controller_mapper.native_usb_worker import HEADER, _capture
from controller_mapper.native_video_output import NativeVideoOutput


def _read_packets(data):
    packets = []
    offset = 0
    while offset < len(data):
        magic, version, kind, _, metadata_size, payload_size = HEADER.unpack_from(data, offset)
        assert magic == b"CMU1"
        assert version == 1
        offset += HEADER.size
        metadata = json.loads(data[offset:offset + metadata_size])
        offset += metadata_size
        payload = data[offset:offset + payload_size]
        assert len(payload) == payload_size
        offset += payload_size
        packets.append((kind, metadata, payload))
    return packets


def test_bytesio_output_preserves_packet_format_and_control_order():
    output = BytesIO()
    writer = NativeVideoOutput(output).start()
    writer.write_control(1, {"phase": "waiting"})
    writer.write_control(1, {"phase": "mux-ready", "endpoint": {"port": 1234}})
    writer.write_frame({"width": 2, "height": 2}, b"frame-data")

    assert writer.close(timeout=1)
    assert _read_packets(output.getvalue()) == [
        (1, {"phase": "waiting"}, b""),
        (1, {"phase": "mux-ready", "endpoint": {"port": 1234}}, b""),
        (2, {"width": 2, "height": 2}, b"frame-data"),
    ]


def test_stalled_video_write_keeps_only_latest_frame_and_bounds_control_queue():
    started = threading.Event()
    release = threading.Event()
    written = []

    class StalledOutput:
        def write(self, data):
            blob = bytes(data)
            if blob.startswith(b"CMU1"):
                kind = HEADER.unpack_from(blob)[2]
                if kind == 2 and not started.is_set():
                    started.set()
                    release.wait()
            written.append(blob)
            return len(data)

        def flush(self):
            pass

    output = StalledOutput()
    writer = NativeVideoOutput(output, control_capacity=3).start()
    try:
        writer.write_control(1, {"phase": "waiting"})
        first_frame = b"a" * (1024 * 1024)
        writer.write_frame({"frame": 1}, first_frame)
        assert started.wait(1)

        writer.write_control(1, {"phase": "mux-ready"})
        for index in range(2, 20):
            writer.write_frame({"frame": index}, bytes([index]) * len(first_frame))
        writer.write_control(1, {"phase": "state-a"})
        writer.write_control(1, {"phase": "state-b"})
        writer.write_control(1, {"phase": "error", "error": "fixture"}, terminal=True)
        writer.write_control(1, {"phase": "cleanup-error"}, terminal=True)

        assert writer.pending_frame_count == 1
        assert writer.max_pending_frame_count == 1
        assert writer.buffered_frame_bytes == 2 * len(first_frame)
        assert writer.max_buffered_frame_bytes <= 2 * len(first_frame)
        assert writer.queued_control_count == 5

        with pytest.raises(RuntimeError, match="control queue is full"):
            writer.write_control(1, {"phase": "state-overflow"})
        assert writer.queued_control_count == 5
    finally:
        release.set()
        assert writer.close(timeout=2)

    packets = _read_packets(b"".join(written))
    assert [kind for kind, _, _ in packets] == [1, 2, 1, 2, 1, 1, 1, 1]
    controls = [metadata["phase"] for kind, metadata, _ in packets if kind == 1]
    assert controls == ["waiting", "mux-ready", "state-a", "state-b", "error", "cleanup-error"]
    assert [metadata["frame"] for kind, metadata, _ in packets if kind == 2] == [1, 19]
    assert writer.pending_frame_count == 0


def test_blocked_write_close_has_a_fixed_wait_and_does_not_own_core():
    entered = threading.Event()
    release = threading.Event()

    class BlockedOutput:
        def write(self, data):
            entered.set()
            release.wait()
            return len(data)

        def flush(self):
            pass

    writer = NativeVideoOutput(BlockedOutput()).start()
    writer.write_control(1, {"phase": "waiting"})
    assert entered.wait(1)
    started = time.monotonic()
    assert writer.close(timeout=0.03) is False
    assert time.monotonic() - started < 0.5
    assert not hasattr(writer, "core")

    release.set()
    assert writer.close(timeout=1)


def test_output_write_failure_is_recorded_and_rejects_future_packets():
    failed = threading.Event()

    class BrokenOutput:
        def write(self, _data):
            failed.set()
            raise BrokenPipeError("fixture pipe closed")

        def flush(self):
            pass

    writer = NativeVideoOutput(BrokenOutput()).start()
    writer.write_control(1, {"phase": "waiting"})
    assert failed.wait(1)
    deadline = time.monotonic() + 1
    while writer.failure is None and time.monotonic() < deadline:
        time.sleep(0.001)

    assert isinstance(writer.failure, BrokenPipeError)
    with pytest.raises(RuntimeError, match="Native video output failed"):
        writer.raise_if_failed()
    with pytest.raises(RuntimeError, match="Native video output failed"):
        writer.write_control(1, {"phase": "error"})
    assert writer.close(timeout=1)


@pytest.mark.asyncio
async def test_stalled_pipe_does_not_pause_capture_loop_or_shared_mux_tasks(monkeypatch):
    from controller_mapper import native_mux

    entered = threading.Event()
    release = threading.Event()

    class StalledOutput:
        def write(self, data):
            blob = bytes(data)
            if blob.startswith(b"CMU1") and HEADER.unpack_from(blob)[2] == 2 and not entered.is_set():
                entered.set()
                release.wait()
            return len(data)

        def flush(self):
            pass

    relay_ticks = 0
    bridge_closed = False

    class FakeBridge:
        def __init__(self, _core, _udid, _identity):
            pass

        async def start(self):
            async def relay_work():
                nonlocal relay_ticks
                while True:
                    relay_ticks += 1
                    await asyncio.sleep(0)

            self.relay_task = asyncio.create_task(relay_work())
            await asyncio.sleep(0)
            return {"host": "127.0.0.1", "port": 1234, "token": "fixture"}

        async def close(self):
            nonlocal bridge_closed
            bridge_closed = True
            self.relay_task.cancel()
            await asyncio.gather(self.relay_task, return_exceptions=True)

    class FakeCore:
        mux_available = True

        def __init__(self, stop):
            self.frames = 0
            self.stop = stop

        def start(self, _udid):
            pass

        def frame(self, _previous):
            self.frames += 1
            if self.frames == 8:
                self.stop.set()
            return self.frames, {"frame": self.frames}, b"fixture-frame"

        def status(self):
            pass

    monkeypatch.setattr(native_mux, "NativeMuxBridge", FakeBridge)
    stop = threading.Event()
    core = FakeCore(stop)
    output = NativeVideoOutput(StalledOutput()).start()
    try:
        await asyncio.wait_for(
            _capture(core, SimpleNamespace(udid="fixture"), output, {"buid": "fixture"}, stop=stop),
            timeout=1,
        )

        assert entered.is_set()
        assert core.frames == 8
        assert relay_ticks > 0
        assert bridge_closed
        assert output.max_pending_frame_count == 1
        assert output.max_buffered_frame_bytes <= 2 * len(b"fixture-frame")

        started = time.monotonic()
        assert output.close(timeout=0.03) is False
        assert time.monotonic() - started < 0.5
    finally:
        release.set()
        assert output.close(timeout=1)


def test_raw_stdout_pipe_backpressure_allows_natural_child_exit(tmp_path):
    marker = tmp_path / "cleanup.json"
    project_root = Path(__file__).resolve().parents[1]
    child = r"""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, sys.argv[2])
from controller_mapper.native_video_output import NativeVideoOutput

marker = Path(sys.argv[1])
output = NativeVideoOutput(sys.stdout.buffer.raw).start()
payload = b"x" * (16 * 1024 * 1024)
output.write_frame({"fixture": "blocked-stdout"}, payload)
deadline = time.monotonic() + 1.5
while (output.pending_frame_count or output.buffered_frame_bytes < len(payload)) and time.monotonic() < deadline:
    time.sleep(0.005)
time.sleep(0.1)
active_bytes = output.buffered_frame_bytes
if output.pending_frame_count or active_bytes != len(payload):
    raise RuntimeError(f"stdout pipe did not retain the blocked frame: {active_bytes}")

marker.write_text(json.dumps({"cleanup_started": True}), encoding="utf-8")
close_started = time.monotonic()
closed = output.close(timeout=0.1)
close_elapsed = time.monotonic() - close_started
marker.write_text(json.dumps({
    "cleanup_started": True,
    "active_bytes": active_bytes,
    "close_returned": closed,
    "close_elapsed": close_elapsed,
}), encoding="utf-8")
"""
    process = subprocess.Popen(
        [sys.executable, "-c", child, str(marker), str(project_root)],
        cwd=project_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        try:
            exit_code = process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2.0)
            stderr = process.stderr.read().decode("utf-8", errors="replace")
            pytest.fail(f"child did not naturally exit with blocked raw stdout; stderr={stderr}")
        stderr = process.stderr.read().decode("utf-8", errors="replace")
        assert exit_code == 0, stderr
        assert marker.is_file(), "child did not write its independent cleanup marker"
        cleanup = json.loads(marker.read_text(encoding="utf-8"))
        assert cleanup["cleanup_started"] is True
        assert cleanup["active_bytes"] == 16 * 1024 * 1024
        assert cleanup["close_returned"] is False
        assert cleanup["close_elapsed"] < 0.75
    finally:
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()


@pytest.mark.parametrize("failure_stage", ["constructor", "start"])
def test_output_initialization_failure_is_preserved_without_none_write_control(
    monkeypatch, tmp_path, capsys, failure_stage
):
    from controller_mapper import native_usb_worker, native_video_output

    monkeypatch.setattr(native_usb_worker, "native_log_path", lambda: tmp_path / "native.log")
    if failure_stage == "constructor":
        def fail_constructor(_output):
            raise RuntimeError("fixture constructor failure")

        monkeypatch.setattr(native_video_output, "NativeVideoOutput", fail_constructor)
    else:
        def fail_start(_writer):
            raise RuntimeError("fixture start failure")

        monkeypatch.setattr(native_video_output.NativeVideoOutput, "start", fail_start)

    assert native_usb_worker.main(["--udid", "fixture"]) == 1
    error = capsys.readouterr().err
    assert f"fixture {failure_stage} failure" in error
