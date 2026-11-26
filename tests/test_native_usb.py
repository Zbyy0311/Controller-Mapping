import asyncio
import struct
from types import SimpleNamespace

import pytest

from controller_mapper.native_usb import NativeUsbCapture, read_packet, worker_command
from controller_mapper.native_usb_worker import nv12_to_i420, packet, validate_filter_stack


def test_native_start_requests_standard_quicktime_negotiation_without_a_second_apple_session(monkeypatch):
    import ctypes as C
    from controller_mapper import native_usb_worker as worker
    seen = []
    monkeypatch.setattr(worker, "check_target_filter_stack", lambda _: None)
    monkeypatch.setattr(worker, "prepare_configuration_helper", lambda _: None)
    class Dll:
        def im_session_create(self, udid, pointer, _handle):
            options = C.cast(pointer, C.POINTER(worker.CaptureOptions)).contents
            seen.append((udid, list(options.reserved), options.width, options.height))
            return 0
    core = object.__new__(worker.NativeCore)
    core.dll, core.handle = Dll(), C.c_uint64()
    core.start("exact-fixture")
    assert seen == [("exact-fixture", [0, 0, 0, 0, 1], 0, 0)]


def test_usbdk_configuration_mismatch_explains_actual_capability_and_preserves_original_reason(tmp_path, monkeypatch, capsys):
    from controller_mapper.native_usb_worker import capture_status_error
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    detail = "采集失败：QuickTime configuration is not active on the owned UsbDk handle: expected=5, actual=1"
    error = capture_status_error(detail)
    assert isinstance(error, RuntimeError)
    assert "配置 1" in str(error) and "配置 5" in str(error)
    assert "兼容 USB" in str(error)
    assert str((tmp_path / "Controller Mapping/logs/native-usb.log").resolve()) in str(error)
    assert detail in capsys.readouterr().err
    assert str(capture_status_error("another real capture error")) == "another real capture error"


def test_known_conflicting_filter_stack_is_rejected_before_capture_can_activate():
    validate_filter_stack([], ["AppleLowerFilter"])
    validate_filter_stack(["libusb0"], [])
    with pytest.raises(RuntimeError, match="已知冲突"):
        validate_filter_stack(["LiBuSb0"], ["AppleLowerFilter"])


def test_native_nv12_chroma_is_deinterleaved_without_downscaling_or_luma_changes():
    pixels = bytes(range(16)) + bytes((20, 40, 21, 41, 22, 42, 23, 43))
    meta, data = nv12_to_i420(4, 4, pixels)
    assert data == bytes(range(16)) + bytes((20, 21, 22, 23)) + bytes((40, 41, 42, 43))
    assert meta["planeSizes"] == [16, 4, 4]
    assert meta["strides"] == [4, 2, 2]
    assert meta["captureBackend"] == "quicktime"
    assert meta["fullRange"] is True
    for width, height, body in ((3, 4, pixels), (0, 4, pixels), (4, 4, pixels[:-1]), (8194, 4, pixels)):
        with pytest.raises(ValueError):
            nv12_to_i420(width, height, body)


async def test_native_worker_pipe_preserves_dimensions_and_rejects_oversized_header_before_body():
    reader = asyncio.StreamReader()
    meta, data = nv12_to_i420(4, 2, bytes(range(12)))
    wire = packet(2, meta, data)
    for value in wire:
        reader.feed_data(bytes((value,)))
    reader.feed_eof()
    assert await read_packet(reader) == (2, meta, data)

    for kind, metadata, payload in ((1, {"phase": "waiting"}, b"pixels"),
                                    (2, {**meta, "strides": [0, 0, 0]}, data),
                                    (2, {**meta, "width": 8194}, data)):
        reader = asyncio.StreamReader()
        reader.feed_data(packet(kind, metadata, payload))
        with pytest.raises(ValueError):
            await read_packet(reader)
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("<4sBBHII", b"CMU1", 1, 2, 0, 1, 64 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match="invalid"):
        await read_packet(reader)


async def test_native_host_error_fails_first_frame_and_cleanup_closes_stdin_without_killing():
    errors = []
    host = NativeUsbCapture("fixture", lambda *args: pytest.fail("No frame should arrive"), errors.append)
    reader = asyncio.StreamReader()
    reader.feed_data(packet(1, {"phase": "error", "error": "fixture driver unavailable"}))
    reader.feed_eof()
    closed = []

    async def exited():
        process.returncode = 0
        return 0

    process = SimpleNamespace(stdout=reader, stdin=SimpleNamespace(close=lambda: closed.append(True)),
                              wait=exited, returncode=None)
    host.process = process
    host.first_frame = asyncio.get_running_loop().create_future()
    host.reader_task = asyncio.create_task(host._read())
    with pytest.raises(RuntimeError, match="原生 USB 启动失败.*driver unavailable") as failed:
        await host.first_frame
    assert errors == [failed.value]
    assert "采集中断" not in str(failed.value)
    await asyncio.gather(host.close(), host.close())
    assert closed == [True]


async def test_native_host_failure_after_real_frame_is_reported_as_interruption():
    errors, frames = [], []
    host = NativeUsbCapture("fixture", lambda *args: frames.append(args), errors.append)
    reader = asyncio.StreamReader()
    meta, data = nv12_to_i420(4, 2, bytes(range(12)))
    reader.feed_data(packet(2, meta, data))
    reader.feed_data(packet(1, {"phase": "error", "error": "device disconnected"}))
    reader.feed_eof()
    host.process = SimpleNamespace(stdout=reader)
    host.first_frame = asyncio.get_running_loop().create_future()
    await host._read()
    assert await host.first_frame is True
    assert frames == [(meta, data)]
    assert len(errors) == 1
    assert str(errors[0]) == "原生 USB 采集中断：device disconnected"


async def test_worker_mux_capability_is_scoped_to_capture_and_revoked_on_error():
    udid = "00008110-00123D090285401E"
    endpoint = {"host": "127.0.0.1", "port": 12345, "token": "a" * 64, "udid": udid}
    errors = []
    host = NativeUsbCapture(udid, lambda *_: None, errors.append)
    reader = asyncio.StreamReader()
    reader.feed_data(packet(1, {"phase": "mux-ready", "endpoint": endpoint}))
    meta, data = nv12_to_i420(4, 2, bytes(range(12)))
    reader.feed_data(packet(2, meta, data))
    host.process = SimpleNamespace(stdout=reader)
    host.first_frame = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(host._read())
    await host.first_frame
    assert host.mux_endpoint == endpoint
    reader.feed_data(packet(1, {"phase": "error", "error": "owner stopped"}))
    await task
    assert host.mux_endpoint is None
    assert "采集中断" in str(errors[0])


@pytest.mark.parametrize("update", [{"host": "198.51.100.1"}, {"udid": "00008110-00123D090285401F"}])
async def test_worker_cannot_publish_a_remote_or_other_device_mux(update):
    udid = "00008110-00123D090285401E"
    endpoint = {"host": "127.0.0.1", "port": 12345, "token": "a" * 64, "udid": udid, **update}
    host = NativeUsbCapture(udid, lambda *_: pytest.fail("No frame expected"), lambda _: None)
    reader = asyncio.StreamReader()
    reader.feed_data(packet(1, {"phase": "mux-ready", "endpoint": endpoint}))
    host.process = SimpleNamespace(stdout=reader)
    host.first_frame = asyncio.get_running_loop().create_future()
    await host._read()
    with pytest.raises(RuntimeError):
        await host.first_frame
    assert host.mux_endpoint is None


@pytest.mark.parametrize("detail", [
    "backend_attempts=libusb0:target_not_found; libusb1:target_not_found; usbdk:LIBUSB_ERROR_NOT_FOUND (-5)",
    "libusb1:target_not_openable; LIBUSB_ERROR_ACCESS (-3)",
])
def test_native_startup_error_preserves_backend_diagnostics_and_absolute_log_path(monkeypatch, tmp_path, capsys, detail):
    import ctypes
    from controller_mapper import native_usb_worker as worker
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(worker, "check_target_filter_stack", lambda _: None)
    monkeypatch.setattr(worker, "prepare_configuration_helper", lambda _: None)
    core = worker.NativeCore.__new__(worker.NativeCore)
    core.handle = ctypes.c_uint64()
    core.dll = SimpleNamespace(im_session_create=lambda *_: -4, im_last_error=lambda: detail)
    with pytest.raises(RuntimeError) as failed:
        core.start("fixture")
    expected_log = tmp_path / "Controller Mapping" / "logs" / "native-usb.log"
    assert str(expected_log.resolve()) in str(failed.value)
    assert detail in capsys.readouterr().err
    if "target_not_found" in detail:
        assert "清晰优先" in str(failed.value)
        assert "检测到 iPad 不代表原生采集可用" in str(failed.value)
    else:
        assert detail in str(failed.value)
    assert not expected_log.exists()


def test_worker_command_keeps_udid_as_one_argument_and_uses_frozen_dispatch(monkeypatch):
    monkeypatch.setattr("sys.frozen", False, raising=False)
    assert worker_command("exact usb device")[-1] == "exact usb device"
    assert "controller_mapper.native_usb_worker" in worker_command("fixture")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    assert worker_command("fixture")[1:] == ["--native-usb-worker", "--udid", "fixture"]


async def test_cancelled_close_keeps_restoration_owned_and_second_close_waits_for_it():
    host = NativeUsbCapture("fixture", lambda *_: None, lambda *_: None)
    finish, started, stdin_closes = asyncio.Event(), asyncio.Event(), []

    async def wait():
        started.set()
        await finish.wait()
        process.returncode = 0
        return 0

    process = SimpleNamespace(stdin=SimpleNamespace(close=lambda: stdin_closes.append(True)),
                              wait=wait, returncode=None)
    host.process = process
    close = asyncio.create_task(host.close())
    await started.wait()
    close.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close
    assert not host.close_task.done()
    retry = asyncio.create_task(host.close())
    finish.set()
    await retry
    assert stdin_closes == [True]


async def test_native_video_is_independent_and_multitouch_auth_opens_only_when_mapping_requests_it(monkeypatch):
    from controller_mapper import usb_media, native_usb, native_touch
    from pymobiledevice3 import lockdown
    order, frames = [], []
    parent = usb_media.CoreDeviceMediaSession("fixture", lambda *args: frames.append(args), lambda _: None)
    parent.decoder.prepare = lambda: None
    parent.set_video(True, "native")

    async def create_device(**kwargs):
        pytest.fail("Native capture must not require Apple usbmuxd when WDM owns the parent")

    class FakeCapture:
        def __init__(self, udid, on_frame, on_error): pass
        async def start(self): order.append("native-start")
        async def close(self): order.append("native-close")

    class FakeCompanion:
        def __init__(self, capture, _):
            assert isinstance(capture, FakeCapture)
            order.append("auth-create")
        async def __aenter__(self): order.extend(("auth-start", "hid-open"))
        async def send(self, contacts): order.append(tuple(contacts))
        async def __aexit__(self, *_): order.append("auth-close")

    monkeypatch.setattr(lockdown, "create_using_usbmux", create_device)
    monkeypatch.setattr(native_usb, "NativeUsbCapture", FakeCapture)
    monkeypatch.setattr(native_touch, "NativeTouchSession", FakeCompanion)
    await parent.__aenter__()
    assert order == ["native-start"]
    parent._native_frame({"width": 4}, b"real-native-frame")
    assert len(frames) == 1
    await parent.send(("held-contact",))
    assert order == ["native-start", "auth-create", "auth-start", "hid-open", ("held-contact",)]
    parent.set_video(False)
    parent._native_frame({}, b"hidden")
    assert len(frames) == 1
    assert not any(item == "native-close" for item in order)
    await parent.__aexit__(None, None, None)
    assert order[-2:] == ["auth-close", "native-close"]
